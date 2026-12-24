"""Rates for private packet readers. Keep optional DSP imports out of CLI help."""

from importlib import import_module

FAMILIES = {
    "sigfox": {"sigfox": 250000},
    "srd": {
        "fhss-23000": 100000,
        "e9ca": 100000,
        "cc-76800": 250000,
        "cc-50000": 250000,
        "si443x": 250000,
        "paired-fsk": 250000,
        "paired-2400": 250000,
        "v23-kermit": 48000,
    },
    "pulses": {"repeated-ppm": 250000, "fsk-30000": 250000, "fsk-2504": 500000},
    "mesh": {"lora": 500000, "lorawan": 500000, "meshtastic": 500000, "meshcore": 250000},
    "enocean": {"enocean": 500000},
    "meters": {
        "mbus-2400": 48000,
        "mbus-n-b": 48000,
        "wmbus": 500000,
        "knx-rf": 500000,
        "wize-ld1200": 48000,
        "zigbee-subghz": 500000,
    },
    "sensors": {
        "telemetry-crc8": 150000,
        "toyota-tpms": 500000,
        "sensor-rtl433": 1000000,
        "tyre-rtl433": 1000000,
        "eurochron": 250000,
    },
    "home": {"ramses2": 500000, "zwave": 250000, "x3d": 500000},
}
DEVICES = {
    mode: (family, rate) for family, rates in FAMILIES.items() for mode, rate in rates.items()
}


def packets(iq, rate, mode):
    family, _ = DEVICES[mode]
    module = import_module("airsweeper.listen_" + family)
    # Bound working memory on long captures. Assign a frame to the window
    # containing its onset, including when it ends in the next window.
    slow = family in ("mesh", "sigfox")
    step = rate * (8 if slow else 1)
    pad = rate * {"mesh": 10, "sigfox": 3}.get(family, 1)
    for pos in range(0, len(iq), step):
        start = max(0, pos - rate // 20)
        part = iq[start : pos + step + pad]
        for delay, check, data in module.read(part, rate, mode):
            at = start + round(delay * rate)
            if pos <= at < min(pos + step, len(iq)):
                yield at / rate, check, data, module.NAME, module.VERSION
