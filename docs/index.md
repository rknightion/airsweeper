---
description: What airsweeper does and where to start.
kind: explanation
reader: operator
---

# airsweeper

airsweeper records a wide stretch of radio spectrum, works out what every signal in it is, and shows the result on a web page.

Recording and analysis are separate. A recorder steps the radio across the spectrum and saves every sample. An analyser takes each recording, finds everything that stands out from the noise, and asks its detectors what each signal is. The page reads the results and changes nothing.

## Where to go

- New here: [getting started](getting-started.md).
- [Which radios work](radios.md), and [every setting](configuration.md).
- [Running it day to day](operations.md): disk space, analysing again, taking samples out.
- [What it can recognise](detectors.md), and [how well](benchmark.md).
- [Law and privacy](law-and-privacy.md). Read this before you listen to anything.

## How sure is a name?

| Word | What it means |
| --- | --- |
| Decoded | Data was read, and its checksum or error-correcting code was right. Noise passes less than once in a million recordings. |
| Measured | The waveform has the timing or structure that defines the type, such as a known sync pattern at the right interval. |
| Likely | The width, the place and the shape fit, but that is not proof. |
| Unknown | Nothing recognised it. |

A type whose name was given wrongly too often in the [benchmark](benchmark.md), or was never measured, is called experimental and never shown as more than "likely".

An unknown signal under 10 dB is listed apart, as "too weak to name", since hardly any detector works at that strength. Unknown signals that look alike are put in one group.
