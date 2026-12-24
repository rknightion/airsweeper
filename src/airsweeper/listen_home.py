"""G.9959 MAC headers, evofw3 serial framing and external Delta Dore reports."""

from airsweeper.listen_fields import fields
from airsweeper.listen_sensors import external
from airsweeper.listen_srd import frames

NAME = "listen_home"
VERSION = 1
MODES = ("zwave", "ramses2", "x3d")


def temperatures(data):
    # RAMSES RF parsers 1290, 2309 and 30C9. Each entry starts with a zone.
    key = {"1290": "outdoor", "2309": "setpoint", "30c9": "temperature"}.get(data["opcode"])
    body = bytes.fromhex(data["body_hex"])
    if not key or len(body) % 3 or (key == "outdoor" and len(body) != 3):
        return []
    values = []
    for n in range(0, len(body), 3):
        raw = int.from_bytes(body[n + 1 : n + 3], "big", signed=True)
        if -27315 < raw < 32767:
            values.append({"name": f"{key}_{body[n]}_{n // 3}", "value": raw / 100, "unit": "°C"})
    return values


def read(iq, rate, mode):
    if mode not in MODES:
        raise ValueError("unknown home protocol")
    if mode == "x3d":
        yield from external(iq, rate, "DeltaDore-X3D")
        return
    for delay, frame, baud in frames(iq, rate, mode):
        b = frame.wire
        data = fields(
            "ramses2" if mode == "ramses2" else "zwave_r2",
            {"frame_hex": b.hex(), "variant": frame.mode, "symbol_rate": baud},
        )
        if mode == "ramses2":
            data.update(
                type=frame.message,
                header=b[0],
                address_mode=b[0] >> 2 & 3,
                parameter_flags=b[0] & 3,
            )
            data["parties"] = [
                {"scheme": "ramses2", "value": address, "role": f"address-{i}"}
                for i, address in enumerate(data["addresses"])
            ]
            if frame.mode == "sum-zero" and frame.message != "request":
                data["measurements"] = temperatures(data)
            check = "sum8 " + frame.mode
        else:
            stop = -2 if frame.mode == "R3" else -1
            check = "CRC-16/AUG-CCITT" if stop == -2 else "XOR-8"
            body = b[9:stop]
            if body[:1] in (b"\x98", b"\x9f"):
                continue
            if b[5] & 15 == 1 and not b[5] & 128 and len(body) >= 2:
                data.update(command_class=body[0], command=body[1], parameters_hex=body[2:].hex())
            data.update(
                layout="home, source, flags, sequence, length, destination, body, " + check,
                frame_type=b[5] & 15,
                routed=bool(b[5] & 128),
                ack_requested=bool(b[5] & 64),
                low_power=bool(b[5] & 32),
                sequence=b[6] & 15,
                length=b[7],
                body_hex=body.hex(),
            )
            data["parties"] = [
                {"scheme": "zwave", "value": f"{data['home']}/{b[i]}", "role": role}
                for i, role in ((4, "sender"), (8, "receiver"))
            ]
        yield delay, check, data
