"""Persistence of a checked D-STAR NMEA fix."""

from airsweeper import listen_store


def test_nmea_position_check(tmp_path):
    row = {
        "utc": "2025-01-01T00:00:00Z",
        "frequency_hz": 1000,
        "format": "dstar-nmea",
        "latitude": 0,
        "longitude": 0,
    }
    with listen_store.run(tmp_path / "db", {}) as store:
        listen_store.save_batch(
            store,
            tmp_path,
            {"path": "generated"},
            "demo",
            {"messages": [], "calls": [], "positions": [row]},
        )
        result = store[0].execute(
            "SELECT format,check_kind FROM positions p JOIN messages m ON p.message=m.id"
        )
        assert [tuple(r) for r in result] == [("dstar-nmea", "NMEA XOR")]
