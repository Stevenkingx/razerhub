#!/usr/bin/env python3
"""The translations, razerhub/locale/<language>.json: {English: translation}, for the application and its installer.

    tools/translations.py               what each language lacks, has too much of, or has wrong
    tools/translations.py update        put the missing phrases in every file, empty, and drop those no longer used
    tools/translations.py update xx     start a new language (add it to NAMES in razerhub/i18n.py and to installer/src/lang.rs)

An empty translation is shown in English. {gaps} must stay as they are; so must what the blue firmware screen says.
"""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCALE = ROOT / "razerhub" / "locale"
GAP = re.compile(r"\{[^{}]*\}")
TAG = re.compile(r"</?\w+[^>]*>")
# Labels are written in English in the devices and translated where they are shown.
LABELS = ["devices/audio.py", "devices/headset.py", "devices/kiyo.py", "devices/openrazer_bridge.py", "devices/webcam.py",
          "devices/base.py", "lighting.py", "audiofx.py"]
ALSO = ["Logo lighting", "Scroll wheel lighting", "Name", "USB ID", "Backend", "Serial", "Firmware", "{level} (charging)",
        "Spectrum", "Wave (speed)", "no response", "Speaker volume", "Headphone enabled", "Speaker enabled",
        "Microphone enabled", "auto"]
# Names, units and technical details that are the same in every language.
SAME = re.compile(r"[\W\d]*|\S*[/_=<\[]\S*|.*(?:\n|\{ type|=).*|\d+ k?Hz|[A-Z]{2,4}\d?|card .*|Razer .*|OpenRazer.*|USB audio.*|cmd .*|error .*|"
                  r"no PipeWire .*|RazerHub .*|Mic \{.*|\{.*\} (Hz|min|%|Mbps)|.*\{f\.id\}.*|.* not in .*|HDR|DPI|K|UNKNOWN|Headphone|Speaker|Node|hidraw .*|V4L2 .*", re.S)
# What the blue firmware screen says, quoted in the instructions: it is English on every computer.
SCREEN = ["Enroll MOK", "Delete MOK", "“Continue”", "“Yes”", "“Reboot”", "12345678"]


def number_gap(text: str) -> str:
    numbers = re.findall(r"\d+", text)
    return text.replace(numbers[0], "{n}") if len(numbers) == 1 else text


def in_python(path: Path) -> list[str]:
    """What the calls tr("...") hold."""
    out = []
    for x in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(x, ast.Call) and getattr(x.func, "id", "") == "tr":
            chosen = [x.args[0].body, x.args[0].orelse] if isinstance(x.args[0], ast.IfExp) else [x.args[0]]
            out += [a.value for a in chosen if isinstance(a, ast.Constant)]
    return out


def labels(path: Path) -> list[str]:
    """Texts of a device: those that look like something to read."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skip = set()
    for x in ast.walk(tree):
        if isinstance(x, (ast.Module, ast.ClassDef, ast.FunctionDef)) and ast.get_docstring(x):
            skip.add(id(x.body[0].value))
        elif isinstance(x, ast.JoinedStr):
            skip.update(id(v) for v in x.values)
        elif isinstance(x, ast.Dict):
            skip.update(id(k) for k in x.keys)
        elif isinstance(x, ast.Compare):
            skip.update(id(y) for y in ast.walk(x))
    out = []
    for x in ast.walk(tree):
        if id(x) in skip:
            continue
        if isinstance(x, ast.JoinedStr):
            parts = ["{n}" if isinstance(v, ast.FormattedValue) else v.value for v in x.values]
            text = "".join(parts)
            if text.count("{n}") != 1 or not re.fullmatch(r"[A-Z][a-z]+ \{n\}", text):
                continue
        elif isinstance(x, ast.Constant) and isinstance(x.value, str):
            text = x.value
        else:
            continue
        if re.match(r"[A-Z]", text) or " " in text.strip() and re.search(r"[a-z]{3}", text):
            out.append(number_gap(text) if re.fullmatch(r"\d+ min", text) else text)
    return [t for t in out if not SAME.fullmatch(t) or t in ALSO]


def in_rust(path: Path) -> list[str]:
    found = re.findall(r'\b(?:t|tf)\(\s*"((?:[^"\\]|\\.|\\\n)*)"', path.read_text(encoding="utf-8").split("#[cfg(test)]")[0])
    return [re.sub(r"\\\n\s*", "", t).replace('\\"', '"') for t in found]


def tabs() -> list[str]:
    """Tab and section names of the device pages."""
    tree = ast.parse((ROOT / "razerhub/gui/device_page.py").read_text(encoding="utf-8"))
    out = []
    for x in tree.body:
        target = x.targets[0] if isinstance(x, ast.Assign) else x.target if isinstance(x, ast.AnnAssign) else None
        if getattr(target, "id", "") == "TITLES":
            out += [v.value for v in x.value.values]
        elif getattr(target, "id", "") == "TABS":
            out += [t.elts[0].value for plans in x.value.values for t in plans.elts]
    return out


def firmware() -> list[str]:
    out = []
    for d in json.loads((ROOT / "razerhub/data/firmware.json").read_text(encoding="utf-8"))["devices"]:
        out += [d.get("notes", "")] + [p.get(k, "") for p in d["parts"] for k in ("name", "prepare")]
    return [t for t in out if t]


def phrases() -> list[str]:
    found: list[str] = []
    for path in sorted((ROOT / "razerhub").rglob("*.py")):
        if path.name != "i18n.py":
            found += in_python(path)
    found += tabs() + firmware() + ALSO
    for name in LABELS:
        found += labels(ROOT / "razerhub" / name)
    for path in sorted((ROOT / "installer/src").glob("*.rs")):
        if path.name != "lang.rs":
            found += in_rust(path)
    found += ["Continue"]
    return list(dict.fromkeys(t for t in found if t.strip()))


def problems(english: str, translation: str) -> list[str]:
    out = []
    if sorted(GAP.findall(english)) != sorted(GAP.findall(translation)):
        out.append("the {gaps} are not the same")
    if sorted(TAG.findall(english)) != sorted(TAG.findall(translation)):
        out.append("the <tags> are not the same")
    out += [f"it has to say {s}" for s in SCREEN if s in english and s.strip("“”") not in translation]
    if english[:1].isspace() != translation[:1].isspace() or english[-1:].isspace() != translation[-1:].isspace():
        out.append("the spaces at the ends are not the same")
    return out


def check(code: str, wanted: list[str]) -> dict[str, list[str]]:
    have = json.loads((LOCALE / f"{code}.json").read_text(encoding="utf-8"))
    return {"missing": [t for t in wanted if not have.get(t)], "not used": [t for t in have if t not in wanted],
            "wrong": [f"{t!r}: {p}" for t, x in have.items() if x for p in problems(t, x)]}


def main(args: list[str]) -> int:
    wanted = phrases()
    if args[:1] == ["update"]:
        for path in [LOCALE / f"{c}.json" for c in args[1:]] or sorted(LOCALE.glob("*.json")):
            have = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            text = json.dumps({t: have.get(t, "") for t in wanted}, ensure_ascii=False, indent=1)
            path.write_text(text + "\n", encoding="utf-8")
    bad = 0
    print(len(wanted), "phrases")
    for path in sorted(LOCALE.glob("*.json")):
        for what, items in check(path.stem, wanted).items():
            bad += len(items)
            for item in items:
                print(f"{path.stem}: {what}: {item}")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
