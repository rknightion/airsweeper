# airsweeper

airsweeper sweeps a wide stretch of radio spectrum with one or more software-defined radios. It keeps the samples, works out what each signal is, and shows the result on a web page that it serves itself.

![The spectrum page of the built-in demo, with named signals listed under a chart](docs/images/spectrum.png)

- **It names what it hears.** About 75 kinds of signal, from airband voice, DMR and TETRA to ships' AIS, pagers, weather balloons, LoRa, digital radio and mobile networks, and the interference that your own electronics make.
- **It says how sure it is.** *Decoded* means that a checksum was right. *Measured* means that the waveform has the structure that defines the type. *Likely* means that it only fits. The rest is *unknown*, and stays easy to look into.
- **It keeps every sample.** When a detector gets better, analyse the old recordings again. Nothing has to be received twice.
- **It works without a radio.** The demo invents a small world of signals and analyses it for real.

The pictures show invented signals and calls, as does everything else in this repository.

## What you get

Every signal has its own page, with what its name rests on and a waterfall.

![The page of a DMR signal, with its facts above a waterfall](docs/images/signal.png)

Calls that you export can be searched and played, with transcripts and messages.

![The conversations view, with a list of calls beside the transcript and messages of one](docs/images/conversations.png)

A personal collection keeps examples of each kind of signal over time.

![The signal collection, with a small spectrogram for each entry](docs/images/collection.png)

[See every view](docs/web-page.md).

For authorised recordings, [export digital voice calls and checked positions](docs/listen.md) with the separate `airsweeper listen` command.

## Try it, without a radio

You need [Docker](https://docs.docker.com/get-started/get-docker/).

```sh
docker run --rm -p 127.0.0.1:8080:8080 ghcr.io/rknightion/airsweeper:latest demo
```

This takes a few minutes. When it says so, open <http://localhost:8080>. Press Ctrl+C to stop. The container and its results are then gone.

## Use your radio

On a fresh data volume, save `country = "uk"` so `plan` and `up` use the same country pack. The `printf` command replaces any existing `/data/config.toml` in the volume. To keep other settings, edit your config file and follow [Choose the settings](docs/getting-started.md#choose-the-settings) instead.

```sh
curl -O https://raw.githubusercontent.com/rknightion/airsweeper/main/compose.yml
docker compose run --rm airsweeper doctor
printf '%s\n' 'country = "uk"' | docker compose run --rm --no-deps -T --entrypoint sh airsweeper -c 'cat > /data/config.toml'
docker compose run --rm airsweeper plan
```

`doctor` says which radios it can see. `plan` estimates the time and disk space without recording. Choosing a country pack does not narrow the default sweep. Check the estimates before starting:

```sh
docker compose up -d
```

[Getting started](docs/getting-started.md) explains each step and what to do if no radio is found.

| Radio | State |
| --- | --- |
| Airspy R2, Airspy Mini | written against the real driver library; not yet run with a radio by this version |
| RTL-SDR sticks | written against the real program; not yet run with a radio |
| Recordings from anything else | any [SigMF](https://sigmf.org) recording can be imported |

## What it needs

About 4 GB of memory while it analyses. A first pass from 24 MHz to 1.7 GHz with an Airspy takes about 50 minutes and 30 to 60 GB. airsweeper always leaves some of the disk free, 20 GB unless you change it.

## Before you switch it on

In the United Kingdom it is an offence to tell others what was in a message that was not meant for you, or who sent it. Other countries have their own rules. That is why airsweeper stores types, counts and measurements, and **not** what messages say, unless you turn that on. Read [Law and privacy](docs/law-and-privacy.md).

## How good is it?

Every detector is measured with generated signals at several strengths, in noise and among interference, and CI repeats a short form of that for every change. See the [benchmark](docs/benchmark.md) and [what each detector was tested against](docs/detectors.md). A few have also been run on real recordings, and the table says which.

## More

- [Getting started](docs/getting-started.md)
- [Radios](docs/radios.md) and [settings](docs/configuration.md)
- [Running it day to day](docs/operations.md)
- [Add a detector](docs/adding-a-detector.md) and [add a country](docs/country-packs.md)
- [Optional traces, metrics and logs](docs/telemetry.md)
- [How it is built](docs/designs/architecture.md)

## Licence

MIT. The container image also holds other programs with their own licences, listed in [THIRD_PARTY.md](THIRD_PARTY.md). The UK pack contains information from Ofcom's Wireless Telegraphy Register under the Open Government Licence v3.0.
