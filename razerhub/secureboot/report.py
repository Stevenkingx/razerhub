"""Plain-text and JSON summary for `razerhub secureboot status`."""
from __future__ import annotations

from dataclasses import asdict

from . import flow, system

NEXT = {
    "unsupported": "Not available on this system.",
    "enroll": "Next: trust Universal Blue's signing key (step 1 of 3).",
    "install": "Next: install the signed drivers (step 2 of 3).",
    "restart": "Next: restart the computer to load the signed drivers.",
    "keys": "Next: remove the keys the anti-cheat rejects (step 3 of 3).",
    "done": "Nothing left to do.",
}
STATES = {"requested": " Restart and confirm on the blue screen.",
          "missed": " The blue screen was skipped at the last restart; ask again."}


def as_dict(p: system.Probe, step: flow.Step) -> dict:
    data = asdict(p)
    data["step"] = {"id": step.id, "state": step.state, "kernel": step.kernel, "needs": asdict(step.needs),
                    "keys": [k.sha1 for k in step.keys]}
    return data


def as_text(p: system.Probe, step: flow.Step) -> str:
    mark = lambda ok: "ok " if ok else "NO "   # noqa: E731
    lines = [f"Fedora {p.fedora or '?'}, kernel {p.kernel}"]
    if not p.supported:
        lines += ["", p.unsupported_reason]
    lines += ["", "Anti-cheat requirements"]
    lines += [f"  {mark(c.ok)} {c.label}" + (f"  ({c.detail})" if c.detail and not c.ok else "") for c in p.checks]
    if p.supported:
        lines += ["", "Keys trusted by the firmware (MOK)"]
        for k in p.keys:
            verdict = {"trusted": "accepted", "named": "accepted (by name)", "foreign": "REJECTED by the anti-cheat"}[k.trust]
            lines.append(f"  {k.cn}: {verdict}; {k.origin}" + (f"; signs {len(k.used_by)} driver files" if k.used_by else ""))
        if p.ublue_key != "enrolled":
            lines.append(f"  Universal Blue's key: {p.ublue_key}")
        lines += ["", "Drivers for the running kernel"]
        for s in p.sets.values():
            if not s.wanted:
                continue
            signers = sorted({m.signer or "unsigned" for m in s.modules}) or ["not installed"]
            state = "signed by Universal Blue" if s.signed else "signed by " + ", ".join(signers)
            lines.append(f"  {s.title} {s.version}: {state}" + (f"  [{s.blocker}]" if s.blocker else ""))
        if p.holds:
            lines += ["", "Held back in dnf: " + ", ".join(p.holds)]
    nxt = NEXT[step.id]
    if step.id == "install" and not step.needs.sets:
        nxt = "Next: apply the remaining settings (the drivers are already the signed ones)."
    lines += ["", nxt + STATES.get(step.state, "")]
    if step.id not in ("done", "unsupported"):
        lines.append("Open the assistant with: razerhub secureboot")
    return "\n".join(lines)
