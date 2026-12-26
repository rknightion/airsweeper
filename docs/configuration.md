---
description: Every setting in config.toml, with its default.
kind: reference
reader: operator
---

# Settings

Settings are read from `config.toml` in the data folder. Optional tables can be omitted. A name that airsweeper does not know is an error, so a spelling mistake does not go unnoticed.

```toml
country = "generic"        # or a country pack, such as "uk"
bandplan = ""              # optional band plan file

[storage]
reserve_gb = 20            # always left free on the disk
limit_gb = 0               # most that recordings may take; 0 is no limit
lossless = false           # true keeps 16-bit samples where 8 bits would do
delete_oldest = false      # true deletes the oldest analysed samples when room runs out
collection = ""            # optional private collection folder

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
conversation_copies = ""   # optional private copies for a shared harvest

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

The following settings use the table names shown above. There is no default location or radio table. Without a `pass` table the two default passes run. `latitude` and `longitude`, `label` and `driver`, and `name` are required when their respective tables are present.

| Setting | Default | Meaning |
| --- | --- | --- |
| `country` | `generic` | Country pack. |
| `bandplan` | `""` | Local band plan file, relative to the data folder unless absolute. See [band plans](country-packs.md). |
| `storage.reserve_gb` | `20` | Disk space kept free. |
| `storage.limit_gb` | `0` | Recording limit in GB; zero means no limit. |
| `storage.lossless` | `false` | Keep 16-bit samples. |
| `storage.delete_oldest` | `false` | Delete oldest analysed samples to make room. |
| `storage.collection` | `""` | Private collection folder, relative to the configuration file. See [the collection guide](operations.md#keep-a-personal-signal-collection). |
| `analysis.memory_mb` | `2048` | Memory limit for one recording's analysis. |
| `analysis.time_factor` | `10.0` | Time limit as a multiple of recording length. |
| `web.listen` | `127.0.0.1` | Page listen address. |
| `web.port` | `8080` | Page port. |
| `web.hosts` | `[]` | Additional host names accepted by the page. |
| `web.share_samples` | `false` | Allow browsers to download samples. |
| `web.conversation_database` | `""` | SQLite store for conversation search. |
| `web.conversation_dsn_file` | `""` | PostgreSQL connection file for conversation search. Choose this or `web.conversation_database`. |
| `web.conversation_audio` | `""` | Directory containing conversation MP3s. See [conversation search](listen.md#search-and-play-conversations). |
| `web.conversation_copies` | `""` | Private directory for [shared listening copies](web-page.md#browse-a-shared-harvest), absolute or relative to the data folder. |
| `content.store_for` | `[]` | Types whose messages may be stored. |
| `location.latitude` | required | Latitude used to sort the licence register. |
| `location.longitude` | required | Longitude used to sort the licence register. |
| `radio.label` | required | Radio label. |
| `radio.driver` | required | Radio driver. |
| `radio.serial` | `""` | Radio serial. |
| `radio.rate_hz` | `0` | Sample rate; zero selects the radio's best rate. |
| `radio.gain` | `"auto"` | Automatic or numeric gain. |
| `radio.low_hz` | `0` | Lower frequency limit; zero uses the radio limit. |
| `radio.high_hz` | `0` | Upper frequency limit; zero uses the radio limit. |
| `pass.name` | required | Pass name. |
| `pass.ranges_mhz` | `[]` | Frequency ranges. |
| `pass.seconds` | `10.0` | Seconds per slice. |
| `pass.visits` | `1` | Number of visits. |
| `pass.gain` | `""` | Empty uses the radio gain; otherwise automatic or numeric gain. |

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
