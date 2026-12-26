---
description: Export analogue and digital voice calls and checked positions from recordings you may use.
kind: guide
reader: operator
---

# Export calls from recordings

Run `listen` only on recordings you have authority to decode. It saves speech, identifiers, times and positions in a private folder. Read [law and privacy](law-and-privacy.md) first.

Install airsweeper on the computer holding the recordings. For digital voice install [dsd-fme](https://github.com/lwvmobile/dsd-fme) with support for per-call WAV files, its event journal and Codec2 for M17. Install [FFmpeg](https://ffmpeg.org/) with the libmp3lame encoder for MP3 or the AAC encoder for AAC. Check the [licences and patent notice](https://github.com/rknightion/airsweeper/blob/main/THIRD_PARTY.md) before installing. These are separate programs on your PATH. The standard container omits them. APRS works without either program.

For Yaesu System Fusion, install `dsd-neo` on PATH to retain short voice
fragments that `dsd-fme` can miss. Both automatic and explicit Fusion replay
prefer this executable, including when a DSD-FME pool is configured. If it
is absent, Fusion uses `dsd-fme`. A failed Neo run stays eligible for retry.

Give the centre frequency in MHz. To include extra recordings, repeat `--in` with a folder, a metadata file or its data file. For example, with invented frequencies and dates, run

```sh
airsweeper listen 440
airsweeper listen 440 440.025 --in archive --in cuts --out channel-audio \
  --from 2026-01-01T00:00:00Z --to 2026-01-01T00:03:00Z --format aac
```

The first command looks in the recordings under `--data` or `AIRSWEEPER_DATA` and writes MP3s under `calls`. The second command also searches two folders and restricts the input interval. Give the UTC offset in both times. The end is exclusive.

## Save analogue transmissions

Choose a mode explicitly, for example `airsweeper listen 440 --mode amateur-fm`.
These modes require FFmpeg alone. To keep each file and its measurements in a
private database, add `--database calls/listen.db`.

| Mode | Channel width | De-emphasis |
| --- | --- | --- |
| `airband-am` | 8 kHz | none |
| `am`, `military-am` | 10 kHz | none |
| `nfm`, `business-fm`, `short-fm` | 12.5 kHz | 300 µs |
| `amateur-fm`, `repeater-fm` | 15 kHz | 300 µs |
| `marine-fm` | 18 kHz | 300 µs |
| `usb`, `lsb` | 3 kHz on the chosen side of the supplied carrier | none |
| `broadcast-fm` | 200 kHz, mono | 50 µs |

Give the suppressed carrier frequency for sideband speech. Broadcast FM needs
100 kHz of usable recording bandwidth on each side of the centre. Squelch tests
20 ms blocks and keeps up to
80 ms either side of each transmission. A transmission must span at least 100 ms.
The reader filters and levels each file and rejects unmodulated carriers. It checks
longer narrow channels for speech. Weak calls and short access tones can be missed.

The call fields include the file start, carrier onset, duration, input level in
dBFS and any recognised `ctcss_hz` or `dcs_code`. DCS has no start marker.
The same repeating bits can describe more than one code and polarity.
`inverted` applies to the selected code. `alternatives` lists the other valid
readings with their own polarity. Sort by `snr_db` to find poor
audio. This estimates signal to noise after demodulation and before de-emphasis,
using a nearby noise band or the opposite sideband. Adjacent signals can lower it.
For long calls the reader reports the strongest qualifying four-second window,
including any access tone found there. It keeps one gain and one file per call.
Memory use stays bounded. Allow scratch space for filtered samples and a mono
WAV, about 1.04 GB per hour of broadcast FM or 173 MB per hour of narrow audio.

## Make a second copy for listening

After an export, you can reduce noise on analogue voice MP3s. For example,
`call.mp3` gains a neighbour called `call.listening.mp3`. The reports, database
and speech recogniser keep using the original. Compare the two if a word
sounds doubtful. Noise reduction can also hide speech.

Install the optional software in a separate environment. Only the fetch step
contacts the model host. It prints the [Ceva DPDFNet2 licence](https://huggingface.co/Ceva-IP/DPDFNet)
(Apache 2.0) and checks the 10.2 MB download against a pinned SHA-256.
The weights stay outside the installation.

```sh
uv venv --python 3.12 .venv-listening
uv pip install --python .venv-listening/bin/python dpdfnet==0.6.0 soundfile==0.14.0
model=models/dpdfnet2_8khz.onnx
airsweeper listen enhance --fetch --model "$model"
airsweeper listen enhance --out calls --model "$model" --python .venv-listening/bin/python
```

For a database export replace `--out calls` with `--database calls/listen.db`.
Run this on your own trusted exports. It checks the model again, reads one
call at a time and limits attenuation to 12 dB. It skips existing copies,
broadcast FM, digital modes and encrypted calls. If you replace an original,
remove its old listening copy before running the command again. For sealed shared
results, use the [private listening-copy directory](web-page.md#browse-a-shared-harvest)
instead of writing beside the originals.

## Keep a digital squelch code without speech

Run `airsweeper listen 440 --mode dcs --database calls/listen.db --save-data`.
This stores signalling alone, even where squelch rejects the audio. Each run
needs four matching 23-bit words out of five and a valid Golay check. The
reader measures the bit rate and frequency offset. A continuous code has no
start marker. Other rotations or the opposite polarity can represent the
same waveform. The row keeps alternative readings alongside the preferred
three-digit octal code. No station identity can be inferred from that code.

## Read DMR voice and data together

Use `airsweeper listen 440 --mode dmr --database calls/listen.db --save-data`
to save MP3s and checked messages from the same channel. The call row
includes the slot, source, destination, colour code and group flag where
available. A checked link can fill gaps in the voice reader’s identifiers
when the slot or both identifiers match and the transmission has one matching
call. Conflicting matches leave the missing fields unknown. Omit `--save-data`
to keep only the call records and audio.

Both `dmr` and `auto` save audio when a recording starts mid-call and no
link control passes its check. A checked encryption indication for the call
takes precedence over a clear link, in either order. It can come from the
service options in a voice header, embedded link or terminator, a privacy
header, or the decoder’s per-call encryption indication. Checked bursts must
match one call on the same channel by time, slot, colour code and available
source and destination identifiers. Embedded indications use the time of
the burst that carried them. The reader allows
120 ms either side of the estimated audio interval. If no call matches or
several do, the indication gets its own metadata row and the audio is kept.
An untimed decoder event needs a known source and destination and one
matching WAV. The reader also checks the event’s slot and colour code
where available.

## Read DMR data without exporting voice

For recordings you may decode, run
`airsweeper listen 440 --mode dmr-data --database calls/listen.db --save-data`.
This mode needs neither a vocoder nor FFmpeg. It timestamps each checked burst
at sync. The reader checks the slot type and CRC before saving control, data
headers and status. Protected blocks, unrecognised manufacturer extensions and unknown
single-block services supply header fields only. A checked packet header
alone gives no assurance about the following data blocks.

The reader follows each slot and colour separately. A complete clear packet
needs a message CRC, plus the serial and CRC of each confirmed block.
Unconfirmed delivery still requires the message CRC. It omits the per-block
serial and CRC-9. The checked blocks stay in `blocks_hex`. Short data can carry text, binary
data or a status code. The reader also recognises IPv4 endpoints, LRRP,
UDT NMEA and single-block LIP positions. A missing or damaged block leaves
the checked header. Tests generate all three coding rates and both delivery
modes. A real replay checked Capacity Plus controls and ARS packets.
The reader also handles selected Tier III and Connect Plus grants, registration,
status, call alerts, radio checks, Hytera XPT activity and UDP text services.
It keeps the network indices in compressed IP headers. Their local mappings
are unknown. An address hash never identifies a radio.

The reader checks four consecutive common announcement channel (CACH)
fragments, their product code and CRC-8 before saving short link control.
These messages span both slots. They identify the network and site for
Connect Plus and Tier III, the site and rest slot for Capacity Plus, or the
free and priority repeaters for Hytera XPT. An incomplete sequence yields
no short link row. Tier III site numbers are the transmitted values before
any local subdivision into registration areas. Adjacent site broadcasts
carry a separate neighbour identity, channel and priorities. Capacity Plus
status lists active groups by logical slot. Linked Capacity Plus wide-area
calls carry a rest slot, group and sending radio. The reader does not tune
to another channel.

The layouts follow [ETSI TS 102 361-1](https://www.etsi.org/deliver/etsi_ts/102300_102399/10236101/02.06.01_60/ts_10236101v020601p.pdf)
and [TS 102 361-4](https://www.etsi.org/deliver/etsi_ts/102300_102399/10236104/01.09.01_60/ts_10236104v010901p.pdf).
For vendor fields see [SDRTrunk’s short link readers](https://github.com/DSheirer/sdrtrunk/tree/master/src/main/java/io/github/dsheirer/module/decode/dmr/message/data/lc/shorty)
and [DSD-FME’s control reader](https://github.com/lwvmobile/dsd-fme/blob/audio_work/src/dmr_csbk.c).

For embedded positions and talker aliases, include the preceding clear call
link control in the cut. The reader validates four embedded signalling words,
the product code and the link control sum. A gap or privacy indication stops
assembly. Tests use generated calls. A slot or party absent from the signalling
is null.

An offline caller can use `listen_dmr.read(iq, rate, "dmr")` on one channel
or cut. It returns rows with offsets in seconds and separate CRC pass and
failure totals. The decoder name and version travel with each row.

## Save paging data

For authorised recordings, use `--mode pocsag` or `--mode flex` with both
`--save-data` and `--database calls/listen.db`. Install multimon-ng separately
with the POCSAG and FLEX_NEXT demodulators. Tests used version 1.6.2.
The reader sends it raw demodulated samples on standard input. It saves private
pages and recipient addresses in SQLite, with no decoder output on the console.

The reader times a POCSAG address word by its exact BCH and parity and a
FLEX frame by its sync and checked cycle and frame number. It pairs repeats
in order. If the match is ambiguous, `time_basis=range` marks the start of
the input and `time_window_s` gives its length. Every clock gets one
continuous stream, even across 30-second
filter blocks. Long inputs need temporary space for two PCM streams (about
320 MB per hour per channel). The reader keeps the
fixed clock and a clock fitted to the signal. It counts checked words once per
rate and window and takes pages from just one clock with BCH evidence. This
check does not guarantee every character. The reader keeps the modulation,
routing and service fields separately from FLEX text.

## Read amateur transmissions

Choose one mode for an authorised recording. For example, run
`airsweeper listen 145.500 --mode cw-fm --database calls/listen.db --out calls --save-data`.
Use the USB dial frequency for weak signals. Their slots need the recording's UTC start.
For fldigi, tune to the centre of the signal. The reader moves it to 1500 Hz in audio.

Width below is the complex channel rate that `listen` requests, in kHz. It includes
space for filtering. A transmitter can occupy much less. Keep the whole signal within
the usable recording. The automatic voice check does not try these modes.

| Mode | Width (kHz) | Program | Check | Stored result |
| --- | ---: | --- | --- | --- |
| `cw`, `cw-fm` | 48 | Built in | Timing only | Morse text, speed and score. FM adds tone and possible calls heard |
| `rtty`, `psk31` | 48 | Built in | Framing or phase only | Text, baud, score and RTTY shift |
| `ft8`, `ft4`, `fst4`, `fst4w`, `msk144` | 48 | WSJT-X `jt9` | Error correction and CRC | Slot, text, signal level, time and frequency offsets, available calls, locator and reports |
| `jt4`, `jt9`, `jt65`, `q65`, `wspr` | 48 | WSJT-X `jt9` or `wsprd` for WSPR | Observation only | Same slot fields, plus Q65 quality or WSPR power and drift when available |
| `js8`, `js8-slow`, `js8-fast`, `js8-turbo`, `js8-ultra` | 48 | Standalone `js8` and Python 3 with JS8Py | Error correction and CRC-12 | Slot, text, nine payload bytes, thread, variant and available parties |
| `packet-300`, `packet-2400`, `packet-2400-j`, `packet-4800` | 48 | Dire Wolf `atest` | AX.25 frame check and addresses | Frame bytes without the check, addresses, path, control, information and rate |
| `packet-19200`, `packet-38400` | 96, 192 respectively | Dire Wolf `atest` | Same packet checks | Same packet fields |
| `ardop` | 48 | `ardopcf` | Reed-Solomon and data CRC | Session, frame type, quality, correction counts, data bytes and printable text |
| `sstv` | 48 | Built in | Mode parity and line sync only | Martin, Scottie, Robot, PD or Wraase mode, start and picture |
| `feldhell` | 48 | Built in | Raster timing only | Strip and column rate |
| `atv-625-am`, `atv-625-fm` | 8000 | Built in | Line and field sync only | Monochrome field preview and line rate |
| `datv-dvbs-125`, `datv-dvbs-250`, `datv-dvbs-333`, `datv-dvbs-500`, `datv-dvbs-1000`, `datv-dvbs-2000` | 250, 500, 666, 1000, 2000, 4000 respectively | `leandvb` and FFmpeg | CRC on both programme tables only | Checked table bytes, programme, streams, packet identifiers and an optional unchecked preview. QPSK rate 1/2 only |

Pictures are private PPM files in the output directory. Keep them with the database.
Each row records the file name, SHA-256 and dimensions. A digest lets you check the
saved file. It cannot tell you whether the picture arrived intact.

### Text without a checksum

All the modes below use a 48 kHz channel and a separate `fldigi-benchmark` executable.
Use a benchmark build of fldigi 4.2.10 with access to an X display. The modem numbers
depend on that release. An ordinary desktop build can lack the file interface.
The reader stores text, profile, printable fraction and signal contrast as observations.
Noise can produce plausible words. Select a mode only when you have evidence for it.

| Family | Mode names |
| --- | --- |
| PSK | `psk125r`, `psk250r`, `psk500r`, `psk1000r`, `psk63`, `psk63f`, `psk125`, `psk250`, `psk500`, `psk1000` |
| QPSK | `qpsk31`, `qpsk63`, `qpsk125`, `qpsk250`, `qpsk500` |
| 8PSK | `8psk125`, `8psk125fl`, `8psk125f`, `8psk250`, `8psk250fl`, `8psk250f`, `8psk500`, `8psk500f`, `8psk1000`, `8psk1000f`, `8psk1200f` |
| CONTESTIA | `contestia-4-125`, `contestia-4-250`, `contestia-4-500`, `contestia-4-1000`, `contestia-4-2000`, `contestia-8-125`, `contestia-8-250`, `contestia-8-500`, `contestia-8-1000`, `contestia-8-2000`, `contestia-16-250`, `contestia-16-500`, `contestia-16-1000`, `contestia-16-2000`, `contestia-32-1000`, `contestia-32-2000`, `contestia-64-500`, `contestia-64-1000`, `contestia-64-2000` |
| OLIVIA | `olivia-4-125`, `olivia-4-250`, `olivia-4-500`, `olivia-4-1000`, `olivia-4-2000`, `olivia-8-125`, `olivia-8-250`, `olivia-8-500`, `olivia-8-1000`, `olivia-8-2000`, `olivia-16-500`, `olivia-16-1000`, `olivia-16-2000`, `olivia-32-1000`, `olivia-32-2000`, `olivia-64-500`, `olivia-64-1000`, `olivia-64-2000` |
| DOMINOEX | `dominoex4`, `dominoex5`, `dominoex8`, `dominoex11`, `dominoex16`, `dominoex22`, `dominoex44`, `dominoex88` |
| MFSK | `mfsk8`, `mfsk16`, `mfsk32`, `mfsk4`, `mfsk11`, `mfsk22`, `mfsk31`, `mfsk64`, `mfsk128`, `mfsk64l`, `mfsk128l` |
| MT63 | `mt63-500s`, `mt63-500l`, `mt63-1000s`, `mt63-1000l`, `mt63-2000s`, `mt63-2000l` |
| THOR | `thor4`, `thor5`, `thor8`, `thor11`, `thor16`, `thor22`, `thor25`, `thor32`, `thor44`, `thor56`, `thor25x4`, `thor50x1`, `thor50x2`, `thor100` |
| THROB | `throb1`, `throb2`, `throb4`, `throbx1`, `throbx2`, `throbx4` |

### What has worked

FM Morse matched earlier text on real recordings. Direct Morse also read recorded
audio. Positive tests for RTTY, PSK31, PSK63, FT8, FST4, Q65, ARDOP, Feld Hell,
625-line AM and 1000 kBd DVB-S used generated signals only. The same applies to
the five packet speeds above, excluding the alternate `packet-2400-j` mapping,
and to SSTV Martin M1, Scottie S1, Robot 36 and PD90. The other profiles lack
a confirmed positive signal test. Starting a modem or parsing a sample output
line alone does not establish reception.

## Reuse the decoder on Linux

For many short transmissions you can avoid loading the same shared libraries for every stretch.
Build the same DSD-FME revision and options you use for the standalone command. Use CMake with
Unix Makefiles and build the `dsd-fme` target first. From an airsweeper checkout, with a C++17
compiler and GNU objcopy installed, give the trusted build directory and a fresh output path.

```sh
just decoder-pool ../dsd-fme/build ../dsd-pool
airsweeper listen 440 --decoder-pool ../dsd-pool --out pooled
```

The build uses the upstream linker command and a copy of its main object. Keep this executable
local. Check the [component terms](https://github.com/rknightion/airsweeper/blob/main/THIRD_PARTY.md)
before building. Each of up to four busy channel threads keeps one parent alive. A fresh child
handles each stretch. Requests that still fail after any automatic retry appear in the normal retry list.
Omit `--decoder-pool` to retry with the standalone decoder. Use separate output folders to compare both runs from scratch.

## What it reads

Use one-channel SigMF with a sample rate, frequency and start time. The reader follows links and accepts plain or zstd-compressed samples in `ci8`, `ci16_le` and `cf32_le`. An index in `listen.sqlite` under the data folder caches folder listings and recording headers. You can remove it between runs. If a narrow recording covers a whole requested interval, the reader prefers it. It takes simultaneous channels from one transform of each block. Allow scratch space for 384 kB per second per selected channel (1.92 MB for broadcast FM) in the largest recording, plus the decoder's temporary files.

The default `--mode auto` checks sync before running a decoder. To restrict the check, choose `dmr`, `dpmr`, `nxdn48`, `nxdn96`, `p25-1`, `p25-2`, `ysf`, `dstar`, `m17`, `x2-tdma` or `aprs`. A short fragment may have too few sync words. For trunked systems you need recordings of the voice channels. A control channel alone cannot supply audio. Phase 2 decoding can also require system parameters unavailable in a voice cut.

## What it saves

- The `encrypted` field in JSON is `true` for encrypted calls, `false` for calls explicitly signalled as clear and `null` when encryption was not stated. CSV leaves the last case blank. Encrypted calls keep their metadata with status `encrypted-skip` and no audio file.
- Other calls get audio, including calls with no encryption information. Their MP3s are eligible for transcription and search as usual. Each file is named with UTC time, frequency in Hz, format, slot, destination, source and a sequence number. A missing slot is shown as `s0`.
- `calls.csv` and `calls.jsonl` list calls, including those skipped for encryption. The level is received power in dB relative to full scale. The code field can hold a colour code, RAN, NAC or CAN. Unknown fields are left empty. Decoders may report zero for an unknown address.
- `positions.jsonl` and `positions.geojson` contain only reports that pass a frame or message check. The reader understands uncompressed APRS, D-PRS, M17 GNSS, YSF GPS, DMR location link control and a subset of LRRP. It ignores unsupported fields and unchecked location logs.

Times use the recording clock and sample offsets. The first onset is estimated from the received envelope to a millisecond. When the format changes without a gap, the two decoders share the samples around the change. The new call is timed from its first recognised sync. When a recording starts during a call, the earliest possible time is the first sample. The dsd-fme journal uses the computer clock and supplies no sample offsets. For successive calls with no detectable gap on one slot, the reader estimates the next start from the preceding audio length. Location reports from decoder logs use the transmission onset. Audio length can differ from time on air if frames were lost.

Temporary channels, logs and WAVs are removed on exit. After a forced kill, the next run in the same output folder clears abandoned scratch. The command checks for required programs before reading any recordings. If the DMR voice decoder times out, whether standalone or pooled, the reader tries once more with the same input in a fresh scratch folder. It discards partial results from the first attempt. This also applies to DMR found in `auto` mode and to harvest voice readers. Other pooled failures are not retried automatically. If a decoder fails or times out after any retry, the reports show `failed` for that stretch without the program's diagnostic text. The command continues and exits with a failure count and a non-zero status. Missing samples, damaged recordings and unreadable headers also get a failed row. Unknown times and frequencies are blank. A broken narrow recording leaves a wider copy available. Repair the input and rerun to replace its failed row.

## Continue an export

The command creates a private output folder. If you supply an existing folder, only its owner may have access. The command leaves its permissions alone.

After each recording, the command saves the audio, updates the reports and writes a private checkpoint in `.listen.jsonl`. Keep it with the reports. It contains the same sensitive information, including positions. Run the same command again to retry failed stretches and skip completed work, including silent channels. You can add frequencies or recordings. Changing the time cut, input file, mode or output format can create a new export of the same call. Use a new folder if you have reports without a checkpoint.

Synthetic tests cover sync for all listed voice modes, output handling and the M17 audio path. The DMR timeout retry is tested with a synthetic channel and a simulated voice reader. The optional FreeDV test exercises the Codec2 modem separately. FreeDV is not yet a listen mode.

## Keep results in a private database

For SQLite, choose a private output folder on a local disk and use MP3. The store keeps call rows and restart checkpoints. Add `--save-data` to keep checked positions and messages. The existing `--data` flag chooses the input data folder. The web page can search this database when you configure conversation search below.

```sh
airsweeper listen 440 --out calls --database calls/listen.db
airsweeper listen 440 --out calls --database calls/listen.db --save-data --mode mpt
airsweeper listen import old-results --database calls/listen.db --save-data
airsweeper listen query --kind calls --mhz 440 --limit 10
airsweeper listen query --protocol mpt --format csv --output frames.csv
airsweeper listen query --kind positions --format geojson --output fixes.geojson
```

Query defaults to JSON lines from `calls/listen.db`. Use `--from` and `--to` for a time range, `--words` for an indexed phrase or `--text` for a substring. Export to a new file. An import reads the named folders and leaves the reports in place. A position needs an explicit passing check, including on import. Older reports without a check need a fresh decode.

The packet modes `mpt` and `telemetry-4fsk` require both storage options. MPT checks the word after each sync and reads its category or channel assignment. When the preceding system word also passes its own check, the row includes the control system code. Aloha and acknowledgement rows include their function and parameters. Where direction is unknown, both request and ahoy interpretations are labelled separately. The telemetry reader saves unstuffed octets after checking the HDLC frame. Neither interprets proprietary applications. Tests use generated signals.

### Writing results from a recording

The harvest and listen writers share SQLite. Use a stable recording UID or the checksum of the complete input. When neither is known the writer includes the resolved input path. This keeps two recordings with matching clocks and sample counts apart. A move without a checksum can create another recording.

Pass the absolute input sample offset in `sample_offset`. For several events at that sample, assign a stable `event_index` to each. Include `decoder`, `decoder_version`, `width_hz`, `level_db` (dBFS) and `snr_db` when known. An observation may include its modulation, symbol rate, deviation, sync, frame layout, duration and group. A later decode replaces the named reader's results over a half-open sample range in the caller's transaction. Observations remain available for replay.

The writer keeps reader fields under `decoded` and copies typed lists to the top level for search. Each member of `parties` has a string `scheme`, `value` and `role`. Keep leading zeros. Use separate schemes for radio and group identifiers. Use the roles `sender`, `receiver`, `group` and `device`. Each member of `measurements` has a unique `name`, a finite numeric `value` and a `unit`. To link a measurement to a particular party, include its `scheme` and `value` in a `party` object. Leave numbers with unknown units in the original fields.

With both `--database` and `--save-data`, use `--mode ax25` for packet radio, including APRS. Centre 300 baud SSB between the two tones. For 1200 baud Bell 202 and 4800 or 9600 baud scrambled direct FSK, tune to the FM carrier. The `il2p` and `fx25` modes also require the inner AX.25 frame check after Reed–Solomon correction. The private store keeps the addresses, path, control, information and frame bytes without the FCS. An IL2P frame without a valid trailer can still count as a detection.

Use `--mode pocsag-512-batch` with the same storage options to recover individual words when a full page is unavailable. Each batch needs at least four uncorrected words with valid BCH and parity, or five if the sync has one error. At least two words must differ. The reader saves their indices and values without guessing missing words.

## Decode a channel in memory

An offline worker can call the same reader with a one-dimensional `complex64` array at 48,000 samples a second, or 240,000 for `broadcast-fm`. Set `cut.start` to the time of the first sample, with its UTC offset. Use a separate cut for each gap. `cut.rate` and `cut.first` describe the original recording. The reader never opens that recording.

```python
from airsweeper.listen import decode_channel

batch = decode_channel(cut, hz, iq, mode="auto", work=stage)
```

This call opts in to private results. Give each job its own private directory with mode `0700`. Use a packet mode explicitly to collect its messages. The batch holds calls, checked positions and messages. Calls have audio files unless encrypted or decoding failed. Their names are relative to `stage`. Move the MP3 files into the private output folder before passing `vars(batch)` to `airsweeper.listen_store.save_batch`. The caller owns publication and cleanup. Audio names are stable by default for database retries. Set `database=False` for the descriptive names used by loose reports. Neither choice writes to SQLite by itself.

For a failed stretch, `batch.retry` holds sample offsets from the start of the channel at its input rate. Pass the same samples with `previous=batch` to retry. Keep earlier successes and replace the failed rows with the new results. Use `upgrade=True` with a previous batch to collect checked data for completed calls without publishing more audio. Tests use generated channels, a simulated voice reader and the SQLite writer.

## Search and play conversations

The private store groups calls after a successful listen, import, harvest or backfill. It uses call identifiers where available, then addressing, channel access and timing. A group without a network reference is an estimate. Grouping does not run the decoders again. An earlier call added later can change a conversation's identifier.

To inspect the groups, write JSON lines to a new private file. To rebuild them or examine and change the pause limits, use:

```sh
airsweeper listen conversations --database calls/listen.db --list --output conversations.jsonl
airsweeper listen conversations --database calls/listen.db --gaps
airsweeper listen conversations --database calls/listen.db --gap dmr=5
```

Pause counts use half-second bins for consecutive calls on the same route, recording and channel. Overlaps and recording boundaries cannot establish silence. Repeat `--gap MODE=SECONDS` to save more limits and regroup. Use `--words PHRASE --output FILE` to find conversations by transcript, or `--play ID --output FILE.mp3` to join the clear clips with FFmpeg. Playback omits duplicate receptions and keeps at most one second of each gap. For a PostgreSQL search copy, use `--dsn-file` to regroup or inspect its separate pause limits.

To enable the browser view, add one store to `[web]` in `config.toml`:

```toml
[web]
conversation_database = "calls/listen.db"
conversation_audio = "calls"
```

Paths are absolute or relative to the data folder. For the search copy, use `conversation_dsn_file` instead of `conversation_database` and install the `search` extra. The connection file must be private. SQLite defaults the audio root to the database directory; PostgreSQL playback requires `conversation_audio`. Only MP3 files inside that root are playable. FFmpeg joins them on request.

Open **Conversations** on the web page. Search by words, UTC time, frequency, type, talk group or radio ID. A matching transcript or checked message returns the whole conversation. The page lists up to 100 related messages per conversation. When a word search matches a message beyond that list but none in it, the page shows a matching excerpt separately. The web server has no login: anyone who can reach it can read this private data and play its audio. Keep it on a private interface. If the store is unavailable, check the paths and regroup it. If audio is unavailable, check the audio root and original files.

## Transcribe calls locally

Transcription reads MP3s from an existing private SQLite store. It excludes calls marked encrypted, but can transcribe calls whose encryption state was not stated. Transcripts can contain sensitive speech and can be wrong. Keep the database private and check the words against the audio.

For a CPU-only English profile, install `airsweeper[speech]` and FFmpeg. Obtain a local Parakeet TDT integer export with `encoder.int8.onnx`, `decoder.int8.onnx`, `joiner.int8.onnx` and `tokens.txt` in one directory. The command does not download the model. Save a private `speech.toml`:

```toml
[speech]
directory = "/opt/speech/parakeet"
version = "v3-int8"
```

```sh
airsweeper listen transcribe --database calls/listen.db --config speech.toml
airsweeper listen transcribe --database calls/listen.db --config speech.toml --watch
```

The first command processes pending calls and exits. The watcher checks every 15 seconds. `--call ID` retries one call and cannot be combined with `--watch`. The CPU profile compares two readings at different speeds and withholds uncertain text and calls over 30 seconds. It records the result, model version and timed segments in `call_transcripts`. After three failed attempts for the same settings, repair the problem and use `--call` to retry. A changed model version permits fresh attempts.

An alternative uses a local OpenAI-compatible transcription server. Set `endpoint`, `model`, `version`, `verifier` and `verifier_version` under `[speech]`. The two model names must differ. The endpoint must be numeric loopback HTTP with a port and path. Both readings must agree before text is accepted. Watching this profile also requires `[gpu]` with a shared `lock` path and `nvidia-smi`; the worker defers when the card has less than 6144 MiB free.

For automatic search readings, use `python`, `directory`, `version` and optional `batch_size` under `[speech]`, plus `[speech.airband]` with `endpoint`, `model` and `version`, and `[gpu]` with `lock`. The default batch size is 24, with a maximum of 32. The separate Python 3.12 GPU environment and pinned dependencies are listed in [the batch worker](https://github.com/rknightion/airsweeper/blob/main/src/airsweeper/cohere_batch.py). Cohere reads every eligible call and the local airband server also reads `airband-am` and `military-am` by default. These readings are not verified. Each model and version has its own row in `automatic_transcripts`; change the version when weights change. Search shows their model names and warns that the text may contain mistakes. Search sync copies these automatic readings; embeddings use messages, not transcripts.

For a verified GPU profile, use `python`, `directory`, `version`, `parakeet` and `verifier_version` under `[speech]`, plus the GPU `lock`. Install the `speech` extra for the CPU verifier. This profile compares two Cohere readings with Parakeet and withholds text unless `minimum` is set above zero and at most one. Measure that threshold on labelled local calls before relying on it. The default batch size is 16, with a maximum of 32, and calls over 30 seconds remain unclear.

After grouping, the worker can label speakers from radio sources. To compare anonymous voices, install a local Sherpa ONNX speaker model and set `model`, `version` and `threshold` in `[speakers]`. The default threshold is `0.55`; allowed values are `0.35` to `1`. A short or ambiguous voice can remain unlabelled. Acoustic vectors are discarded after each conversation. Synthetic tests cover the transcription queue and grouping; model accuracy on your recordings is not guaranteed.

The transcription settings file is separate from the sweep configuration. Choose one profile; settings without a default are required by that profile.

| Setting | Default | Meaning |
| --- | --- | --- |
| `speech.directory` | required | Local model directory for Parakeet or Cohere. |
| `speech.version` | required | Operator-supplied model version. |
| `speech.python` | required for Cohere | Python executable for the GPU worker. |
| `speech.parakeet` | required for verified Cohere | Local Parakeet verifier directory. |
| `speech.verifier_version` | required for verified Cohere or HTTP | Verifier model version. |
| `speech.minimum` | unset | Verified Cohere confidence threshold; unset withholds text. |
| `speech.batch_size` | `16` verified, `24` automatic | Cohere batch size, from 1 to 32. |
| `speech.endpoint` | required for HTTP | Local transcription endpoint. |
| `speech.model` | required for HTTP | First model name. |
| `speech.verifier` | required for HTTP | Independent verifier model name. |
| `speech.airband.endpoint` | required for automatic | Local airband transcription endpoint. |
| `speech.airband.model` | required for automatic | Airband model name. |
| `speech.airband.version` | required for automatic | Airband model version. |
| `speech.airband.protocols` | `["airband-am", "military-am"]` | Protocols sent to the airband model. |
| `gpu.lock` | unset | Shared lock path; required for Cohere and the HTTP watcher. |
| `speakers.model` | `""` | Optional local speaker model path. |
| `speakers.version` | `"1"` | Speaker model version. |
| `speakers.threshold` | `0.55` | Minimum anonymous speaker match score. |

## Search a private copy

Install the optional `search` extra. The database needs PostgreSQL with pg_search, PostGIS and vector. Give the writer a private `radio` schema and permission to create temporary tables. Keep that schema out of the web application's search path. The login file contains one libpq connection string. Restrict it and the settings file to the account running the command.

```sh
airsweeper listen sync --dsn-file writer.dsn --database calls/listen.db
airsweeper listen embed --dsn-file writer.dsn --settings embedding.json
```

The first command reads a snapshot of a version 2 SQLite store. Repeat `--database` to add another store. Use the same local paths on each pass. Replacing a store at its path removes events which have disappeared from every source. Moving the source database creates a second import source. The MP3 paths refer to the recorder's disk. Audio stays there.

The second command estimates the number of distinct texts, tokens and cost without sending text. It needs only PostgreSQL and a settings file. Here is a local example with an illustrative price per million input tokens.

```json
{
  "address": "http://localhost:8080/v1",
  "model": "example",
  "dimensions": 1024,
  "headers": {},
  "encoding": "cl100k_base",
  "tokens_per_day": 100000,
  "price_per_million": "0.10"
}
```

Only use `--execute` if you intend to send the selected text to that server. The command appends `/embeddings` to the address. It sends no metadata with the text. It selects checked, clear messages and skips position reports. A conservative English filter excludes digits, codes, routing marks and most abbreviations. It misses some prose and cannot guarantee anonymity. Use an approved endpoint. The command reserves tokens against a shared UTC daily cap before each request. A failed request can consume the reservation. Distinct texts share a vector within one model and dimension. The similarity index covers 1024 dimensions.

For a service, add `--loop 300` to either command to wait five minutes between passes. Include the `otel` extra for optional job telemetry. Preload the chosen tokenizer in the image with the same writable `TIKTOKEN_CACHE_DIR` at build and run time. Mount the login and settings files at run time. Neither command needs a radio. The embedding service needs no access to recordings or the SQLite folder.

### Short-range data

Use `airsweeper listen 868.300 --mode e9ca --save-data --database private.db --out private`.
The mode selects a channel rate. A narrow voice cut cannot replace a wider packet recording.
Use `--mode` with one of the following names.

* Packet formats include `e9ca`, `fhss-23000`, `cc-76800`, `paired-fsk`, `paired-2400`, `si443x` and `v23-kermit`.
* Meter formats include `mbus-2400`, `mbus-n-b`, `wmbus`, `wize-ld1200` and `zigbee-subghz`.
* Home and sensor formats include `ramses2`, `zwave`, `x3d`, `toyota-tpms`, `telemetry-crc8`, `sensor-rtl433` and `eurochron`. The external rtl_433 program supplies X3D, Toyota, sensor-rtl433 and Eurochron. Eurochron lacks a checksum and goes into observations.
* Radio profiles include `lora`, `meshtastic` and `meshcore`. Check the scope of the integrity result on each row. A valid header alone cannot verify a payload. With a passing PHY CRC-16, the reader returns clear LoRa APRS text or public Meshtastic and LoRaWAN data headers. The Meshtastic application port is inside the protected body. LoRaWAN exposes the low 16 bits of the counter and an optional port. Its MIC is unchecked. Other bodies stay private.

For an already centred complex64 array, pass its actual sample rate as `channel_rate` to `decode_channel`. Device modes default to their rate in `listen_devices.DEVICES`. The original recording rate determines absolute sample offsets.

Use `cc-50000` for coherent 50 kbaud packets with a passing CRC. The `repeated-ppm`, `fsk-30000` and `fsk-2504` modes retain framing observations only. The command writes them to the SQLite observations table and excludes them from checked messages.


### Times from external readers

rtl_433 gives a relative packet time. The reader subtracts its leading pad and
adds the channel offset. M17 data uses the sample of the checked setup frame.
For dsd-fme the first call follows RF onset or the first sync after a long
carrier. A unique checked DMR link header takes precedence (`time_basis=link`).
Without one, later WAVs in a slot use elapsed audio. Their `time_basis=elapsed`
is an estimate within the transmission from `onset_utc` for `time_window_s`,
since audio can omit pauses. An untimed encryption indication that cannot be
matched to one call gets a separate metadata row with `time_basis=range`.
Its time marks the transmission window start, not a call onset, and
`time_window_s` gives the window length. Audio whose encryption state is
unknown is kept. Checked DSD positions use matching native frames or a
transmission range. Tests of this attribution use synthetic input and decoder
stand-ins. FreeDV has a Codec2 loopback test only in this tree.

## Voice synthesis on Linux

Use a trusted DSD-FME Unix Makefiles build linked to shared mbelib, a local
mbelib-neo installation with headers and a static archive, GNU binutils and
the C and C++ compilers. Check the third-party terms before building. From
this checkout, choose a new output directory.

```sh
just decoder-neo ../dsd-fme/build ../mbelib-neo/install ../voice-tools
export PATH="$PWD/../voice-tools:$PATH"
```

This builds two separate programs. The default standalone reader selects
`dsd-fme-neo` for AMBE and IMBE when installed. It keeps FME's demodulation,
channel correction, call handling and per-slot WAV output. Only the speech
synthesis changes. For a warm reader pass the new `dsd-pool` explicitly to
`--decoder-pool`. A previously built pool keeps its own decoder.
`AIRSWEEPER_VOCODER=legacy` selects original mbelib in either new program.
Start a fresh process after changing it. Without the new build the existing
`dsd-fme` command still works. Fusion still prefers standalone `dsd-neo`
to retain short fragments. M17 uses Codec2.

Builds tested with FME d2b36f9 and mbelib-neo 9366601. Keep both source
revisions fixed when comparing results. The build copies and renames Neo's
symbols to isolate its incompatible data structures. A fixed random seed
makes replay repeatable within the same build and input order.

### Replay from an MP3

The new reader stores corrected speech bits with the audio in a private
ID3v2.4 frame. It holds no IQ, channel parity or soft decisions. Keep the
original MP3 because retagging or transcoding can strip private frames.
The existing audio and database formats still work without the tag.
The old standalone FME binary does not supply these records. Fusion uses
the Neo payload log only when all frames match the WAV lengths. The
call row keeps unknown privacy as unknown. Its MP3 carries the frames too.
If encryption is signalled, the call loses its audio and frames together.

Use `airsweeper.listen.frames.read(path)` to iterate in playback order.
Each record gives the speech rate (2450, 2400 or 4400), first retained
sample relative to call start at 8 kHz, samples to skip and keep within
the decoded 160 samples, C0 and total correction counts, and bits packed
most significant first. AMBE uses the first 49 bits and IMBE uses all 88.
A join can split a frame between segments. Decode each whole frame, then
take `pcm[frame.skip:frame.skip + frame.length]`. Playback times do not
identify gaps where the receiver never produced a frame. Decoder history
before the cut is unavailable, so a new rendering can differ at the start.

On disk the owner is `airsweeper/mbe/1`. Each run starts with a big-endian
one-byte codec (1 for 2450, 2 for 2400, 3 for 4400), two-byte initial skip
and four-byte retained sample count. Each 20 ms record has two error bytes
and seven or eleven parameter bytes. The extra space per hour is 1.62 MB
for AMBE or 2.34 MB for IMBE, plus seven bytes per run and one tag header.
Private staging WAVs carry the same runs in an `asvf` RIFF chunk until
the harvest has joined and checked the whole call.
