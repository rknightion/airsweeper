"""Analogue voice: AM, narrow FM with its access tones, and single sideband.

Speech is told from data by its rhythm: syllables and pauses move its level by several dB a few times a second. The
level of data moves less, and at random from one moment to the next. The energy of speech stays between about 300 and 3,000 Hz and spreads over many frequencies. CTCSS tones and DCS (a 23-bit Golay word
at 134.4 bit/s) follow ETSI TS 103 236 and TIA-603.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy import fft, signal

from airsweeper.channel import Channel
from airsweeper.detectors.base import Context
from airsweeper.model import Candidate, Certainty, Evidence, Fact, FactValue, score_db

AUDIO_HZ = 8000
CTCSS = (
    67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5, 107.2,
    110.9, 114.8, 118.8, 123.0, 127.3, 131.8, 136.5, 141.3, 146.2, 151.4, 156.7, 159.8, 162.2,
    165.5, 167.9, 171.3, 173.8, 177.3, 179.9, 183.5, 186.2, 189.9, 192.8, 196.6, 199.5, 203.5,
    206.5, 210.7, 218.1, 225.7, 229.1, 233.6, 241.8, 250.3, 254.1,
)  # fmt: skip
DCS_RATE = 134.4
DCS_CODES = frozenset(
    int(code)
    for code in [
        "023",
        "025",
        "026",
        "031",
        "032",
        "036",
        "043",
        "047",
        "051",
        "053",
        "054",
        "065",
        "071",
        "072",
        "073",
        "074",
        "114",
        "115",
        "116",
        "122",
        "125",
        "131",
        "132",
        "134",
        "143",
        "145",
        "152",
        "155",
        "156",
        "162",
        "165",
        "172",
        "174",
        "205",
        "212",
        "223",
        "225",
        "226",
        "243",
        "244",
        "245",
        "246",
        "251",
        "252",
        "255",
        "261",
        "263",
        "265",
        "266",
        "271",
        "274",
        "306",
        "311",
        "315",
        "325",
        "331",
        "332",
        "343",
        "346",
        "351",
        "356",
        "364",
        "365",
        "371",
        "411",
        "412",
        "413",
        "423",
        "431",
        "432",
        "445",
        "446",
        "452",
        "454",
        "455",
        "462",
        "464",
        "465",
        "466",
        "503",
        "506",
        "516",
        "523",
        "526",
        "532",
        "546",
        "565",
        "606",
        "612",
        "624",
        "627",
        "631",
        "632",
        "654",
        "662",
        "664",
        "703",
        "712",
        "723",
        "731",
        "732",
        "734",
        "743",
        "754",
    ]
)
GOLAY = 0xC75  # generator polynomial of the (23,12) Golay code


@dataclass(frozen=True, slots=True)
class Speech:
    rhythm_db: float  # how much the level moves from syllable to syllable
    in_band: float  # share of audio power between 300 and 3,000 Hz
    tonal: float  # share of that power in the strongest 60 Hz
    active_s: float
    slow: float  # correlation of the level with itself 32 ms later; near 0 for data and noise

    @property
    def margin_db(self) -> float:
        """Above 0 when it sounds like speech. The rhythm decides; the rest must fit."""
        if self.active_s < 0.4 or self.in_band < 0.6 or self.tonal > 0.45:
            return -1.0
        if self.slow < 0.35:
            return -1.0
        return self.rhythm_db - 2.0


def speech(audio: NDArray[np.floating], noise_shape: str) -> Speech:
    """Judge audio at 8 kHz. noise_shape is "flat" for AM and SSB, "rising" for an FM discriminator."""
    frame = 256
    count = audio.size // frame
    if count < 12:
        return Speech(0, 0, 1, 0, 0)
    frames = audio[: count * frame].reshape(count, frame) * np.hanning(frame)
    power = np.abs(fft.rfft(frames, axis=1)) ** 2
    hz = np.fft.rfftfreq(frame, 1 / AUDIO_HZ)
    voice = (hz >= 300) & (hz <= 3000)
    above = (hz >= 3400) & (hz <= 3900)
    # noise in the voice band, judged from just above it
    weight = hz**2 if noise_shape == "rising" else np.ones_like(hz)
    noise = np.median(power[:, above].mean(axis=1)) / weight[above].mean() * weight
    clean = np.maximum(power - noise, 0)
    level = clean[:, voice].sum(axis=1) + 1e-12
    loud = float(np.percentile(level, 90))
    on = level > loud * 1e-3
    heard = level[on]
    if heard.size < 12:
        return Speech(0, 0, 1, 0, 0)
    rhythm = float(np.std(10 * np.log10(np.maximum(heard, loud * 3e-3))))
    moves = 10 * np.log10(np.maximum(level, loud * 3e-3))
    pairs = on[1:] & on[:-1]
    slow = float(np.corrcoef(moves[1:][pairs], moves[:-1][pairs])[0, 1]) if rhythm > 0 else 0.0
    mean = clean[on].mean(axis=0)
    total = float(mean[hz > 260].sum()) + 1e-12
    in_voice = mean * voice
    strongest = np.convolve(in_voice, np.ones(2), mode="same").max()
    return Speech(
        rhythm_db=rhythm,
        in_band=float(in_voice.sum()) / total,
        tonal=float(strongest) / (float(in_voice.sum()) + 1e-12),
        active_s=float(on.sum()) * frame / AUDIO_HZ,
        slow=slow,
    )


def ctcss(audio: NDArray[np.floating]) -> float | None:
    """The access tone below the speech, if one is held steadily."""
    low = signal.resample_poly(audio, 1, 10)  # 800 Hz
    size = 800
    if low.size < size:
        return None
    starts = range(0, low.size - size + 1, size // 2)
    heard: list[float] = []
    for start in starts:
        part = low[start : start + size]
        if np.mean(part == 0) > 0.2:
            continue
        spectrum = np.abs(fft.rfft(part * np.hanning(size), 4 * size)) ** 2
        hz = np.fft.rfftfreq(4 * size, 1 / 800)
        band = (hz > 62) & (hz < 260)
        top = float(hz[band][np.argmax(spectrum[band])])
        near = np.abs(hz - top) < 2.6
        if spectrum[near].sum() > 0.7 * spectrum[band].sum():
            heard.append(top)
        else:
            heard.append(0.0)
    if not heard:
        return None
    typical = float(np.median(heard))
    if typical == 0 or np.mean(np.abs(np.array(heard) - typical) < 0.7) < 0.7:
        return None
    nearest = min(CTCSS, key=lambda tone: abs(tone - typical))
    return nearest if abs(nearest - typical) <= 0.8 else None


def golay_parity(data: int) -> int:
    value = data << 11
    for bit in range(22, 10, -1):
        if value >> bit & 1:
            value ^= GOLAY << (bit - 11)
    return value


def dcs_codes(ring: NDArray[np.bool_]) -> list[tuple[str, bool]]:
    # A continuous word has no start marker. Rotation or inversion can give
    # more than one named code, so retain all readings with their polarity.
    matches = []
    for inverted in (False, True):
        for shift in range(23):
            word = sum((int(ring[(shift + i) % 23]) ^ inverted) << i for i in range(23))
            number = word & 511
            if word >> 9 & 7 != 4 or word >> 12 != golay_parity(word & 4095):
                continue
            matches.append((f"{number:03o}", inverted))
    return sorted(matches, key=lambda pair: (int(pair[0]) not in DCS_CODES, pair[1], pair[0]))


def dcs_readings(audio: NDArray[np.floating]) -> list[tuple[str, bool]]:
    """All readings of the repeated word, with listed codes first."""
    word = 23 / DCS_RATE
    low = signal.sosfilt(signal.butter(4, 200, fs=AUDIO_HZ, output="sos"), audio)
    words = min(24, int(low.size / AUDIO_HZ / word) - 1)
    if words < 4:
        return []
    best = None
    for offset in np.arange(0, 1, 0.125):
        t = (np.arange(words * 23) + offset + 0.5) / DCS_RATE * AUDIO_HZ
        bits = np.interp(t, np.arange(low.size), low).reshape(words, 23)
        folded = bits.mean(axis=0) - bits.mean()
        spread = bits.std(axis=0).mean() + 1e-9
        quality = float(np.abs(folded).min() / spread)
        if best is None or quality > best[0]:
            best = (quality, folded > 0)
    if best is None or best[0] < 0.7:
        return []
    codes = dcs_codes(best[1])
    return codes if codes and int(codes[0][0]) in DCS_CODES else []


def dcs(audio: NDArray[np.floating]) -> int | None:
    """The preferred code, as the three octal digits printed on radios."""
    codes = dcs_readings(audio)
    return int(codes[0][0]) if codes else None


def _voice_facts(margin: float) -> dict[str, FactValue]:
    return {"carries": "voice", "rhythm": round(margin + 2.0, 1)}


RHYTHM = Fact("dB", 0, 60)


class NarrowFm:
    name = "nfm-voice"
    version = 2
    scope = "channel"
    types = ("nfm-voice",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {
        "tone": Fact("Hz", 60, 260),
        "code": Fact("", 0, 777),
        "deviation": Fact("Hz", 0, 20_000),
        "rhythm": RHYTHM,
    }

    def wants(self, candidate: Candidate) -> bool:
        # A voice transmission keeps its FM carrier between syllables.
        # Adding short pulses would count the switching rhythm as speech.
        return 2000 <= candidate.width_hz <= 36_000 and candidate.longest_s >= 0.4

    def examine(self, subject: Channel, context: Context) -> Iterator[Evidence]:
        found = subject.measurements
        if found.envelope_cv > 0.17 or subject.snr < 3 or found.occupied_hz > 30_000:
            return
        audio = subject.audio_fm(AUDIO_HZ)
        on = audio != 0
        if on.sum() < 0.4 * AUDIO_HZ:
            return
        audio = np.where(on, audio - np.median(audio[on]), 0)
        audio = np.clip(audio, -8000, 8000)
        tone = ctcss(audio)
        code = dcs(audio) if tone is None else None
        judged = speech(audio, "rising")
        spoken = judged.margin_db
        if spoken < 0 and tone is None and code is None:
            return
        facts = _voice_facts(max(spoken, -2.0))
        facts["deviation"] = round(found.deviation_hz)
        if tone:
            facts["tone"] = tone
        if code:
            facts["code"] = code
        if spoken < 0:
            facts["carries"] = "idle"
        yield Evidence("nfm-voice", Certainty.MEASURED, max(score_db(spoken), 0.3), facts)


class AmVoice:
    name = "am-voice"
    version = 1
    scope = "channel"
    types = ("am-voice",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {"depth": Fact("", 0, 2), "rhythm": RHYTHM}

    def wants(self, candidate: Candidate) -> bool:
        return candidate.width_hz <= 14_000 and candidate.on_air_s >= 0.4

    def examine(self, subject: Channel, context: Context) -> Iterator[Evidence]:
        found = subject.measurements
        if found.carrier_fraction < 0.4 or subject.snr < 3:
            return
        audio = subject.audio_am(AUDIO_HZ)
        judged = speech(audio, "flat")
        if judged.margin_db < 0:
            return
        if self._symmetry(subject) < 0.5:
            return
        on = audio[audio != 0]
        # the noise share of the envelope is not modulation
        depth = np.sqrt(max(0.0, 2 * float(np.var(on)) - 1 / max(subject.snr, 1e-9)))
        if depth < 0.04:
            return
        facts = _voice_facts(judged.margin_db) | {"depth": round(min(depth, 2.0), 2)}
        yield Evidence("am-voice", Certainty.MEASURED, score_db(judged.margin_db), facts)

    def _symmetry(self, subject: Channel) -> float:
        """How alike the two sidebands are, from 0 to 1. AM sends the same speech on both."""
        rate = subject.rate_hz
        size = 2 ** round(np.log2(rate / 12))
        iq = subject.active_iq
        if iq.size < 4 * size:
            return 0.0
        spectrum = np.abs(
            fft.fft(iq[: iq.size // size * size].reshape(-1, size) * np.hanning(size))
        )
        mean = (spectrum**2).mean(axis=0)
        top = int(np.argmax(mean))
        step = rate / size
        reach = np.arange(round(300 / step), round(3000 / step))
        upper = spectrum[:, (top + reach) % size].sum(axis=1)
        lower = spectrum[:, (top - reach) % size].sum(axis=1)
        if upper.std() == 0 or lower.std() == 0:
            return 0.0
        return float(np.corrcoef(upper, lower)[0, 1])


class SsbVoice:
    name = "ssb-voice"
    version = 1
    scope = "channel"
    types = ("ssb-voice",)
    needs: tuple[str, ...] = ()
    facts: Mapping[str, Fact] = {"rhythm": RHYTHM}

    def wants(self, candidate: Candidate) -> bool:
        return 1000 <= candidate.width_hz <= 7000 and candidate.on_air_s >= 0.5

    def examine(self, subject: Channel, context: Context) -> Iterator[Evidence]:
        found = subject.measurements
        if found.carrier_fraction > 0.35 or found.envelope_cv < 0.3 or subject.snr < 3:
            return
        if not 1200 <= found.occupied_hz <= 4500:
            return
        # move the signal so that its lowest frequency sits near 300 Hz, as in the speaker's voice
        iq = subject.resampled(AUDIO_HZ)
        audio = np.real(iq * np.exp(2j * np.pi * 1650 / AUDIO_HZ * np.arange(iq.size)))
        judged = speech(audio, "flat")
        if judged.margin_db < 1.0 or not self._pitched(subject):
            return
        yield Evidence(
            "ssb-voice",
            Certainty.LIKELY,
            score_db(judged.margin_db),
            _voice_facts(judged.margin_db),
        )

    def _pitched(self, subject: Channel) -> bool:
        """Voiced speech makes the envelope beat at the pitch of the voice, 70 to 350 Hz."""
        envelope = signal.resample_poly(subject.envelope**2, 1, subject.rate_hz // 2500)
        frame = 512
        count = envelope.size // frame
        frames = envelope[: count * frame].reshape(count, frame)
        frames = frames - frames.mean(axis=1, keepdims=True)
        loud = frames.std(axis=1)
        frames = frames[loud > np.percentile(loud, 60)]
        if len(frames) < 3:
            return False
        power = np.abs(fft.rfft(frames, 2 * frame, axis=1)) ** 2
        lag = fft.irfft(power, axis=1)
        lag /= lag[:, :1]
        return float(np.median(lag[:, 7:36].max(axis=1))) > 0.15


DETECTORS = (NarrowFm(), AmVoice(), SsbVoice())
