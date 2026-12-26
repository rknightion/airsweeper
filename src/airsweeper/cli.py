"""Sweeps radio spectrum, records it, works out what every signal is and shows it on a web page."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from textwrap import fill

from airsweeper import __version__, diagnostics, packs
from airsweeper.config import ConfigError, PassPlan, load
from airsweeper.listen_devices import DEVICES, FAMILIES
from airsweeper.listen_readers import NARROW_MODES
from airsweeper.storage import GB, Folder

OK, FAILED, USAGE = 0, 1, 2
UNRECORDED = "no recording matches"

# Keep discovery independent of the DSP imports. A parity test checks the reader registries.
_LISTEN_MODE_GROUPS = {
    "automatic": ("auto",),
    "analogue voice": (
        "am",
        "airband-am",
        "military-am",
        "nfm",
        "marine-fm",
        "amateur-fm",
        "repeater-fm",
        "business-fm",
        "short-fm",
        "broadcast-fm",
        "usb",
        "lsb",
    ),
    "digital voice": (
        "dmr",
        "dpmr",
        "nxdn48",
        "nxdn96",
        "p25-1",
        "p25-2",
        "ysf",
        "dstar",
        "m17",
        "x2-tdma",
        "fusion",
        "p25",
        "p25p2",
        "x2",
    ),
    "packet and signalling": (
        "aprs",
        "dmr-data",
        "dcs",
        *(mode for mode in NARROW_MODES if mode not in DEVICES),
        "mpt",
        "telemetry-4fsk",
        "p25-data",
        "smartnet",
        "edacs",
        "dpmr-data",
        "fusion-data",
        "tetra-bsch",
        "dstar-data",
        "m17-data",
        "nxdn-data",
    ),
    **FAMILIES,
}


class Failure(Exception):
    """Something the user can act on. Printed without a traceback."""


def _mhz(text: str) -> int:
    """A frequency in MHz, as Hz."""
    return round(float(text) * 1e6)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="airsweeper", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--data", type=Path, help="data folder (default: ./airsweeper-data)")
    shared.add_argument(
        "--config", type=Path, help="settings file (default: config.toml in the data folder)"
    )
    shared.add_argument("--country", help="country pack, such as uk")
    shared.add_argument("--bandplan", type=Path, metavar="FILE", help="use a local band plan")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def add(name: str, does: str) -> argparse.ArgumentParser:
        return commands.add_parser(name, help=does, description=does, parents=[shared])

    def limits(command: argparse.ArgumentParser, needed: bool = False) -> None:
        command.add_argument("--low", type=_mhz, default=0, required=needed, metavar="MHZ")
        command.add_argument("--high", type=_mhz, default=0, required=needed, metavar="MHZ")

    for name, does in (
        ("plan", "show how long a sweep takes and what it needs, without recording"),
        ("run", "record, analyse and serve the page"),
        ("record", "only record"),
    ):
        command = add(name, does)
        command.add_argument("--pass", dest="passes", action="append", metavar="NAME")
        if name == "record":
            command.add_argument("--radio", metavar="LABEL")
    command = add(
        "listen",
        "export authorised digital voice, identifiers and checked positions from recordings",
    )
    command.formatter_class = argparse.RawDescriptionHelpFormatter
    command.epilog = """Listen subcommands:
  conversations  browse or regroup recorded calls
  enhance        make a cleaner copy of analogue audio
  transcribe     transcribe saved calls
  sync           sync a private database to a search copy
  embed          index transcripts for semantic search
  import         import listen reports into a private database
  query          export results from a private database
  modes          list accepted modes by family"""
    command.add_argument("frequencies", nargs="+", type=_mhz, metavar="MHZ")
    command.add_argument(
        "--in", dest="inputs", action="append", type=Path, default=[], metavar="FILE_OR_FOLDER"
    )
    command.add_argument("--out", type=Path, default=Path("calls"))
    command.add_argument(
        "--decoder-pool", type=Path, metavar="PATH", help="use a persistent Linux DSD-FME launcher"
    )
    command.add_argument(
        "--database", type=Path, help="use private SQLite output instead of loose reports"
    )
    command.add_argument(
        "--save-data",
        action="store_true",
        help="save checked positions and messages in the private database",
    )
    command.add_argument(
        "--mode",
        default="auto",
        choices=tuple(mode for modes in _LISTEN_MODE_GROUPS.values() for mode in modes),
        metavar="MODE",
        help="decoder mode (default: auto); list modes with airsweeper listen modes",
    )
    command.add_argument("--format", choices=("mp3", "aac"), default="mp3")
    command.add_argument("--from", dest="after", metavar="ISO_TIME")
    command.add_argument("--to", dest="before", metavar="ISO_TIME")
    command = add("analyse", "only analyse")
    command.add_argument("--once", action="store_true", help="stop when nothing is left to do")
    command = add(
        "harvest", "check specified channels in SigMF recordings, resuming incomplete work"
    )
    command.add_argument("paths", nargs="+", type=Path, metavar="PATH")
    command.add_argument("--channel", action="append", required=True, metavar="HZ:WIDTH:DETECTOR")
    command.add_argument("--jobs", type=int, default=1, help="parallel recordings")
    command.add_argument(
        "--checkpoint",
        action="store_true",
        help="save completed decoder batches in private staging until commit",
    )
    command.add_argument(
        "--worker-timeout",
        type=int,
        metavar="SECONDS",
        help="time limit per recording (default 3600 seconds)",
    )
    command.add_argument(
        "--retain",
        action="store_true",
        help="keep checked content, audio and the replay index privately",
    )
    command.add_argument(
        "--from-cache", action="store_true", help="apply new readers to saved active cuts only"
    )
    command.add_argument(
        "--cache-type",
        action="append",
        default=[],
        help="also cache IQ for this reader or protocol",
    )
    command.add_argument(
        "--cache-mb", type=int, default=0, help="total IQ cache limit in decimal MB"
    )
    command.add_argument("--gate", action="store_true", help="skip quiet windows")
    command.add_argument(
        "--audit", type=int, default=2, help="percentage of quiet channel minutes to test"
    )
    command.add_argument("--repeat", action="store_true", help="repeat completed checks")
    command = add("backfill", "preview or apply a new reader to selected private intervals")
    command.add_argument(
        "--read-from", choices=["auto", "cache", "original", "slice"], default="auto"
    )
    command.add_argument("--slices", type=Path, help="root of full-length SigMF slices")
    command.add_argument("--reader", required=True, help="new channel reader")
    command.add_argument("--source", choices=["sqlite", "postgresql"], default="sqlite")
    command.add_argument("--dsn-file", type=Path, help="private PostgreSQL settings file")
    command.add_argument("--decoder", help="name of previous reader")
    command.add_argument("--version", help="previous reader build")
    command.add_argument("--protocol")
    command.add_argument("--kind", choices=["signal", "message", "frame", "call"])
    command.add_argument("--group")
    command.add_argument("--frequency-hz", type=int)
    command.add_argument("--from", dest="after")
    command.add_argument("--to", dest="before")
    command.add_argument("--speed", type=float, help="input seconds processed per second")
    command.add_argument(
        "--apply", action="store_true", help="save private results, otherwise estimate only"
    )
    add("web", "only serve the page")
    command = add("demo", "try it with invented signals and no radio")
    command.add_argument("--seconds", type=float, default=6.0, help="length of each recording")
    command.add_argument("--no-web", action="store_true", help="stop after the analysis")
    command.add_argument(
        "--check", action="store_true", help="fail when a signal of the demo was not named"
    )
    command = add("import", "copy SigMF recordings into the data folder")
    command.add_argument("paths", nargs="+", type=Path, metavar="PATH")
    command.add_argument("--move", action="store_true", help="move them instead")
    command = add("reanalyse", "analyse recordings again")
    command.add_argument(
        "--names", action="store_true", help="only name again, from stored evidence"
    )
    command.add_argument("--type", default="", help="only recordings where this type was heard")
    command.add_argument("--since", default="", metavar="DATE")
    limits(command)
    command = add(
        "quiet", "say what each slice holds, and how strong a signal could be missed there"
    )
    limits(command)
    command = add("cut", "write a piece of spectrum from every recording that covers it")
    limits(command, needed=True)
    command.add_argument("--out", type=Path, required=True)
    command.add_argument("--start", type=float, default=0.0, metavar="SECONDS")
    command.add_argument("--seconds", type=float)
    command = add("export", "write one recording as a standard SigMF pair")
    command.add_argument("recording")
    command.add_argument("--out", type=Path, required=True)
    command = add("remove", "delete samples and keep their results")
    command.add_argument("--before", default="", metavar="DATE")
    command.add_argument("--yes", action="store_true", help="do it without asking")
    limits(command)
    command = add("detectors", "list every signal type and how well it is recognised")
    command.add_argument("--markdown", action="store_true")
    command = add("bench", "measure the detectors against generated signals")
    command.add_argument("--profile", choices=("ci", "full", "local"), default="ci")
    command.add_argument("--family", action="append")
    command.add_argument("--type", dest="types", action="append")
    command.add_argument("--background", type=Path)
    command.add_argument("--update-quality", action="store_true")
    command.add_argument("--jobs", type=int, default=0, help="processes (default: one a core)")
    command.add_argument("--trials", type=int, default=0, help="for each type and strength")
    command.add_argument("--shard", default="1/1", help="which part of the types, as in 2/4")
    command.add_argument("--out", type=Path)
    add("check-bandplan", "check the selected band plan and list its frequency ranges")
    add("fetch-register", "get the current UK licence register from Ofcom")
    add("doctor", "check radios, programs and the disk")
    command = commands.add_parser("_job", parents=[shared])
    command.add_argument("kind", choices=("prepare", "examine"))
    command.add_argument("name")
    command.add_argument("--recording", type=int, required=True)
    command.add_argument("--limit", type=float, required=True)
    command.add_argument("--off", action="append", default=[])
    return parser


class App:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        chosen = args.data or os.environ.get("AIRSWEEPER_DATA") or "airsweeper-data"
        self.folder = Folder(Path(chosen).resolve())
        self.config_path: Path = args.config or self.folder.config
        if args.config and not args.config.exists():
            raise ConfigError(f"{args.config} does not exist")
        config = load(self.config_path)
        self.config = replace(config, country=args.country) if args.country else config
        if args.bandplan is not None:
            self.config = replace(self.config, bandplan=str(args.bandplan.absolute()))
        self.bandplan = packs.bandplan(
            self.config.country, self.config.bandplan_file(self.folder.root)
        )

    def shared(self) -> list[str]:
        """The options that a child process needs to see the same settings."""
        out = ["--data", str(self.folder.root), "--country", self.config.country]
        if self.args.config:
            out += ["--config", str(self.args.config)]
        if path := self.config.bandplan_file(self.folder.root):
            out += ["--bandplan", str(path)]
        return out

    def catalogue(self):
        from airsweeper.catalogue import Catalogue

        self.folder.make()
        return Catalogue(self.folder.catalogue)

    def passes(self) -> list[PassPlan]:
        names = getattr(self.args, "passes", None)
        if not names:
            return list(self.config.passes)
        known = {plan.name: plan for plan in self.config.passes}
        missing = [name for name in names if name not in known]
        if missing:
            raise ConfigError(f"no pass called {', '.join(missing)}; there is: {', '.join(known)}")
        return [known[name] for name in names]

    def everyone(self):
        """Every radio with what it can do."""
        from airsweeper.sources import SourceError, open_source, radios, shared

        if found := shared():
            return found
        for radio in radios(self.config):
            try:
                source = open_source(radio)
            except SourceError as error:
                raise Failure(f"{radio.label}: {error}") from error
            found.append((radio, source.describe()))
            source.close()
        if not found:
            raise Failure("no radio found. Is it plugged in? Try: airsweeper doctor")
        return found

    # commands

    def plan(self) -> int:
        self._say_plan(self.everyone())
        return OK

    def _say_plan(self, everyone) -> None:
        from airsweeper.plan import needs, slices

        passes = self.passes()
        try:
            total = needs(passes, everyone, self.config.storage.lossless)
        except ValueError as error:
            raise ConfigError(str(error)) from error
        if not total.slices:
            raise ConfigError("no radio reaches any part of the planned ranges")
        swept = []
        for plan in passes:
            planned = slices(plan, everyone)
            print(
                f"pass {plan.name}: {len(planned)} slices of {plan.seconds:g} s, {plan.visits} visit(s)"
            )
            if self.config.bandplan:
                swept.extend(
                    (s.centre_hz - s.usable_hz // 2, s.centre_hz + s.usable_hz // 2)
                    for s in planned
                )
        free = self.folder.free() if self.folder.root.exists() else _free_near(self.folder.root)
        print(f"recordings:  {total.recordings}")
        print(f"time:        {_hours(total.hours)}")
        print(f"disk:        {_size(total.low_bytes)} to {_size(total.high_bytes)} when finished")
        print(
            f"             {_size(total.waiting_bytes)} more while recordings wait for compression"
        )
        print(
            f"free now:    {_size(free)}, of which {self.config.storage.reserve_gb:g} GB is kept free"
        )
        print(f"memory:      about {total.memory_mb / 1000:.1f} GB while analysing")
        room = free - self.config.storage.reserve_gb * GB
        if total.waiting_bytes > room:
            raise Failure("the disk cannot hold even the first recordings above the reserve")
        if total.low_bytes + total.waiting_bytes > room:
            print(
                "warning:     the whole plan does not fit; recording will pause when the disk is full"
            )
        self._say_country()
        if self.config.bandplan:
            covered = [
                band
                for band in self.bandplan.bands
                if any(low < band.high_hz and band.low_hz < high for low, high in swept)
            ]
            print(f"bands in sweep: {len(covered)}")
            self._say_bands(covered)

    def check_bandplan(self) -> int:
        path = self.config.bandplan_file(self.folder.root)
        count = len(self.bandplan.bands)
        print(f"{path or self.bandplan.country}: {count} {'band' if count == 1 else 'bands'}")
        self._say_bands(self.bandplan.bands)
        return OK

    @staticmethod
    def _say_bands(bands: Sequence[packs.Band]) -> None:
        for band in bands:
            print(f"  {band.low_hz} to {band.high_hz} Hz: {band.name}")

    def _say_country(self) -> None:
        if self.config.country == "generic" and not self.config.bandplan:
            others = ", ".join(name for name in packs.available() if name != "generic")
            if others:
                print(
                    f'country:     none chosen. Add --country NAME, or country = "NAME" in config.toml. There is: {others}'
                )

    def run(self) -> int:
        from airsweeper.sources import share
        from airsweeper.supervise import Supervisor

        everyone = self.everyone()
        share(everyone)
        self._say_plan(everyone)
        self.folder.make()
        keeper = Supervisor()
        for radio, _ in everyone:
            extra = [part for name in self.args.passes or () for part in ("--pass", name)]
            keeper.add(
                f"record {radio.label}", "record", "--radio", radio.label, *extra, *self.shared()
            )
        keeper.add("analyse", "analyse", *self.shared())
        keeper.add("page", "web", *self.shared())
        return keeper.run()

    def record(self) -> int:
        from airsweeper.record import Recorder
        from airsweeper.sources import SourceError, open_source

        everyone = self.everyone()
        labels = [radio.label for radio, _ in everyone]
        wanted = self.args.radio or (labels[0] if len(labels) == 1 else "")
        if wanted not in labels:
            raise ConfigError(f"choose a radio with --radio: {', '.join(labels)}")
        radio = next(radio for radio, _ in everyone if radio.label == wanted)
        source = open_source(radio)
        try:
            Recorder(self.folder, self.config, radio, everyone, source).run(self.passes())
        except SourceError as error:
            raise Failure(f"{radio.label}: {error}") from error
        finally:
            source.close()
        return OK

    def listen(self) -> int:
        import sqlite3
        import wave
        from compression import zstd

        from airsweeper.listen import listen
        from airsweeper.listen.pool import decoder_pool
        from airsweeper.listen.recordings import utc

        args = self.args
        try:
            with decoder_pool(args.decoder_pool) as decoder:
                saved, skipped, positions, failed = listen(
                    self.folder,
                    args.inputs,
                    args.out,
                    args.frequencies,
                    args.mode,
                    args.format,
                    utc(args.after) if args.after else None,
                    utc(args.before) if args.before else None,
                    decoder=decoder,
                    database=args.database,
                    save_data=args.save_data,
                )
        except (OSError, ValueError, sqlite3.Error, wave.Error, zstd.ZstdError, EOFError) as error:
            raise Failure(str(error)) from error
        print(
            f"{saved} calls saved, {skipped} encrypted calls skipped, {positions} checked positions"
        )
        if failed:
            error = Failure(f"{failed} failed stretches, rerun to retry them")
            if active := diagnostics.current():
                active.child_error = error
            raise error
        return OK

    def analyse(self) -> int:
        from airsweeper.analyse import Analyser, Busy

        try:
            analyser = Analyser(self.folder, self.config, config_path=self.args.config)
        except Busy as error:
            raise Failure(str(error)) from error
        for name in analyser.damaged:
            diagnostics.log("skip", "DamagedInput")
            print(f"left alone, it is damaged or incomplete: {name}", file=sys.stderr)
        try:
            analyser.run(once=self.args.once)
        finally:
            analyser.close()
        return OK

    def backfill(self) -> int:
        import sqlite3

        from airsweeper.harvest.backfill import run

        try:
            return OK if run(self.folder.root, self.args) else FAILED
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise Failure(f"backfill failed ({type(exc).__name__})") from exc

    def harvest(self) -> int:
        from airsweeper.harvest import run

        args = self.args
        try:
            ok = run(
                self.folder.root,
                args.paths,
                args.channel,
                args.jobs,
                args.audit,
                args.gate,
                args.repeat,
                args.retain,
                args.from_cache,
                tuple(args.cache_type),
                args.cache_mb * 1_000_000,
                worker_timeout=args.worker_timeout,
                checkpoint=args.checkpoint,
            )
        except BlockingIOError as exc:
            raise Failure("a harvest is already running") from exc
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        return OK if ok else FAILED

    def web(self) -> int:
        from airsweeper.web import serve

        self.catalogue().close()
        serve(self.folder, self.config)
        return OK

    def demo(self) -> int:
        from airsweeper.demo import run

        return run(
            self.folder.root / "demo",
            self.args.seconds,
            not self.args.no_web,
            self.config.country if self.config.bandplan else self.args.country,
            self.args.check,
            bandplan=self.config.bandplan_file(self.folder.root),
        )

    def fetch_register(self) -> int:
        from airsweeper.reference import RegisterError, fetch

        print("fetching the register from Ofcom, about 55 MB", flush=True)
        try:
            rows, dated = fetch(self.folder.root / "reference")
        except RegisterError as error:
            raise Failure(str(error)) from error
        print(f"kept {rows} transmitters from the file dated {dated.isoformat()}")
        return OK

    def import_(self) -> int:
        from airsweeper.maintain import bring_in
        from airsweeper.sigmf import RecordingError

        catalogue = self.catalogue()
        failures = 0
        for path in self.args.paths:
            for one in sorted(path.glob("*.sigmf-meta")) if path.is_dir() else [path]:
                try:
                    with (
                        diagnostics.operation(one.name, diagnostics.token()),
                        diagnostics.phase("write"),
                    ):
                        print(f"imported {bring_in(self.folder, catalogue, one, self.args.move)}")
                except (RecordingError, OSError) as error:
                    diagnostics.log("skip", "DamagedInput")
                    failures += 1
                    print(f"not imported: {error}", file=sys.stderr)
        catalogue.close()
        return FAILED if failures else OK

    def reanalyse(self) -> int:
        from airsweeper import storage
        from airsweeper.maintain import rename, select

        catalogue = self.catalogue()
        try:
            if self.args.names:
                count = rename(catalogue, self.config.country, plan=self.bandplan)
                print(f"named {count} observations again")
                return OK
            args = self.args
            rows = select(
                catalogue,
                ("done", "failed"),
                args.low,
                args.high,
                since=args.since,
                type_id=args.type,
            )
            for row in rows:
                with (
                    diagnostics.operation(row["name"] + ".sigmf-meta", diagnostics.token()),
                    diagnostics.phase("queue"),
                ):
                    ready = storage.is_prepared(self.folder, row["name"])
                    catalogue.set_state(row["id"], "prepared" if ready else "ready")
            print(f"{len(rows)} recordings will be analysed again" if rows else UNRECORDED)
        finally:
            catalogue.close()
        return OK

    def quiet(self) -> int:
        import json

        from airsweeper.quiet import slices
        from airsweeper.receiver import Suspect

        catalogue = self.catalogue()
        count = 0
        try:
            for one in slices(self.folder, catalogue, self.args.low, self.args.high):
                count += 1
                print(
                    f"{one.low_hz / 1e6:.3f} to {one.high_hz / 1e6:.3f} MHz, {one.radio},"
                    f" {one.recordings} recordings, {one.seconds:.0f} s: {one.verdict()}"
                )
                for line in one.faint:
                    print(
                        f"  only in the average: {line.low_hz / 1e6:.4f} to {line.high_hz / 1e6:.4f} MHz,"
                        f" {line.over_db:+.0f} dB"
                    )
            for row in catalogue.rows(
                "SELECT centre_hz, suspect FROM signal WHERE suspect IS NOT NULL"
                " AND centre_hz > ? AND (? = 0 OR centre_hz < ?) ORDER BY centre_hz",
                (self.args.low, self.args.high, self.args.high),
            ):
                reason = Suspect(**json.loads(row["suspect"])).reason()
                print(f"{row['centre_hz'] / 1e6:.4f} MHz is doubtful. {reason}.")
        finally:
            catalogue.close()
        if not count:
            diagnostics.log("skip", "NoCoverage")
            raise Failure(UNRECORDED)
        return OK

    def cut(self) -> int:
        from airsweeper.maintain import covering, cut

        args = self.args
        count = 0
        catalogue = self.catalogue()
        for meta in covering(self.folder, args.low, args.high):
            try:
                with (
                    diagnostics.operation(meta.file, diagnostics.token()) as op,
                    diagnostics.phase("cut"),
                ):
                    made = cut(
                        self.folder,
                        meta,
                        args.low,
                        args.high,
                        args.out,
                        args.start,
                        args.seconds,
                        catalogue,
                    )
                    if op:
                        op.seconds = made.seconds
            except ValueError as error:
                diagnostics.log("skip", error)
                print(f"{meta.name}: {error}", file=sys.stderr)
                continue
            print(f"wrote {made.file}: {made.seconds:.1f} s at {made.rate_hz} samples a second")
            count += 1
        catalogue.close()
        if not count:
            diagnostics.log("skip", "NoCoverage")
            raise Failure(UNRECORDED)
        return OK

    def export(self) -> int:
        from airsweeper.maintain import annotations
        from airsweeper.sigmf import Reader, RecordingError, export_pair, meta_path, read_meta

        path = meta_path(self.folder.recordings, self.args.recording)
        if path.parent != self.folder.recordings or not path.exists():
            diagnostics.log("skip", "NoCoverage")
            raise Failure(UNRECORDED)
        catalogue = self.catalogue()
        with (
            diagnostics.operation(path.name, diagnostics.token()) as op,
            diagnostics.phase("write"),
            Reader(self.folder.recordings, read_meta(path)) as reader,
        ):
            if op:
                op.seconds = reader.meta.seconds
            try:
                heard = annotations(catalogue, self.args.recording, reader.meta)
                made = export_pair(reader, self.args.out, self.args.recording, heard)
            except RecordingError as error:
                raise Failure(str(error)) from error
            finally:
                catalogue.close()
        print(f"wrote {made.file}")
        return OK

    def remove(self) -> int:
        from airsweeper.maintain import select
        from airsweeper.storage import remove

        args = self.args
        if not (args.before or args.low or args.high):
            raise ConfigError("say which recordings: --before DATE, --low MHZ or --high MHZ")
        catalogue = self.catalogue()
        try:
            rows = select(catalogue, ("done", "failed"), args.low, args.high, before=args.before)
            if not rows:
                print(UNRECORDED)
                return OK
            size = _size(sum(row["bytes"] for row in rows))
            print(f"{len(rows)} recordings, {size}. Their results are kept.")
            if not args.yes and input("Delete these samples? [y/N] ").strip().lower() != "y":
                print("nothing was deleted")
                return OK
            for row in rows:
                with (
                    diagnostics.operation(row["name"] + ".sigmf-meta", diagnostics.token()),
                    diagnostics.phase("write"),
                ):
                    remove(self.folder, catalogue, row["id"])
            print(f"freed {size}")
        finally:
            catalogue.close()
        return OK

    def detectors(self) -> int:
        from airsweeper.report import markdown, plain

        print(markdown() if self.args.markdown else plain())
        return OK

    def bench(self) -> int:
        from airsweeper.bench import run

        args = self.args
        return run(
            args.profile,
            families=args.family,
            types=args.types,
            background=args.background,
            update=args.update_quality,
            out=args.out,
            jobs=args.jobs,
            trials=args.trials,
            shard=args.shard,
        )

    def doctor(self) -> int:
        from airsweeper.detectors import detectors, missing_programs
        from airsweeper.sources import SourceError, open_source, radios

        found = radios(self.config)
        for radio in found:
            try:
                source = open_source(radio)
                info = source.describe()
                source.close()
                says = f"{info.low_hz / 1e6:.0f} to {info.high_hz / 1e6:.0f} MHz, best rate {info.rates[0] / 1e6:g} MS/s"
            except SourceError as error:
                says = f"problem: {error}"
            print(f"radio {radio.label} ({radio.driver}): {says}")
        if not found:
            print("radios: none found")
        missing = sorted({program for d in detectors() for program in missing_programs(d)})
        print(f"programs missing: {', '.join(missing) or 'none'}")
        self.folder.make()
        path = self.folder.working / "speed.tmp"
        block = os.urandom(8 * 2**20)
        began = time.monotonic()
        with path.open("wb") as out:
            for _ in range(32):
                out.write(block)
            out.flush()
            os.fsync(out.fileno())
        speed = 32 * len(block) / (time.monotonic() - began) / 1e6
        path.unlink()
        print(f"disk: writes {speed:.0f} MB/s, {_size(self.folder.free())} free")
        if speed < 60:
            print(
                "warning: an Airspy at 10 MS/s needs 40 MB/s with room to spare; use a faster disk"
            )
        self._say_country()
        return OK

    def job(self) -> int:
        from airsweeper.analyse import job

        args = self.args
        job(
            self.folder,
            args.kind,
            args.name,
            args.recording,
            self.bandplan,
            args.limit,
            args.off,
            self.config,
        )
        return OK


def _hours(hours: float) -> str:
    minutes = round(hours * 60)
    return (
        f"{minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f"{max(1, minutes)} min"
    )


def _size(count: float) -> str:
    return (
        f"{count / 1e9:.0f} GB"
        if count >= 1e10
        else f"{count / 1e9:.1f} GB"
        if count >= 1e8
        else f"{count / 1e6:.0f} MB"
    )


def _free_near(path: Path) -> int:
    import shutil

    while not path.exists():
        path = path.parent
    return shutil.disk_usage(path).free


def _listen_modes(argv: Sequence[str]) -> int:
    argparse.ArgumentParser(
        prog="airsweeper listen modes", description="List decoder modes by family."
    ).parse_args(argv)
    for family, modes in _LISTEN_MODE_GROUPS.items():
        print(f"{family}:")
        print(
            fill(
                " ".join(sorted(modes)),
                initial_indent="  ",
                subsequent_indent="  ",
                break_on_hyphens=False,
            )
        )
    return OK


def main(argv: Sequence[str] | None = None) -> int:
    values = list(sys.argv[1:] if argv is None else argv)
    if values[:2] == ["listen", "modes"]:
        return _listen_modes(values[2:])
    if values[:2] == ["listen", "conversations"]:
        from airsweeper.listen_conversations import command as conversations

        return conversations(values[2:])
    if values[:2] == ["listen", "enhance"]:
        from airsweeper.listen_enhance import command as enhance

        return enhance(values[2:])
    if values[:2] == ["listen", "transcribe"]:
        from airsweeper.listen_transcribe import command as transcribe

        return transcribe(values[2:])
    if len(values) >= 2 and values[0] == "listen" and values[1] in ("sync", "embed"):
        from airsweeper.listen_search import command as search_command

        return search_command(values[1:])
    if len(values) >= 2 and values[0] == "listen" and values[1] in ("import", "query"):
        from airsweeper.listen_store import command as store_command

        return store_command(values[1:])
    args = _parser().parse_args(values)
    # a stop asked for by Docker or systemd should end every command as Ctrl+C does
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        worker = args.command == "_job"
        role = args.kind if worker else args.command
        with diagnostics.command(role, worker=worker) as run:
            with diagnostics.phase("load"):
                app = App(args)
                command: Callable[[], int] = getattr(
                    app,
                    {"import": "import_", "_job": "job"}.get(
                        args.command, args.command.replace("-", "_")
                    ),
                )
            with diagnostics.phase("stage"):
                result = command()
            if run and result:
                run.error = "ExitCode"
                run.reported = run.child_error is not None
            return result
    except ConfigError as error:
        print(f"airsweeper: {error}", file=sys.stderr)
        return USAGE
    except Failure as error:
        print(f"airsweeper: {error}", file=sys.stderr)
        return FAILED
    except KeyboardInterrupt:
        return OK


if __name__ == "__main__":
    sys.exit(main())
