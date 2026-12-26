"""Check listen command discovery and the reader names shared with harvest."""

import argparse
import re
from collections import Counter

import pytest

from airsweeper import cli, listen
from airsweeper.harvest import amateur, decode, events
from airsweeper.listen_devices import FAMILIES


def test_listen_help_discovers_commands(capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["listen", "--help"])
    assert stopped.value.code == 0
    help_text = capsys.readouterr().out
    assert "--mode MODE" in help_text, "listen help must show --mode MODE"
    assert "--mode {" not in help_text
    assert "airsweeper listen modes" in " ".join(help_text.split())
    for name in (
        "conversations",
        "enhance",
        "transcribe",
        "sync",
        "embed",
        "import",
        "query",
        "modes",
    ):
        assert re.search(rf"^ +{name} +\S", help_text, re.MULTILINE), name


@pytest.mark.parametrize("name", ("import", "query"))
def test_listen_command_help_reports_invocation(name, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["listen", name, "--help"])
    assert stopped.value.code == 0
    assert capsys.readouterr().out.startswith(f"usage: airsweeper listen {name} ")


def test_listen_legacy_frequency_syntax(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    args = ["listen", "1.234", "--mode", "aprs", "--data", str(tmp_path / "data")]
    assert cli.main([*args, "--out", str(tmp_path / "calls")]) == 0
    assert "0 calls saved" in capsys.readouterr().out


def test_listen_refuses_unknown_mode(capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["listen", "1.234", "--mode", "no-such-mode"])
    assert stopped.value.code == 2
    assert "argument --mode:" in capsys.readouterr().err


def test_listen_mode_parity(capsys):
    analogue = listen.analogue.PROFILES.keys()
    voice = listen.FLAGS.keys()
    data = set(listen.DATA_MODES)
    modes = {"auto", "aprs", *analogue, *voice, *listen.MODES.values(), *data}

    # Read argparse's actual choices, not the table used to print the listing.
    commands = next(a for a in cli._parser()._actions if isinstance(a, argparse._SubParsersAction))
    choices = next(
        a.choices for a in commands.choices["listen"]._actions if "--mode" in a.option_strings
    )
    assert choices is not None
    assert Counter(choices) == Counter(modes)

    # Harvest uses canonical voice names, excludes broadcast FM and routes DMR data as packet-dmr.
    harvest_analogue = analogue - {"broadcast-fm"}
    harvest_calls = harvest_analogue | voice | {"auto"}
    assert harvest_analogue == events.ANALOGUE
    assert harvest_calls == amateur.CALLS
    assert harvest_calls | {"aprs"} == decode.AUDIO
    assert FAMILIES["amateur"].keys() == amateur.AMATEUR
    packets = data - amateur.AMATEUR - decode.SIGNALLING
    packet_names = {
        mode
        if mode in {"mpt", "telemetry-4fsk"}
        else f"packet-{'dmr' if mode == 'dmr-data' else mode}"
        for mode in packets
    }
    assert packet_names <= decode.PACKETS
    listen_names = {f"listen-{mode}" for mode in decode.AUDIO | amateur.AMATEUR | decode.SIGNALLING}
    assert listen_names | packet_names <= decode.EXTRA
    assert "listen-broadcast-fm" not in decode.EXTRA

    assert cli.main(["listen", "modes"]) == 0
    listing = capsys.readouterr().out
    printed = (
        mode for line in listing.splitlines() if not line.endswith(":") for mode in line.split()
    )
    assert Counter(printed) == Counter(modes)
