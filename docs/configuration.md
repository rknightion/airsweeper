---
description: Every setting in config.toml, with its default.
kind: reference
reader: operator
---

# Settings

Settings are read from `config.toml` in the data folder. Everything has a default. A name that airsweeper does not know is an error, so a spelling mistake does not go unnoticed.

```toml
country = "generic"        # or a country pack, such as "uk"

[storage]
reserve_gb = 20            # always left free on the disk
limit_gb = 0               # most that recordings may take; 0 is no limit
lossless = false           # true keeps 16-bit samples where 8 bits would do
delete_oldest = false      # true deletes the oldest analysed samples when room runs out

[analysis]
memory_mb = 2048           # most that the analysis of one recording may use
time_factor = 10.0         # a recording may take this many times its own length

[web]
listen = "127.0.0.1"       # the container sets this to every address
port = 8080
hosts = []                 # host names, besides IP addresses, that the page answers to
share_samples = false      # true lets the page hand out pieces of recordings
conversation_database = "" # call database for the Conversations view, see "The web page"
conversation_dsn_file = "" # or a file with a PostgreSQL connection string, not both
conversation_audio = ""    # folder of the MP3 files, if not beside the database

[content]
store_for = []             # types whose messages are stored: read "Law and privacy" first

[location]                 # optional: sorts possible users of a channel by distance
latitude = 0.0
longitude = 0.0

[[radio]]                  # optional: see "Radios"
label = "roof"             # letters, digits and hyphens
driver = "airspy"          # or "rtlsdr", "synthetic"
serial = ""
rate_hz = 0                # 0 is the best rate of the radio
gain = "auto"              # or a number
low_hz = 0                 # 0 is the limit of the radio
high_hz = 0

[[pass]]                   # without any, two passes over everything: 10 s, then 60 s
name = "evening"
ranges_mhz = [[118, 137], [430, 440]]
seconds = 30               # on each slice
visits = 1                 # how often to go round
gain = "auto"              # leave out to use the setting of the radio
```

When the disk reaches its limit, recording pauses. Nothing is deleted unless `delete_oldest` is on.

**Downloads from the page.** By default only a browser on the same computer can download a piece of a recording. In a container, airsweeper cannot tell your browser from another computer, so it refuses every download there. Set `share_samples = true` if only you can reach the port, as with the `compose.yml` that comes with airsweeper, or use `airsweeper cut`.

**8-bit samples.** Where the noise is high enough that 8 bits lose nothing that matters, a recording is stored in 8 bits, at less than half the size. The scale is stored with it. Set `lossless = true` to keep all 16 bits.

**Location.** It stays in this file. It is used on your own computer to sort the licence register, and is never sent anywhere or written into a recording.

## Environment

| Variable | Meaning |
| --- | --- |
| `AIRSWEEPER_DATA` | the data folder. The container uses `/data` |
| `AIRSWEEPER_LISTEN` | the address of the page, instead of `listen` |

`--data`, `--config` and `--country` on the command line win over both.
