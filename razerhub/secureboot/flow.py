"""Which step comes next, and what survives a reboot.

The setup needs two or three restarts, and at two of them the user has to act on
the firmware's blue "MOK management" screen, where RazerHub is not running. So
nothing here is a script that runs top to bottom: every time, the machine is
inspected and the next step follows from what is actually there. The only thing
remembered across restarts is what the last restart was *supposed* to do, to tell
"not done yet" apart from "the blue screen was skipped".

  enroll   ask the firmware to trust Universal Blue's key      -> restart, blue screen
  install  swap the locally built drivers for the signed ones  -> restart
  keys     remove the keys the anti-cheat rejects              -> restart, blue screen
  done
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..i18n import tr
from . import registry, system
from .system import Probe

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "razerhub"
STATE = CONFIG / "secureboot.json"


@dataclass
class UserState:
    active: bool = False        # the user started the assistant: reopen it after a restart until done
    awaiting: str = ""          # what the next restart should achieve: "enroll" | "delete" | ""
    boot_id: str = ""           # the boot during which `awaiting` was set
    keep_keys: list[str] = field(default_factory=list)   # foreign keys the user decided to keep (sha1)
    update_seen: str = ""       # newest kernel the user was already told about

    @classmethod
    def load(cls) -> "UserState":
        try:
            data = json.loads(STATE.read_text())
            return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        except (OSError, ValueError, TypeError):
            return cls()

    def save(self) -> None:
        CONFIG.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(asdict(self), indent=2))

    def expect(self, what: str, boot_id: str) -> None:
        self.active, self.awaiting, self.boot_id = True, what, boot_id
        self.save()


@dataclass
class Needs:
    """What the install step still has to do for the running kernel."""
    sets: list[str] = field(default_factory=list)       # module sets to swap
    holds: list[str] = field(default_factory=list)      # packages to hold back in dnf
    kernel_args: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.sets or self.holds or self.kernel_args)


def handled_sets(p: Probe) -> list[str]:
    """The module sets this machine uses and RazerHub can take care of."""
    return [sid for sid, s in p.sets.items() if s.wanted and not s.blocker]


def needs(p: Probe) -> Needs:
    sets = handled_sets(p)
    n = Needs()
    n.sets = [sid for sid in sets if not p.sets[sid].signed or p.sets[sid].builder == "dkms"]
    n.holds = [pkg for pkg in system.hold_packages(sets) if pkg not in p.holds]
    # Options already written to the boot loader only show up in the checks after a restart.
    configured = p.root_state.get("kernel_args", [])
    n.kernel_args = [a for a in system.missing_kernel_args(p.checks) if a not in configured]
    return n


@dataclass
class Step:
    id: str                 # unsupported | enroll | install | restart | keys | done
    state: str = "todo"     # todo | requested (restart now) | missed (the blue screen was skipped)
    kernel: str = ""        # restart: the kernel the computer will start
    needs: Needs = field(default_factory=Needs)
    keys: list[system.MokKey] = field(default_factory=list)


def _blue_screen_state(u: UserState, what: str, p: Probe, pending: bool = False) -> str:
    if pending or (u.awaiting == what and u.boot_id == p.boot_id):
        return "requested"
    return "missed" if u.awaiting == what else "todo"


def kernel_ready(kernel: str, sets: list[str]) -> bool:
    """Every module of these sets is in place and signed for `kernel`."""
    cert = system.ublue_cert()
    return bool(sets) and all(system.module_set(sid, kernel, {}, cert).signed for sid in sets)


def current(p: Probe, u: UserState) -> Step:
    if not p.supported:
        return Step("unsupported")
    if p.ublue_key != "enrolled":
        return Step("enroll", _blue_screen_state(u, "enroll", p, pending=p.ublue_key == "pending"))
    n = needs(p)
    rs = p.root_state
    if n.sets:
        # The drivers may already be installed for another kernel that is waiting to be booted.
        target = rs.get("kernel", "")
        if target and target != p.kernel and target in system.installed_kernels() and kernel_ready(target, n.sets):
            return Step("restart", kernel=target)
    if n:
        return Step("install", needs=n)
    if rs.get("restart_needed") and rs.get("boot_id") == p.boot_id:
        return Step("restart", kernel=rs.get("kernel", p.kernel))
    foreign = [k for k in p.foreign_keys if k.sha1 not in u.keep_keys]
    if foreign:
        return Step("keys", _blue_screen_state(u, "delete", p), keys=foreign)
    return Step("done")


STEP_ORDER = ("enroll", "install", "keys", "done")


def position(step: Step) -> int:
    """Index of the step in the four-step progress display."""
    return STEP_ORDER.index("install" if step.id == "restart" else step.id) if step.id != "unsupported" else -1


# --- what to install ----------------------------------------------------------------------

@dataclass
class Plan:
    kernel: str = ""                 # the kernel the drivers are installed for
    install_kernel: bool = False     # that kernel has to be installed first
    sets: list[str] = field(default_factory=list)
    nvidia_upgrade: str = ""         # NVIDIA driver version the system packages move to ("" = they match)
    offer: registry.Offer | None = None
    problem: str = ""                # why nothing can be installed right now

    @property
    def download_bytes(self) -> int:
        if not self.offer:
            return 0
        return sum(layer.get("size", 0) for m in self.offer.manifests.values() for layer in m.get("layers", []))


def in_repos(spec: str) -> bool:
    """Whether dnf could install this, ignoring RazerHub's own holds."""
    out = system.run("dnf", "-q", "repoquery", "--setopt=excludepkgs=", "--qf", "%{name}\n", spec, timeout=180)
    return bool(out.strip()) and "rror" not in out


def plan(p: Probe, sets: list[str] | None = None, prefer_latest: bool = False) -> Plan:
    """Pick the kernel to install signed drivers for. Talks to ghcr.io and to dnf's metadata.

    The running kernel when Universal Blue has built for it; otherwise the newest kernel it
    has built for, provided that one is installed or still in the repositories.
    `prefer_latest` looks for something newer than the running kernel instead (updates).
    """
    everything = handled_sets(p)
    missing = sets if sets is not None else needs(p).sets
    pl = Plan(sets=everything)
    if not everything:
        pl.problem = tr("There is no driver on this computer that RazerHub can replace.")
        return pl
    if missing and not prefer_latest:
        # The usual case: the running kernel is covered, fetch only what is not signed yet.
        offer = registry.offer_for(p.fedora, p.kernel, missing)
        if offer:
            pl.kernel, pl.offer, pl.sets = p.kernel, offer, missing
    latest = "" if pl.offer else registry.latest_kernel(p.fedora, everything)
    if latest is None:
        pl.problem = tr("Universal Blue does not publish signed drivers for Fedora {fedora} (yet).", fedora=p.fedora)
        return pl
    # Another kernel needs every driver, not only the missing ones.
    installed = system.installed_kernels()
    candidates = [] if pl.offer else [latest, *sorted(installed, key=system.kernel_key, reverse=True)]
    for kernel in dict.fromkeys(candidates):
        if kernel not in installed and not in_repos(f"kernel-core-{kernel}"):
            continue
        offer = registry.offer_for(p.fedora, kernel, everything)
        if offer:
            pl.kernel, pl.offer, pl.install_kernel = kernel, offer, kernel not in installed
            break
    if not pl.offer:
        pl.problem = (tr("Signed drivers for kernel {kernel} are not published yet (the newest are for {latest}). "
                         "Universal Blue usually catches up within a day or two; try again then.", kernel=p.kernel,
                         latest=latest))
        return pl
    wanted = pl.offer.versions.get("nvidia", "")
    have = (system.rpm_version("xorg-x11-drv-nvidia") or p.sets["nvidia"].version) if "nvidia" in pl.sets else ""
    if wanted and have and wanted != have:
        if in_repos(f"xorg-x11-drv-nvidia-{wanted}"):
            pl.nvidia_upgrade = wanted
        else:
            pl.problem = (tr("The signed NVIDIA module is version {wanted}, but this computer has driver {have} and "
                             "{wanted} is not in its repositories. Try again in a day or two.", wanted=wanted,
                             have=have))
    return pl


def update(p: Probe) -> Plan | None:
    """A newer kernel (or NVIDIA driver) with signed drivers, once the setup is complete."""
    sets = handled_sets(p)
    if not sets or not all(p.sets[s].signed for s in sets):
        return None
    pl = plan(p, prefer_latest=True)
    if pl.problem or not pl.kernel:
        return None
    newer = system.kernel_key(pl.kernel) > system.kernel_key(p.kernel)
    return pl if newer or pl.nvidia_upgrade else None
