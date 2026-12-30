#!/usr/bin/python3 -I
"""The part of the Secure Boot assistant that needs root. Run through pkexec:

    pkexec /opt/razerhub/razerhub/secureboot/helper.py enroll
    pkexec .../helper.py install --kernel 7.3.6-300.fc45.x86_64 --bundle ~/.cache/razerhub/secureboot/7.3.6-...
    pkexec .../helper.py delete-keys --sha1 32:70:55:...
    pkexec .../helper.py undo

Progress goes to stdout as one JSON object per line:
    {"t": "step", "msg": "..."}     a new stage started
    {"t": "log", "msg": "..."}      detail
    {"t": "result", "ok": true, "msg": "...", "restart": false}   always the last line

It trusts nothing it is handed: module files are copied to a root-owned directory and
their signature is checked there before anything is installed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__ in (None, ""):   # started as a script: make `razerhub` importable, after the stdlib
    sys.path.append(str(Path(__file__).resolve().parents[2]))
    import razerhub.secureboot  # noqa: F401

    __package__ = "razerhub.secureboot"

from .. import i18n  # noqa: E402
from ..i18n import tr  # noqa: E402
from . import MOK_PASSWORD, UBLUE_CERT, UBLUE_CERT_SHA1, registry, system, ublue_cert  # noqa: E402
from .system import DNF_CONF, KMODS, ROOT_STATE  # noqa: E402

VAR = ROOT_STATE.parent
MODULE_FILE_RE = re.compile(r"^[\w-]+\.ko(\.xz|\.zst|\.gz)?$")
MAX_MODULE = 256 << 20
LOCAL_CERTS = (Path("/etc/pki/akmods/certs/public_key.der"), Path("/var/lib/dkms/mok.pub"))


class Failed(Exception):
    pass


def emit(kind: str, msg: str = "", **extra) -> None:
    print(json.dumps({"t": kind, "msg": msg, **extra}), flush=True)


def step(msg: str) -> None:
    emit("step", msg)


def sh(*cmd: str, check: bool = True, quiet: bool = False) -> subprocess.CompletedProcess:
    """Run a command, forwarding its output as log lines."""
    if not quiet:
        emit("log", "$ " + " ".join(cmd))
    r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if not quiet:
        for line in (r.stdout + r.stderr).splitlines()[-40:]:
            emit("log", line)
    if check and r.returncode != 0:
        raise Failed(f"`{cmd[0]}` failed: " + ((r.stderr or r.stdout).strip().splitlines() or ["no output"])[-1])
    return r


def load_state() -> dict:
    try:
        return json.loads(ROOT_STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    VAR.mkdir(parents=True, exist_ok=True)
    tmp = ROOT_STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    os.chmod(tmp, 0o644)
    tmp.replace(ROOT_STATE)


# --- Machine Owner Keys -----------------------------------------------------------------

def password_hash(directory: Path) -> Path:
    """mokutil's hash of the one-time password, so no command ever prompts for it."""
    out = sh("mokutil", f"--generate-hash={MOK_PASSWORD}", quiet=True).stdout.strip()
    path = directory / "hash"
    path.write_text(out + "\n")
    os.chmod(path, 0o600)
    return path


def import_key(cert: Path, what: str) -> None:
    with tempfile.TemporaryDirectory(prefix="razerhub-mok-") as tmp:
        if "enrollment request" in system.run("mokutil", "--test-key", str(cert)):
            sh("mokutil", "--revoke-import", check=False)   # start over, with the password we show
        sh("mokutil", "--import", str(cert), "--hash-file", str(password_hash(Path(tmp))))
    emit("log", f"{what} will be offered for enrollment at the next start")


def cmd_enroll(_args) -> dict:
    ublue_cert()
    if any(k.sha1 == UBLUE_CERT_SHA1 for k in system.parse_mok_list(system.run("mokutil", "--list-enrolled"))):
        return {"msg": tr("Universal Blue's key is already trusted."), "restart": False}
    step(tr("Asking the firmware to trust Universal Blue's key"))
    import_key(UBLUE_CERT, "Universal Blue's key")
    return {"msg": tr("Request stored. It is confirmed on the blue screen at the next start."), "restart": True}


def cmd_delete_keys(args) -> dict:
    wanted = {fp.lower() for fp in args.sha1}
    protected = wanted & set(system.TRUSTED_KEYS)
    if protected:
        raise Failed(tr("refusing to remove a distribution key"))
    step(tr("Asking the firmware to remove the selected keys"))
    with tempfile.TemporaryDirectory(prefix="razerhub-mok-") as tmp:
        subprocess.run(["mokutil", "--export"], cwd=tmp, capture_output=True)
        files = []
        for der in sorted(Path(tmp).glob("MOK-*.der")):
            digest = hashlib.sha1(der.read_bytes()).hexdigest()
            if ":".join(digest[i:i + 2] for i in range(0, 40, 2)) in wanted:
                files.append(str(der))
        if len(files) != len(wanted):
            raise Failed(tr("could not find every selected key among the enrolled ones"))
        sh("mokutil", "--revoke-delete", check=False, quiet=True)
        sh("mokutil", "--delete", *files, "--hash-file", str(password_hash(Path(tmp))))
    return {"msg": tr("Request stored. It is confirmed on the blue screen at the next start."), "restart": True}


# --- installing signed modules ----------------------------------------------------------

def stage(bundle: Path, kernel: str, sets: list[str]) -> tuple[Path, dict[str, dict]]:
    """Copy the user's download into a root-owned directory and verify it there."""
    staging = VAR / "staging" / kernel
    shutil.rmtree(staging, ignore_errors=True)
    staged: dict[str, dict] = {}
    cert = ublue_cert()
    for sid in sets:
        (staging / sid).mkdir(parents=True)
        allowed = {n.replace("-", "_") for n in KMODS[sid]["names"]}
        names = []
        for entry in sorted(os.listdir(bundle / sid)):
            if not MODULE_FILE_RE.match(entry) or entry.split(".ko")[0].replace("-", "_") not in allowed:
                continue
            fd = os.open(bundle / sid / entry, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as src:
                data = src.read(MAX_MODULE + 1)
            if len(data) > MAX_MODULE:
                raise Failed(f"{entry} is implausibly large")
            (staging / sid / entry).write_bytes(data)
            names.append(entry)
        try:
            version = registry.verify_set(staging / sid, kernel, names, cert)
        except registry.RegistryError as e:
            raise Failed(str(e)) from e
        staged[sid] = {"version": version, "modules": names}
    return staging, staged


def sync_nvidia_packages(version: str) -> None:
    """Move the NVIDIA packages to the version the signed module was built from."""
    have = system.rpm_version("xorg-x11-drv-nvidia")
    if not have:
        raise Failed(tr("the NVIDIA driver packages (xorg-x11-drv-nvidia) are not installed"))
    if have == version:
        return
    step(tr("Updating the NVIDIA driver packages {have} → {version}", have=have, version=version))
    names = sorted({line for line in system.run("rpm", "-qa", "--qf", "%{NAME}\n").split()
                    if system.NVIDIA_PACKAGES.match(line)})
    sh("dnf", "-y", "upgrade", "--setopt=excludepkgs=", *[f"{n}-{version}" for n in names])
    if system.rpm_version("xorg-x11-drv-nvidia") != version:
        raise Failed(tr("the NVIDIA driver packages could not be moved to {version}", version=version))


def install_kernel(kernel: str, running: str) -> None:
    """Install Fedora's kernel `kernel` with the same sub-packages the running one has."""
    version, arch = kernel.rsplit(".", 1)
    running_vr = running.rsplit(".", 1)[0]
    names = [n for n in system.KERNEL_PACKAGES
             if "not installed" not in system.run("rpm", "-q", f"{n}-{running_vr}.{arch}")] or ["kernel-core"]
    step(tr("Installing Fedora kernel {version}", version=version))
    sh("dnf", "-y", "install", "--setopt=excludepkgs=", *[f"{n}-{version}.{arch}" for n in names])
    if not (system.MODULES_DIR / kernel).is_dir():
        raise Failed(tr("kernel {kernel} did not install", kernel=kernel))


def place_modules(staging: Path, kernel: str, sid: str, names: list[str], state: dict) -> bool:
    """Put one set's modules in place, keeping what they replace. True if anything changed."""
    dest = system.MODULES_DIR / kernel / KMODS[sid]["dest"]
    backup = VAR / "backup" / kernel / sid
    cert = ublue_cert()
    files = state.setdefault("files", {}).setdefault(kernel, {}).setdefault(sid, [])
    changed = False
    # Copies elsewhere (a DKMS build in extra/) would shadow ours.
    for name in KMODS[sid]["names"]:
        for other in system.module_files(kernel, name):
            if other.parent != dest:
                backup.mkdir(parents=True, exist_ok=True)
                emit("log", f"moving aside {other}")
                shutil.move(str(other), str(backup / ("stray-" + other.name)))
                state.setdefault("strays", {}).setdefault(kernel, {}).setdefault(sid, []).append(str(other))
                changed = True
    dest.mkdir(parents=True, exist_ok=True)
    for name in names:
        new = (staging / sid / name).read_bytes()
        target = dest / name
        if target.exists():
            if target.read_bytes() == new:
                continue
            if not (backup / name).exists() and not system.modsig.is_signed_by(target, cert):
                backup.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup / name)
        tmp = target.with_name(target.name + ".razerhub-new")
        tmp.write_bytes(new)
        os.chmod(tmp, 0o644)
        tmp.replace(target)
        changed = True
        if str(target) not in files:
            files.append(str(target))
    if shutil.which("restorecon"):
        sh("restorecon", "-R", str(dest), check=False, quiet=True)
    return changed


def unregister_dkms(module: str) -> bool:
    """Take a module out of DKMS so it is no longer rebuilt next to ours. Its package stays."""
    if not shutil.which("dkms"):
        return False
    versions = system.parse_dkms_status(system.run("dkms", "status")).get(module, [])
    for version in versions:
        step(tr("Removing the locally built {module} {version} from DKMS", module=module, version=version))
        sh("dkms", "remove", f"{module}/{version}", "--all")
    return bool(versions)


def write_holds(packages: list[str]) -> None:
    text = system.read(DNF_CONF)
    try:
        new = system.merge_holds(text + "\n" if text else "", packages)
    except ValueError as e:
        raise Failed(str(e)) from e
    if new.strip() != text.strip():
        backup = VAR / "dnf.conf.before-razerhub"
        if not backup.exists() and DNF_CONF.exists():
            VAR.mkdir(parents=True, exist_ok=True)
            shutil.copy2(DNF_CONF, backup)
        tmp = DNF_CONF.with_name(DNF_CONF.name + ".razerhub-new")
        tmp.write_text(new)
        os.chmod(tmp, 0o644)
        tmp.replace(DNF_CONF)


def cmd_install(args) -> dict:
    kernel, running = args.kernel, os.uname().release
    if not system.STOCK_KERNEL.match(kernel):
        raise Failed(f"{kernel!r} is not a Fedora kernel release")
    reason = system.unsupported_reason(system.os_release(), running)
    if reason:
        raise Failed(reason)
    sets = [s for s in args.sets.split(",") if s]
    if any(s not in KMODS for s in sets) or (sets and not args.bundle):
        raise Failed("unknown driver set")
    state = load_state()

    step(tr("Checking the signed drivers"))
    staging, staged = stage(Path(args.bundle), kernel, sets) if sets else (VAR / "staging", {})
    for sid in sets:
        emit("log", f"{KMODS[sid]['title']} {staged[sid]['version']}: {len(staged[sid]['modules'])} modules, "
                    f"signed by Universal Blue, built for {kernel}")

    if "nvidia" in sets:
        sync_nvidia_packages(staged["nvidia"]["version"])
    if not (system.MODULES_DIR / kernel).is_dir():
        install_kernel(kernel, running)

    changed = False
    if "openrazer" in sets:
        changed |= unregister_dkms("openrazer-driver")
    for sid in sets:
        step(tr("Installing the signed driver: {name}", name=KMODS[sid]["title"]))
        changed |= place_modules(staging, kernel, sid, staged[sid]["modules"], state)

    step(tr("Holding back the packages that would rebuild these drivers"))
    # Also the sets that were already signed before RazerHub was asked (a manual setup).
    cert = ublue_cert()
    present = [sid for sid in KMODS if system.module_set(sid, running, {}, cert).signed]
    all_sets = sorted(set(state.get("sets", {})) | set(sets) | set(present))
    write_holds(system.hold_packages(all_sets))

    args_added = system.missing_kernel_args(system.checks())
    args_added = [a for a in args_added if a not in state.get("kernel_args", [])]
    if args_added:
        step(tr("Adding the kernel options the anti-cheat requires"))
        sh("grubby", "--update-kernel=ALL", "--args", " ".join(args_added))
        state["kernel_args"] = state.get("kernel_args", []) + args_added

    step(tr("Rebuilding the module index and the start-up image"))
    sh("depmod", "-a", kernel)
    if Path("/boot", f"vmlinuz-{kernel}").exists() or (system.MODULES_DIR / kernel / "vmlinuz").exists():
        sh("dracut", "--force", "--kver", kernel)
    if kernel != running and shutil.which("grubby") and Path("/boot", f"vmlinuz-{kernel}").exists():
        sh("grubby", "--set-default", f"/boot/vmlinuz-{kernel}")

    step(tr("Verifying"))
    for sid in sets:
        result = system.module_set(sid, kernel, {}, cert)
        if not result.signed:
            # akmods may have rebuilt the driver while the kernel was being installed.
            emit("log", f"{KMODS[sid]['title']}: replacing a locally rebuilt copy")
            place_modules(staging, kernel, sid, staged[sid]["modules"], state)
            sh("depmod", "-a", kernel)
            result = system.module_set(sid, kernel, {}, cert)
        if not result.signed:
            raise Failed(f"the {KMODS[sid]['title']} driver for {kernel} is not the signed one after installing")
        emit("log", f"{KMODS[sid]['title']}: {len(result.modules)} modules signed by Universal Blue")

    restart = changed or bool(args_added) or kernel != running
    state.setdefault("sets", {}).update({sid: staged[sid]["version"] for sid in sets})
    state.update(kernel=kernel, boot_id=system.read("/proc/sys/kernel/random/boot_id"), restart_needed=restart)
    save_state(state)
    shutil.rmtree(VAR / "staging", ignore_errors=True)
    return {"msg": tr("Signed drivers installed.") if restart else tr("Everything was already in place."), "restart": restart}


# --- undo -------------------------------------------------------------------------------

def restore_modules(state: dict) -> list[str]:
    """Put back every module file RazerHub replaced or moved aside. Returns the kernels touched."""
    kernels = []
    for kernel, sets in state.get("files", {}).items():
        if not (system.MODULES_DIR / kernel).is_dir():
            continue
        kernels.append(kernel)
        for sid, files in sets.items():
            backup = VAR / "backup" / kernel / sid
            for path in files:
                target = Path(path)
                saved = backup / target.name
                if saved.exists():
                    shutil.copy2(saved, target)
                else:
                    target.unlink(missing_ok=True)
            for original in state.get("strays", {}).get(kernel, {}).get(sid, []):
                saved = backup / ("stray-" + Path(original).name)
                if saved.exists():
                    shutil.copy2(saved, original)
    return kernels


def cmd_undo(_args) -> dict:
    state = load_state()
    running = os.uname().release
    step(tr("Releasing the held packages"))
    write_holds([])
    step(tr("Restoring the previous drivers"))
    for kernel in restore_modules(state):
        sh("depmod", "-a", kernel, check=False)
    if "openrazer" in state.get("sets", {}) and shutil.which("dkms"):
        for src in sorted(Path("/usr/src").glob("openrazer-driver-*")):
            version = src.name.removeprefix("openrazer-driver-")
            step(tr("Rebuilding OpenRazer {version} with DKMS", version=version))
            sh("dkms", "add", f"openrazer-driver/{version}", check=False)
            sh("dkms", "install", f"openrazer-driver/{version}", "-k", running, check=False)
    if state.get("kernel_args"):
        step(tr("Removing the kernel options RazerHub added"))
        sh("grubby", "--update-kernel=ALL", "--remove-args", " ".join(state["kernel_args"]), check=False)
    if Path("/boot", f"vmlinuz-{running}").exists():
        sh("dracut", "--force", "--kver", running, check=False)

    # The restored drivers are signed with this computer's own key; it has to be trusted again.
    enrolled = {k.sha1 for k in system.parse_mok_list(system.run("mokutil", "--list-enrolled"))}
    awaiting = ""
    for cert in LOCAL_CERTS:
        try:
            digest = hashlib.sha1(cert.read_bytes()).hexdigest()
        except OSError:
            continue
        if ":".join(digest[i:i + 2] for i in range(0, 40, 2)) not in enrolled:
            step(tr("Asking the firmware to trust this computer's own signing key again"))
            import_key(cert, "This computer's signing key")
            awaiting = "enroll"
    save_state({})
    return {"msg": tr("The previous, locally built drivers are back."), "restart": True, "awaiting": awaiting}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="razerhub-secureboot-helper")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("enroll")
    s = sub.add_parser("install")
    s.add_argument("--kernel", required=True)
    s.add_argument("--bundle", default="")
    s.add_argument("--sets", default="", help="comma-separated driver sets to install from the bundle")
    s = sub.add_parser("delete-keys")
    s.add_argument("--sha1", action="append", required=True)
    sub.add_parser("undo")
    p.add_argument("--language", default="en", choices=list(i18n.NAMES), help="for the messages shown in the window")
    args = p.parse_args(argv)
    i18n.use(args.language)
    if os.geteuid() != 0:
        emit("result", "This helper must run as root (it is started through pkexec).", ok=False)
        return 1
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    os.environ["LC_ALL"] = "C"
    try:
        result = {"enroll": cmd_enroll, "install": cmd_install, "delete-keys": cmd_delete_keys,
                  "undo": cmd_undo}[args.cmd](args)
    except Failed as e:
        emit("result", str(e), ok=False)
        return 1
    except Exception as e:  # a bug or an unexpected system state: say so instead of dying silently
        emit("result", f"Unexpected error: {type(e).__name__}: {e}", ok=False)
        return 1
    emit("result", result.pop("msg", ""), ok=True, **result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
