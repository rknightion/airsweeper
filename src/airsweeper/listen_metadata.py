"""Normalise typed reader metadata without changing the event's identity."""

import math


def _parties(data, protocol, kind):
    def party(key, scheme, role):
        value = data.get(key)
        if type(value) in (str, int) and str(value).strip() and value != "unknown":
            yield {"scheme": scheme, "role": role, "value": str(value)}

    mode = protocol.lower().replace("_", "-")
    if mode.startswith(("dmr", "p25", "nxdn")):
        family = mode.split("-")[0]
        yield from party("source", family + "-radio", "sender")
        yield from party("talkgroup", family + "-group", "group")
        if kind == "calls" or data.get("group") is True:
            yield from party("destination", family + "-group", "group")
        elif data.get("group") is False:
            yield from party("destination", family + "-radio", "receiver")
    elif mode in ("pocsag", "flex"):
        yield from party("address", mode, "receiver")
    elif mode in ("aprs", "ax25", "il2p", "d-star", "ysf", "m17"):
        yield from party("source", "callsign", "sender")
    elif mode == "ais":
        yield from party("mmsi", "mmsi", "sender")
    elif mode in ("ads-b", "adsb", "mode-s"):
        yield from party("icao", "icao24", "sender")
    elif mode in ("wmbus", "wmbus-c", "wmbus-t") and all(
        data.get(k) is not None for k in ("manufacturer", "address", "version", "medium")
    ):
        value = "/".join(str(data[k]) for k in ("manufacturer", "address", "version", "medium"))
        yield {"scheme": "wmbus", "role": "device", "value": value}


def _labels(item, *keys):
    if not isinstance(item, dict) or not all(
        isinstance(item.get(k), str) and item[k].strip() for k in keys
    ):
        raise ValueError("invalid reader label")
    return tuple(item[k] for k in keys)


def normalise(row: dict, protocol: str, kind: str) -> dict:
    data = row.get("decoded", row)
    if not isinstance(data, dict):
        raise TypeError("expected decoded fields")
    result = row.copy()
    for key in (
        "decoder",
        "decoder_version",
        "width_hz",
        "level_db",
        "snr_db",
        "altitude_m",
        "speed_kmh",
        "course_deg",
        "parties",
        "measurements",
    ):
        if key in data and key not in result:
            result[key] = data[key]
    if "level_db" not in result and row.get("dbfs") not in ("", None):
        result["level_db"] = float(row["dbfs"])
    if "parties" not in result and (people := list(_parties(data, protocol, kind))):
        result["parties"] = people
    parties = set()
    for item in result.get("parties", []):
        _labels(item, "role")
        parties.add(_labels(item, "scheme", "value"))
    names = set()
    for item in result.get("measurements", []):
        name, _ = _labels(item, "name", "unit")
        if (
            name in names
            or type(item.get("value")) not in (int, float)
            or not math.isfinite(item["value"])
        ):
            raise ValueError("invalid measurement")
        if "party" in item and _labels(item["party"], "scheme", "value") not in parties:
            raise ValueError("unknown measurement party")
        names.add(name)
    return result
