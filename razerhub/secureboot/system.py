"""Read-only inspection of the machine: enrolled keys, kernel modules, requirements.

Nothing here needs root or changes anything. The parsers take text so they can be
tested without the tools they read from.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from ..i18n import tr
from . import UBLUE_CERT, UBLUE_CERT_SHA1, UBLUE_SIGNER, modsig, ublue_cert

ROOT_STATE = Path("/var/lib/razerhub/secureboot/state.json")
DNF_CONF = Path("/etc/dnf/dnf.conf")
MODULES_DIR = Path("/lib/modules")
HOLD_BEGIN = "# razerhub-secureboot: begin (managed by RazerHub, see `razerhub secureboot`)"
HOLD_PREVIOUS = "# razerhub-secureboot: previous"
HOLD_END = "# razerhub-secureboot: end"

FEDORA_CA_SHA1 = "2b:b0:10:e2:4d:94:c6:32:24:58:89:ba:aa:9e:d0:f3:d5:ef:1f:68"
# Verified by fingerprint.
TRUSTED_KEYS = {FEDORA_CA_SHA1: "Fedora", UBLUE_CERT_SHA1: "Universal Blue"}
# Named on Epic's published list of accepted keys; recognised here by name only, so they are
# left alone but not vouched for.
NAMED_KEYS = ("Canonical Ltd. Master Certificate Authority", "Debian Secure Boot CA", "openSUSE Secure Boot CA",
              "SUSE Linux Enterprise Secure Boot CA", "Rocky Linux Secure Boot Root CA", "AlmaLinux Secure Boot CA",
              "Microsoft Corporation UEFI CA", "Fedora Secure Boot CA")

# The module sets Universal Blue publishes signed, and where each one lives.
#   image: ghcr.io/ublue-os/<image>, rpm: package inside it, dest: directory under /lib/modules/<kernel>/
KMODS = {
    "openrazer": {"title": "OpenRazer", "image": "akmods", "rpm": "kmod-openrazer", "dest": "extra/openrazer",
                  "names": ("razerkbd", "razermouse", "razeraccessory", "razerkraken")},
    "nvidia": {"title": "NVIDIA", "image": "akmods-nvidia-open", "rpm": "kmod-nvidia", "dest": "extra/nvidia",
               "names": ("nvidia", "nvidia-modeset", "nvidia-drm", "nvidia-uvm", "nvidia-peermem")},
}
KERNEL_PACKAGES = ("kernel", "kernel-core", "kernel-modules", "kernel-modules-core", "kernel-modules-extra",
                   "kernel-devel", "kernel-devel-matched", "kernel-uki-virt")
# Fedora's own kernels: 7.3.6-300.fc45.x86_64, or 7.4.0-0.rc1.20261201gitabc.12.fc46.x86_64 on Rawhide.
# Kernels from COPRs (CachyOS, Nobara...) carry a name in the release and have no signed drivers.
STOCK_KERNEL = re.compile(r"^\d+\.\d+\.\d+-(\d+|0\.rc\d+\.[\w.]+)\.fc\d+\.(x86_64|aarch64)$")
NVIDIA_PACKAGES = re.compile(r"^(akmod-nvidia|xorg-x11-drv-nvidia.*|nvidia-settings|nvidia-modprobe|"
                             r"nvidia-persistenced|nvidia-xconfig)$")


def read(path: str | Path, default: str = "") -> str:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return default


def run(*cmd: str, timeout: int = 30) -> str:
    """stdout+stderr of a command, "" when it is missing or times out."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout + r.stderr


# --- Machine Owner Keys -----------------------------------------------------------------

@dataclass
class MokKey:
    sha1: str
    subject: str
    cn: str
    trust: str = "foreign"        # trusted | named | foreign
    origin: str = ""              # where it came from, for the user
    used_by: list[str] = field(default_factory=list)   # drivers on disk signed with it

    @property
    def removable(self) -> bool:
        return self.trust == "foreign"


def parse_mok_list(text: str) -> list[MokKey]:
    """Parse `mokutil --list-enrolled`."""
    keys = []
    for block in re.split(r"(?m)^\[key \d+\]\s*$", text)[1:]:
        fp = re.search(r"SHA1 Fingerprint:\s*([0-9A-Fa-f:]+)", block)
        subject = re.search(r"(?m)^\s*Subject:\s*(.+)$", block)
        if not fp or not subject:
            continue
        subj = subject.group(1).strip()
        cn = re.search(r"CN\s*=\s*([^,/]+)", subj)
        keys.append(classify_key(MokKey(fp.group(1).lower(), subj, cn.group(1).strip() if cn else subj)))
    return keys


def classify_key(key: MokKey) -> MokKey:
    if key.sha1 in TRUSTED_KEYS:
        key.trust, key.origin = "trusted", TRUSTED_KEYS[key.sha1]
    elif any(name in key.subject for name in NAMED_KEYS):
        key.trust, key.origin = "named", tr("a distribution key (recognised by name only)")
    elif "akmods@" in key.subject:
        key.origin = tr("created on this computer by akmods, to sign drivers built here")
    elif "DKMS" in key.subject:
        key.origin = tr("created on this computer by DKMS, to sign drivers built here")
    elif "ventoy" in key.subject.lower():
        key.origin = tr("installed by a Ventoy USB stick")
    elif re.search(r"virtualbox|vbox", key.subject, re.I):
        key.origin = tr("created for VirtualBox's drivers")
    else:
        key.origin = tr("unknown origin")
    return key


def ublue_key_state(enrolled: list[MokKey]) -> str:
    """enrolled | pending (waiting for the blue screen at the next boot) | absent"""
    if any(k.sha1 == UBLUE_CERT_SHA1 for k in enrolled):
        return "enrolled"
    return "pending" if "enrollment request" in run("mokutil", "--test-key", str(UBLUE_CERT)) else "absent"


# --- kernel modules ---------------------------------------------------------------------

@dataclass
class Module:
    name: str
    path: str
    signer: str
    ublue: bool       # carries a valid Universal Blue signature
    loaded: bool


@dataclass
class ModuleSet:
    id: str
    title: str
    wanted: bool = False          # this machine uses it
    version: str = ""             # version of what is installed now
    builder: str = ""             # dkms | akmods | "" (prebuilt or unknown)
    modules: list[Module] = field(default_factory=list)   # for the running kernel
    stray: list[str] = field(default_factory=list)        # second copies that would shadow ours
    blocker: str = ""             # why RazerHub cannot handle it ("" = it can)

    @property
    def signed(self) -> bool:
        return bool(self.modules) and all(m.ublue for m in self.modules) and not self.stray


def module_files(kernel: str, name: str) -> list[Path]:
    """Every copy of an out-of-tree module for a kernel (there should be exactly one)."""
    found = []
    for sub in ("updates", "extra", "weak-updates"):
        base = MODULES_DIR / kernel / sub
        for variant in {name, name.replace("-", "_"), name.replace("_", "-")}:
            found += [p for p in base.rglob(f"{variant}.ko*") if p.is_file()]
    return sorted(set(found))


def module_field(path: Path, field_name: str) -> str:
    return run("modinfo", "-F", field_name, str(path)).strip().splitlines()[0] if path.exists() else ""


def parse_dkms_status(text: str) -> dict[str, list[str]]:
    """{module: [versions]} from `dkms status`."""
    out: dict[str, list[str]] = {}
    for m in re.finditer(r"(?m)^([\w.+-]+)/([\w.+~-]+)[,:]", text):
        out.setdefault(m.group(1), [])
        if m.group(2) not in out[m.group(1)]:
            out[m.group(1)].append(m.group(2))
    return out


def rpm_version(package: str) -> str:
    out = run("rpm", "-q", "--qf", "%{VERSION}\n", package).strip()
    return "" if "not installed" in out or not out else out.splitlines()[0]


def module_set(set_id: str, kernel: str, dkms: dict[str, list[str]], cert: bytes) -> ModuleSet:
    spec = KMODS[set_id]
    s = ModuleSet(set_id, spec["title"])
    ours = MODULES_DIR / kernel / spec["dest"]
    for name in spec["names"]:
        files = module_files(kernel, name)
        if not files:
            continue
        keep = next((p for p in files if p.parent == ours), files[0])
        s.stray += [str(p) for p in files if p != keep]
        s.modules.append(Module(name, str(keep), module_field(keep, "signer"), modsig.is_signed_by(keep, cert),
                                Path("/sys/module", name.replace("-", "_")).exists()))
    if set_id == "openrazer":
        s.builder = "dkms" if "openrazer-driver" in dkms else ""
        s.version = (dkms.get("openrazer-driver") or [""])[0] or rpm_version("openrazer-daemon")
        s.wanted = bool(s.modules or s.builder or s.version or list(Path("/usr/src").glob("openrazer-driver-*")))
    else:
        akmod = rpm_version("akmod-nvidia")
        s.builder = "akmods" if akmod else "dkms" if "nvidia" in dkms else ""
        s.version = read("/sys/module/nvidia/version") or rpm_version("xorg-x11-drv-nvidia") or akmod
        # Files of the driver stay behind when the card is replaced by another brand's.
        s.wanted = Path("/sys/module/nvidia").exists() or bool((s.modules or s.builder) and nvidia_card())
        if s.wanted and not s.signed:
            if s.builder == "dkms":
                s.blocker = tr("the NVIDIA driver was built with DKMS; only RPM Fusion's akmod-nvidia is supported")
            elif not s.builder:
                s.blocker = tr("the NVIDIA driver was not installed from RPM Fusion (akmod-nvidia)")
    return s


def signers_on_disk() -> dict[str, list[str]]:
    """{signer name: ["module (kernel)", ...]} for every out-of-tree module of every installed kernel."""
    out: dict[str, list[str]] = {}
    for kdir in sorted(MODULES_DIR.glob("*")):
        for sub in ("extra", "updates"):
            for p in sorted((kdir / sub).rglob("*.ko*")):
                signer = module_field(p, "signer")
                if signer:
                    out.setdefault(signer, []).append(f"{p.name.split('.ko')[0]} ({kdir.name})")
    return out


# --- anti-cheat requirements ------------------------------------------------------------

@dataclass
class Check:
    id: str
    label: str
    ok: bool
    detail: str = ""
    fix: str = ""        # "kernel" = RazerHub adds a kernel option, "firmware" = a firmware setting, "" = nothing to do


def secure_boot_enabled() -> bool:
    try:
        data = Path("/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c").read_bytes()
        return data[-1] == 1
    except (OSError, IndexError):
        return "enabled" in run("mokutil", "--sb-state")


def nvidia_card(devices: Path = Path("/sys/bus/pci/devices")) -> bool:
    return any(read(d / "vendor") == "0x10de" and read(d / "class").startswith("0x03") for d in devices.glob("*"))


def passthrough_off(cmdline: str) -> bool:
    """Whether the kernel was told to keep the IOMMU out of passthrough.

    Epic's launcher looks at the setting, not at each device: it flagged a Fedora that was not in
    passthrough but did not say so, and accepts one that says so although the amdgpu card has a
    direct ("identity") mapping, which the kernel gives some graphics cards whatever the setting is.
    """
    off = False
    for arg in cmdline.split():     # the last one wins
        name, _, value = arg.partition("=")
        if name == "iommu.passthrough":
            off = value.lower() in ("0", "n", "no", "off", "false")
        elif name == "iommu" and "pt" in value.split(","):
            off = False
    return off


def checks() -> list[Check]:
    """The requirements Epic published for Easy Anti-Cheat Linux v2, as far as they can be read."""
    lockdown = read("/sys/kernel/security/lockdown")
    lsm = read("/sys/kernel/security/lsm").split(",")
    iommu = bool(list(Path("/sys/class/iommu").glob("*")))
    cmdline = read("/proc/cmdline")
    # Fedora leaves Intel's IOMMU off unless the firmware or this option asks for it.
    ask_intel = not iommu and "GenuineIntel" in read("/proc/cpuinfo") and "intel_iommu=on" not in cmdline.split()
    sb = secure_boot_enabled()
    return [
        Check("secure_boot", tr("Secure Boot"), sb, tr("enabled") if sb else
              tr("disabled in the firmware settings"), "firmware"),
        Check("tpm", tr("TPM 2.0"), read("/sys/class/tpm/tpm0/tpm_version_major") == "2",
              "" if Path("/sys/class/tpm/tpm0").exists() else tr("no TPM found: enable fTPM / PTT in the firmware "
                                                                 "settings"),
              "firmware"),
        Check("lockdown", tr("Kernel lockdown"), "[integrity]" in lockdown or "[confidentiality]" in lockdown,
              lockdown or tr("not available"), "kernel"),
        Check("kexec", tr("kexec disabled"), read("/proc/sys/kernel/kexec_load_disabled") == "1", "", "kernel"),
        Check("iommu", tr("IOMMU on, passthrough off"), iommu and passthrough_off(cmdline),
              "" if iommu or ask_intel else tr("no IOMMU: enable AMD-Vi / VT-d in the firmware settings"),
              "kernel" if iommu or ask_intel else "firmware"),
        Check("bpf_lsm", tr("BPF security module"), "bpf" in lsm, ",".join(lsm), ""),
    ]


def missing_kernel_args(results: list[Check]) -> list[str]:
    """Kernel options that fix the failing checks RazerHub can fix."""
    failing = {c.id for c in results if not c.ok and c.fix == "kernel"}
    args = []
    if "lockdown" in failing:
        args.append("lockdown=integrity")
    if "iommu" in failing:
        args.append("iommu.passthrough=0")
        if "GenuineIntel" in read("/proc/cpuinfo"):
            args.append("intel_iommu=on")
    if "kexec" in failing:
        args.append("sysctl.kernel.kexec_load_disabled=1")
    return args


# --- dnf holds --------------------------------------------------------------------------

def hold_packages(sets: list[str]) -> list[str]:
    """Packages dnf must not update on its own while these module sets are prebuilt.

    A new kernel, driver or DKMS package would be rebuilt locally and signed with a key the
    anti-cheat rejects (or not signed at all). RazerHub updates them together with the modules.
    """
    hold: list[str] = []
    if "openrazer" in sets:
        hold += ["openrazer-kernel-modules-dkms"]
    if "nvidia" in sets:
        hold += [*KERNEL_PACKAGES, "akmod-nvidia", "kmod-nvidia*", "xorg-x11-drv-nvidia*", "nvidia-settings",
                 "nvidia-modprobe", "nvidia-persistenced"]
    return hold


_HOLD_BLOCK = re.compile(re.escape(HOLD_BEGIN) + r"\n(.*?)" + re.escape(HOLD_END) + r"\n?", re.S)
_EXCLUDE_LINE = re.compile(r"\s*(excludepkgs|exclude)\s*=\s*(.*)$")


def parse_holds(dnf_conf: str) -> list[str]:
    """The packages held by RazerHub's block in dnf.conf."""
    block = _HOLD_BLOCK.search(dnf_conf)
    line = re.search(r"(?m)^excludepkgs\s*=\s*(.*)$", block.group(1)) if block else None
    return [p for p in re.split(r"[,\s]+", line.group(1)) if p] if line else []


def remove_holds(dnf_conf: str) -> str:
    """dnf.conf without RazerHub's block, with the user's own exclude line put back."""
    block = _HOLD_BLOCK.search(dnf_conf)
    if not block:
        return dnf_conf
    previous = re.search(r"(?m)^" + re.escape(HOLD_PREVIOUS) + r" (.*)$", block.group(1))
    return dnf_conf[:block.start()] + (previous.group(1) + "\n" if previous else "") + dnf_conf[block.end():]


def merge_holds(dnf_conf: str, packages: list[str]) -> str:
    """dnf.conf with `packages` excluded from updates, inside a marked block in [main].

    dnf keeps only the last `excludepkgs=` line of a section, so an exclude line the user
    already has is folded into the block (and remembered, for remove_holds) instead of
    being silently overridden.
    """
    lines = remove_holds(dnf_conf).splitlines()
    if not packages:
        return "\n".join(lines) + "\n"
    start = next((i for i, line in enumerate(lines) if line.strip() == "[main]"), None)
    if start is None:
        lines.insert(0, "[main]")
        start = 0
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
    own = [i for i in range(start + 1, end) if _EXCLUDE_LINE.match(lines[i])]
    if len(own) > 1 or (own and own[0] + 1 < end and lines[own[0] + 1][:1] in (" ", "\t")):
        raise ValueError(tr("dnf.conf has an exclude list RazerHub cannot merge safely"))
    existing, remembered, at = [], [], start + 1
    if own:
        at = own[0]
        existing = [p for p in re.split(r"[,\s]+", _EXCLUDE_LINE.match(lines[at]).group(2)) if p]
        remembered = [f"{HOLD_PREVIOUS} {lines[at].strip()}"]
        del lines[at]
    merged = existing + [p for p in packages if p not in existing]
    lines[at:at] = [HOLD_BEGIN, *remembered, "excludepkgs=" + ",".join(merged), HOLD_END]
    return "\n".join(lines) + "\n"


# --- everything together ----------------------------------------------------------------

@dataclass
class Probe:
    supported: bool = False
    unsupported_reason: str = ""
    fedora: str = ""
    kernel: str = ""
    boot_id: str = ""
    keys: list[MokKey] = field(default_factory=list)
    ublue_key: str = "absent"
    sets: dict[str, ModuleSet] = field(default_factory=dict)
    checks: list[Check] = field(default_factory=list)
    holds: list[str] = field(default_factory=list)
    root_state: dict = field(default_factory=dict)

    @property
    def wanted_sets(self) -> list[str]:
        return [k for k, s in self.sets.items() if s.wanted]

    @property
    def foreign_keys(self) -> list[MokKey]:
        return [k for k in self.keys if k.removable]

    def check(self, check_id: str) -> Check:
        return next(c for c in self.checks if c.id == check_id)


def os_release() -> dict[str, str]:
    out = {}
    for line in read("/etc/os-release").splitlines():
        k, _, v = line.partition("=")
        out[k] = v.strip('"')
    return out


def unsupported_reason(osr: dict[str, str], kernel: str) -> str:
    if osr.get("ID") != "fedora":
        return (tr("This assistant works on Fedora with its stock kernel. The signed drivers it installs are built "
                   "for Fedora's kernels and do not fit {system}.", system=osr.get("NAME", "?")))
    if Path("/run/ostree-booted").exists():
        return (tr("This is an image-based Fedora (Silverblue, Kinoite, Bazzite...). Universal Blue images already "
                   "ship signed drivers; nothing to do here."))
    if not STOCK_KERNEL.match(kernel):
        return tr("The running kernel ({kernel}) is not a stock Fedora kernel, so the signed drivers do not fit it.",
                  kernel=kernel)
    if platform.machine() not in ("x86_64", "aarch64"):
        return tr("No signed drivers are published for {machine}.", machine=platform.machine())
    if not Path("/sys/firmware/efi").exists():
        return tr("This computer was started in legacy BIOS mode. Secure Boot needs UEFI.")
    if not shutil.which("mokutil"):
        return tr("The `mokutil` tool is missing (sudo dnf install mokutil).")
    return ""


def probe() -> Probe:
    kernel = platform.release()
    osr = os_release()
    p = Probe(fedora=osr.get("VERSION_ID", ""), kernel=kernel, boot_id=read("/proc/sys/kernel/random/boot_id"))
    p.unsupported_reason = unsupported_reason(osr, kernel)
    p.supported = not p.unsupported_reason
    p.checks = checks()
    if not p.supported:
        return p
    cert = ublue_cert()
    p.keys = parse_mok_list(run("mokutil", "--list-enrolled"))
    signers = signers_on_disk()
    for key in p.keys:
        key.used_by = signers.get(key.cn, [])
    p.ublue_key = ublue_key_state(p.keys)
    dkms = parse_dkms_status(run("dkms", "status")) if shutil.which("dkms") else {}
    p.sets = {sid: module_set(sid, kernel, dkms, cert) for sid in KMODS}
    p.holds = parse_holds(read(DNF_CONF))
    try:
        p.root_state = json.loads(ROOT_STATE.read_text())
    except (OSError, ValueError):
        p.root_state = {}
    return p


def arch_tag() -> str:
    return platform.machine()


def installed_kernels() -> list[str]:
    return sorted(d.name for d in MODULES_DIR.glob("*") if (d / "vmlinuz").exists()
                  or Path("/boot", f"vmlinuz-{d.name}").exists())


def kernel_key(release: str) -> tuple:
    """Sort key for kernel releases such as 7.3.6-300.fc45.x86_64."""
    return tuple((0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.split(r"[.-]", release))


def is_root() -> bool:
    return os.geteuid() == 0
