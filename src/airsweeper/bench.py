"""The benchmark: how often each type is found, named rightly and named wrongly, at several strengths."""

from __future__ import annotations

import multiprocessing
import os
import resource
import sys
import time
import tomllib
from collections import defaultdict
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from itertools import groupby
from pathlib import Path

import numpy as np
from scipy import stats

from airsweeper.detectors import detectors, missing_programs
from airsweeper.model import Certainty
from airsweeper.synth import generators
from airsweeper.synth.scene import Placement
from airsweeper.taxonomy import Quality, load
from airsweeper.trial import analyse, one

QUALITY = Path(__file__).parent / "data" / "quality"
CI_LEVELS = (10.0, 20.0)
FULL_LEVELS = (0.0, 5.0, 10.0, 15.0, 20.0, 30.0)
BAR_DB = 15.0
BAR = 0.9
FALSE_BAR = 0.01
MARGIN = 0.1  # how far below a measured result the CI floor is set
CI_LONGEST_S = 10.0
BUSY_HZ = (127_000_000, 162_000_000, 433_900_000, 868_500_000)
NEGATIVE = ("noise", "comb-steady", "comb-pulsed", "pulses", "carriers", "strong")
LIKELY_LIMIT = 0.05
LUCK = 0.001  # a few wrong names in a short run prove nothing; this few by chance do


@dataclass(frozen=True, slots=True)
class Task:
    kind: str  # "type" or "negative"
    name: str
    snr_db: float
    seed: int


@dataclass(frozen=True, slots=True)
class Result:
    task: Task
    found: bool = False
    level: int = 0  # certainty of the right name; 0 when it was not named rightly
    others: tuple[
        tuple[str, int], ...
    ] = ()  # every wrong name given in the scene, with its certainty
    candidates: int = 0
    took_s: float = 0.0
    seconds: float = 0.0
    peak_mb: float = 0.0


@dataclass(slots=True)
class Score:
    trials: int = 0
    found: int = 0
    right: int = 0
    levels: dict[int, int] = field(default_factory=lambda: defaultdict(int))


def _scene(name: str, seed: int) -> list[Placement]:
    known = generators()
    rng = np.random.default_rng(seed)
    centre = BUSY_HZ[seed % len(BUSY_HZ)]
    if name == "noise":
        return []
    if name == "carriers":
        places = rng.uniform(-900_000, 900_000, 20)
        return [
            Placement(known["carrier"], centre + round(p), float(rng.uniform(8, 35)))
            for p in places
        ]
    if name == "strong":
        place = centre + round(rng.uniform(-700_000, 700_000))
        return [Placement(known["carrier"], place, 65.0)]
    return [Placement(known[name], centre, float(rng.uniform(5, 25)))]


def work(task: Task) -> Result:
    began = time.monotonic()
    known = load()
    if task.kind == "negative":
        seconds = 3.0
        centre = BUSY_HZ[task.seed % len(BUSY_HZ)]
        found = analyse(_scene(task.name, task.seed), centre, seconds, task.seed)
        wrong = tuple(
            (o.named.type, int(o.named.certainty))
            for o in found
            if o.named.type and known[o.named.type].kind == "signal"
        )
        count = len(found)
        result = Result(task, others=wrong, candidates=count, seconds=seconds)
    else:
        near, found = one(task.name, task.snr_db, seed=task.seed)
        named = near.named if near else None
        right = bool(named and named.type and known.is_a(named.type, task.name))
        wrong = tuple(
            (o.named.type, int(o.named.certainty))
            for o in found
            if o.named.type
            and not known.related(o.named.type, task.name)
            # one line of a weak comb is rightly called a bare carrier
            and not known[o.named.type].kind == known[task.name].kind == "interference"
        )
        result = Result(
            task,
            found=near is not None,
            level=int(named.certainty) if right and named else 0,
            others=wrong,
            candidates=len(found),
            seconds=max(1.0, generators()[task.name].min_seconds),
        )
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    return replace(result, took_s=time.monotonic() - began, peak_mb=peak)


def _start() -> None:
    # one thread each: the processes already use every core
    os.environ["OMP_NUM_THREADS"] = os.environ["OPENBLAS_NUM_THREADS"] = "1"


def execute(tasks: Sequence[Task], jobs: int = 0) -> list[Result]:
    _start()
    count = jobs or max(1, os.cpu_count() or 1)
    context = multiprocessing.get_context("spawn")
    done = []
    # long ones first, so that no process is left alone with one at the end
    ordered = sorted(
        tasks, key=lambda t: -(generators()[t.name].min_seconds if t.kind == "type" else 3)
    )
    with ProcessPoolExecutor(count, mp_context=context) as pool:
        for number, result in enumerate(pool.map(work, ordered), 1):
            done.append(result)
            if number % 100 == 0:
                print(f"{number} of {len(tasks)} trials", file=sys.stderr, flush=True)
    return done


def recognised() -> list[str]:
    """Types that have both a detector that can run here and a generator."""
    known = load()
    able = {t for d in detectors() if not missing_programs(d) for t in d.types}
    return [t for t in known if t in able and t in generators()]


def tasks_for(
    types: Sequence[str], levels: Sequence[float], trials: int, negative: int
) -> list[Task]:
    out = [
        Task("type", name, level, 1000 * round(level) + seed + 1)
        for name in types
        for level in levels
        for seed in range(trials)
    ]
    return out + [Task("negative", n, 0, s) for n in NEGATIVE for s in range(negative)]


@dataclass(slots=True)
class Summary:
    scores: dict[tuple[str, float], Score]
    false_names: dict[str, float]  # share of the trials of other types in which this name was given
    false_trials: dict[str, int]
    likely_names: int
    sure_names: list[str]
    candidates: int
    results: list[Result]


def summarise(results: Sequence[Result]) -> Summary:
    known = load()
    scores: dict[tuple[str, float], Score] = defaultdict(Score)
    given: dict[str, int] = defaultdict(int)
    trials: dict[str, int] = defaultdict(int)
    likely, candidates, sure = 0, 0, []
    for r in results:
        if r.task.kind == "negative":
            candidates += r.candidates
            likely += sum(level == Certainty.LIKELY for _, level in r.others)
            sure += [
                f"{name} in {r.task.name} scene {r.task.seed}"
                for name, level in r.others
                if level >= Certainty.MEASURED
            ]
            continue
        score = scores[r.task.name, r.task.snr_db]
        score.trials += 1
        score.found += r.found
        score.right += r.level > 0
        score.levels[r.level] += 1
        trials[r.task.name] += 1
        for name in {name for name, _ in r.others}:
            given[name] += 1
    false_names, false_trials = {}, {}
    for name in known:
        others = sum(count for t, count in trials.items() if not known.related(t, name))
        false_trials[name] = others
        false_names[name] = given[name] / others if others else 0.0
    return Summary(dict(scores), false_names, false_trials, likely, sure, candidates, list(results))


def judge(summary: Summary) -> list[str]:
    """What CI refuses."""
    known = load()
    problems = [f"a sure name where there was no signal: {text}" for text in summary.sure_names]
    if summary.likely_names > max(1, LIKELY_LIMIT * summary.candidates):
        problems.append(
            f"{summary.likely_names} likely names for {summary.candidates} candidates that were no signal"
        )
    for type_id in sorted({name for name, _ in summary.scores}):
        quality = known.quality.get(type_id)
        if quality is None:
            problems.append(f"{type_id} has no entry in data/quality; run bench --update-quality")
            continue
        if quality.floor >= 0:
            share = _share(summary, type_id)
            if share < quality.floor:
                problems.append(f"{type_id}: named rightly {share:.0%}, floor {quality.floor:.0%}")
    for type_id, share in summary.false_names.items():
        limit = known.quality.get(type_id, Quality()).false_limit
        count = round(share * summary.false_trials[type_id])
        chance = float(stats.binom.sf(count - 1, summary.false_trials[type_id], limit))
        if count and chance < LUCK:
            problems.append(f"{type_id}: given to {share:.1%} of other signals, limit {limit:.1%}")
    return problems


def _share(summary: Summary, type_id: str) -> float:
    mine = [s for (name, _), s in summary.scores.items() if name == type_id]
    return sum(s.right for s in mine) / max(1, sum(s.trials for s in mine))


def update_quality(full: Summary, ci: Summary) -> None:
    """Write what was measured. What a type was tested against is kept: only a person knows that."""
    known = load()
    names = sorted({name for name, _ in full.scores}, key=lambda n: (known[n].family, n))
    for family, members in groupby(names, key=lambda n: known[n].family):
        path = QUALITY / f"{family}.toml"
        kept = tomllib.loads(path.read_text("utf-8")) if path.exists() else {}
        for name in members:
            score = full.scores.get((name, BAR_DB))
            right = score.right / score.trials if score else 0.0
            false = full.false_names[name]
            had_ci = any(n == name for n, _ in ci.scores)
            before = kept.get(name, {})
            made = Quality(
                experimental=false > FALSE_BAR,
                weak=right < BAR,
                floor=max(0.0, round(_share(ci, name) - MARGIN, 2)) if had_ci else -1.0,
                false_limit=max(FALSE_BAR, round(1.5 * false + 0.005, 3)),
                tested=before.get("tested", "synthetic"),
                crosscheck=before.get("crosscheck", ""),
            )
            kept[name] = asdict(made)
        lines = [
            '# Written by "airsweeper bench --update-quality". Only tested and crosscheck are set by hand.'
        ]
        for name, values in sorted(kept.items()):
            lines += ["", f"[{name}]"]
            for key, value in values.items():
                shown = f'"{value}"' if isinstance(value, str) else str(value).lower()
                lines.append(f"{key} = {shown}")
        QUALITY.mkdir(exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def table(summary: Summary, title: str) -> str:
    known = load()
    levels = sorted({level for _, level in summary.scores})
    names = sorted({name for name, _ in summary.scores}, key=lambda n: (known[n].family, n))
    lines = [
        "---",
        "description: How often each type is named rightly and wrongly, at several strengths.",
        "kind: reference",
        "reader: operator",
        "---",
        "",
        f"# {title}",
        "",
        "Made by `airsweeper bench`. Every number comes from generated signals, not from the air. Each cell is the share",
        "of trials in which the type was named rightly, at that signal-to-noise ratio in the signal's own width. In",
        'brackets: the share in which anything was found there at all. "Wrongly given" is the share of trials of other',
        "types in which this name appeared. A dash means that nothing was measured.",
        "",
    ]
    for family, members in groupby(names, key=lambda n: known[n].family):
        head = " | ".join(f"{level:g} dB" for level in levels)
        lines += [
            f"## {family}",
            "",
            f"| Type | {head} | Best level reached | Wrongly given |",
            "| --- |" + " --- |" * (len(levels) + 2),
        ]
        for name in members:
            cells = []
            best = 0
            for level in levels:
                s = summary.scores.get((name, level))
                if s is None:
                    cells.append("-")
                    continue
                cells.append(f"{s.right / s.trials:.0%} ({s.found / s.trials:.0%})")
                best = max([best, *(k for k, count in s.levels.items() if count)])
            reached = Certainty(best).name.lower() if best else "none"
            wrong = f"{summary.false_names[name]:.1%}"
            lines.append(f"| {known[name].label} | {' | '.join(cells)} | {reached} | {wrong} |")
        lines.append("")
    count = sum(r.task.kind == "negative" for r in summary.results)
    if count:
        lines += [
            "## Scenes with no signal",
            "",
            f"{count} scenes of noise, combs, pulses and carriers held {summary.candidates} candidates.",
            f"{len(summary.sure_names)} got a measured or decoded signal name and {summary.likely_names} a likely one.",
            "",
        ]
    return "\n".join(lines)


def _speed(summary: Summary) -> str:
    took = sum(r.took_s for r in summary.results) / max(
        1.0, sum(r.seconds for r in summary.results)
    )
    peak = max(r.peak_mb for r in summary.results)
    slow = max(summary.results, key=lambda r: r.took_s)
    return (
        f"{took:.2f} s of work for each second recorded, including making the signals;"
        f" most memory {peak:.0f} MB; slowest trial {slow.task.name}, {slow.took_s:.0f} s"
    )


def run(
    profile: str,
    families: Sequence[str] | None = None,
    types: Sequence[str] | None = None,
    background: Path | None = None,
    update: bool = False,
    out: Path | None = None,
    jobs: int = 0,
    trials: int = 0,
    shard: str = "1/1",
) -> int:
    known = load()
    part, parts = (int(x) for x in shard.split("/"))
    chosen = [
        t
        for t in recognised()
        if (not families or known[t].family in families) and (not types or t in types)
    ]
    # slow types are spread evenly; each part has its own scenes with no signal
    chosen = sorted(chosen, key=lambda t: -generators()[t].min_seconds)[part - 1 :: parts]
    if profile == "local":
        return _local(chosen, background, trials or 5)
    quick = [t for t in chosen if generators()[t].min_seconds <= CI_LONGEST_S]
    began = time.monotonic()
    if update or profile == "full":
        tasks = tasks_for(chosen, FULL_LEVELS, trials or 40, 24)
        print(f"{len(tasks)} trials", file=sys.stderr, flush=True)
        summary = summarise(execute(tasks, jobs))
        title = "Benchmark"
        if update:
            ci = summarise(execute(tasks_for(quick, CI_LEVELS, 6, 0), jobs))
            update_quality(summary, ci)
    else:
        summary = summarise(execute(tasks_for(quick, CI_LEVELS, trials or 6, 8), jobs))
        title = "Benchmark, short profile"
    text = table(summary, title)
    if out:
        out.write_text(text, encoding="utf-8")
    else:
        print(text)
    print(f"{len(summary.results)} trials in {time.monotonic() - began:.0f} s. {_speed(summary)}")
    if update or profile != "ci":
        return 0  # the floors and limits were set for the short profile
    problems = judge(summary)
    for problem in problems:
        print(f"FAIL {problem}", file=sys.stderr)
    return 1 if problems else 0


def _local(types: Sequence[str], background: Path | None, trials: int) -> int:
    """Add generated signals to the user's own recordings. Prints totals only, never what was already there."""
    from airsweeper.sigmf import Reader, read_meta
    from airsweeper.synth.scene import mix
    from airsweeper.trial import examine_iq

    if background is None:
        print("bench --profile local needs --background FOLDER", file=sys.stderr)
        return 2
    paths = sorted(background.glob("*.sigmf-meta"))
    if not paths:
        print("no recordings there", file=sys.stderr)
        return 2
    known = load()
    rng = np.random.default_rng(1)
    for type_id in types:
        generator = generators()[type_id]
        if generator.min_seconds > CI_LONGEST_S:
            continue
        right = done = 0
        for _ in range(trials):
            meta = read_meta(paths[int(rng.integers(len(paths)))])
            seconds = max(1.0, generator.min_seconds)
            if meta.removed or meta.seconds < seconds or meta.rate_hz < 1.2 * generator.width_hz:
                continue
            with Reader(paths[0].parent, meta) as reader:
                iq = reader.read(0, round(seconds * meta.rate_hz)).copy()
            half = max(0.0, 0.38 * meta.rate_hz - generator.width_hz / 2)
            hz = meta.centre_hz + round(rng.uniform(-half, half))
            floor = _quiet(iq)
            iq += mix(
                [Placement(generator, hz, 20.0)], meta.centre_hz, meta.rate_hz, seconds, rng, floor
            )
            found = examine_iq(iq, meta.centre_hz, meta.rate_hz)
            done += 1
            middle = hz + generator.offset_hz
            right += any(
                o.named.type
                and known.is_a(o.named.type, type_id)
                and o.candidate.low_hz - 2000 <= middle <= o.candidate.high_hz + 2000
                for o in found
            )
        print(f"{type_id:18} {right} of {done}")
    return 0


def _quiet(iq: np.ndarray) -> float:
    """The noise of a recording over its whole rate, from the quieter part of its spectrum."""
    size = 4096
    parts = iq[: iq.size // size * size].reshape(-1, size)
    power = np.mean(np.abs(np.fft.fft(parts, axis=1)) ** 2, axis=0) / size
    return float(np.sqrt(np.percentile(power, 30)))
