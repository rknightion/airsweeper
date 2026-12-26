"""Steps 1 to 7 for one recording. Runs inside a child process; see analyse.py."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from pathlib import Path

from airsweeper import __version__, candidates, diagnostics, packs, survey
from airsweeper.catalogue import Analysis, Observed
from airsweeper.channel import WIDEST_HZ, Channel, Channeliser, measure
from airsweeper.detectors import detectors, missing_programs
from airsweeper.detectors.base import Context, Detector, SliceSubject, ToolError
from airsweeper.model import Candidate, Certainty, Finding, Measurements, Span
from airsweeper.naming import Named, check, from_findings
from airsweeper.sigmf import Meta, Reader, archive
from airsweeper.storage import survey_path
from airsweeper.survey import Survey, make_survey
from airsweeper.taxonomy import Taxonomy, load

type Step = Callable[[str], None]


def prepare(folder: Path, meta: Meta, lossless: bool) -> Meta:
    """Survey the raw samples and archive them."""
    recordings = folder / "recordings"
    with Reader(recordings, meta) as reader:
        found = make_survey(reader, burst_map=False)
    path = survey_path(folder, meta.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    found.save(path)
    return archive(recordings, meta, found.noise_rms(), lossless)


class Examiner:
    """Runs the detectors over one recording."""

    def __init__(
        self,
        reader: Reader,
        country: str = "generic",
        store_content_for: Sequence[str] = (),
        off: Iterable[str] = (),
        only: Iterable[str] | None = None,
        taxonomy: Taxonomy | None = None,
        step: Step = lambda name: None,
        deadline: float = float("inf"),
        *,
        plan: packs.BandPlan | None = None,
    ) -> None:
        self.reader = reader
        self.plan = plan if plan is not None else packs.bandplan(country)
        self.store_for = tuple(store_content_for)
        self.taxonomy = taxonomy or load()
        self.off = set(off)
        chosen = None if only is None else set(only)
        self.detectors = [
            d
            for d in detectors()
            if d.name not in self.off
            and (chosen is None or d.name in chosen)
            and not missing_programs(d)
        ]
        self.step = step
        self.deadline = deadline
        self.errors: set[str] = set()
        self.context = Context(reader.meta.centre_hz, reader.meta.rate_hz, reader.meta.seconds)

    def ask(self, detector: Detector, subject: Channel | SliceSubject) -> list[Finding]:
        """Run one detector. Whatever goes wrong is recorded as an error, without its text."""
        self.step(f"detector:{detector.name}")
        found: list[Finding] = []
        active = diagnostics.current()
        began = time.monotonic() if active else 0.0
        try:
            for item in detector.examine(subject, self.context):  # ty: ignore[invalid-argument-type]
                verifying = time.monotonic() if active else 0.0
                kept = check(item, detector.types, detector.facts, self.store_for, self.taxonomy)
                found.append(Finding(detector.name, detector.version, kept))
                if active and kept.certainty == Certainty.DECODED:
                    active.checks[kept.type] += 1
                    active.checking[kept.type] = active.checking.get(kept.type, 0) + (
                        time.monotonic() - verifying
                    )
        except ToolError as error:
            diagnostics.failure(error)
            self.errors.add(f"{detector.name}: {error}")
            found.append(Finding(detector.name, detector.version, error=str(error)))
        except Exception as error:  # noqa: BLE001 - one detector must not end the analysis
            # the text of an exception may hold part of a message, so only its kind is kept
            diagnostics.failure(error)
            self.errors.add(f"{detector.name}: {type(error).__name__}")
            found.append(Finding(detector.name, detector.version, error=type(error).__name__))
        if active:
            active.decoding[detector.name] = active.decoding.get(detector.name, 0) + (
                time.monotonic() - began
            )
        return found

    def slice_step(
        self, survey: Survey, found: list[Candidate]
    ) -> tuple[list[Candidate], dict[int, list[Finding]]]:
        """Run the slice detectors and number the candidates they add."""
        findings: dict[int, list[Finding]] = {}
        numbered: dict[Candidate, Candidate] = {}
        found = list(found)
        for detector in self.detectors:
            if detector.scope != "slice":
                continue
            wanted = tuple(c for c in found if detector.wants(c))
            for finding in self.ask(detector, SliceSubject(survey, wanted, self.reader)):
                target = finding.evidence.candidate if finding.evidence else None
                if target is None:
                    continue
                if target.id < 0:
                    if target not in numbered:
                        numbered[target] = replace(
                            target,
                            id=len(found),
                            origin="fold" if target.origin == "fold" else "detector",
                        )
                        found.append(numbered[target])
                    target = numbered[target]
                findings.setdefault(target.id, []).append(finding)
        return found, findings

    def _covered(self, found: list[Candidate], findings: dict[int, list[Finding]]) -> set[int]:
        """Candidates that are only a piece of a wide signal."""
        wide = [
            c
            for c in found
            if any(
                f.evidence
                and self.taxonomy[f.evidence.type].wide
                and f.evidence.certainty >= Certainty.MEASURED
                for f in findings.get(c.id, ())
            )
        ]
        inside: set[int] = set()
        for c in found:
            for w in wide:
                if c.id == w.id or c.width_hz >= 0.95 * w.width_hz:
                    continue
                overlap = min(c.high_hz, w.high_hz) - max(c.low_hz, w.low_hz)
                if overlap > 0.5 * c.width_hz and c.peak_db < w.peak_db + 10:
                    inside.add(c.id)
        return inside

    def _explained(self, found: list[Candidate], findings: dict[int, list[Finding]]) -> set[int]:
        """Candidates in a range that a detector says belongs to another one."""
        ranges = [
            (c.id, f.evidence.covers)
            for c in found
            for f in findings.get(c.id, ())
            if f.evidence and f.evidence.covers and f.evidence.certainty >= Certainty.MEASURED
        ]
        return {
            c.id
            for c in found
            for owner, (low, high) in ranges
            if c.id != owner
            and low <= c.centre_hz <= high
            and not self._own(findings.get(c.id, ()))
        }

    def _own(self, findings: Iterable[Finding]) -> bool:
        """Whether something proved that this is a signal in its own right."""
        return any(
            f.evidence
            and f.evidence.certainty >= Certainty.MEASURED
            and self.taxonomy[f.evidence.type].kind == "signal"
            for f in findings
        )

    def _order(self, found: list[Candidate], findings: dict[int, list[Finding]]) -> list[Candidate]:
        """Strongest first, every fourth place to the weakest or shortest, known interference last."""

        def known(c: Candidate) -> bool:
            return any(
                f.evidence
                and f.evidence.certainty >= Certainty.MEASURED
                and self.taxonomy[f.evidence.type].kind != "signal"
                for f in findings.get(c.id, ())
            )

        strong = sorted((c for c in found if not known(c)), key=lambda c: -c.snr_db)
        out: list[Candidate] = []
        while strong:
            take_weak = len(out) % 4 == 3
            pick = min(strong, key=lambda c: (c.on_air_s, c.snr_db)) if take_weak else strong[0]
            strong.remove(pick)
            out.append(pick)
        return out + sorted((c for c in found if known(c)), key=lambda c: -c.snr_db)

    def run(self) -> Analysis:
        began = time.monotonic()
        self.step("survey")
        with diagnostics.phase("transform"):
            made = make_survey(self.reader)
        self.step("candidates")
        with diagnostics.phase("gate"):
            found = candidates.find(made)
        if active := diagnostics.current():
            active.job.phase("decode")
        found, findings = self.slice_step(made, found)
        inside = self._covered(found, findings) | self._explained(found, findings)
        inside |= candidates.companions([c for c in found if c.id not in inside], made.burst_row_s)
        measured: dict[int, Measurements] = {}
        examined: set[int] = set()
        narrow = [c for c in found if c.id not in inside and not c.teeth]
        wide = [c for c in narrow if c.width_hz > WIDEST_HZ]
        narrow = self._order([c for c in narrow if c.width_hz <= WIDEST_HZ], findings)
        for c in wide:
            self.step("measure")
            measured[c.id] = self._measure_wide(made, c)
            examined.add(c.id)
        channels = Channeliser(self.reader, made).run(narrow)
        self.step("channels")
        for channel in channels:
            c = channel.candidate
            for detector in self.detectors:
                if detector.scope == "channel" and detector.wants(c):
                    findings.setdefault(c.id, []).extend(self.ask(detector, channel))
            self.step("measure")
            measured[c.id] = channel.measurements
            examined.add(c.id)
            if time.monotonic() > self.deadline:
                diagnostics.log("skip", "TimeLimit")
                break
            self.step("channels")
        made.bursts = None
        inside |= self._explained(found, findings)
        self.step("naming")
        observations = []
        combs = [c for c in found if c.teeth]
        for c in found:
            own = tuple(findings.get(c.id, ()))
            named = from_findings(c, measured.get(c.id), own, self.plan, self.taxonomy)
            # One tone of a decoded FSK burst looks keyed on and off. Keep its
            # findings, but a general guess cannot name a second transmitter.
            if (
                c.id in inside
                and named.type
                and named.certainty == Certainty.LIKELY
                and self.taxonomy[named.type].general
            ):
                named = Named(None, Certainty.UNKNOWN)
            if named.type and not c.teeth and self._is_tooth(c, named.type, combs):
                continue
            if not c.teeth and named.certainty < Certainty.DECODED and self._is_hop(own):
                continue
            done = c.id in examined or bool(c.teeth)
            observations.append(
                Observed(c, named, measured.get(c.id), own, done, inside=c.id in inside)
            )
        return Analysis(
            code_version=__version__,
            survey_version=survey.VERSION,
            took_s=time.monotonic() - began,
            floor_db=float(made.floor_db[made.usable].mean()),
            clip=made.clip,
            not_examined=sum(not o.examined and not o.inside for o in observations),
            turned_off=tuple(sorted(self.off)),
            observations=tuple(observations),
            errors=tuple(sorted(self.errors)),
        )

    def _is_tooth(self, c: Candidate, type_id: str, combs: list[Candidate]) -> bool:
        if self.taxonomy[type_id].kind != "interference":
            return False
        return any(any(c.low_hz <= tooth <= c.high_hz for tooth in comb.teeth) for comb in combs)

    def _is_hop(self, own: Sequence[Finding]) -> bool:
        """Whether this is one channel of a hopping signal, which is listed as a whole."""
        return any(f.evidence and f.evidence.type == "hopping" for f in own)

    def _measure_wide(self, made: Survey, c: Candidate) -> Measurements:
        """A wide candidate gets a simpler description, from half a second of full-rate samples."""
        start = max(0.0, min(c.spans[0].start, made.seconds - 0.5)) if c.spans else 0.0
        subject = SliceSubject(made, (c,), self.reader)
        rate = made.rate_hz
        iq = subject.tune(c.centre_hz, min(c.width_hz * 1.1, rate), start, 0.5, rate)
        width = min(c.width_hz * 1.1, rate)
        noise = made.noise_density(c.low_hz, c.high_hz) * width
        whole = (Span(start, start + iq.size / rate),)
        return measure(Channel(c, rate, iq, whole, noise))
