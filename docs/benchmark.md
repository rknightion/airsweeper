---
description: How often each type is named rightly and wrongly, at several strengths.
kind: reference
reader: operator
---

# Benchmark

Made by `airsweeper bench`. Every number comes from generated signals, not from the air. Each cell is the share
of trials in which the type was named rightly, at that signal-to-noise ratio in the signal's own width. In
brackets: the share in which anything was found there at all. "Wrongly given" is the share of trials of other
types in which this name appeared. A dash means that nothing was measured.

These figures are a snapshot of the detector and tool versions used for this run. They may differ from later runs.

CI pools the trials at both levels for each type. A binomial test fails a floor only if there is less than
a 1% chance of getting that count or fewer right names at the floor rate. A short run can
miss a few names by chance without lowering the floor.

The CI workflow asks for four trials per level. Types with a positive floor below 90%
get at least 8 per level. With eight trials in total, zero right names has a 4.6% chance at a
32% floor and a 1.7% chance at a 40% floor. With sixteen trials, both chances are below 1%, so a total
loss fails for either floor.

## amateur

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Morse code | 0% (0%) | 0% (0%) | 0% (80%) | 98% (100%) | 98% (100%) | 98% (100%) | measured | 0.0% |
| FT8 | 0% (0%) | 0% (0%) | 80% (80%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| PSK31 | 0% (0%) | 0% (0%) | 68% (78%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Radio teletype (RTTY) | 0% (0%) | 65% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Slow-scan television (SSTV) | 0% (100%) | 2% (100%) | 90% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## analogue

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| AM voice | 8% (100%) | 18% (100%) | 98% (100%) | 98% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Narrow FM voice | 0% (100%) | 8% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.4% |
| Single-sideband voice | 0% (100%) | 0% (100%) | 0% (100%) | 0% (100%) | 88% (100%) | 100% (100%) | likely | 0.0% |

## aviation

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ACARS | 2% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| DME | 0% (2%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| ILS landing aid | 0% (100%) | 88% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| UAT | 0% (2%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| VDL Mode 2 | 0% (82%) | 92% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| VOR beacon | 2% (100%) | 10% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## broadcast

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Broadcast FM with RDS | 0% (100%) | 0% (100%) | 0% (100%) | 68% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Broadcast FM | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## cellular

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| GSM | 40% (100%) | 100% (100%) | 98% (100%) | 100% (100%) | 98% (100%) | 100% (100%) | measured | 0.0% |
| GSM-R railway radio | 40% (100%) | 100% (100%) | 98% (100%) | 100% (100%) | 98% (100%) | 100% (100%) | measured | 0.0% |
| LTE (4G) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| NR (5G) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## dsc

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| DSC on medium and short wave | 0% (0%) | 82% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| DSC on VHF | 20% (100%) | 48% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## fourfsk

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| DMR | 0% (100%) | 50% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.2% |
| dPMR | 0% (100%) | 75% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| D-STAR | 0% (100%) | 22% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| M17 | 0% (100%) | 95% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| NXDN | 0% (100%) | 10% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| P25 phase 1 | 0% (100%) | 98% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| P25 phase 2 | 0% (100%) | 30% (100%) | 100% (100%) | 100% (100%) | 95% (100%) | 100% (100%) | measured | 0.0% |
| System Fusion | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## general

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Data transmission | 0% (100%) | 0% (100%) | 55% (100%) | 100% (100%) | 98% (100%) | 95% (100%) | measured | 0.2% |
| OFDM signal | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.2% |

## hdlc

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| AIS | 0% (100%) | 5% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| APRS | 0% (100%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Packet radio, 1200 baud | 0% (100%) | 0% (100%) | 98% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Packet radio, 9600 baud | 0% (42%) | 2% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## interference

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Bare carrier | 0% (100%) | 0% (100%) | 25% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Interference: pulsed comb | 0% (15%) | 98% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Interference: steady comb | 0% (85%) | 0% (100%) | 92% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.3% |
| Interference: broadband pulses | 0% (0%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 92% (100%) | measured | 1.2% |

## lora

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| LoRa | 57% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| LoRaWAN | 52% (100%) | 95% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | likely | 0.0% |
| MeshCore | 35% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | likely | 0.0% |
| Meshtastic | 78% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## modes

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ADS-B | 0% (25%) | 0% (72%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Mode S | 0% (15%) | 0% (45%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## ofdm

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| DAB digital radio | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| DVB-T television | 0% (0%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| DVB-T2 television | 5% (5%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## paging

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ERMES pager | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| FLEX pager | 0% (60%) | 82% (82%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| POCSAG pager | 0% (10%) | 65% (65%) | 95% (95%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## radar

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Long-range radar | 0% (0%) | 42% (42%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Wireless microphone | 0% (100%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## satellite

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 406 MHz emergency beacon | 57% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Inmarsat-C | 95% (100%) | 98% (100%) | 100% (100%) | 98% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Iridium | 0% (55%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Weather satellite picture (LRPT) | 75% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## sensors

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Alarm sensor | 0% (100%) | 0% (100%) | 50% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Utility meter | 0% (80%) | 0% (100%) | 0% (100%) | 30% (100%) | 80% (100%) | 80% (100%) | decoded | 0.0% |
| Other sensor | 0% (100%) | 0% (100%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Remote control | 0% (100%) | 0% (100%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | likely | 0.3% |
| Tyre pressure sensor | 0% (0%) | 0% (0%) | 90% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Weather sensor | 0% (0%) | 0% (0%) | 10% (20%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## sondes

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Graw DFM | 0% (100%) | 42% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| InterMet iMet | 0% (100%) | 15% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 95% (100%) | decoded | 0.0% |
| Lockheed Martin LMS6 | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Meteomodem M10 | 0% (72%) | 2% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Meteomodem M20 | 0% (62%) | 35% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Meisei iMS-100 or RS-11G | 0% (100%) | 80% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Vaisala RS41 | 0% (100%) | 90% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## srd

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| FSK device | 0% (68%) | 40% (92%) | 100% (100%) | 98% (100%) | 90% (100%) | 100% (100%) | measured | 0.0% |
| On-off keyed device | 0% (100%) | 0% (100%) | 72% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Sigfox | 0% (0%) | 92% (98%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Wireless M-Bus | 0% (100%) | 12% (100%) | 100% (100%) | 100% (100%) | 98% (100%) | 100% (100%) | decoded | 0.0% |
| Delta Dore X3D | 0% (0%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Smart meter Zigbee | 0% (100%) | 92% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Z-Wave | 0% (100%) | 22% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## tetra

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| TETRA base station | 60% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| TETRA radio | 0% (2%) | 98% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## timing

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Frequency hopper | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Regularly repeating bursts | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## tones

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| CCIR five-tone call | 0% (100%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| DTMF tones | 0% (100%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| EEA five-tone call | 0% (100%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| ZVEI five-tone call | 0% (100%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## trunking

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| DMR tier III control channel | 0% (100%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| EDACS control channel | 0% (100%) | 92% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| MPT 1327 signalling | 0% (100%) | 48% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| P25 control channel | 0% (100%) | 18% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| SmartNet control channel | 0% (100%) | 98% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## Weak and rare signals

Whether the search finds a signal at all, before anything is named. Each scene is 10 seconds long, or 3 for the
voices. The level is the power while on air over the noise in the signal's own width.

| Scene | Level: share found |
| --- | --- |
| 0.4 s of a hopping signal | -6 dB: 0%, -3 dB: 2%, 0 dB: 100%, 3 dB: 100%, 6 dB: 100% |
| 12 voices on a floor that slopes by 10 dB | 6 dB: 100%, 9 dB: 100%, 12 dB: 100%, 15 dB: 100%, 18 dB: 100% |
| one burst of 0.5 s | -11 dB: 0%, -8 dB: 42%, -5 dB: 100%, -2 dB: 100%, 1 dB: 100% |
| one burst of 0.5 s while the gain drifts by 1 dB | -11 dB: 0%, -8 dB: 28%, -5 dB: 100%, -2 dB: 100%, 1 dB: 100% |
| one burst of 10 ms | -3 dB: 0%, 0 dB: 22%, 3 dB: 100%, 6 dB: 100%, 9 dB: 100% |
| one burst of 3 s | -12 dB: 2%, -9 dB: 100%, -6 dB: 100%, -3 dB: 100%, 0 dB: 100% |
| one burst of 50 ms | -7 dB: 0%, -4 dB: 25%, -1 dB: 100%, 2 dB: 100%, 5 dB: 100% |
| one pulse of 0.1 ms, 200 kHz wide | 12 dB: 0%, 15 dB: 48%, 18 dB: 100%, 21 dB: 100%, 24 dB: 100% |

100 minutes with nothing in them gave 0 findings.

## Scenes with no signal

144 scenes of noise, combs, pulses and carriers held 628 candidates.
0 got a measured or decoded signal name and 3 a likely one.
