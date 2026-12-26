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

Keep a backup before upgrading if you may need to go back. Requests to the web page
can read a version 3 catalogue without changing it. The first writable open, including
`airsweeper web` at startup, upgrades it to version 4 by adding an index without changing
any rows. Versions that support only schema version 3 or earlier refuse to open the
upgraded catalogue for writing. Use the backup if you need to run an older writer.

## Analyse again

After an update, ask for old recordings to be analysed with the new detectors:

```sh
airsweeper reanalyse --low 430 --high 440     # only these frequencies, in MHz
airsweeper reanalyse --type lora              # only recordings where this was heard
airsweeper reanalyse --names                  # only decide on names again; takes seconds
```

The page says how each signal was found and what its name rests on. For results from an older version, `--names` fills in the second; the first needs the whole analysis again.

A running airsweeper does the work. If none runs, start `airsweeper analyse --once`.
Signals and unknown groups are rebuilt at startup, when analysis becomes idle and at intervals while it is busy. New results can take a short time to appear on the page after a recording is analysed.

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

## Check known channels

Use `airsweeper harvest` when you already know which detectors to try at which
frequencies. Supply SigMF metadata files or folders in priority order. The example
below uses an invented centre frequency and a channel width in Hz.

```sh
airsweeper harvest --data results --channel 200031000:15000:pocsag captures
```

Repeat the channel option to share a recording pass. Use channel detector names,
not signal types. Only complete passbands inside the recording's usable width run.
Plain files and zstd streams are read in place. Rates must be whole kS/s up to
50 MS/s. Each worker accepts up to 64 MS/s of combined channel output.
The worker opens the input once and shares the FFT across readers. Give each
frequency and decoder a single width. Use a new private output folder
(mode 0700) for the shared listen and harvest database.

Each worker has 25 minutes to complete a window or observer block and an hour
from submission to return a recording. Set `--worker-timeout SECONDS` to
change the total time for unusually long captures. A missed deadline stops
only that worker and fails the run after the others finish.
Workers also have 15 seconds to exit after
the last result. Repeat the command with the same output folder to retry
unfinished recordings. The writer keeps already committed results.
For DMR voice decoder timeouts, see [what listen saves](listen.md#what-it-saves).

Add `--checkpoint` to keep completed voice batches, including PCM for calls
in progress, and independent packet batches under `.unfinished` in the
private output directory. A restart reads the input again, rebuilds the
channel bank and stateful histories, and reuses matching batches. An
unindexed compressed source can require a full prefix read. The writer
removes the restart files after committing the recording. Keep this
directory private, including during an interruption.

The parent writes counts, active slots, idle times and the most recent
error class to `progress.json`. The optional Linux service wrapper
`airsweeper.harvest.service.control` takes an output folder, a unique user
unit name, an action, the launch command and its settings. Use `start`
once and `status` to inspect progress. Use `pause` to freeze the whole
control group, including input copies. Frozen time does not count towards
worker deadlines. Use `stop` to release workers or `resume` to thaw or
restart. Restore the original settings and reader code before resuming
after a change. The wrapper records their digest in `launch.json` and
refuses to mix builds.

Start each survey with an empty data folder. The harvest checks the
database format and requested reader builds before recording a run.
An older database or a different build of the same reader requires
a fresh output folder. Repeating the command cannot override this check.
Use `backfill` to upgrade selected windows in a compatible interval index.
A partial upgrade can leave other windows on the old build. Keep those
generations separate when exporting a complete survey.

The `harvest` view in `results/harvest.db` has a row per recording, passband,
detector and minute from the start of the recording. The strongest reported type
and its certainty describe the evidence. Narrow detectors read a minute at
a time. If narrow channels together exceed 1 MS/s the bank uses overlapping
four-second windows for them too. Faster channels use overlapping four-second windows through 250 kS/s
and two seconds above that. Their summary
keeps the largest count from any one window for that type. A zero can mean
the detector supplies no count. Frames spanning a minute boundary or longer
than the overlap can be missed. The default keeps summaries only.

### Reader selection

The command requires an explicit channel plan. It runs the requested
readers on covered windows, subject to service restrictions, amateur
admission and the optional signal gate. It adds no
readers by default. A frequency alone cannot distinguish a voice call,
a control channel and a packet burst. Repeat `--channel` to request all
applicable readers in the same pass. A voice reader alone can miss data.

| Input | Readers to request |
| --- | --- |
| Unclassified | `observe` for measurements and interval offsets |
| Analogue speech | Prefix `listen-` to `am`, `airband-am`, `military-am`, `nfm`, `marine-fm`, `amateur-fm`, `repeater-fm`, `business-fm`, `short-fm`, `usb` or `lsb` |
| Digital speech | Prefix `listen-` to `auto`, `dmr`, `dpmr`, `nxdn48`, `nxdn96`, `p25-1`, `p25-2`, `ysf`, `dstar`, `m17` or `x2-tdma` |
| Digital signalling | `packet-dmr` for DMR data and counts. For the remaining signalling modes use the list below. |
| Paging, squelch and packet radio | `packet-pocsag`, `packet-flex`, `packet-pocsag-512-batch`, `packet-dcs`, `packet-ax25`, `packet-il2p`, `packet-fx25`, `listen-aprs` |
| Narrow data | `mpt`, `telemetry-4fsk`, `packet-v23-kermit` |
| Short-range and telemetry | Prefix `packet-` to `fhss-23000`, `e9ca`, `si443x`, `paired-fsk`, `paired-2400`, `cc-50000`, `cc-76800`, `telemetry-crc8`, `toyota-tpms`, `sensor-rtl433` or `eurochron` |
| Metering and home devices | Prefix `packet-` to `mbus-2400`, `mbus-n-b`, `wmbus`, `wize-ld1200`, `zigbee-subghz`, `zwave`, `ramses2` or `x3d` |
| Chirps and mesh | `packet-lora`, `packet-meshtastic`, `packet-meshcore` |
| Pulse measurements | `packet-repeated-ppm`, `packet-fsk-30000`, `packet-fsk-2504` |
| Navigation measurements | `packet-dme` needs at least 2 MS/s. Use `packet-nav-ident` for identifiers. |

Use the canonical names `ysf`, `p25-1`, `p25-2` and `x2-tdma` for
the listen aliases `fusion`, `p25`, `p25p2` and `x2`. These are the same
readers. The harvest excludes broadcast FM audio by design. Use
`broadcast-fm` for metadata and declare known protected services below.

### Amateur slots and pictures

With the amateur listen family installed, prefix its mode with `listen-`.
For example, use `--retain --channel 145662500:15000:listen-cw-fm`. The
default reason is `band-plan`. It selects only listed mode and frequency
pairs. You can add a fourth field to the channel option for amateur modes.
For example, `144144000:15000:listen-psk63:rsid` means an independent
Reed-Solomon identifier has already identified PSK63 on that channel.

Use `detector` only for an independent detection of that mode on the
requested channel, or `checked-frame` for a previous checked message in
a checked mode. These are assertions from the channel planner. Use
`manual` for a targeted trial inside a supported amateur band. Neither
manual selection nor a band-plan entry suffices for fldigi text. Only
`detector` or `rsid` can enable it. The native Morse reader looks for
keying first. RTTY and PSK31 require their own framing or phase evidence.
The harvest rejects unchecked text if the reader also produces text from
a frequency-shifted copy. It never stores the control output.

The work settings and accepted events include `admission_reason`.
The `amateur_rejections` table records counts by channel, reader, minute,
source, reason and refusal. A rejected interval has state `rejected`.
An `empty` interval ran the reader without a result. A rejected attempt
cannot erase an earlier accepted message.

Use the USB dial frequency for WSJT-X modes. A channel of up to 25 kHz
can read complete UTC slots across decoder boundaries. SSTV takes up to
296 seconds of following samples to finish a picture whose header starts
in the window. Each job releases the extra samples after processing them.
Replay uses only contiguous intervals of the same capture. A missing
interval can truncate a slot or picture.

The reader receives its registered sample rate. Allow at least 48 and
96 kHz for 19,200 and 38,400 baud packet channels respectively. DVB-S
needs at least 1.35 times the symbol rate in usable bandwidth. Use the
available 8 MHz for 625-line television. These wide channels use short
windows. JS8 uses the UTC period of its selected speed.

Packet radio and ARDOP readers timestamp frame ends. The 300 baud
reader can inspect the previous 70 seconds, other packet rates and
ARDOP the previous 20 seconds. Each gets one more second for decoder
output. Only the interval containing the end owns the result. Replay
stops at gaps and leaves adjacent results in place.

For LoRa and Sigfox packets, the interval containing the onset owns the result.
The reader can use samples from later cuts to finish a packet. A saved-cut
replay uses adjacent cuts as context without replacing their results. A gap
can leave a packet incomplete.

Explicit and automatic voice readers decode once per minute with one second
of context on either side when available. Busy banks share this read across
their four-second intervals. Above 128 MiB of pending channel samples the
worker uses unlinked temporary files in its staging directory.
Each interval contributes only the PCM
samples inside it. Adjacent audio with the same channel, format, slot and
call identity stays open until silence or the end of the input. The writer
encodes one MP3 and records the first sample. A continuous carrier splits
every 30 minutes and `previous_part_sample` links each part to its predecessor.
If the worker stops mid-call, a fresh claim replays the unfinished recording.
Backfill follows calls that start in the selected interval until silence,
a gap, the part limit or the end of the recording. It leaves other starts
outside that interval alone. A shorter retry cannot truncate a stored
call at the same start. A failed final encode affects only its reader.
An encrypted call keeps its metadata without audio. A missing encryption
flag does not suppress audio or trigger a second pass. The interval
index lets you replay from the original. The harvest withholds new sample
caches on overlapping channels during the affected minutes. Use
`--read-from original` to revisit an indexed window from its parent.

An unverified result is an observation. A picture from SSTV, Feld Hell,
analogue television or a checked digital television message is listed under `decoded.file` and `decoded.sha256`. A table check does not verify video.
The PPM file lives in the private audio folder. It is published after the same passband
checks as a call.

### Private output and replay

Use `--retain` only for recordings you have permission to decode and keep.
The offline database can contain checked messages, readings, positions
and references to MP3 files under `audio/`. The default with `--retain`
keeps an interval index for replay and writes no IQ. Never publish the folder.
A detector which only supplies a count cannot recover the original fields.
Its evidence describes a window. The dedicated `mpt` and `telemetry-4fsk`
readers give checked frames. Use `listen-auto` for digital calls or specify a
listen mode such as `listen-dmr` or `listen-aprs`. These readers use the same
tuning and store on every band. Voice needs the external tools described
under listen. Encrypted calls yield no audio.

With the corresponding listen modules installed, use `listen-fusion-data`,
`listen-tetra-bsch`, `listen-dstar-data`, `listen-m17-data`, `listen-p25-data`,
`listen-smartnet`, `listen-edacs`, `listen-dpmr-data` or `listen-nxdn-data`
to check signalling on the same channel as voice. The signalling reader
uses the shared 48 kS/s input and can return messages and positions without
starting the audio encoder. Include the voice reader separately for calls.

For short-range packets choose `packet-` followed by a mode from an installed
reader's `MODES`, for example `packet-cc-50000` or `packet-wmbus`. The
`packet-repeated-ppm`, `packet-fsk-30000` and `packet-fsk-2504` readers
supply measurements without a check. Find them under observations. A
LoRa header check covers the physical header alone.

Use `observe` where the reader is unknown. For offline access without
the original, request a cache by reader name or detected type. Repeat
`--cache-type` for more choices. Supply a positive `--cache-mb` limit
for all published pairs in this data folder, in decimal MB. Each worker
may also stage one temporary pair. Windows beyond the limit keep their
index entries and remain eligible for backfill from a recording or slice.
To cache observer windows and later try a pager reader on them, run

```sh
airsweeper harvest --data results --retain --gate --cache-type observe --cache-mb 50 --channel 200031000:15000:observe capture.sigmf-meta
airsweeper harvest --data results --retain --from-cache --channel 200031000:15000:pocsag capture.sigmf-meta
```

Use `packet-pocsag`, `packet-flex` and `packet-dmr` when the checked packet
readers are installed. They report separate counts in `packet_checks`.
For paging these are BCH words, for DMR they are CRC checks on data.
Read `frames` for recovered messages and filter `from_cache` to zero for
the original capture or one for replay. A reader can supply an address or frame time. Otherwise pages share the
receiver window time. The event key uses stable page fields and an
ordinal for identical events at the same sample. The
`pocsag` and `flex` detectors have different acceptance rules.

Short E9CA and hopping FSK packets use 100 kS/s, and telemetry with
CRC-8 uses 150 kS/s. One-second detection intervals keep a loud neighbour
from setting the threshold for an entire cut. Their overlap is 100 ms for
E9CA and 200 ms for the others. Repeated checks on the same bytes within
a millisecond count once in retained output.

For `packet-sensor-rtl433`, matching checked reports at the same sample with the
same decoded fields are counted once across neighbouring overlapping cuts of
the same request. Reports without decoded fields cannot be matched this way.

The analogue modes use the listen reader at 48 kS/s. A recording of
analogue audio is a measurement. It does not prove a digital protocol.
Use the `broadcast-fm` detector for broadcast metadata. When the selected
detectors identify broadcast FM, DAB or a public mobile signal, the harvest
keeps metadata alone and skips audio and IQ retention for that passband
and window. Other tunings in the same recording remain eligible. Unknown
bursts still need an explicit tuning or an `observe` request.

A prior scan can mark a passband with `metadata-wfm`, `metadata-rds`,
`metadata-dab`, `metadata-gsm`, `metadata-umts`, `metadata-lte` or
`metadata-nr`. The resulting observations are labelled as declared.
A service classification covers overlapping passbands in that recording
even if a narrow reader finished first. The worker holds files privately
until the pass finishes, then publishes only eligible results. The
restriction persists when later runs add readers. Replacing a recording invalidates
its old interval index and replay checkpoints in the same transaction
as its first successful replacement. A failed write leaves the previous
index usable.

The second command accepts the original metadata path even after the source
is offline. The path, frequency and width must match. Only retained intervals
are searched. This operation has its own `replays` checkpoint. It cannot
mark a full pass complete. Keep the original files for new frequencies,
missed windows and wider readers. The `intervals` table records the parent, tuning, window and
stored-stream SHA-256. Optional compressed SigMF pairs live under
`intervals/`. At 50 kS/s a minute of complex 16-bit
samples takes 12 MB before compression. Each pair carries its scale and
an index of one-second zstd frames. The reader uses the same quantised
samples on the first pass and later replays. A checksum failure leaves
earlier results intact.

Unresolved observations have a recording and original sample offset, tuning,
width, duration, level and a group based on tuning and measured levels.
Where possible the reader adds modulation, deviation, symbol rate, sync
and layout. Missing measurements stay null. Energy onsets have a five
millisecond resolution. Window times are explicitly marked. A group is a
search aid and does not identify a transmitter.

### Backfill selected events

Use the same private data folder as the original harvest. Preview the work
before adding `--apply`. The preview counts matching events, distinct
outstanding cuts, unavailable rows, recorded seconds and bytes. The time
estimate uses previous measured throughput for that reader build, or real
time for the first pass. Supply `--speed` to override the estimate.

```sh
airsweeper backfill --data results --kind signal --frequency-hz 200031000 --reader pocsag
airsweeper backfill --data results --kind signal --frequency-hz 200031000 --reader pocsag --apply
```

Combine `--decoder`, `--version` (the previous build digest), `--protocol`,
`--kind` (signal, call, frame or message), `--group`, `--frequency-hz` and
`--from` or `--to` with offset-aware ISO times. The lower bound includes
the event time. The upper bound excludes it. Each matching row selects
the original analysis window, including acquisition context. This may
also recover neighbouring events. New or updated readers replace their
own results within those windows. The queries exclude metadata-only rows.
A signal outside the requested channels still needs a fresh harvest.

A recording path can be reused. Selection checks each event's capture
identity against the interval index before checking replay history. The
search replica stores the first 128 bits of that identity. A stale event
reports `original no longer available` and leaves the new recording alone.
A matching slice can still supply samples after the original is offline.

When a navigation or DME reader declares `HISTORY_SECONDS`, replay first
feeds it the preceding contiguous indexed windows up to that limit.
A gap or capture boundary starts a fresh history. These windows count
towards the estimated time and bytes. They cannot replace earlier results
or mark earlier intervals complete. Missing required files leave the
affected selection unavailable.

The default tries an optional cached pair, then a covering version 3 SigMF slice
under `--slices DIRECTORY` if given, then the source if no matching slice is found.
Use `--read-from cache`, `--read-from slice` or `--read-from original` to require
one. The source must have at least the indexed cut's sample rate and any higher
minimum required by the selected reader. `packet-dme` and `gen2-query` require
2 MS/s; `dvbt-tps` requires the original recording's rate. For satellite
readers, the minimum is 64000 samples/s for `packet-sat-telemetry`, 96000 for
`packet-orbcomm` and `packet-inmarsat-c`, 160000 for `packet-iridium` and
240000 for `packet-lrpt`. An insufficient cache is skipped in automatic mode.
If the required source is unavailable or too slow, the interval remains
unavailable and can be retried with a suitable source.

A slice must match the parent, sample clock, time origin and complete passband.
Filtering a wider slice can move individual detections by a few samples. Unindexed
zstd needs the preceding stream, so its byte estimate allows the whole file.
Keep the local `intervals` index even when copying the IQ elsewhere.
For new index entries the slice must carry the same parent SHA-256, source
rate, centre and start, with the whole requested width in the flat passband.
Original reads compare the file and metadata stamps before and after decoding.
A changed original records a `ChangedInput` failure. Re-harvest the changed
recording or supply a matching slice to replay the old selection. Missing
intervals produce a non-zero exit and a count. A run with `--apply` still
saves the available ones. A retry skips successful cuts, including empty
ones. The `interval_work` table distinguishes found, empty and skipped
windows by source sample range, decoder and build. No row means no
completed attempt. `replay_times` supplies the next estimate.
If one source is damaged, other selected jobs still run. The command
returns a non-zero status. Read `backfill_failures` for the affected
intervals, error types and attempt counts. A successful retry clears
its entries without repeating successful jobs.

For a search replica use `--source postgresql` with psycopg 3 installed.
Use libpq settings or `--dsn-file` with an owner-only settings file.
The connection reads the radio schema in a read-only transaction. The
local harvest database still supplies sample ranges and receives all
writes. Resynchronise the replica after a successful run.

Run the same command after an interruption. The `work` table records each
attempt's state. A changed input or detector version makes its checks due again.
Adding a channel leaves the previous results in place. Use a separate data folder
for independent experiments.

By default every window runs. The optional energy gate tests the mean and the
peak over short steps. It marks a quiet minute as skipped, distinct from a detector
that ran and found nothing. The audit percentage selects a repeatable sample of
quiet channel minutes for a full check. The `sampled` column identifies these.
Silence in a gated run cannot justify discarding a recording.

## Move a shared harvest to another release

Use the new installation for all the commands below. Keep the exact same plan
file, dedicated PostgreSQL replica and results mount. Only the release changes.
Keep both releases, the old queue, immutable results, frozen legacy database
and browser seed until you no longer need a way back. This procedure moves
one original queue to one successor. It does not chain moves or transfer clip
stores. Do not use the ordinary loader or the single-plan browser export for a
moved queue.

### Check the two releases

Run on a machine that can see the original files under their plan paths.
A missing original counts as unavailable, even if a worker could fetch it.
Make a private inventory for each release. Use the `airsweeper` package
directory from the pinned old image or checkout and the installed new package.
The command reads the old files without importing or executing them.
Supply the exact release strings from the node settings. Supply verified
versions for the runtime, numerical libraries, native tools, external data,
hooks and settings from provisioning. The inventory cannot infer a deployed
binary from a source checkout. This example shows the shape of a tools file:

```json
{"runtime":{"python":"example","libraries":"example","settings":"example"},"readers":{"observe":{},"listen-am":{"ffmpeg":"example"},"packet-sensor-rtl433":{"rtl_433":"example"}}}
```

An empty reader object asserts that it needs no external tools. It cannot
waive a known dependency. For example, the tyre, Toyota, Eurochron, X3D and
sensor readers all need an `rtl_433` version. For digital voice give the
actual DSD binary name and version alongside `ffmpeg`. Omit a reader if you
cannot establish its dependencies. Unknown evidence means rerun, not
compatibility. The planner checks module and data hashes as well as the
stored reader build, work, intervals and arithmetic. Unclassified changes
can therefore invalidate more than one reader. A frozen legacy recording
has no individual seal and is never reported as proved compatible.

```sh
umask 077
python -m airsweeper.harvest.move inventory OLD_RELEASE OLD_PACKAGE OLD_TOOLS.json > old.json
python -m airsweeper.harvest.move inventory NEW_RELEASE NEW_PACKAGE NEW_TOOLS.json > new.json
python -m airsweeper.harvest.move dry-run NEW_NODE.json old.json new.json --rerun observe --ordinal 1
```

Repeat `--rerun READER` and `--ordinal N` to force selected work. Ordinals
restrict explicit choices, not the checks on other recordings. To retain
an uncertain reader, including a known policy or tool change, name it with
`--keep READER 'reason for retaining this result between the two releases'`.
It is recorded as `kept, not proved`. A forced rerun wins. Supply
`--legacy PATH` to the frozen database for a queue with legacy rows.

Check each reason and the dependency list. Overlapping passbands can share
protection decisions. The preview includes those extra readers and counts
estimated fetch bytes and processing seconds once per recording needing work.
Unknown estimates are counted separately. No queue is created by the preview.

### Stage and accept

Stop scheduled loads and feed exports. Drain all old workers and wait for
them to exit. Resolve held reservations first. Keep old binaries stopped:
they do not know about the new loader guard. Run `stage` with the same
arguments as `dry-run`. Add `--expand` only after checking the extra readers.
The command rechecks the sources. If a finished recording has disappeared,
all its previous results remain in use. An unfinished recording with no
original and no result needs its input restored before staging.

Rejecting a loaded result leaves that attempt visible until its replacement
loads. If stage reports a replica mismatch, finish and load the replacement
on the old queue, drain again and repeat the preview. Do not clear the
replica source or the old loaded mark by hand.

```sh
python -m airsweeper.harvest.cluster OLD_NODE.json drain --all
python -m airsweeper.harvest.move stage NEW_NODE.json old.json new.json --rerun observe --ordinal 1 --expand
python -m airsweeper.harvest.cluster NEW_NODE.json resume --all
python -m airsweeper.harvest.cluster NEW_NODE.json run
python -m airsweeper.harvest.cluster NEW_NODE.json status
python -m airsweeper.harvest.move accept NEW_NODE.json
```

Stage needs permission to create tables and an index in `radio`. It adds
`harvest_move` for the release evidence and phase, `harvest_selection` for
frozen source references and decisions, and `harvest_winner` for the reader
index. It installs a separate paused queue in the existing job and control
tables. Give supervisors read access to the move and selection tables.
The operator needs read and write access to the new tables and the usual
loader rights. No old job or seal is rewritten.

Run a supervisor on each new worker. Check for errors before accepting.
Pass the same `--legacy PATH` to `accept` and `revert` when needed.
Acceptance and reversion commit bounded batches of whole recordings.
Calls, messages, the reader index, loaded marks and conversation membership
switch together. A new reader with no rows still replaces the old reader.
A failed batch keeps its old view. Earlier batches can already have committed.
Fix the cause and repeat `accept`, or revert directly. Do not export until
the switch completes.

### Publish or go back

Use the [shared browser prerequisites](web-page.md#browse-a-shared-harvest).
For the index command give the export account read access to `harvest_move`
(columns `plan`, `previous`, `phase`), `harvest_selection` (`plan`, `ordinal`,
`prior_legacy`, `prior_digest`, `prior_artifact`, `decision`) and all columns
of `harvest_winner`. Keep the index private. Use a frozen seed, never the
current output. Keep `PAGE.db` outside `ROOT`. Put the frozen database at
`LEGACY/harvest.db` beside its
`audio` directory under `ROOT`. With no legacy recordings use an empty
browser seed and an empty legacy directory.

```sh
python -m airsweeper.harvest.move index NEW_NODE.json > index.json
python -m airsweeper.listen_shared index.json PAGE.db ROOT LEGACY --seed SEED.db
```

The feed rebuilds privately and renames the complete snapshot. It keeps the
previous page on failure. PostgreSQL and the browser switch separately.
To abandon a staged, failed or accepted move, drain the new workers, wait for
them to exit and run the following command. It needs no original samples.

```sh
python -m airsweeper.harvest.move revert NEW_NODE.json
```

Repeat the index and feed commands with the same new settings to publish the
old view. Resume the old release and its schedules only after reverting.
Before staging, a dry run needs no rollback.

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

## Keep a personal signal collection

Choose a private folder outside the recordings directory. Relative paths start beside the configuration file.
Add the setting to the existing storage section.

```toml
[storage]
collection = "my-signals"
```

Run these commands from the folder containing your configuration, or pass
`--config FILE` before the command name.

```sh
python -m airsweeper.web.collection build
python -m airsweeper.web.collection legacy OLD_FOLDER
python -m airsweeper.web.collection note ENTRY "Heard again in the evening"
python -m airsweeper.web.collection rename ENTRY "New name"
python -m airsweeper.web.collection pin ENTRY EXAMPLE
python -m airsweeper.web.collection merge OLD_ENTRY KEEP_ENTRY
python -m airsweeper.web.collection export NEW_BACKUP_FOLDER
```

Open `my-signals/site/index.html` locally. Each page gives the entry and example identifiers.
The site includes downloadable samples and may contain speech. Keep it private.
A merge keeps the destination name if both names were corrected, combines notes and keeps the old link.
Use `unpin` to put an automatically generated example back into selection.
Imports preserve pinned clips and media you added yourself. If a stronger identification
excludes a format or limits it to metadata, those clips stay in the private database
and its backups. The next build removes them from the site. The same rule hides
sound for encrypted calls. A weaker identification cannot undo the stronger one.

The legacy importer reads the original static index and its media together.
Imported examples start pinned. Excluded formats leave an explanation at the old address.
Use `restore BACKUP_FOLDER` with a configuration pointing at a new, absent collection folder.
Restore checks the SHA-256 digest before copying. Use only your own trusted backups.
Keep the database even if you discard the generated site. Run `build` to recreate the pages.

### Add new finds

After each sweep or harvest, run the build again with any combination of trusted local inputs.

```sh
python -m airsweeper.web.collection build --survey catalogue.db --sensitive weak --listen calls/listen.db
```

The survey includes weak burst and periodic searches. The optional sensitive scan directory holds JSON files with
a UTC `start`, an optional SigMF `recording` and a `finds` array. Each find gives `f` in MHz and can give
`type`, `certainty`, `method`, `count`, `best_db`, `width_khz`, `burst_ms`, `offset_s` and a SigMF `clip`.
Only use inputs you trust. They can point to local files. Use `--audio DIRECTORY` for relocated call MP3s.

An entry groups a type in a broad frequency band. Unidentified signals use width and burst length.
A sighting counts once per source event, even after another build. A survey observation and a decoded
packet can describe the same transmission. The total counts observations across sources.
Legacy snapshots have their own identifiers. Merge matching entries by hand when the old names differ.

Three automatic examples compete by signal strength, or duration for calls without a level.
Pins are extra. New channel cuts cover up to two seconds and 192,000 complex samples.
A full cut takes at most 768 kB before plots, burst detail and sound. Imported files and call MP3s retain
their original size. Allow space for both the collection and the offline site.

The plots show time from left to right. Download both SigMF files with matching names to open a cut.
AM and FM previews show what demodulation sounds like. Digital calls use available decoded audio.
The collection skips ACARS, VDL2, ADS-B, Mode S and AIS. Broadcast FM, DAB and mobile networks
keep metadata only. Encrypted calls have no sound. The rules depend on the identification supplied by the source.
