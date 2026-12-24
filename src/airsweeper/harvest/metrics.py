"""Publish the parent's progress snapshot without file names or error text."""

from airsweeper import telemetry


def consume(snapshot: dict) -> None:
    """Use the same worker clocks as the stall detector, including during pauses."""
    telemetry.update(
        files_done=snapshot["done"],
        files_open=snapshot["open"],
        files_waiting=snapshot["waiting"] + snapshot["open"],
        paused=int(snapshot["state"] == "paused"),
        worker_idle={worker["slot"]: worker["idle_seconds"] for worker in snapshot["workers"]},
    )
