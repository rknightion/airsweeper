---
description: Disk space, analysing again, taking samples out, and what to do when something fails.
kind: guide
reader: operator
---

# Running it day to day

In Docker, put `docker compose run --rm airsweeper` in front of each command here instead of `airsweeper`. To write files to your computer, add a folder, as in `docker compose run --rm -v "$PWD/out:/out" --user "$(id -u)" airsweeper …`.

## What is in the data folder

| Path | Holds |
| --- | --- |
| `recordings/` | the samples, as SigMF, compressed with zstd |
| `spectra/` | the spectrum of each recording, for the page |
| `catalogue.db` | the results, in SQLite |
| `config.toml` | your settings |

To back up the results alone, copy `catalogue.db` and `config.toml` while airsweeper is stopped.

## Analyse again

After an update, ask for old recordings to be analysed with the new detectors:

```sh
airsweeper reanalyse --low 430 --high 440     # only these frequencies, in MHz
airsweeper reanalyse --type lora              # only recordings where this was heard
airsweeper reanalyse --names                  # only decide on names again; takes seconds
```

The page says how each signal was found and what its name rests on. For results from an older version, `--names` fills in the second; the first needs the whole analysis again.

A running airsweeper does the work. If none runs, start `airsweeper analyse --once`.

## Take a signal out

```sh
airsweeper cut --low 433.8 --high 434.0 --out /out
```

This writes that piece of spectrum from every recording that covers it, as SigMF, for use in programs such as inspectrum or GNU Radio. The page of a signal has a button for the same thing. The file also lists the signals found there, with how each was found and named.

## Is a slice really quiet?

```sh
airsweeper quiet --low 430 --high 440
```

This averages all recordings of each slice and says what they hold. Where nothing was found, it gives the levels above which it would have been: "nothing found above these levels". It never says "empty", and you should not use it to choose recordings to delete. Averaging helps with steady signals only. A short burst under the level given, or one that came while nobody was recording, leaves no trace. The page of a recording says the same about its slice. The levels are in dB over the noise in the width given, and hold for places without a stronger signal.

The command also lists signals that were perhaps made in the receiver or by electronics close to it. They lie at the same distance from the tuned centre in several slices, or at multiples of one frequency. The list on the page marks them, and "Show: Perhaps made in or near the receiver" lists only them. This needs at least four slices from one radio and is a strong hint, not proof: a signal that happens to lie at such a place is marked too. A signal whose type was measured or decoded is never marked, unless that type is itself interference, such as a bare carrier.

## Import recordings

```sh
airsweeper import /path/to/folder
```

Any SigMF recording with one channel and one capture works. Only the frequency, rate, time and format are taken over: an author's name or a position in the file is not copied.

## Free the disk

```sh
airsweeper remove --before 2026-06-01
```

This deletes samples and keeps their results. It says how much it will delete, and asks first.

## Ask who might use a frequency

The UK pack comes with a cut-down copy of Ofcom's licence register. A signal's page lists licence holders whose entry matches its frequency and type, nearest first when you have set a location. A match is a possibility, not proof. To get the current register:

```sh
airsweeper fetch-register
```

## When something fails

- **Recordings, "failed".** The page says why. A recording that takes too long or too much memory fails alone; the others go on. Raise `time_factor` or `memory_mb` and run `reanalyse`.
- **Detectors that failed.** A recording's page names them. A detector that crashes is never counted as "nothing heard".
- **"This host name is not allowed".** Add the name to `hosts` under `[web]`. The page only answers to names that it knows, so that a web site you visit cannot read it through your browser.
- **Everything looks weak, or "overload" is everywhere.** See [gain](radios.md#gain).

The page has no login. Keep it inside your own network.
