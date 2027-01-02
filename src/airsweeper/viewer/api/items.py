"""Everything known about one item, for the panel beside the lists.

A decoder repeats what a column already holds, often in another form. So every value is one part of
the reply, and a decoder's field is left out only where a part says the same. If the two differ,
both are there. A part has a name, a label and a value, and may have:

    as      how to write the value: time, length, seconds, mhz, hz, db, dbfs
    unit    the unit of any other number
    says    the value in plain words
    find    the text for the search box that finds items with this value
    parts   the parts inside it, in place of a value
    hidden  why the value is not shown, in place of a value

A stored place, such as the path of a file, never leaves the server.
"""

from __future__ import annotations

import itertools
import json
import math
import re
import struct
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from airsweeper.listen_metadata import unconfirmed_sensor
from airsweeper.viewer import content, ids, refresh
from airsweeper.viewer.api.changes import tables
from airsweeper.viewer.api.pictures import availability as picture_state
from airsweeper.viewer.api.signal import _signals
from airsweeper.viewer.api.summary import _name, _public
from airsweeper.viewer.edits import store
from airsweeper.viewer.edits.store import copy_there
from airsweeper.viewer.errors import Problem
from airsweeper.viewer.media.signal import Signals, Where
from airsweeper.viewer.names import title
from airsweeper.viewer.paging import stamp
from airsweeper.viewer.query import parse, tunings

Part = dict[str, Any]


def _names(text: str) -> frozenset[str]:
    return frozenset(text.split())


_BASES = {
    "onset": "The start of the transmission",
    "link": "A link message that names the call",
    "elapsed": "Counted from the start of the transmission",
    "address": "The address word",
    "frame": "The start of the frame",
    "range": "Somewhere in the searched window",
    "window": "Somewhere in the searched window",
    "energy": "Where the energy rose",
    "measurement": "Measured on the signal",
}
# With any other timing, "seconds" is how long the decoder searched and not how long the item was.
_MEASURED = (None, "energy", "measurement")
_UNITS = {
    "hz": "Hz",
    "s": "s",
    "ms": "ms",
    "db": "dB",
    "kmh": "km/h",
    "deg": "°",
    "m": "m",
    "c": "°C",
    "v": "V",
    "mv": "mV",
    "w": "W",
    "kw": "kW",
    "kwh": "kWh",
    "ma": "mA",
    "pct": "%",
    "hpa": "hPa",
    "ppm": "ppm",
    "dbm": "dBm",
    "kt": "kt",
    "ft": "ft",
    "fpm": "ft/min",
    "khz": "kHz",
    "mhz": "MHz",
}
_SHORT = _names("bch crc fcs id ip mac mcc mic mnc pdu qos sap snr udp utc")
_CHECKS = {
    "payload": """check crc integrity payload_checked payload_crc_present block_check message_check
        mic ip_checksum udp_checksum slot_check""",
    "corrected": """corrected_bits corrected_words phase_corrected_bits phase_corrected_words
        address_corrected""",
    "certainty": "certainty",
    "other": "alternatives",
}
_GROUP = {name: group for group, names in _CHECKS.items() for name in names.split()}
# A decoder names an identity in these too. The identity itself is listed with its role.
_WHO = """address destination destination_id group id receiver sender source source_id talkgroup
    target"""

_ENCRYPTED = "This {} is encrypted, so its content was not kept and there is nothing to play."
_ENCRYPTED_HEADERS = "This {} is encrypted, so only its clear outer headers were kept."
_STATES = {
    "encrypted": "left_out",
    "left_out": "left_out",
    "no_audio": "never",
    "not_stored": "never",
    "storage_offline": "offline",
    "storage_missing": "offline",
    "storage_busy": "waiting",
    "audio_busy": "waiting",
}  # any other reason means that the file is not there as it was stored
# The same for clips and stored spectrums, for the reasons of viewer.media and of the storage.
_SIGNAL = {
    "encrypted": "left_out",
    "excluded": "left_out",
    "too_weak": "not_kept",
    "sampled": "not_kept",
    "other": "not_kept",
    "waiting": "waiting",
    "original_removed": "removed",
    "no_folder": "not_available",
    "file_missing": "missing",
    "folder_missing": "missing",
    "storage_offline": "offline",
    "storage_missing": "offline",
    "storage_busy": "unknown",
    "signal_busy": "unknown",
    "signal_unsure": "unknown",
}  # any other reason means that the files are there but cannot be used
_NO_FOLDER = "No folder for clips and spectrums is set up on this viewer."
_NO_SPECTRUM = {  # the reasons of the catalogue speak of clips
    "waiting": "No spectrum of this recording has been made yet.",
    "original_removed": "The original recording was removed, so no spectrum can be made.",
    "unreadable": "The spectrum of this recording is there but cannot be used.",
}
_CLIP_FAULTS = {
    "missing": "The file of the clip is no longer there.",
    "changed": "The file of the clip is not the one that was stored.",
}
_AWAY = "The storage of the clips and spectrums does not answer."


def _label(name: str) -> str:
    words = [word.upper() if word in _SHORT else word for word in name.split("_") if word]
    text = " ".join(words) or name
    return text[0].upper() + text[1:]


def _find(asked: str, wanted: dict[str, Any], kind: str) -> str | None:
    """This text for the search box, if the search reads it as exactly the filter that is meant."""
    if kind == "frame":  # a search leaves routine frames out unless it is told not to
        asked, wanted = f"{asked} routine:yes", wanted | {"routine": True}
    try:
        return asked if parse(asked)[0].json() == wanted else None
    except Problem:
        return None


def _quoted(value: str) -> str:
    return value if re.fullmatch(r"[^\s\",]+", value) else f'"{value}"'


def _listed(box: str, part: str, value: str | None, kind: str) -> str | None:
    return _find(f"{box}:{_quoted(value)}", {part: [value]}, kind) if value else None


def _field(path: tuple[str, ...], value: Any, kind: str) -> str | None:
    text = value if isinstance(value, str) else json.dumps(value)
    if isinstance(value, float) and not re.fullmatch(r"-?\d{1,30}(\.\d{1,30})?", text):
        return None  # the search does not read a number such as 1e-07
    name = ".".join(path)
    wanted = {"fields": [{"name": name, "value": text}]}
    return _find(f"field.{name}:{_quoted(text)}", wanted, kind)


def _part(name: str, label: str, value: Any, **more: Any) -> list[Part]:
    """One part, or none where there is no value."""
    if value is None or value == "":
        return []
    if isinstance(value, datetime):
        value, more["as"] = stamp(value), "time"
    return [{"name": name, "label": label, "value": value} | {k: v for k, v in more.items() if v}]


def _number(value: Any) -> float | None:
    try:
        return None if isinstance(value, bool) else float(value)
    except TypeError, ValueError, OverflowError:
        return None


def _flag(value: Any) -> bool | None:
    words = {"yes": True, "true": True, "1": True, "no": False, "false": False, "0": False}
    return words.get(str(value).lower())


def _same(shown: Any, value: Any) -> bool:
    """Whether a decoder's value says what is shown. A column can hold fewer digits."""
    if isinstance(shown, bool):
        return _flag(value) is shown
    if isinstance(shown, datetime):
        try:
            when = datetime.fromisoformat(value)
        except TypeError, ValueError:
            return False
        return (when if when.tzinfo else when.replace(tzinfo=UTC)) == shown
    if isinstance(value, bool | dict | list):
        return False
    a, b = _number(shown), _number(value)
    if a is None or b is None or isinstance(shown, str):
        return str(shown) == str(value)
    try:
        return a == b or struct.pack("f", a) == struct.pack("f", b)
    except OverflowError:
        return False


class _Item:
    """One row with its tables, and what of it has been shown."""

    def __init__(self, row: dict[str, Any], more: dict[str, list[dict[str, Any]]]) -> None:
        self.row, self.more = row, more
        self.kind: str = row["kind"]
        self.shown: dict[str, list[Any]] = {}
        fields = row["fields"] if isinstance(row["fields"], dict) else {}
        inner = {
            name: fields[name]
            for name in ("decoded", "facts")
            if isinstance(fields.get(name), dict)
        }
        # The search looks beside "decoded" and in it for the same name, and nowhere else.
        self.levels: list[tuple[tuple[str, ...], dict[str, Any]]] = [
            ((), {k: v for k, v in fields.items() if k not in inner}),
            *((() if name == "decoded" else (name,), level) for name, level in inner.items()),
        ]
        self.places = content.stored_places(row["path"], row["mp3"], fields)
        self.partial = content.partial_decode(fields, self.places)
        if self.partial:
            self.levels[0][1].pop("partial_decode")

    def claim(self, names: str, value: Any) -> None:
        """Note that this value is shown, under any of these names that a decoder may use."""
        if value is not None:
            for name in names.split():
                self.shown.setdefault(name, []).append(value)

    def value(self, name: str) -> Any:
        """The first value of a decoder's field."""
        return next((level[name] for _, level in self.levels if level.get(name) is not None), None)

    def column(self, name: str, label: str, value: Any, names: str = "", **more: Any) -> list[Part]:
        self.claim(names, value)
        if why := self.hidden((name,), value, content.COLUMNS):
            return [{"name": name, "label": label, "hidden": why}]
        return _part(name, label, value, **more)

    def _names_file(self, text: str) -> bool:
        return any(place in text for place in self.places)

    def hidden(
        self,
        path: tuple[str, ...],
        value: Any,
        allowed: frozenset[str] | None = content.FIELDS,
    ) -> str | None:
        """Why the value at this place must not leave the server, if it must not.

        Every part, text and correction of the reply asks this. "path" has each name on the way to
        the value, so that a list or an object under a name is held to the same rule. "allowed" has
        the names that an encrypted item may show, or is nothing for what is not about the item.
        """
        names = [name.lower() for name in path]
        if isinstance(value, str) and (
            self._names_file(value) or any(name in content.STORED_FIELDS for name in names)
        ):
            return content.STORED
        if any(self._names_file(name) for name in path):
            return content.STORED
        if allowed is None or not self.row["encrypted"] or content.shows(path, value, allowed):
            return None
        if any(name == "raw" or name.endswith(("_hex", "_raw")) for name in names):
            return "Bytes of an encrypted item are not shown."
        return "The content of an encrypted item is not shown."

    def _key(self, name: str) -> str:
        return "hidden" if self._names_file(name) else name

    def safe(self, path: tuple[str, ...], value: Any) -> Any:
        """The value with {"hidden": why} in place of each one inside it that must stay here."""
        if isinstance(value, dict | list) and (why := self.hidden(path, value)):
            return {"hidden": why}
        if isinstance(value, dict):
            return {self._key(k): self.safe((*path, k), v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.safe(path, one) for one in value]
        if value is None:
            return None
        why = self.hidden(path, value)
        return {"hidden": why} if why else value

    def _covered(self, name: str, value: Any) -> bool:
        # A partial never displays attributed sections, even on a legacy import.
        if self.partial and name in ("parties", "measurements"):
            return False
        if name == "parties" and isinstance(value, list):
            known = {(p["scheme"], p["value"], p["role"]) for p in self.more["parties"]}
            return all(
                isinstance(one, dict)
                and one.keys() <= {"scheme", "value", "role"}
                and (one.get("scheme"), str(one.get("value")), one.get("role")) in known
                for one in value
            )
        if name == "measurements" and isinstance(value, list):
            return all(isinstance(one, dict) and self._measured(one) for one in value)
        return any(_same(shown, value) for shown in self.shown.get(name, ()))

    def _measured(self, one: dict[str, Any]) -> bool:
        whose = one.get("party")
        return one.keys() <= {"name", "value", "unit", "party"} and any(
            row["name"] == one.get("name")
            and row["unit"] == one.get("unit")
            and _same(row["value"], one.get("value"))
            and (not whose or (row["scheme"], row["whose"]) == (whose["scheme"], whose["value"]))
            for row in self.more["readings"]
        )

    def tree(
        self,
        name: str,
        value: Any,
        path: tuple[str, ...],
        find: bool = True,
        allowed: frozenset[str] | None = content.FIELDS,
    ) -> list[Part]:
        """A field as one part, with the ones inside it. Nothing for a field without a value."""
        if value is None or value in ("", [], {}):
            return []
        name = self._key(name)
        part: Part = {"name": name, "label": _label(name)}
        why = self.hidden(path, value, allowed)
        if why and isinstance(value, dict | list):
            return [part | {"hidden": why}]
        if isinstance(value, dict):
            inside = [self.tree(k, v, (*path, k), find, allowed) for k, v in value.items()]
        elif isinstance(value, list):
            # The search finds a value that a list holds, but not one inside an object of a list.
            inside = [
                [{"name": str(i), "label": str(i), "value": None, "says": "Missing"}]
                if self.partial and one is None and not self.row["encrypted"]
                else self.tree(
                    str(i), one, path, find and not isinstance(one, dict | list), allowed
                )
                for i, one in enumerate(value, 1)
            ]
        else:
            part |= {"hidden": why} if why else {"value": value}
            tail = name.rpartition("_")[2] if "_" in name else ""
            if tail in _UNITS and _number(value) is not None and not isinstance(value, str):
                part |= {"unit": _UNITS[tail], "label": _label(name.rpartition("_")[0])}
            if find and not why and (text := _field(path, value, self.kind)):
                part["find"] = text
            return [part]
        parts = [one for some in inside for one in some]
        return [part | {"parts": parts}] if parts else []

    def fields(self) -> tuple[list[Part], dict[str, list[Part]]]:
        """Every decoder field that no column shows, and apart from them those about checks."""
        rest: list[Part] = []
        checks: dict[str, list[Part]] = {name: [] for name in _CHECKS}
        seen: list[tuple[str, str]] = []
        for path, level in self.levels:
            for name, value in level.items():
                if (
                    name.lower() in content.STORED_FIELDS
                    or name.startswith("_")
                    or self._covered(name, value)
                ):
                    continue
                twin = (name, json.dumps(value, sort_keys=True))
                if twin in seen:
                    continue
                seen.append(twin)
                into = checks[_GROUP[name]] if name in _GROUP else rest
                into += self.tree(name, value, (*path, name), find=not self.partial)
        return rest, checks


# Protocol presentation: a few scannable facts for list rows, with the panel reading the
# same fields from its ordinary reply. Only clear, verified rows reach this table.
_SUMMARY_FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "pocsag": (("address", "Address"), ("function", "Function"), ("speed", "Speed")),
    "flex": (("address", "Address"), ("service", "Service"), ("speed", "Speed")),
    "ermes": (
        ("country_code", "Country"),
        ("operator_code", "Operator"),
        ("paging_area", "Paging area"),
        ("zone", "Zone"),
    ),
    "tetra": (("source", "From"), ("destination", "To"), ("type", "Type")),
    "dmr": (("source", "From"), ("destination", "To"), ("type", "Type")),
    "dmr-data": (("source", "From"), ("destination", "To"), ("type", "Type")),
    "meshtastic": (
        ("source", "From"),
        ("destination", "To"),
        ("portnum", "Port"),
        ("hop_limit", "Hops"),
    ),
    "meshcore": (
        ("source", "From"),
        ("destination", "To"),
        ("route_type", "Route"),
        ("payload_type", "Type"),
    ),
    "aprs": (("source", "From"), ("destination", "To"), ("type", "Type")),
    "acars": (("label", "Label"), ("mode", "Mode"), ("block_id", "Block")),
    "navtex": (("b1_station", "Station"), ("b2_subject", "Subject"), ("serial", "Serial")),
    "ramses2": (("opcode", "Opcode"), ("addresses", "Addresses"), ("variant", "Variant")),
    "zwave": (
        ("home", "Home"),
        ("source", "Source"),
        ("destination", "Destination"),
        ("command_class", "Class"),
    ),
    "knx-rf": (("source", "From"), ("destination", "To"), ("apci", "APCI")),
    "enocean": (("eep", "EEP"), ("rorg", "RORG"), ("sender", "Sender")),
    "e9ca": (("subtype", "Subtype"), ("counter", "Counter"), ("key_source", "Key")),
    "x3d": (("action", "Action"), ("id", "ID"), ("model", "Model")),
    "sigfox": (("device", "Device"), ("sequence", "Sequence"), ("frame_class", "Class")),
    "mains-energy": (
        ("device_type", "Device"),
        ("voltage_v", "Voltage"),
        ("frequency_hz", "Frequency"),
    ),
    "wmbus": (("manufacturer", "Manufacturer"), ("medium", "Medium"), ("address", "Address")),
    "wize-ld1200": (("length", "Length"),),
    "ble-adv": (
        ("pdu_type", "PDU"),
        ("adva", "Address"),
        ("local_name", "Name"),
        ("tx_power_dbm", "Power"),
    ),
    "sensor-rtl433": (("model", "Model"), ("id", "ID"), ("status", "Status")),
    "tyre-rtl433": (("model", "Model"), ("id", "ID"), ("status", "Status")),
    "dect": (("rfpi", "RFPI"), ("ari_class", "Class"), ("arc", "ARC")),
    "ieee802154": (("protocol", "Protocol"), ("network_name", "Network"), ("update_id", "Update")),
    "inmarsat-c": (
        ("satellite", "Satellite"),
        ("station", "Station"),
        ("variant", "Variant"),
        ("network_version", "Network"),
    ),
    "inmarsat-aero-1200": (("signal_units", "Signal units"), ("variant", "Variant")),
    "iridium": (
        ("sv_id", "Satellite"),
        ("beam_id", "Beam"),
        ("slot", "Slot"),
        ("variant", "Variant"),
    ),
    "orbcomm": (("variant", "Variant"), ("channel_hz", "Channel"), ("list_index", "List")),
    "sat-telemetry": (("octets", "Octets"), ("type", "Type")),
    "dab": (("eid", "Ensemble"), ("ensemble_label", "Name"), ("service_labels", "Services")),
    "rds": (("pi", "Programme"), ("ps", "Service"), ("pty", "Type"), ("station", "Station")),
    "gsm": (("mcc", "MCC"), ("mnc", "MNC"), ("lac", "LAC"), ("cell_id", "Cell")),
    "lte": (("pci", "PCI"), ("plmn", "PLMN"), ("tac", "TAC"), ("cell_id", "Cell")),
    "nr": (("pci", "PCI"), ("plmn", "PLMN"), ("tac", "TAC"), ("cell_id", "Cell")),
    "dvb-t": (("mode", "Mode"), ("guard", "Guard"), ("code_rate", "Code rate")),
    "dvb-t2": (("facts.cell_id", "Cell"), ("facts.network_id", "Network")),
    "dvbt-tps": (("mode", "Mode"), ("guard", "Guard"), ("code_rate", "Code rate")),
    "dvbt2-l1": (("facts.cell_id", "Cell"), ("facts.network_id", "Network")),
}
_SUMMARY_TEXT = frozenset(
    {
        "pocsag",
        "flex",
        "ermes",
        "tetra",
        "dmr",
        "dmr-data",
        "meshtastic",
        "meshcore",
        "aprs",
        "acars",
        "navtex",
        "inmarsat-c",
        "inmarsat-aero-1200",
        "rds",
        "dab",
    }
)
_SUMMARY_TELEMETRY = frozenset(
    {
        "ramses2",
        "zwave",
        "knx-rf",
        "enocean",
        "e9ca",
        "x3d",
        "sigfox",
        "mains-energy",
        "wmbus",
        "wize-ld1200",
        "ble-adv",
        "sensor-rtl433",
        "tyre-rtl433",
    }
)


def _summary_value(item: _Item, name: str) -> Any:
    path = tuple(name.split("."))
    for prefix, level in item.levels:
        # A level holds the unwrapped body of "decoded" or "facts" and keeps that wrapper
        # as its path. A qualified name such as facts.cell_id starts at that level.
        steps = path[len(prefix) :] if prefix and path[: len(prefix)] == prefix else path
        value: Any = level
        for step in steps:
            value = value.get(step) if isinstance(value, dict) else None
        if value is not None:
            return value
    return None


def _summary_text(item: _Item) -> str | None:
    if item.row["encrypted"]:
        return None
    for one in item.more.get("texts", []):
        value = one.get("text")
        if (
            one.get("part") != "transcript"
            and isinstance(value, str)
            and value.strip()
            and item.hidden((), value) is None
        ):
            return value.strip()
    value = _summary_value(item, "text")
    if isinstance(value, str) and value.strip() and item.hidden(("text",), value) is None:
        return value.strip()
    return None


def protocol_summary(
    item: _Item, protocol: str, *, include_readings: bool = False
) -> list[dict[str, Any]]:
    """Two to four scannable facts about a clear, verified protocol row."""
    if item.row["encrypted"] or item.partial:
        return []
    found: list[dict[str, Any]] = []
    most = 3 if protocol in _SUMMARY_TEXT else 4
    for name, label in _SUMMARY_FIELDS.get(protocol, ()):
        value = _summary_value(item, name)
        if (
            isinstance(value, list)
            and value
            and all(
                isinstance(one, str | int | float) and not isinstance(one, bool) for one in value
            )
        ):
            value = ", ".join(str(one) for one in value)
        if value is None or isinstance(value, dict | list):
            continue
        if isinstance(value, bool):
            value = "yes" if value else "no"
        if not isinstance(value, str | int | float):
            continue
        if item.hidden(tuple(name.split(".")), value) is not None:
            continue
        shown = str(value)
        if len(shown) > 60:
            shown = shown[:57] + "…"
        found.append({"name": name, "label": label, "value": shown})
        item.claim(name, value)
        if len(found) >= most:
            break
    if protocol in _SUMMARY_TEXT and len(found) < 4 and (text := _summary_text(item)):
        if len(text) > 60:
            text = text[:57] + "…"
        found.append({"name": "text", "label": "Text", "value": text})
    readings = item.more.get("readings", [])
    if (
        include_readings
        and len(found) < 4
        and not item.row["encrypted"]
        and not item.partial
        and readings
        and (protocol in _SUMMARY_FIELDS or protocol in _SUMMARY_TELEMETRY)
    ):
        for row in readings:
            value = row.get("value")
            if not isinstance(value, int | float) or isinstance(value, bool):
                continue
            unit = row.get("unit") or ""
            label = _label(str(row.get("name", "")))
            shown = f"{value:g} {unit}".strip()
            found.append({"name": row.get("name", ""), "label": label, "value": shown})
            if len(found) >= 4:
                break
    return found


def _hex_bytes(raw: str | bytes | None) -> bytes:
    if isinstance(raw, bytes):
        return raw
    if (
        not isinstance(raw, str)
        or not raw
        or len(raw) % 2
        or not re.fullmatch(r"[0-9a-fA-F]+", raw)
    ):
        return b""
    return bytes.fromhex(raw)


def _span(start: int, end: int, name: str, label: str, group: str) -> dict[str, Any] | None:
    if end <= start:
        return None
    return {"start": start, "end": end, "name": name, "label": label, "group": group}


def _clean_spans(value: Any, size: int) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    found = []
    for one in value:
        if not isinstance(one, dict):
            continue
        start, end = one.get("start"), one.get("end")
        name, label, group = one.get("name"), one.get("label"), one.get("group")
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= size:
            continue
        if not isinstance(name, str) or not name or not isinstance(label, str) or not label:
            continue
        group = group if isinstance(group, str) and group else "other"
        found.append({"start": start, "end": end, "name": name, "label": label, "group": group})
    return sorted(found, key=lambda span: (span["start"], span["end"]))


def _ramses_spans(raw: bytes) -> list[dict[str, Any]]:
    if len(raw) < 8 or raw[0] & 128:
        return []
    head = raw[0]
    count = (3, 1, 2, 2)[head >> 2 & 3]
    addresses_at = 1 + 3 * count
    opcode_at = addresses_at + (head & 3).bit_count()
    if len(raw) < opcode_at + 4 or raw[opcode_at + 2] != len(raw) - opcode_at - 4:
        return []
    spans = [_span(0, 1, "header", "Header", "header")]
    for i in range(count):
        at = 1 + 3 * i
        spans.append(_span(at, at + 3, f"address_{i}", f"Address {i + 1}", "address"))
    spans.append(_span(addresses_at, opcode_at, "parameters", "Parameters", "header"))
    spans.append(_span(opcode_at, opcode_at + 2, "opcode", "Opcode", "opcode"))
    spans.append(_span(opcode_at + 2, opcode_at + 3, "length", "Body length", "length"))
    spans.append(_span(opcode_at + 3, len(raw) - 1, "body", "Payload", "payload"))
    spans.append(_span(len(raw) - 1, len(raw), "checksum", "Checksum", "checksum"))
    return [one for one in spans if one]


def _zwave_spans(raw: bytes, layout: str | None, variant: str | None) -> list[dict[str, Any]]:
    if len(raw) < 10 or raw[7] != len(raw):
        return []
    check = 2 if variant == "R3" or "CRC-16" in (layout or "") else 1
    if len(raw) < 9 + check:
        return []
    spans = [
        _span(0, 4, "home", "Home ID", "header"),
        _span(4, 5, "source", "Source", "address"),
        _span(5, 6, "flags", "Flags", "control"),
        _span(6, 7, "sequence", "Sequence", "control"),
        _span(7, 8, "length", "Length", "length"),
        _span(8, 9, "destination", "Destination", "address"),
        _span(9, len(raw) - check, "payload", "Payload", "payload"),
        _span(len(raw) - check, len(raw), "checksum", "Checksum", "checksum"),
    ]
    return [one for one in spans if one]


def _bidcos_spans(raw: bytes) -> list[dict[str, Any]]:
    if len(raw) < 4 or raw[0] < 9 or len(raw) != raw[0] + 3:
        return []
    length = raw[0]
    header_end = min(10, 1 + length)
    spans = [
        _span(0, 1, "length", "Length", "length"),
        _span(1, header_end, "header", "BidCoS header", "header"),
        _span(header_end, 1 + length, "payload", "BidCoS payload", "payload"),
        _span(1 + length, len(raw), "checksum", "Checksum", "checksum"),
    ]
    return [one for one in spans if one]


def _wmbus_payload(ci: int) -> tuple[str, str]:
    if ci in (0x8C, 0x8D, 0x8E, 0x8F, 0x90):
        return "ELL payload", "ell"
    if ci in (0x72, 0x73, 0x78, 0x7A, 0x7B):
        return "TPL payload", "tpl"
    return "Payload", "payload"


def _wmbus_spans(raw: bytes, *, protocol: str | None = None) -> list[dict[str, Any]]:
    if protocol == "knx-rf" or (len(raw) >= 4 and raw[1:4] == b"\x44\xff\x03"):
        return []
    if len(raw) < 12 or raw[0] < 9:
        return []
    length = raw[0]
    format_a = len(raw) == length + 3 + 2 * ((length - 9 + 15) // 16)
    format_b = len(raw) == length + 1
    if not (format_a or format_b):
        return []
    spans = [
        _span(0, 1, "length", "DLL length", "length"),
        _span(1, 2, "control", "DLL control", "control"),
        _span(2, 4, "manufacturer", "DLL manufacturer", "address"),
        _span(4, 8, "address", "DLL address", "address"),
        _span(8, 9, "version", "DLL version", "header"),
        _span(9, 10, "medium", "DLL medium", "header"),
    ]
    if format_a:
        spans.append(_span(10, 12, "header_checksum", "DLL checksum", "checksum"))
        remaining = length - 9
        at = 12
        block = 0
        while remaining > 0:
            size = min(remaining, 16)
            end = at + size
            if end + 2 > len(raw):
                return []
            if block == 0:
                ci = raw[at]
                spans.append(_span(at, at + 1, "ci", "CI", "ci"))
                label, group = _wmbus_payload(ci)
                spans.append(_span(at + 1, end, "payload_0", label, group))
            else:
                spans.append(_span(at, end, f"payload_{block}", "TPL payload", "tpl"))
            spans.append(_span(end, end + 2, f"checksum_{block}", "Block checksum", "checksum"))
            remaining -= size
            at = end + 2
            block += 1
    else:
        spans.append(_span(10, 11, "ci", "CI", "ci"))
        label, group = _wmbus_payload(raw[10])
        if len(raw) <= 128:
            spans.append(_span(11, len(raw) - 2, "payload_0", label, group))
            spans.append(_span(len(raw) - 2, len(raw), "checksum_0", "Checksum", "checksum"))
        else:
            spans.append(_span(11, 126, "payload_0", label, group))
            spans.append(_span(126, 128, "checksum_0", "Block checksum", "checksum"))
            spans.append(_span(128, len(raw) - 2, "payload_1", "TPL payload", "tpl"))
            spans.append(_span(len(raw) - 2, len(raw), "checksum_1", "Checksum", "checksum"))
    return [one for one in spans if one]


def _ax25_spans(raw: bytes, *, aprs: bool) -> list[dict[str, Any]]:
    if len(raw) < 16:
        return []
    addresses = []
    at = 0
    while at + 7 <= len(raw) and len(addresses) < 10:
        part = raw[at : at + 7]
        if any(byte & 1 for byte in part[:6]):
            return []
        addresses.append((at, at + 7))
        at += 7
        if part[6] & 1:
            break
    if len(addresses) < 2 or not (raw[addresses[-1][0] + 6] & 1) or at >= len(raw):
        return []
    control = raw[at]
    has_pid = control & 1 == 0 or control & 0xEF == 0x03
    if has_pid and at + 2 > len(raw):
        return []
    spans = [
        _span(addresses[0][0], addresses[0][1], "destination", "Destination", "address"),
        _span(addresses[1][0], addresses[1][1], "source", "Source", "address"),
    ]
    for i, (start, end) in enumerate(addresses[2:], 1):
        spans.append(_span(start, end, f"path_{i}", f"Path {i}", "address"))
    spans.append(_span(at, at + 1, "control", "Control", "control"))
    if has_pid:
        spans.append(_span(at + 1, at + 2, "pid", "PID", "control"))
        info_at = at + 2
    else:
        info_at = at + 1
    spans.append(
        _span(
            info_at,
            len(raw),
            "information",
            "APRS information" if aprs else "Information",
            "payload",
        )
    )
    return [one for one in spans if one]


def frame_spans(
    protocol: str | None,
    raw: str | bytes | None,
    *,
    layout: str | None = None,
    variant: str | None = None,
    aprs: bool = False,
    supplied: Any = None,
) -> list[dict[str, Any]]:
    """Deterministic byte spans for stored frame bytes, in order and within the frame."""
    data = _hex_bytes(raw)
    if not data:
        return []
    chosen = _clean_spans(supplied, len(data))
    if chosen:
        return chosen
    name = (protocol or "").lower()
    text = layout if isinstance(layout, str) else None
    mode = variant if isinstance(variant, str) else None
    if name == "ramses2" or (text or "").startswith("header, addresses"):
        return _ramses_spans(data)
    if name in ("zwave", "zwave_r2", "zwave-r2") or (text or "").startswith("home, source"):
        return _zwave_spans(data, text, mode)
    if name in ("e9ca", "bidcos"):
        return _bidcos_spans(data)
    if name == "knx-rf":
        return []
    if name in ("wmbus", "mbus-2400", "mbus-n-b") or (text or "").startswith("EN 13757-4"):
        return _wmbus_spans(data, protocol=name)
    if name in ("ax25", "aprs") or (text or "").startswith("AX.25"):
        return _ax25_spans(data, aprs=aprs or name == "aprs")
    return []


def known_length(
    kind: str,
    seconds: float | None,
    encrypted: bool,
    timing: Any,
    basis: Any,
    metadata_only: Any,
    window: Any,
) -> float | None:
    """Distinguish an item's measured length from the window in which it was found."""
    if kind == "call":
        return None if encrypted and basis in ("range", "elapsed") else seconds
    if timing not in _MEASURED or metadata_only or (basis and _same(seconds, window)):
        return None
    return seconds


def _length(item: _Item) -> list[Part]:
    """The length, or that it is not known. A searched window is never given as a length."""
    row = item.row
    seconds = row["seconds"]
    measured = known_length(
        item.kind,
        seconds,
        row["encrypted"],
        item.value("timing"),
        item.value("time_basis"),
        item.value("metadata_only"),
        item.value("time_window_s"),
    )
    item.claim("seconds duration_s time_window_s", seconds)
    found: list[Part] = [{"name": "seconds", "label": "Length", "value": measured, "as": "length"}]
    if measured is None:
        found += _part("window", "Searched window", seconds, **{"as": "seconds"})
    if not _same(seconds, row["audio_seconds"]):
        found += _part(
            "audio_seconds", "Length of the audio", row["audio_seconds"], **{"as": "seconds"}
        )
    return found


def _heard(item: _Item) -> list[Part]:
    row, kind = item.row, item.kind
    hz = row["freq_hz"]
    item.claim("mhz", hz / 1e6)
    exact = {"frequencies": [{"hz": hz, "tolerance": 0}]}
    db, level = {"as": "db"}, {"as": "dbfs"}
    return [
        *item.column("t", "Heard", row["t"], "utc start_utc onset_utc"),
        *_length(item),
        *item.column("freq_hz", "Frequency", hz, "frequency_hz control_hz",
            **{"as": "mhz", "find": _find(f"freq:{hz}Hz", exact, kind)}),
        *item.column("bandwidth_hz", "Width", row["bandwidth_hz"], "width_hz", **{"as": "hz"}),
        *item.column("snr_db", "Strength", row["snr_db"], "snr_db snr", **db),
        *item.column("level_db", "Level", row["level_db"], "level_db dbfs", **level),
        *item.column("radio", "Heard by", row["radio"], "receiver radio",
            find=_listed("receiver", "receivers", row["radio"], kind)),
        *item.column("frame_type", "Frame type", row["frame_type"], "type",
            find=_listed("frame", "frame_types", row["frame_type"], kind)),
    ]  # fmt: skip


def _call(item: _Item) -> list[Part]:
    row = item.row
    found: list[Part] = []
    for name, label in (("status", "Status"), ("slot", "Time slot"), ("colour", "Colour code")):
        value = row[name]
        if value is not None:
            find = _field((name,), value, item.kind)
            stored = item.value(name) is not None or name == "colour"
            found += item.column(name, label, value, name, find=find if stored else None)
    if row["colour"] is not None:
        item.claim("code", f"CC {row['colour']}")
    return found


def _signal(item: _Item) -> list[Part]:
    row, kind = item.row, item.kind
    found = [
        *item.column("modulation", "Modulation", row["modulation"], "modulation",
            find=_listed("modulation", "modulations", row["modulation"], kind)),
        *item.column("signal_group", "Group of signals", row["group_label"], "group_id",
            find=_listed("signal_group", "signal_groups", row["group_label"], kind)),
        *item.column("group_note", "Note on the group", row["group_note"]),
    ]  # fmt: skip
    for name, label, more in (
        ("symbol_rate", "Symbol rate", {"unit": "a second"}),
        ("deviation_hz", "Deviation", {"as": "hz"}),
        ("sync", "Sync word", {}),
        ("layout", "Layout", {}),
        ("frame_bits", "Bits in a frame", {}),
        ("repeat_seconds", "Repeats every", {"as": "seconds"}),
    ):
        if (value := row[name]) is not None:
            find = _field((name,), value, kind)
            found += item.column(name, label, value, name, find=find, **more)
    found += item.column(
        "occupied_hz", "Occupied width", row["occupied_hz"], "occupied_hz", **{"as": "hz"}
    )
    found += item.column(
        "line_hz", "Distance of its lines", row["line_hz"], "line_hz", **{"as": "hz"}
    )
    found += item.column("evidence", "Why it is listed", row["evidence"])
    return found + item.tree("detail", row["detail"], ("detail",), find=False)


def _position(item: _Item) -> list[Part]:
    row = item.row
    return [
        *item.column("latitude", "Latitude", row["latitude"], "latitude", unit="°"),
        *item.column("longitude", "Longitude", row["longitude"], "longitude", unit="°"),
        *item.column("altitude_m", "Height", row["altitude_m"], "altitude altitude_m", unit="m"),
        *item.column("speed_kmh", "Speed", row["speed_kmh"], "speed speed_kmh", unit="km/h"),
        *item.column("course_deg", "Course", row["course_deg"], "course course_deg", unit="°"),
        *item.column("format", "Sent as", row["format"], "format position_format"),
    ]


def _readings(item: _Item) -> list[Part]:
    several = (
        len({(p["scheme"], p.get("network", ""), p["value"]) for p in item.more["parties"]}) > 1
    )
    found: list[Part] = []
    for row in item.more["readings"]:
        item.claim(row["name"], row["value"])
        whose = f" of {row['whose']}" if several and row["whose"] else ""
        name = row["name"]
        found += _part(name, _label(name) + whose, row["value"], unit=row["unit"])
    return found


def _source(item: _Item) -> list[Part]:
    row, kind = item.row, item.kind
    timing, basis = item.value("timing"), item.value("time_basis")
    if timing == "window" and basis == "range":
        timing = None  # two words for one thing
        item.claim("timing", "window")
    basis = basis or timing
    says = _BASES.get(basis) if isinstance(basis, str) else None
    version, uid = row["version"], row["recording"].hex
    decoder = f"{row['decoder']}/{version}"
    return [
        *_part("recording", "Recording", uid, find=_listed("recording", "recordings", uid, kind)),
        *_part("start", "Recording began", row["start"]),
        *_part("recording_seconds", "Recording length", row["recording_seconds"], **{"as": "seconds"}),
        *_part("centre_hz", "Centre frequency", row["centre_hz"], **{"as": "mhz"}),
        *_part("rate", "Samples a second", row["rate"]),
        *_part("stage", "Stage", row["stage"]),
        *item.column("sample_start", "Start sample", row["sample_start"], "sample_offset"),
        *item.column("time_basis", "Time basis", basis, "time_basis timing", says=says),
        *item.column("type", "Type name", row["protocol"], "mode protocol system format",
            find=_listed("type", "types", row["protocol"], kind)),
        *item.column("decoder", "Decoder", row["decoder"], "decoder",
            find=_listed("decoder", "decoders", row["decoder"], kind)),
        *item.column("version", "Decoder version", version, "decoder_version",
            find=_listed("decoder", "decoders", decoder, kind)),
    ]  # fmt: skip


def _correction(item: _Item, row: dict[str, Any]) -> dict[str, Any]:
    """A field that the owner corrected, before and after, by the rules of any other field."""
    field = row["field"]
    name = field.removeprefix("field.").removeprefix("decoded.")
    path = tuple(name.split("."))
    return {
        "field": field,
        "label": _label(field.removeprefix("field.")),
        "original": item.safe(path, _original(item, name)),
        "corrected": item.safe(path, row["value"]),
        "at": stamp(row["at"]),
    }


def _original(item: _Item, name: str) -> Any:
    """What the decoder said in this field, as it is stored."""
    if name == "transcript" and item.kind == "call":
        return next((t["text"] for t in _transcripts(item) if t["state"] == "done"), None)
    if name == "text":
        return next((d["text"] for d in item.more["texts"] if d["part"] == "message"), None)
    if name == "type":
        return title(item.row["protocol"])
    for _, level in item.levels:
        value: Any = level
        for step in name.split("."):
            value = value.get(step) if isinstance(value, dict) else None
        if value is not None:
            return value
    value = item.row.get(name) if name in _CORRECTED_COLUMNS else None
    return stamp(value) if isinstance(value, datetime) else value


_CORRECTED_COLUMNS = _names(
    """t freq_hz seconds bandwidth_hz snr_db level_db frame_type status slot colour modulation
    symbol_rate deviation_hz sync layout frame_bits repeat_seconds"""
)

_ROW = (
    """SELECT e.id,e.event_key AS key,r.uid AS recording,e.t,e.sample_start,e.freq_hz,e.seconds,
    e.bandwidth_hz,e.snr_db,e.level_db,p.name AS protocol,p.title,d.name AS decoder,d.version,
    e.kind::text AS kind,e.checked::text AS checked,{encrypted} AS encrypted,
    {protection} AS protection,{header_only} AS header_only,{key_source} AS key_source,
    e.frame_type,e.fields,
    encode(e.raw,'hex') AS raw,r.path,r.radio,r.stage,r.start,r.seconds AS recording_seconds,
    r.centre_hz,r.rate,r.setup,c.status,c.slot,c.colour,c.mp3,c.audio_seconds,c.restricted,
    c.historical_reason,c.observed_available,c.observed_encrypted,
    ST_Y(o.geog::geometry) AS latitude,ST_X(o.geog::geometry) AS longitude,o.altitude_m,
    o.speed_kmh,o.course_deg,o.format,g.label AS group_label,g.note AS group_note,s.modulation,
    s.symbol_rate,s.deviation_hz,s.sync,s.frame_bits,s.repeat_seconds,s.detail,
    to_jsonb(s)->>'layout' AS layout,(to_jsonb(s)->>'occupied_hz')::real AS occupied_hz,
    (to_jsonb(s)->>'line_hz')::real AS line_hz,to_jsonb(s)->>'evidence' AS evidence
    FROM event e JOIN recording r ON r.id=e.recording_id JOIN decoder d ON d.id=e.decoder_id
    LEFT JOIN protocol p ON p.id=e.protocol_id LEFT JOIN call c ON c.event_id=e.id
    LEFT JOIN position o ON o.event_id=e.id LEFT JOIN signal_shape s ON s.event_id=e.id
    LEFT JOIN signal_group g ON g.id=s.group_id
    WHERE e.uid=left(%(key)s,32)::uuid AND e.event_key=%(key)s AND r.uid=%(recording)s""".replace(
        "{encrypted}", content.ENCRYPTED
    )
    .replace("{protection}", content.protection_sql(content.ENCRYPTED))
    .replace("{header_only}", content.header_only_sql(content.ENCRYPTED))
    .replace("{key_source}", content.KEY_SOURCE)
)
_MORE = {
    "parties": """SELECT x.role,y.scheme,y.value,
        CASE WHEN count(DISTINCT y.network)=1 THEN min(y.network) ELSE '' END AS network
        FROM event_party x JOIN party y ON y.id=x.party_id
        WHERE x.event_id=%(id)s GROUP BY x.role,y.scheme,y.value
        ORDER BY x.role NOT IN ('sender','source'),x.role,y.scheme,y.value""",
    "readings": """SELECT m.name,m.value,m.unit,y.scheme,y.value AS whose FROM measurement m
        LEFT JOIN party y ON y.id=m.party_id WHERE m.event_id=%(id)s ORDER BY m.name""",
    "texts": "SELECT part,text FROM document WHERE event_id=%(id)s ORDER BY part",
}
_OPTIONAL = {
    "radio.transcript": (
        "transcripts",
        """SELECT model,version,state,text,language,segments,score,attempts,failure,run_started FROM transcript
        WHERE event_key=%(key)s ORDER BY priority,model""",
    ),
    "viewer.correction": (
        "corrections",
        """SELECT field,value,at FROM viewer.correction WHERE key=%(key)s
        AND recording=%(recording)s ORDER BY field""",
    ),
}


async def _all(conn: AsyncConnection, query: str, values: dict[str, Any]) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(query.encode(), values)
        return await cursor.fetchall()


async def _runs(conn: AsyncConnection, item: dict[str, Any]) -> list[list[Part]]:
    """The import runs of the store that this item came from. Their settings can name places."""
    there = await refresh.existing(
        conn, "radio.import_run", "radio.import_source", "radio.harvest_source"
    )
    sources = []
    if "radio.import_source" in there:
        sources.append("SELECT source FROM import_source WHERE uid=left(%(key)s,32)::uuid")
    if "radio.harvest_source" in there:
        sources.append("""SELECT h.source FROM harvest_source h JOIN recording r
            ON r.id=h.recording_id WHERE r.uid=%(recording)s""")
    if "radio.import_run" not in there or not sources:
        return []
    names = (
        ("run_id", "Run"),
        ("program", "Program"),
        ("version", "Program version"),
        ("started", "Began"),
        ("ended", "Ended"),
        ("result", "Result"),
    )
    rows = await _all(
        conn,
        f"""SELECT run_id,details FROM import_run WHERE source IN ({" UNION ".join(sources)})
        ORDER BY source,run_id""",
        item,
    )
    found = []
    for row in rows:
        details = {"run_id": row["run_id"], **(row["details"] or {})}
        parts: list[Part] = []
        for name, label in names:
            value = details.get(name) if name != "run_id" else row["run_id"]
            if name in ("started", "ended") and isinstance(value, str):
                try:  # SQLite writes UTC without saying so
                    when = datetime.fromisoformat(value)
                    value = when if when.tzinfo else when.replace(tzinfo=UTC)
                except ValueError:
                    pass
            parts += _part(name, label, _placeless(value))
        found.append(parts)
    return found


async def place(
    conn: AsyncConnection, key: str, within: str = ""
) -> tuple[list[tuple[str, UUID]], bool]:
    """Where the item with this full or short key is now, and whether it has moved since.

    A better decoder gives an item a new key. An old link then leads to the item's present place,
    if the viewer has kept it. More than one place means that the reader must choose.
    """
    found = await ids.find(conn, key, within)
    if found["items"]:
        return [(one["key"], ids.recording(one["recording"])) for one in found["items"]], False
    if await refresh.existing(conn, "viewer.known_key", "viewer.item") == {
        "viewer.known_key",
        "viewer.item",
    }:
        rows = await conn.execute(
            f"""SELECT DISTINCT e.event_key,r.uid FROM (
                SELECT DISTINCT ON (key,recording) item FROM viewer.known_key
                WHERE left(key,length(%(key)s))=%(key)s
                    AND (%(within)s::uuid IS NULL OR recording=%(within)s)
                ORDER BY key,recording,link IS NOT NULL,link DESC) k
            JOIN viewer.item i ON i.id=k.item JOIN recording r ON r.uid=i.recording
            JOIN {store.KEYED_EVENT.format(w="i")}
            ORDER BY r.uid,e.event_key""",
            {"key": key, "within": ids.recording(within) if within else None},
        )
        if places := await rows.fetchall():
            return places, True
    raise Problem("no_item", "This item is not in the search copy any more.", 404)


async def _choice(conn: AsyncConnection, places: list[tuple[str, UUID]]) -> list[dict[str, Any]]:
    found = []
    for key, uid in places:
        [row] = await _all(
            conn,
            """SELECT e.t,r.radio FROM event e JOIN recording r ON r.id=e.recording_id
            WHERE e.uid=left(%(key)s,32)::uuid AND e.event_key=%(key)s AND r.uid=%(recording)s""",
            {"key": key, "recording": uid},
        )
        one = {"key": key, "recording": uid.hex, "t": stamp(row["t"]), "receiver": row["radio"]}
        found.append(one)
    return found


async def _read(conn: AsyncConnection, key: str, recording: UUID) -> _Item:
    values: dict[str, Any] = {"key": key, "recording": recording}
    [row] = await _all(conn, _ROW, values)
    if row["encrypted"]:
        row["raw"] = None  # whatever a loader may have left there
    values["id"] = row["id"]
    more = {name: await _all(conn, query, values) for name, query in _MORE.items()}
    there = await refresh.existing(conn, *_OPTIONAL)
    for table, (name, query) in _OPTIONAL.items():
        more[name] = await _all(conn, query, values) if table in there else []
    return _Item(row, more)


async def _parties(conn: AsyncConnection, item: _Item) -> list[dict[str, Any]]:
    found = []
    for row in item.more["parties"]:
        item.claim(_WHO, row["value"])
        who = _public({name: row[name] for name in ("scheme", "value", "network")}, scoped=True)
        find = _find(f"id:{who['id']}", {"identities": [{"id": who["id"]}]}, item.kind)
        found.append(who | {"role": row["role"], "find": find})
    if found and await refresh.existing(conn, "viewer.name"):
        await _name(conn, found)
    return found


def _texts(item: _Item) -> Iterator[dict[str, Any]]:
    if item.row["encrypted"]:
        return  # whatever a loader may have left there
    for one in item.more["texts"]:
        if one["part"] != "transcript":
            item.claim("text", one["text"])
            why = item.hidden((), one["text"])
            yield one | {"text": None, "hidden": why} if why else one


def transcript_barred(row: dict[str, Any], protocol: str | None) -> bool:
    """Keep protected calls out of speech; missing encryption metadata is not protection."""
    fields = row["fields"]
    marked = isinstance(fields, dict) and fields.get("encrypted") is True
    return bool(row["encrypted"] or row["restricted"] or marked)


def transcript_metadata(row: dict[str, Any], reading: dict[str, Any]) -> dict[str, Any]:
    """The stored attempt, without file names or scores that cannot be encoded as JSON."""
    found: dict[str, Any] = {}
    score = reading.get("score")
    if reading["state"] == "done" and score is not None and math.isfinite(score):
        found["score"] = score
    if (attempts := reading.get("attempts")) is not None:
        found["attempts"] = attempts
    if (started := reading.get("run_started")) is not None:
        found["run_started"] = stamp(started)
    if (failure := reading.get("failure")) is not None:
        # The program that failed may name any file, and not only the stored one.
        found["failure"] = (
            content.STORED if _placeless(failure) is None else content.words(row, failure)
        )
    return found


def _transcripts(item: _Item) -> list[dict[str, Any]]:
    """What each speech model heard. An earlier release kept only one text for all of them."""
    if transcript_barred(item.row, item.row["protocol"]):
        return []
    joined = [
        {"model": None, "version": None, "state": "done", "text": one["text"]}
        for one in item.more["texts"]
        if one["part"] == "transcript"
    ]
    found = []
    for reading in item.more["transcripts"] or joined:
        one = {
            name: reading[name]
            for name in ("model", "version", "state", "text", "language", "failure")
            if name in reading
        } | transcript_metadata(item.row, reading)
        if text := one["text"]:
            segments = reading.get("segments")
            if content.too_short(item.row):
                one.update(state="too_short", text=content.SHORT_WARNING)
                one.pop("score", None)
            elif item.hidden((), f"{text} {segments}"):
                one["text"] = content.STORED
                one.pop("score", None)
            elif segments is not None:
                one["segments"] = segments
        found.append(one)
    return found


def _payload(item: _Item, parts: Iterable[Part]) -> list[Part]:
    row = item.row
    says = {
        "passed": "Passed",
        "failed": "Failed",
        "none": "The type has no check, or none was made",
    }
    if unconfirmed_sensor(row["protocol"], row["fields"]):
        says["none"] = "Unconfirmed. A short check alone cannot confirm this reading."
    checked = row["checked"]
    find = _listed("check", "checks", checked, item.kind)
    return [*_part("checked", "Payload check", checked, says=says[checked], find=find), *parts]


SEQUENCE_WINDOW_SECONDS = 60
SEQUENCE_LIMIT = 100
_SEQUENCE_ROLE = {
    "device": 0,
    "sender": 1,
    "source": 2,
    "address-0": 3,
    "address-1": 4,
    "address-2": 5,
}
# Each entry names one correlation field, its readable label and the fields that give the
# position, packet count, final index and device that scopes it. The first field with a scalar
# value wins.
_SEQUENCE_SPECS: tuple[dict[str, Any], ...] = (
    {
        "field": "packet_id",
        "label": "Packet ID",
        "position": (),
        "count": (),
        "final": (),
        "device": ("source", "device", "address"),
        "position_label": "Hop",
        "hop": True,
    },
    {
        "field": "fcnt",
        "label": "Frame counter",
        "position": ("fcnt",),
        "count": (),
        "final": (),
        "device": ("device_address", "dev_addr", "device_eui", "address", "source", "device"),
        "position_label": "Frame counter",
        "same_value": False,
    },
    {
        "field": "frame_counter",
        "label": "Frame counter",
        "position": ("frame_counter",),
        "count": (),
        "final": (),
        "device": ("device_address", "dev_addr", "device_eui", "address", "source", "device"),
        "position_label": "Frame counter",
        "same_value": False,
    },
    {
        "field": "counter",
        "label": "Counter",
        "position": ("counter",),
        "count": (),
        "final": (),
        "device": ("source", "device", "address", "adva", "sender", "device_address", "dev_addr"),
        "position_label": "Counter",
        "same_value": False,
    },
    {
        "field": "message_reference_number",
        "label": "Message reference",
        "position": ("packet_sequence_number", "packet_number", "sequence", "block"),
        "positions": ("packet_numbers",),
        "count": ("number_of_packets", "blocks"),
        "final": (),
        "start": 0,
        "assembled": True,
        "device": (),
        "position_label": "Block",
    },
    {
        "field": "message_id",
        "label": "Message ID",
        "position": ("part", "packet_number", "packet_sequence_number", "sequence"),
        "positions": ("packet_numbers",),
        "count": ("number_of_packets",),
        "final": ("last",),
        "start": 1,
        "device": (),
        "position_label": "Part",
    },
    {
        "field": "msg_id",
        "label": "Message ID",
        "position": ("part", "segment", "block", "sequence"),
        "positions": (),
        "count": ("blocks", "total", "parts", "number_of_packets"),
        "final": (),
        "start": 1,
        "device": (),
        "position_label": "Block",
    },
)
# First valid position index for zero-based sequence protocols. Count fields end at
# start + count - 1, whereas final-index fields already name the last valid position.
_SEQUENCE_START: dict[tuple[str, str], int] = {
    ("inmarsat-c", "message_reference_number"): 0,
    ("orbcomm", "message_id"): 0,
}
_COUNTER_FIELDS = frozenset({"fcnt", "frame_counter", "counter"})
# Counter widths per protocol. A drop is read as rollover only when the modular step is less
# than half the range; a larger drop, or a counter of unknown width, is a reset, not a gap.
_COUNTER_MODULUS: dict[tuple[str, str], int] = {
    ("orbcomm", "frame_counter"): 1 << 4,
    ("ble-adv", "frame_counter"): 1 << 8,
    ("ieee802154", "frame_counter"): 1 << 32,
    ("e9ca", "counter"): 1 << 8,
    ("wize-ld1200", "counter"): 1 << 16,
    ("lorawan", "fcnt"): 1 << 32,
}
# Protocol fields that name one concurrent counter stream when no device identity is present.
_SEQUENCE_STREAMS: dict[tuple[str, str], tuple[str, ...]] = {
    ("orbcomm", "frame_counter"): ("satellite", "gateway", "channel_hz"),
}


def _scalar(value: Any) -> Any:
    """A scalar decoder value, or None when it is absent or structured."""
    if value is None or isinstance(value, bool | dict | list):
        return None
    if isinstance(value, str) and not value:
        return None
    return value


def _field_scalar(fields: Any, name: str) -> Any:
    if not isinstance(fields, dict):
        return None
    found = _scalar(fields.get(name))
    if found is not None:
        return found
    for inner in ("decoded", "facts"):
        level = fields.get(inner)
        if isinstance(level, dict) and (found := _scalar(level.get(name))) is not None:
            return found
    return None


def _field_ints(fields: Any, name: str) -> list[int] | None:
    if not isinstance(fields, dict):
        return None
    for level in (fields, fields.get("decoded"), fields.get("facts")):
        if not isinstance(level, dict):
            continue
        value = level.get(name)
        if (
            isinstance(value, list)
            and value
            and all(isinstance(one, int) and not isinstance(one, bool) for one in value)
        ):
            return value
    return None


def _item_scalar(item: _Item, name: str) -> Any:
    for _, level in item.levels:
        if (found := _scalar(level.get(name))) is not None and item.hidden((name,), found) is None:
            return found
    return None


def _party_name(scheme: str, value: str) -> str:
    return f"{scheme}::{value}"


def _primary_party_row(rows: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    ordered = sorted(
        rows,
        key=lambda one: (
            _SEQUENCE_ROLE.get(str(one.get("role") or ""), 9),
            str(one.get("scheme") or ""),
            str(one.get("value") or ""),
        ),
    )
    return ordered[0] if ordered else None


def _party_from_row(one: dict[str, Any] | None) -> str | None:
    if one is None:
        return None
    scheme, value = str(one.get("scheme") or ""), str(one.get("value") or "")
    return _party_name(scheme, value) if scheme or value else None


def _primary_party(rows: Iterable[dict[str, Any]]) -> str | None:
    return _party_from_row(_primary_party_row(rows))


def _device_key(spec: dict[str, Any], get: Any, party: str | None) -> str:
    for name in spec["device"]:
        if (found := _scalar(get(name))) is not None:
            return f"{name}={found}"
    return f"party={party}" if party else ""


def _stream_key(protocol: str, spec: dict[str, Any], get: Any, freq_hz: Any) -> str:
    parts = [
        f"{name}={found}"
        for name in _SEQUENCE_STREAMS.get((protocol, spec["field"]), ())
        if (found := _scalar(get(name))) is not None
    ]
    if freq_hz is not None:
        parts.append(f"freq_hz={freq_hz}")
    return " ".join(parts)


def _scope_key(
    protocol: str, spec: dict[str, Any], get: Any, party: str | None, freq_hz: Any
) -> str:
    device = _device_key(spec, get, party)
    return device or _stream_key(protocol, spec, get, freq_hz)


def _scalar_text(value: Any) -> str:
    return "true" if value is True else "false" if value is False else str(value)


def _field_text_sql(name: str) -> str:
    """SQL text for the first scalar value of a decoder field, as _field_scalar reads it."""
    levels = (
        (f"e.fields->'{name}'", f"e.fields->>'{name}'"),
        (f"e.fields->'decoded'->'{name}'", f"e.fields->'decoded'->>'{name}'"),
        (f"e.fields->'facts'->'{name}'", f"e.fields->'facts'->>'{name}'"),
    )
    branches = " ".join(
        f"WHEN jsonb_typeof({json}) NOT IN ('object','array','boolean')"
        f" AND NULLIF({text},'') IS NOT NULL THEN {text}"
        for json, text in levels
    )
    return f"(CASE {branches} ELSE NULL END)"


def _party_rank_sql(alias: str) -> str:
    whens = " ".join(f"WHEN '{role}' THEN {rank}" for role, rank in _SEQUENCE_ROLE.items())
    return f"CASE {alias}.role {whens} ELSE 9 END"


def _party_primary_sql(scheme: str, value: str, values: dict[str, Any]) -> str:
    values["scope_party_scheme"] = scheme
    values["scope_party_value"] = value
    return f"""EXISTS (
        SELECT 1 FROM event_party x JOIN party q ON q.id=x.party_id
        WHERE x.event_id=e.id AND q.scheme=%(scope_party_scheme)s
            AND q.value=%(scope_party_value)s
            AND NOT EXISTS (
                SELECT 1 FROM event_party y JOIN party z ON z.id=y.party_id
                WHERE y.event_id=e.id
                    AND ROW({_party_rank_sql("y")},z.scheme,z.value)
                        < ROW({_party_rank_sql("x")},q.scheme,q.value)
            )
    )"""


def _no_primary_party_sql() -> str:
    return f"""NOT EXISTS (
        SELECT 1 FROM event_party x JOIN party q ON q.id=x.party_id
        WHERE x.event_id=e.id AND (q.scheme <> '' OR q.value <> '')
            AND NOT EXISTS (
                SELECT 1 FROM event_party y JOIN party z ON z.id=y.party_id
                WHERE y.event_id=e.id AND z.scheme='' AND z.value=''
                    AND ROW({_party_rank_sql("y")},z.scheme,z.value)
                        < ROW({_party_rank_sql("x")},q.scheme,q.value)
            )
    )"""


def _scope_sql(
    protocol: str,
    spec: dict[str, Any],
    get: Any,
    party_row: dict[str, Any] | None,
    freq_hz: Any,
) -> tuple[str, dict[str, Any]]:
    """SQL that keeps only candidates with the same sequence scope as the current item."""
    values: dict[str, Any] = {}
    absent: list[str] = []
    for name in spec["device"]:
        if (found := _scalar(get(name))) is not None:
            values["scope_device"] = _scalar_text(found)
            parts = [f"{_field_text_sql(one)} IS NULL" for one in absent]
            parts.append(f"{_field_text_sql(name)} = %(scope_device)s")
            return " AND ".join(parts), values
        absent.append(name)
    party = _party_from_row(party_row)
    if party is not None and party_row is not None:
        parts = [f"{_field_text_sql(one)} IS NULL" for one in spec["device"]]
        parts.append(
            _party_primary_sql(
                str(party_row.get("scheme") or ""), str(party_row.get("value") or ""), values
            )
        )
        return " AND ".join(parts), values
    stream_names = _SEQUENCE_STREAMS.get((protocol, spec["field"]), ())
    if not any(_scalar(get(name)) is not None for name in stream_names) and freq_hz is None:
        return "", {}
    stream_parts: list[str] = []
    for name in stream_names:
        found = _scalar(get(name))
        if found is None:
            stream_parts.append(f"{_field_text_sql(name)} IS NULL")
        else:
            key = f"scope_stream_{len(values)}"
            values[key] = _scalar_text(found)
            stream_parts.append(f"{_field_text_sql(name)} = %({key})s")
    if freq_hz is not None:
        values["scope_freq_hz"] = freq_hz
        stream_parts.append("e.freq_hz = %(scope_freq_hz)s")
    else:
        stream_parts.append("e.freq_hz IS NULL")
    parts = [f"{_field_text_sql(one)} IS NULL" for one in spec["device"]]
    parts.append(_no_primary_party_sql())
    parts.extend(stream_parts)
    return " AND ".join(parts), values


def _sequence_position(spec: dict[str, Any], get: Any) -> int | None:
    def whole(name: str) -> int | None:
        value = _scalar(get(name))
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    if spec.get("hop"):
        start, limit = whole("hop_start"), whole("hop_limit")
        if start is not None and limit is not None and start >= limit:
            return start - limit + 1
        return whole("hop")
    for name in spec["position"]:
        if (value := whole(name)) is not None:
            return value
    return None


def _sequence_covered(
    spec: dict[str, Any], rows: list[dict[str, Any]], entries: list[dict[str, Any]]
) -> tuple[list[int], bool]:
    """Sorted positions covered by the rows, and whether every positioned row gave an explicit list."""
    covered: set[int] = set()
    any_listed = False
    unlisted_position = False
    for row, entry in zip(rows, entries, strict=True):
        found: list[int] | None = None
        for name in spec.get("positions", ()):
            if (found := _field_ints(row["fields"], name)) is not None:
                break
        if found is not None:
            any_listed = True
            covered.update(found)
        elif entry["position"] is not None:
            unlisted_position = True
            covered.add(entry["position"])
    return sorted(covered), any_listed and not unlisted_position


def _sequence_start(spec: dict[str, Any], protocol: str, positions: list[int]) -> int | None:
    if "start" not in spec:
        return None
    start = _SEQUENCE_START.get((protocol, spec["field"]), spec["start"])
    if 0 in positions:
        return 0
    return start


def _sequence_end(
    spec: dict[str, Any], protocol: str, get: Any, positions: list[int]
) -> int | None:
    """Last valid position index for this sequence, respecting zero-based counts."""
    start = _sequence_start(spec, protocol, positions)
    if start is None:
        return None
    for name in spec["final"]:
        value = _scalar(get(name))
        if isinstance(value, int) and not isinstance(value, bool) and value >= start:
            return value
    for name in spec["count"]:
        value = _scalar(get(name))
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return start + value - 1
    return None


def _same_scalar(a: Any, b: Any) -> bool:
    return a == b or str(a) == str(b)


def _increasing_gaps(positions: list[int]) -> list[dict[str, Any]]:
    gaps: list[dict[str, Any]] = []
    for previous, following in itertools.pairwise(positions):
        if 1 < following - previous <= 100:
            gaps.append(
                {
                    "after": previous,
                    "before": following,
                    "missing": list(range(previous + 1, following)),
                }
            )
    return gaps


def _sequence_gaps(
    spec: dict[str, Any],
    protocol: str,
    entries: list[dict[str, Any]],
    covered: list[int],
    *,
    listed: bool,
) -> list[dict[str, Any]]:
    if spec["field"] not in _COUNTER_FIELDS:
        gaps: list[dict[str, Any]] = []
        start = _sequence_start(spec, protocol, covered)
        if (
            start is not None
            and covered
            and (not spec.get("assembled") or listed)
            and 0 < covered[0] - start <= 100
        ):
            gaps.append(
                {
                    "after": None,
                    "before": covered[0],
                    "missing": list(range(start, covered[0])),
                }
            )
        gaps.extend(_increasing_gaps(covered))
        return gaps
    positions = [one["position"] for one in entries if one["position"] is not None]
    modulus = _COUNTER_MODULUS.get((protocol, spec["field"]))
    gaps: list[dict[str, Any]] = []
    for previous, following in itertools.pairwise(positions):
        if following > previous:
            step = following - previous
            if not 1 < step <= 100:
                continue
            missing = list(range(previous + 1, following))
        elif following < previous and modulus is not None:
            step = following + modulus - previous
            # Half the range or more is a reset, not a wrap through missing counters.
            if step * 2 >= modulus or not 1 < step <= 100:
                continue
            missing = [(previous + offset) % modulus for offset in range(1, step)]
        else:
            continue
        gaps.append({"after": previous, "before": following, "missing": missing})
    return gaps


async def related_sequence(conn: AsyncConnection, item: _Item) -> dict[str, Any] | None:
    """Bounded frames that share this item's correlation or sequence field."""
    spec = next(
        (one for one in _SEQUENCE_SPECS if (value := _item_scalar(item, one["field"])) is not None),
        None,
    )
    if spec is None:
        return None
    value = _item_scalar(item, spec["field"])
    row = item.row
    current = {"id": row["id"], "key": row["key"], "recording": row["recording"]}
    current_party_row = _primary_party_row(item.more["parties"])
    current_party = _party_from_row(current_party_row)

    def current_get(name: str) -> Any:
        return _item_scalar(item, name)

    current_scope = _scope_key(row["protocol"], spec, current_get, current_party, row["freq_hz"])
    scope_sql, scope_values = _scope_sql(
        row["protocol"], spec, current_get, current_party_row, row["freq_hz"]
    )
    start = row["t"] - timedelta(seconds=SEQUENCE_WINDOW_SECONDS)
    end = row["t"] + timedelta(seconds=SEQUENCE_WINDOW_SECONDS)
    text = _scalar_text(value)
    same_value = spec.get("same_value", True)
    if same_value:
        matching = """AND (e.id=%(id)s OR e.fields->>%(field)s=%(text)s
            OR e.fields->'decoded'->>%(field)s=%(text)s
            OR e.fields->'facts'->>%(field)s=%(text)s)"""
    else:
        matching = """AND (e.fields->>%(field)s IS NOT NULL
            OR e.fields->'decoded'->>%(field)s IS NOT NULL
            OR e.fields->'facts'->>%(field)s IS NOT NULL)"""
    scope_clause = f"AND {scope_sql}" if scope_sql else ""
    batch = await _all(
        conn,
        f"""SELECT e.id,e.event_key AS key,r.uid AS recording,e.t,e.freq_hz,e.snr_db,e.fields
        FROM event e JOIN recording r ON r.id=e.recording_id
        LEFT JOIN protocol p ON p.id=e.protocol_id
        WHERE p.name IS NOT DISTINCT FROM %(protocol)s
            AND e.t>=%(start)s AND e.t<=%(end)s
            {matching}
            {scope_clause}
        ORDER BY abs(extract(epoch from (e.t-%(t)s))),e.t,e.uid,e.id
        LIMIT %(limit)s""",
        {
            "protocol": row["protocol"],
            "start": start,
            "end": end,
            "id": row["id"],
            "field": spec["field"],
            "text": text,
            "t": row["t"],
            "limit": SEQUENCE_LIMIT + 1,
            **scope_values,
        },
    )
    truncated = len(batch) > SEQUENCE_LIMIT
    if truncated:
        batch = batch[:SEQUENCE_LIMIT]
    ids = [one["id"] for one in batch]
    # Device fields scope the stream, and when they are absent the scope can still fall
    # back to the current item's party (for example X3D msg_id with a device party).
    load_parties = bool(spec["device"]) or current_party is not None
    party_rows = (
        await _all(
            conn,
            """SELECT x.event_id,q.scheme,q.value,x.role FROM event_party x
            JOIN party q ON q.id=x.party_id WHERE x.event_id=ANY(%(ids)s)""",
            {"ids": ids},
        )
        if ids and current_scope and load_parties
        else []
    )
    parties: dict[int, list[dict[str, Any]]] = {}
    for one in party_rows:
        parties.setdefault(one["event_id"], []).append(one)
    rows: list[dict[str, Any]] = []
    for one in batch:
        fields = one["fields"]
        found = _field_scalar(fields, spec["field"])
        is_current = one["id"] == current["id"]
        if same_value:
            if found is None:
                if not is_current:
                    continue
                found = value
            elif not _same_scalar(found, value) and not is_current:
                continue
        party = _primary_party(parties.get(one["id"], ()))
        if (
            current_scope
            and _scope_key(
                row["protocol"],
                spec,
                lambda name, fields=fields: _field_scalar(fields, name),
                party,
                one["freq_hz"],
            )
            != current_scope
        ):
            continue
        rows.append(one)
    ordered = sorted(rows, key=lambda row: (row["t"], row["key"]))
    entries: list[dict[str, Any]] = []
    for one in ordered:
        fields = one["fields"]
        snr = one["snr_db"]
        entries.append(
            {
                "key": one["key"],
                "recording": one["recording"].hex,
                "t": stamp(one["t"]),
                "snr_db": float(snr) if snr is not None and math.isfinite(snr) else None,
                "position": _sequence_position(
                    spec, lambda name, fields=fields: _field_scalar(fields, name)
                ),
                "current": one["id"] == current["id"],
            }
        )
    if len(entries) < 2:
        return None
    covered, listed = _sequence_covered(spec, ordered, entries)
    gaps = _sequence_gaps(spec, row["protocol"], entries, covered, listed=listed)
    end = _sequence_end(
        spec, row["protocol"], lambda name: _field_scalar(item.row["fields"], name), covered
    )
    if end is not None and covered and covered[-1] < end:
        after = covered[-1]
        missing = list(range(after + 1, min(end, after + 100) + 1))
        if missing:
            gaps.append({"after": after, "before": None, "missing": missing})
    return {
        "field": spec["field"],
        "label": spec["label"],
        "value": value,
        "position_label": spec["position_label"],
        "window_seconds": SEQUENCE_WINDOW_SECONDS,
        "truncated": truncated,
        "entries": entries,
        "gaps": gaps,
    }


async def details(conn: AsyncConnection, key: str, recording: UUID) -> dict[str, Any]:
    """The whole reply for one item that is there."""
    item = await _read(conn, key, recording)
    row = item.row
    encrypted = row["encrypted"]
    if row["checked"] != "none":
        item.claim("passed", row["checked"] == "passed")
    item.claim("encrypted", encrypted)
    item.claim("frame_hex", row["raw"])
    supplied = item.value("layout_spans")
    spans = frame_spans(
        row["protocol"],
        row["raw"],
        layout=item.value("layout"),
        variant=item.value("variant"),
        aprs=bool(item.value("aprs")),
        supplied=item.safe(("layout_spans",), supplied) if supplied is not None else None,
    )
    # What is shown first. The fields come last, because they leave out what these have shown.
    reply = {
        "key": row["key"],
        "recording": row["recording"].hex,
        "kind": item.kind,
        "type": row["title"] or title(row["protocol"]),
        "encrypted": encrypted,
        "protection": row["protection"],
        "header_only": row["header_only"],
        "reason": (
            (_ENCRYPTED_HEADERS if row["header_only"] else _ENCRYPTED).format(item.kind)
            if encrypted
            else None
        ),
        "identities": [] if item.partial else await _parties(conn, item),
        "texts": list(_texts(item)),
        "transcripts": _transcripts(item),
        "corrections": [_correction(item, one) for one in item.more["corrections"]],
        "heard": _heard(item),
        "call": _call(item),
        "signal": _signal(item),
        "position": [] if item.partial else _position(item),
        "readings": [] if item.partial else _readings(item),
        "source": _source(item),
        "runs": await _runs(conn, {"key": key, "recording": recording}),
        "raw": row["raw"],
        "spans": spans,
        "sequence": await related_sequence(conn, item),
    }  # fmt: skip
    if row.get("key_source") is not None:
        reply["key_source"] = row["key_source"]
    if unconfirmed_sensor(row["protocol"], row["fields"]):
        reply["unconfirmed"] = True
    if encrypted:
        reply = content.without(reply)
    if item.kind == "call" and row["restricted"] is not None:
        if metadata := content.call_metadata(row, row["protocol"]):
            reply["call_metadata"] = metadata
        reply["call_observation"] = {
            name: row[name]
            for name in (
                "observed_encrypted",
                "observed_available",
                "restricted",
                "historical_reason",
            )
        }
    if item.partial:
        reply["partial_decode"] = item.partial
    rest, checks = item.fields()
    if item.partial and "corrected" in item.partial and not checks["corrected"]:
        checks["corrected"] = _part("corrected_bits", "Corrected bits", item.partial["corrected"])
    setup = item.tree("setup", _placeless(row["setup"]), (), False, None)
    return reply | {
        "checks": checks | {"payload": _payload(item, checks["payload"])},
        "fields": rest,
        "setup": setup[0]["parts"] if setup else [],
    }


def _placeless(value: Any) -> Any:
    """The settings of a receiver without the places of its files."""
    if isinstance(value, dict):
        return {k: _placeless(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_placeless(v) for v in value]
    return None if isinstance(value, str) and re.search(r"(^|[\s=:])~?/\w", value) else value


def _bytes(row: dict[str, Any]) -> dict[str, Any]:
    if row["encrypted"]:
        return {"state": "left_out", "message": "Bytes of an encrypted item are not kept."}
    if row["raw"]:
        return {"state": "available", "bytes": len(row["raw"]) // 2}
    if row["checked"] == "failed":
        message = "Bytes are kept only when the payload check passes."
        return {"state": "left_out", "message": message}
    return {"state": "never", "message": "The decoder gave no bytes for this item."}


async def _samples(signals: Signals, key: str, recording: UUID, folder: str) -> dict[str, Any]:
    """The clips that may be shown, the best first, or why there is none."""
    try:
        found = await signals.clips(Where(recording.hex, key))
    except Problem as problem:
        error = problem.body["error"]
        if not error["retry"]:  # the item has gone meanwhile
            raise
        return {"state": _SIGNAL.get(error["code"], "unknown"), "message": error["message"]}
    if why := found["why"]:
        state = _SIGNAL.get(why[0]["code"], "damaged")
        if folder == "no_folder" and state != "left_out":
            return {"state": "not_available", "message": _NO_FOLDER}
        return {"state": state, "message": " ".join(one["message"] for one in why)}
    if folder != "available":
        return _away(folder)
    if clips := [one for one in found["clips"] if one["state"] == "available"]:
        return {"state": "available", "clips": clips}
    fault = found["clips"][0]["state"]
    state = "missing" if fault == "missing" else "damaged"
    return {"state": state, "message": _CLIP_FAULTS[fault]}


async def _spectrum(signals: Signals, recording: UUID, folder: str) -> dict[str, Any]:
    """The stored spectrum of the recording. It has levels and no samples, so it is for every item."""
    if folder == "no_folder":
        return _away(folder)
    try:
        await signals.spectrum(recording)
    except Problem as problem:
        error = problem.body["error"]
        message = _NO_SPECTRUM.get(error["code"], error["message"])
        return {"state": _SIGNAL.get(error["code"], "damaged"), "message": message}
    if folder != "available":  # what was read before is still in memory
        return _away(folder)
    return {"state": "available", "message": "It covers the whole recording, on every frequency."}


def _away(folder: str) -> dict[str, Any]:
    message = _NO_FOLDER if folder == "no_folder" else _AWAY
    return {"state": _SIGNAL.get(folder, "offline"), "message": message}


async def _one(request: Request, conn: AsyncConnection) -> tuple[list[tuple[str, UUID]], bool]:
    key = ids.item(request.path_params["key"])
    if not await copy_there(conn):
        raise Problem("no_copy", "The search copy is not there now.", 503, retry=True)
    return await place(conn, key, request.query_params.get("recording", ""))


async def show(request: Request) -> JSONResponse:
    """Show everything known about one item. "recording" says which one if a key is in two.

    With "several", the key is in more than one recording and "items" lists them. "moved" means
    that the item was asked for by a key that it had before.
    """
    async with tables(request.app.state.db.read()) as conn:
        places, moved = await _one(request, conn)
        if len(places) > 1:
            return JSONResponse({"several": True, "items": await _choice(conn, places)})
        [(key, recording)] = places
        found = await details(conn, key, recording)
        found["copies"] = await tunings.copies(conn, key, recording)
    return JSONResponse({"several": False, "moved": moved, **found})


async def media(request: Request) -> JSONResponse:
    """Say what is stored of an item: audio, bytes, samples, spectrum and pictures.

    Each has a "state": available, never, left_out, not_kept, waiting, removed, missing, damaged,
    offline, unknown or not_available. "samples" lists its clips, for the addresses in api/signal.py.
    """
    async with tables(request.app.state.db.read()) as conn:
        places, _ = await _one(request, conn)
        if len(places) > 1:
            raise Problem("several_items", "This key is in two recordings. Say which one.", 409)
        [(key, recording)] = places
        [row] = await _all(conn, _ROW, {"key": key, "recording": recording})
        catalogued = await refresh.existing(conn, "viewer_derived.clip_set")
    # Without a connection, because a slow share must not hold one.
    audio = (await request.app.state.files.audio_state(key, recording.hex))["original"]
    if audio["state"] != "available":
        code = audio["state"]
        audio = {"state": _STATES.get(code, "missing"), "message": audio.get("message")}
    if catalogued:
        signals = _signals(request)
        folders = await request.app.state.files.states()
        folder = folders["clips"]["state"] if "clips" in folders else "no_folder"
        samples = await _samples(signals, key, recording, folder)
        spectrum = await _spectrum(signals, recording, folder)
    else:
        spectrum = {"state": "not_available", "message": "This viewer has no list of clips yet."}
        samples = spectrum
        if row["encrypted"]:
            message = "Samples of an encrypted item are not kept."
            samples = {"state": "left_out", "message": message}
    return JSONResponse(
        {
            "audio": audio,
            "bytes": _bytes(row),
            "samples": samples,
            "spectrum": spectrum,
            "pictures": await picture_state(request, recording, key),
        }
    )


routes = [
    Route("/items/{key}", show),
    Route("/items/{key}/media", media),
]
