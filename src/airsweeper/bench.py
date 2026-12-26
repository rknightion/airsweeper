"""The benchmark: how often each type is found, named rightly and named wrongly, at several strengths."""

from __future__ import annotations

import multiprocessing
import os
import resource
import sys
import time
import tomllib
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from itertools import groupby
from pathlib import Path

import numpy as np
from scipy import stats

from airsweeper import diagnostics
from airsweeper.detectors import detectors, missing_programs
from airsweeper.model import Candidate, Certainty
from airsweeper.synth import generators
from airsweeper.synth.base import IQ, Generator, gfsk, random_bits
from airsweeper.synth.scene import Placement, drift, mix, slope
from airsweeper.taxonomy import Quality, load
from airsweeper.trial import analyse, one, search

QUALITY = Path(__file__).parent / "data" / "quality"
CI_LEVELS = (10.0, 20.0)
FULL_LEVELS = (0.0, 5.0, 10.0, 15.0, 20.0, 30.0)
BAR_DB = 15.0
BAR = 0.9
FALSE_BAR = 0.01
MARGIN = 0.1  # how far below a measured result the CI floor is set
CI_LONGEST_S = 10.0
CI_LOW_FLOOR = 0.9
CI_LOW_FLOOR_TRIALS = 8
FLOOR_LUCK = 0.01
BUSY_HZ = (127_000_000, 162_000_000, 433_900_000, 868_500_000)
NEGATIVE = ("noise", "comb-steady", "comb-pulsed", "pulses", "carriers", "strong")
LIKELY_LIMIT = 0.05
HUNT_LEAST = 0.75  # a level is set where all are found, so that one miss in four is allowed
QUIET_LIMIT = 0.05  # findings in one search scene with nothing in it
LUCK = 0.001  # a few wrong names in a short run prove nothing; this few by chance do


@dataclass(frozen=True, slots=True)
class Task:
    kind: str  # "type", "negative" or "search"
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


@dataclass(frozen=True, slots=True)
class Hunt:
    """A scene for the search alone: whether weak and rare signals are found, not what they are called."""

    place: Callable[[np.random.Generator, float], list[Placement]]
    bar_db: float = 0.0  # CI wants HUNT_LEAST of the trials found at this level
    share: float = 1.0  # of the placed signals that must be found
    seconds: float = 10.0
    slope_db: float = 0.0
    drift_db: float = 0.0


def _burst(rng: np.random.Generator, seconds: float) -> IQ:
    return gfsk(random_bits(rng, max(1, round(seconds * 19_200))), 5, 96_000, 9_600.0, 0.5)


def _sweep(rng: np.random.Generator, seconds: float) -> IQ:
    t = np.arange(round(seconds * 1e6)) / 1e6
    return np.exp(1j * np.pi * 200_000 / seconds * (t - seconds / 2) ** 2).astype(np.complex64)


BURST = Generator("burst", 96_000, 25_000, (0, 0), _burst)
PULSE = Generator("pulse", 1_000_000, 200_000, (0, 0), _sweep)
SEARCH_HZ, SEARCH_RATE = BUSY_HZ[2], 2_400_000


def _once(
    generator: Generator, on_s: float
) -> Callable[[np.random.Generator, float], list[Placement]]:
    """One burst in the whole recording, anywhere."""

    def place(rng: np.random.Generator, snr_db: float) -> list[Placement]:
        hz = SEARCH_HZ + round(rng.uniform(-900_000, 900_000))
        return [Placement(generator, hz, snr_db, rng.uniform(0.1, 9.9 - on_s), on_s)]

    return place


def _hops(rng: np.random.Generator, snr_db: float) -> list[Placement]:
    """20 visits of 19 ms to 16 channels."""
    start = rng.uniform(0.1, 9.0)
    channels = rng.integers(16, size=20)
    return [
        Placement(BURST, SEARCH_HZ + round((int(c) - 7.5) * 1e5), snr_db, start + 0.02 * n, 0.019)
        for n, c in enumerate(channels)
    ]


def _row_of_voices(rng: np.random.Generator, snr_db: float) -> list[Placement]:
    voice = generators()["nfm-voice"]
    return [Placement(voice, SEARCH_HZ + n * 147_000 - 808_000, snr_db) for n in range(12)]


def _nothing(rng: np.random.Generator, snr_db: float) -> list[Placement]:
    return []


HUNTS = {
    "one burst of 3 s": Hunt(_once(BURST, 3.0), -6.0),
    "one burst of 0.5 s": Hunt(_once(BURST, 0.5), -5.0),
    "one burst of 50 ms": Hunt(_once(BURST, 0.05), -1.0),
    "one burst of 10 ms": Hunt(_once(BURST, 0.01), 3.0),
    "one pulse of 0.1 ms, 200 kHz wide": Hunt(_once(PULSE, 1e-4), 18.0),
    "0.4 s of a hopping signal": Hunt(_hops, 0.0, share=0.5),
    "one burst of 0.5 s while the gain drifts by 1 dB": Hunt(_once(BURST, 0.5), -5.0, drift_db=1.0),
    "12 voices on a floor that slopes by 10 dB": Hunt(
        _row_of_voices, 12.0, seconds=3.0, slope_db=10.0
    ),
}
QUIET = {
    "noise": Hunt(_nothing),
    "noise while the gain drifts by 1 dB": Hunt(_nothing, drift_db=1.0),
    "noise on a floor that slopes by 10 dB": Hunt(_nothing, slope_db=10.0),
}
HUNT_STEPS = (-6.0, -3.0, 0.0, 3.0, 6.0)  # levels of the full profile, about each bar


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


def _hunt(task: Task) -> Result:
    hunt = (HUNTS | QUIET)[task.name]
    rng = np.random.default_rng(task.seed)
    placed = hunt.place(rng, task.snr_db)
    iq = mix(placed, SEARCH_HZ, SEARCH_RATE, hunt.seconds, rng)
    if hunt.slope_db:
        iq = slope(iq, hunt.slope_db)
    if hunt.drift_db:
        iq = drift(iq, SEARCH_RATE, hunt.drift_db)
    candidates = search(iq, SEARCH_HZ, SEARCH_RATE)
    hits = sum(any(_is_at(c, p) for c in candidates) for p in placed)
    return Result(
        task,
        found=bool(placed) and hits >= hunt.share * len(placed),
        candidates=len(candidates),
        seconds=hunt.seconds,
    )


def _is_at(c: Candidate, p: Placement) -> bool:
    """Whether a candidate is this signal: at its place, on air at its time and not far wider."""
    stop = p.start_s + (p.seconds or 1e9)
    return (
        abs(c.centre_hz - p.centre_hz) <= p.generator.width_hz / 2 + 2_000
        and c.width_hz < 3 * p.generator.width_hz
        and any(s.start < stop + 0.2 and s.stop > p.start_s - 0.2 for s in c.spans)
    )


def work(task: Task) -> Result:
    began = time.monotonic()
    known = load()
    if task.kind == "search":
        result = _hunt(task)
    elif task.kind == "negative":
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


def _init_worker() -> None:
    diagnostics.init("bench")


def _trial(task: Task, parent: dict) -> Result:
    with diagnostics.operation(None, parent) as active:
        result = work(task)
        if active:
            active.seconds = result.seconds
        return result


def execute(tasks: Sequence[Task], jobs: int = 0) -> list[Result]:
    _start()
    count = jobs or max(1, os.cpu_count() or 1)
    context = multiprocessing.get_context("spawn")
    done = []
    # long ones first, so that no process is left alone with one at the end
    ordered = sorted(
        tasks, key=lambda t: -(generators()[t.name].min_seconds if t.kind == "type" else 3)
    )
    parent = diagnostics.token()
    with ProcessPoolExecutor(
        count,
        mp_context=context,
        initializer=_init_worker if parent else None,
    ) as pool:
        results = (
            pool.map(_trial, ordered, [parent] * len(ordered))
            if parent
            else pool.map(work, ordered)
        )
        for number, result in enumerate(results, 1):
            diagnostics.waiting(len(ordered) - number)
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
    types: Sequence[str],
    levels: Sequence[float],
    trials: int | Mapping[str, int],
    negative: int,
) -> list[Task]:
    out = [
        Task("type", name, level, 1000 * round(level) + seed + 1)
        for name in types
        for level in levels
        for seed in range(trials if isinstance(trials, int) else trials[name])
    ]
    return out + [Task("negative", n, 0, s) for n in NEGATIVE for s in range(negative)]


def hunts_for(part: int, parts: int, steps: Sequence[float], trials: int) -> list[Task]:
    """The search scenes of one shard. The scenes with nothing in them are as many again."""
    names = list(HUNTS)[part - 1 :: parts]
    out = [
        Task("search", name, HUNTS[name].bar_db + step, seed + 1)
        for name in names
        for step in steps
        for seed in range(trials)
    ]
    quiet = list(QUIET)[part - 1 :: parts]
    return out + [Task("search", n, 0.0, s + 1) for n in quiet for s in range(len(steps) * trials)]


@dataclass(slots=True)
class Summary:
    scores: dict[tuple[str, float], Score]
    false_names: dict[str, float]  # share of the trials of other types in which this name was given
    false_trials: dict[str, int]
    likely_names: int
    sure_names: list[str]
    candidates: int
    results: list[Result]
    hunts: dict[tuple[str, float], Score]  # the search scenes, by name and level

    @property
    def quiet(self) -> list[Result]:
        """The search scenes with nothing in them."""
        return [r for r in self.results if r.task.kind == "search" and r.task.name in QUIET]


def summarise(results: Sequence[Result]) -> Summary:
    known = load()
    scores: dict[tuple[str, float], Score] = defaultdict(Score)
    given: dict[str, int] = defaultdict(int)
    trials: dict[str, int] = defaultdict(int)
    likely, candidates, sure = 0, 0, []
    hunts: dict[tuple[str, float], Score] = defaultdict(Score)
    for r in results:
        if r.task.kind == "search":
            if r.task.name in HUNTS:
                hunts[r.task.name, r.task.snr_db].trials += 1
                hunts[r.task.name, r.task.snr_db].found += r.found
            continue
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
    return Summary(
        dict(scores),
        false_names,
        false_trials,
        likely,
        sure,
        candidates,
        list(results),
        dict(hunts),
    )


def judge(summary: Summary) -> list[str]:
    """What CI refuses."""
    known = load()
    problems = [f"a sure name where there was no signal: {text}" for text in summary.sure_names]
    if summary.likely_names > max(1, LIKELY_LIMIT * summary.candidates):
        problems.append(
            f"{summary.likely_names} likely names for {summary.candidates} candidates that were no signal"
        )
    for (name, level), score in summary.hunts.items():
        if level >= HUNTS[name].bar_db and score.found < HUNT_LEAST * score.trials:
            problems.append(f"{name}: found {score.found} of {score.trials} at {level:g} dB")
    false = sum(r.candidates for r in summary.quiet)
    if float(stats.poisson.sf(false - 1, QUIET_LIMIT * len(summary.quiet))) < LUCK:
        problems.append(f"{false} findings in {len(summary.quiet)} scenes with nothing in them")
    for type_id in sorted({name for name, _ in summary.scores}):
        quality = known.quality.get(type_id)
        if quality is None:
            problems.append(f"{type_id} has no entry in data/quality; run bench --update-quality")
            continue
        if quality.floor >= 0:
            right, trials = _right_trials(summary, type_id)
            chance = float(stats.binom.cdf(right, trials, quality.floor))
            if chance < FLOOR_LUCK:
                problems.append(
                    f"{type_id}: named rightly {right} of {trials}, floor {quality.floor:.0%}"
                )
    for type_id, share in summary.false_names.items():
        limit = known.quality.get(type_id, Quality()).false_limit
        count = round(share * summary.false_trials[type_id])
        chance = float(stats.binom.sf(count - 1, summary.false_trials[type_id], limit))
        if count and chance < LUCK:
            problems.append(f"{type_id}: given to {share:.1%} of other signals, limit {limit:.1%}")
    return problems


def _right_trials(summary: Summary, type_id: str) -> tuple[int, int]:
    mine = [s for (name, _), s in summary.scores.items() if name == type_id]
    return sum(s.right for s in mine), sum(s.trials for s in mine)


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
            ci_right, ci_trials = _right_trials(ci, name)
            before = kept.get(name, {})
            made = Quality(
                experimental=false > FALSE_BAR,
                weak=right < BAR,
                floor=max(0.0, round(ci_right / ci_trials - MARGIN, 2)) if ci_trials else -1.0,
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
        "These figures are a snapshot of the detector and tool versions used for this run. They may differ from later runs.",
        "",
        "CI pools the trials at both levels for each type. A binomial test fails a floor only if there is less than",
        f"a {FLOOR_LUCK:.0%} chance of getting that count or fewer right names at the floor rate. A short run can",
        "miss a few names by chance without lowering the floor.",
        "",
        f"The CI workflow asks for four trials per level. Types with a positive floor below {CI_LOW_FLOOR:.0%}",
        f"get at least {CI_LOW_FLOOR_TRIALS} per level. With eight trials in total, zero right names has a 4.6% chance at a",
        "32% floor and a 1.7% chance at a 40% floor. With sixteen trials, both chances are below 1%, so a total",
        "loss fails for either floor.",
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
    if summary.hunts:
        lines += _hunt_table(summary)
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


def _hunt_table(summary: Summary) -> list[str]:
    lines = [
        "## Weak and rare signals",
        "",
        "Whether the search finds a signal at all, before anything is named. Each scene is 10 seconds long, or 3 for the",
        "voices. The level is the power while on air over the noise in the signal's own width.",
        "",
        "| Scene | Level: share found |",
        "| --- | --- |",
    ]
    for name, members in groupby(sorted(summary.hunts), key=lambda key: key[0]):
        shares = [
            f"{key[1]:g} dB: {summary.hunts[key].found / summary.hunts[key].trials:.0%}"
            for key in members
        ]
        lines.append(f"| {name} | {', '.join(shares)} |")
    minutes = sum(r.seconds for r in summary.quiet) / 60
    false = sum(r.candidates for r in summary.quiet)
    return [*lines, "", f"{minutes:.0f} minutes with nothing in them gave {false} findings.", ""]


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
    if missing := sorted({p for d in detectors() for p in missing_programs(d)}):
        # the detectors that need them also take names away from others, so every figure is another one
        print(f"{', '.join(missing)} not found: CI has it and gets other figures", file=sys.stderr)
        if update:
            print("no quality was written; use the image: just quality FAMILY", file=sys.stderr)
            return 2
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
    hunting = not families and not types  # these scenes belong to no type
    began = time.monotonic()
    if update or profile == "full":
        tasks = tasks_for(chosen, FULL_LEVELS, trials or 40, 24)
        if hunting:
            tasks += hunts_for(part, parts, HUNT_STEPS, trials or 40)
        print(f"{len(tasks)} trials", file=sys.stderr, flush=True)
        summary = summarise(execute(tasks, jobs))
        title = "Benchmark"
        if update:
            ci = summarise(execute(tasks_for(quick, CI_LEVELS, 6, 0), jobs))
            update_quality(summary, ci)
    else:
        requested_trials = trials or 6
        type_trials = {
            t: max(requested_trials, CI_LOW_FLOOR_TRIALS)
            if (quality := known.quality.get(t)) is not None and 0 < quality.floor < CI_LOW_FLOOR
            else requested_trials
            for t in quick
        }
        tasks = tasks_for(quick, CI_LEVELS, type_trials, 8)
        if hunting:
            tasks += hunts_for(part, parts, (0.0,), requested_trials)
        summary = summarise(execute(tasks, jobs))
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
