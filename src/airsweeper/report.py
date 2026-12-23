"""The list of signal types and how well each is recognised, as text or Markdown."""

from __future__ import annotations

from itertools import groupby

from airsweeper.detectors import detectors, missing_programs
from airsweeper.taxonomy import Quality, SignalType, Taxonomy, load


def _status(item: SignalType, known: Taxonomy) -> str:
    if item.recognition == "none":
        return "not recognised"
    if item.id not in known.quality:
        return "not measured"
    if known.experimental(item.id):
        return "experimental"
    return "misses some" if known.quality[item.id].weak else "good"


def _named_by() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for detector in detectors():
        for type_id in detector.types:
            out.setdefault(type_id, []).append(detector.name)
    return out


def plain() -> str:
    known = load()
    missing = {t: p for d in detectors() for t in d.types if (p := missing_programs(d))}
    lines = []
    for item in known.values():
        note = f"  (needs {', '.join(missing[item.id])})" if item.id in missing else ""
        lines.append(f"{item.id:18} {_status(item, known):15} {item.label}{note}")
    return "\n".join(lines)


def markdown() -> str:
    known = load()
    named_by = _named_by()
    headings = {item.parent for item in known.values()}
    lines = [
        "---",
        "description: Every signal type, how well it is recognised, and what it was tested against.",
        "kind: reference",
        "reader: operator",
        "---",
        "",
        "# What airsweeper can recognise",
        "",
        'This page is made by `airsweeper detectors --markdown`. "Good" means that the detector met the bar in the',
        '[benchmark](benchmark.md): right in at least 90% of trials at 15 dB, and hardly ever wrong. "Misses some" means',
        'that it finds fewer than that, though the names it gives are sound. "Experimental" means that its name was',
        'given wrongly in more than 1% of trials, so it is never shown as more than "likely".',
        "",
    ]
    items = sorted(
        (i for i in known.values() if i.recognition == "detector" and i.id in named_by),
        key=lambda i: (i.family, i.id),
    )
    for family, members in groupby(items, key=lambda i: i.family):
        lines += [
            f"## {family}",
            "",
            "| Type | Status | Tested against | Also checked with | What it is |",
            "| --- | --- | --- | --- | --- |",
        ]
        for item in members:
            quality = known.quality.get(item.id, Quality())
            tested = {
                "real": "real and synthetic recordings",
                "synthetic": "synthetic recordings",
                "untested": "nothing",
            }[quality.tested]
            check = quality.crosscheck or "-"
            lines.append(
                f"| {item.label} | {_status(item, known)} | {tested} | {check} | {item.description} |"
            )
        lines.append("")
    lines += [
        "## Known, but not recognised yet",
        "",
        "| Type | Why not | What it is |",
        "| --- | --- | --- |",
    ]
    lines += [
        f"| {i.label} | {i.reason} | {i.description} |"
        for i in sorted(known.values(), key=lambda i: i.label.lower())
        if i.recognition == "none" and i.id not in headings
    ]
    return "\n".join(lines)
