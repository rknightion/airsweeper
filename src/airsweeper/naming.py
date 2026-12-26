"""Step 7: turn the evidence about one candidate into one name."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from airsweeper.model import (
    SHARED_FACTS,
    Candidate,
    Certainty,
    Evidence,
    Fact,
    Finding,
    Measurements,
)
from airsweeper.packs import BandPlan
from airsweeper.taxonomy import Taxonomy

NO_MODULATION = "carrier"  # the one interference type that any measured signal beats


@dataclass(frozen=True, slots=True)
class Named:
    type: str | None
    certainty: Certainty
    disputed: bool = False
    hint: str | None = None
    capped: bool = False
    basis: str | None = None  # one of model.NAMED_BY


def check(
    evidence: Evidence,
    allowed_types: Iterable[str],
    facts: Mapping[str, Fact],
    store_content_for: Iterable[str],
    taxonomy: Taxonomy,
) -> Evidence:
    """Drop everything a detector did not declare, and message content unless the user asked for that type."""
    if evidence.type not in allowed_types:
        raise ValueError(f"undeclared type {evidence.type}")
    declared = {**SHARED_FACTS, **facts}
    kept = {
        key: value
        for key, value in evidence.facts.items()
        if key in declared and declared[key].allows(value)
    }
    wanted = any(taxonomy.is_a(evidence.type, chosen) for chosen in store_content_for)
    return replace(evidence, facts=kept, content=evidence.content if wanted else ())


def fits_raster(hz: int, raster_hz: int, offset_hz: int, slack_hz: float = 1500.0) -> bool:
    if not raster_hz:
        return True
    away = (hz - offset_hz) % raster_hz
    return min(away, raster_hz - away) <= min(slack_hz, 0.25 * raster_hz)


def bandplan_evidence(
    candidate: Candidate,
    measurements: Measurements | None,
    plan: BandPlan,
    taxonomy: Taxonomy,
) -> tuple[Evidence | None, str | None]:
    """What the band plan suggests: evidence when the waveform agrees as well, else a hint, else nothing."""
    band = plan.at(candidate.centre_hz)
    if band is None:
        return None, None
    width = candidate.width_hz
    if measurements and measurements.occupied_hz > 0:
        width = min(width, measurements.occupied_hz)
    hint = None
    for type_id in band.types:
        expected = taxonomy[type_id]
        if expected.widths_hz is None or expected.general:  # too vague for a band plan to say
            continue
        if candidate.longest_s < expected.preamble_s:
            continue
        low, high = expected.widths_hz
        if not low <= width <= high:
            continue
        if not fits_raster(candidate.centre_hz, band.raster_hz, band.offset_hz):
            continue
        # without a channel spacing to fit, the width and waveform say too little
        if band.raster_hz and measurements and expected.waveform & measurements.waveform:
            return Evidence(type_id, Certainty.LIKELY, 0.0), None
        hint = hint or type_id
    return None, hint


def _better(
    best: Mapping[str, tuple[Certainty, float, bool]], general: str, exact: str, taxonomy: Taxonomy
) -> bool:
    """Whether an exact type explains away a general one, such as FSK or OFDM."""
    if taxonomy[exact].general or taxonomy[exact].kind != "signal":
        return False
    parent = taxonomy[general].parent
    if parent and taxonomy[exact].parent == parent:
        return best[exact][0] >= Certainty.LIKELY
    return best[exact][0] >= best[general][0]


def shown_as(winner: str, ranked: Iterable[str], taxonomy: Taxonomy) -> str:
    """The name to show for the type that won: the best of its own types told by settings, if any was heard.

    Used for one observation and for merged visits, so that such a name replaces only a parent that has won.
    """
    mine = (key for key in ranked if taxonomy[key].settings and taxonomy[key].parent == winner)
    return next(mine, winner)


def name(evidence: Iterable[Evidence], taxonomy: Taxonomy, hint: str | None = None) -> Named:
    """Pick the name: measured image first, then certainty, interference, ancestry and score."""
    best: dict[str, tuple[Certainty, float, bool]] = {}
    decoded: set[str] = set()
    for item in evidence:
        if item.type == "image" and item.certainty == Certainty.MEASURED:
            # The receiver copied the waveform, so even a valid decode can be a copy.
            return Named(item.type, item.certainty, basis=taxonomy[item.type].told_by or None)
        if item.certainty == Certainty.DECODED:
            decoded.add(item.type)
        certainty, capped = item.certainty, False
        if certainty > Certainty.LIKELY and taxonomy.experimental(item.type):
            certainty, capped = Certainty.LIKELY, True
        entry = (certainty, item.score, capped)
        if item.type not in best or entry[:2] > best[item.type][:2]:
            best[item.type] = entry
    if not best:
        return Named(None, Certainty.UNKNOWN, hint=hint)
    if len(best) > 1 and NO_MODULATION in best:
        top_signal = max(entry[0] for key, entry in best.items() if key != NO_MODULATION)
        if top_signal >= min(best[NO_MODULATION][0], Certainty.MEASURED):
            del best[NO_MODULATION]
    for key in [k for k in best if taxonomy[k].timing]:
        if any(other != key for other in best):
            del best[key]
    for key in [k for k in best if taxonomy[k].general]:
        if any(_better(best, key, other, taxonomy) for other in best if other != key):
            del best[key]
    top = max(entry[0] for entry in best.values())
    pool = {key: entry for key, entry in best.items() if entry[0] == top}
    not_signals = {key for key in pool if taxonomy[key].kind != "signal"}
    running = not_signals or {
        key for key in pool if not any(key in taxonomy.ancestors(other) for other in pool)
    }
    winner = max(running, key=lambda key: (pool[key][1], key))
    disputed = any(not taxonomy.related(key, winner) for key in pool)
    ranked = sorted(best, key=lambda key: (best[key][:2], key), reverse=True)
    winner = shown_as(winner, ranked, taxonomy)
    basis = taxonomy[winner].told_by
    if winner in decoded and basis != "decoder":
        basis = "checksum"
    return Named(winner, best[winner][0], disputed, None, best[winner][2], basis or None)


def from_findings(
    candidate: Candidate,
    measurements: Measurements | None,
    findings: Iterable[Finding],
    plan: BandPlan,
    taxonomy: Taxonomy,
) -> Named:
    evidence = [finding.evidence for finding in findings if finding.evidence]
    # A comb is measured across the slice. Its aggregate keeps that name,
    # but it cannot disprove modulation measured on an individual tooth.
    if not candidate.teeth and any(
        e.certainty >= Certainty.MEASURED and taxonomy[e.type].kind == "signal" for e in evidence
    ):
        evidence = [
            e
            for e in evidence
            if not (taxonomy[e.type].kind == "interference" and "teeth" in e.facts)
        ]
    expected, hint = bandplan_evidence(candidate, measurements, plan, taxonomy)
    if expected and not evidence:  # what was heard counts for more than what is allowed there
        return replace(name([expected], taxonomy, hint), basis="band-plan")
    return name(evidence, taxonomy, hint)
