---
description: From nothing to the web page in Docker, with or without a radio.
kind: guide
reader: operator
---

# Getting started

You need a computer with [Docker](https://docs.docker.com/get-started/get-docker/). USB radios need Docker on Linux: Docker Desktop on a Mac or on Windows does not pass USB devices to containers. The demo works everywhere.

## Try the demo

```sh
docker run --rm -p 127.0.0.1:8080:8080 ghcr.io/rknightion/airsweeper:latest demo
```

The demo makes 19 short recordings with about 50 invented signals, analyses them as if they came from a radio, and lists what it found. It takes a few minutes. When it prints `the page is at`, open <http://localhost:8080>.

On the page:

- Drag across the chart to look closer. Click a signal in the list to see it.
- A signal's own page shows a waterfall, its measurements, and what each detector said.
- **Unknown** groups the signals that nothing recognised. The demo has one made-up system, heard twice, so that there is something to see.
- **What it knows** lists every type, and the ones it knows of but cannot name yet.

Press Ctrl+C to stop. `--rm` removes the container with its results.

## Set up for a radio

Make a folder for the settings and fetch the Compose file:

```sh
mkdir airsweeper && cd airsweeper
curl -O https://raw.githubusercontent.com/rknightion/airsweeper/main/compose.yml
```

Plug the radio in, then ask what airsweeper sees:

```sh
docker compose run --rm airsweeper doctor
```

It lists each radio, says whether a program is missing, and measures the disk.

### If no radio is found

The container runs as an ordinary user, so the computer has to allow ordinary users to open the radio.

1. Check that the computer itself sees it: `lsusb`. An RTL-SDR shows as `0bda:2838`, an Airspy as `1d50:60a1`.
2. Install the rules that allow access. On Debian and Ubuntu: `sudo apt install rtl-sdr airspy`. Then unplug the radio and plug it in again.
3. Those rules may allow only a group, often `plugdev`. Find its number with `getent group plugdev` and add it to `compose.yml` under `airsweeper:`, with your own number:

   ```yaml
       group_add: ["46"]
   ```

4. An RTL-SDR that Linux has taken for a television receiver says that it is busy. Run `sudo modprobe -r dvb_usb_rtl28xxu`.

## See what a sweep needs

```sh
docker compose run --rm airsweeper plan --country uk
```

This records nothing. It prints the number of slices, the time, the disk space and the memory. `--country uk` selects the bundled UK pack for this command only. To use the same pack when you start the sweep, set `country` in `config.toml` as shown below. If there is no pack for your country, use the default or [choose a local band plan](country-packs.md).

With nothing set, a sweep covers everything the radio reaches in two passes: 10 seconds on each slice, then a minute on each.

| | Airspy R2 | RTL-SDR |
| --- | --- | --- |
| First pass | 50 minutes, 27 to 60 GB | 3.3 hours, 38 GB |
| Both passes | 4.7 hours, 190 to 420 GB | 19 hours, 260 GB |

These come from `plan`, not from a stopwatch. To begin with less, name a range in the settings.

## Choose the settings

Settings live in `config.toml` in the data volume. Write the file on your computer:

```toml
country = "uk"

[[pass]]
name = "airband"
ranges_mhz = [[118, 137]]
seconds = 30
```

Copy it into the data volume. This replaces any existing `/data/config.toml`, so include any settings you want to keep. `plan` without `--country` and `docker compose up -d` both read the saved file.

```sh
docker compose run --rm --no-deps -T --entrypoint sh airsweeper -c 'cat > /data/config.toml' < config.toml
docker compose run --rm airsweeper plan
```

[Every setting](configuration.md) has a default.

## Sweep

```sh
docker compose up -d
docker compose logs -f
```

Open <http://localhost:8080>. Results show up as each recording is analysed. After the last pass the page stays up. To sweep again, use another name for the pass: a finished pass is not repeated.

The page has no login, so only this computer can open it. To open it from the rest of your home network, change `127.0.0.1:8080:8080` to `8080:8080` in `compose.yml`. Never put it on the internet.

## Update, stop and remove

```sh
docker compose pull && docker compose up -d   # update
docker compose down                           # stop, and keep the recordings
docker compose down --volumes                 # stop, and delete every recording and result
```
