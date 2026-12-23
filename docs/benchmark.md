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

## amateur

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Morse code | 0% (0%) | 0% (0%) | 0% (70%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| FT8 | 0% (0%) | 0% (0%) | 60% (60%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| PSK31 | 0% (0%) | 0% (0%) | 40% (50%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Radio teletype (RTTY) | 0% (0%) | 60% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Slow-scan television (SSTV) | 0% (100%) | 0% (100%) | 90% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## analogue

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| AM voice | 0% (100%) | 10% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Narrow FM voice | 0% (100%) | 10% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.3% |
| Single-sideband voice | 0% (100%) | 0% (100%) | 0% (100%) | 0% (100%) | 90% (100%) | 100% (100%) | likely | 0.0% |

## aviation

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ACARS | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| DME | 0% (10%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| ILS landing aid | 0% (100%) | 80% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| UAT | 0% (30%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| VDL Mode 2 | 0% (20%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| VOR beacon | 0% (100%) | 20% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## broadcast

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Broadcast FM with RDS | 0% (100%) | 0% (100%) | 0% (100%) | 70% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Broadcast FM | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## cellular

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| GSM | 70% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| GSM-R railway radio | 70% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| LTE (4G) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| NR (5G) | 100% (100%) | 100% (100%) | 100% (100%) | 90% (100%) | 90% (100%) | 100% (100%) | measured | 0.0% |

## dsc

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| DSC on medium and short wave | 0% (0%) | 70% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| DSC on VHF | 30% (100%) | 60% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## fourfsk

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| DMR | 0% (100%) | 40% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.2% |
| dPMR | 0% (100%) | 80% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| D-STAR | 0% (100%) | 30% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| M17 | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| NXDN | 0% (100%) | 10% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| P25 phase 1 | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| P25 phase 2 | 0% (100%) | 20% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| System Fusion | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## general

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Data transmission | 0% (100%) | 0% (100%) | 70% (100%) | 100% (100%) | 100% (100%) | 90% (100%) | measured | 0.1% |
| OFDM signal | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.2% |

## hdlc

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| AIS | 0% (100%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| APRS | 0% (100%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Packet radio, 1200 baud | 0% (100%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Packet radio, 9600 baud | 0% (50%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## interference

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Bare carrier | 0% (100%) | 0% (100%) | 0% (100%) | 90% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Interference: pulsed comb | 0% (20%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.1% |
| Interference: steady comb | 0% (80%) | 0% (100%) | 10% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.2% |
| Interference: broadband pulses | 0% (0%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 1.5% |

## lora

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| LoRa | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Meshtastic | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## modes

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ADS-B | 0% (20%) | 0% (80%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Mode S | 0% (20%) | 0% (90%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## ofdm

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| DAB digital radio | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| DVB-T television | 0% (0%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| DVB-T2 television | 10% (10%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## paging

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ERMES pager | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| FLEX pager | 0% (70%) | 80% (80%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| POCSAG pager | 0% (30%) | 30% (40%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## radar

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Long-range radar | 0% (0%) | 50% (50%) | 100% (100%) | 100% (100%) | 100% (100%) | 10% (100%) | measured | 0.0% |
| Wireless microphone | 0% (100%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

## satellite

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 406 MHz emergency beacon | 70% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Inmarsat-C | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Iridium | 0% (70%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Weather satellite picture (LRPT) | 90% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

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
| Graw DFM | 0% (100%) | 20% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| InterMet iMet | 0% (100%) | 10% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Lockheed Martin LMS6 | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Meteomodem M10 | 0% (60%) | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Meteomodem M20 | 0% (60%) | 30% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Meisei iMS-100 or RS-11G | 0% (100%) | 90% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| Vaisala RS41 | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## srd

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| FSK device | 0% (0%) | 50% (100%) | 100% (100%) | 90% (100%) | 80% (100%) | 100% (100%) | measured | 0.1% |
| On-off keyed device | 0% (100%) | 0% (100%) | 60% (100%) | 40% (100%) | 40% (100%) | 60% (100%) | measured | 0.4% |
| Sigfox | 0% (0%) | 80% (90%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| Wireless M-Bus | 0% (60%) | 0% (100%) | 100% (100%) | 100% (100%) | 80% (100%) | 90% (100%) | decoded | 0.0% |
| Z-Wave | 0% (100%) | 10% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## tetra

| Type | 0 dB | 5 dB | 10 dB | 15 dB | 20 dB | 30 dB | Best level reached | Wrongly given |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| TETRA base station | 60% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |
| TETRA radio | 0% (40%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | measured | 0.0% |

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
| EDACS control channel | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| MPT 1327 control channel | 0% (100%) | 30% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| P25 control channel | 0% (100%) | 30% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |
| SmartNet control channel | 0% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | 100% (100%) | decoded | 0.0% |

## Weak and rare signals

Whether the search finds a signal at all, before anything is named. Each scene is 10 seconds long, or 3 for the
voices. The level is the power while on air over the noise in the signal's own width.

| Scene | Level: share found |
| --- | --- |
| 0.4 s of a hopping signal | -6 dB: 0%, -4 dB: 0%, -2 dB: 20%, 0 dB: 100%, 2 dB: 100%, 4 dB: 100%, 6 dB: 100%, 8 dB: 100% |
| 12 voices on a floor that slopes by 10 dB | 6 dB: 100%, 9 dB: 100%, 12 dB: 100%, 15 dB: 100% |
| one burst of 0.5 s | -6 dB: 100%, -4 dB: 100%, -2 dB: 100%, 0 dB: 100%, 2 dB: 100%, 4 dB: 100%, 6 dB: 100%, 8 dB: 100% |
| one burst of 0.5 s while the gain drifts by 1 dB | -6 dB: 100%, -4 dB: 100%, -2 dB: 100%, 0 dB: 100%, 2 dB: 100%, 4 dB: 100%, 6 dB: 100%, 8 dB: 100% |
| one burst of 10 ms | -6 dB: 0%, -4 dB: 0%, -2 dB: 0%, 0 dB: 20%, 2 dB: 100%, 4 dB: 100%, 6 dB: 100%, 8 dB: 100% |
| one burst of 3 s | -6 dB: 100%, -4 dB: 100%, -2 dB: 100%, 0 dB: 100%, 2 dB: 100%, 4 dB: 100%, 6 dB: 100%, 8 dB: 100% |
| one burst of 50 ms | -6 dB: 0%, -4 dB: 27%, -2 dB: 100%, 0 dB: 100%, 2 dB: 100%, 4 dB: 100%, 6 dB: 100%, 8 dB: 100% |
| one pulse of 0.1 ms, 200 kHz wide | 9 dB: 0%, 12 dB: 0%, 15 dB: 53%, 18 dB: 100%, 21 dB: 100%, 24 dB: 100% |

60 minutes with nothing in them gave 0 findings.

## Scenes with no signal

144 scenes of noise, combs, pulses and carriers held 741 candidates.
0 got a measured or decoded signal name and 7 a likely one.
