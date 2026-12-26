---
kind: design
reader: contributor
design_status: built
---

# airsweeper: architecture

This page records the design of airsweeper. It is updated in the same change when the build departs from it.

*   **Author:** Rob Knight
*   **Status:** Approved by a non-interactive EGM pass (a panel of fresh-context design reviewers) on 22 December 2026
*   **Date:** 2026-12-22

--------------------------------------------------------------------------------

## Offline voice export

`listen` is an explicit offline operation outside the recorder, examiner, catalogue and web page.
It indexes SigMF headers, streams a shared overlap-save channel bank and uses the voice detectors'
sync readers to choose a process. The process interface in `listen/decoder.py` declares IQ or FM
and a rate, builds an argument list and reads call files and checked reports from a private folder.
By default it starts a decoder per stretch. The optional Linux pool keeps a loaded parent per
busy channel thread. It passes the same arguments and a private directory descriptor over a Unix
socket. Each forked child starts with clean decoder state. Both paths use the same output parser.
A DMR decoder that times out gets one fresh attempt on either path, as described in
[what listen saves](../listen.md#what-it-saves).
The adapter reports sample offsets on the 48 kHz channel clock. The exporter dates these from SigMF
capture times and recorded gaps. Neither the catalogue nor a detector fact receives the exports.
`listen.decode_channel` accepts a contiguous array at that same rate, except for mono
broadcast FM at 240 kHz. Explicit analogue modes use the same bank and call writer.
They run squelch, demodulation and tone measurements in process. The command passes a memory
map. An offline worker can pass samples straight from a channel bank. Both get the same batch of
calls, checked positions, messages and retry offsets. The caller publishes audio before saving the batch.
With SQLite output selected, listen_store writes a separate private WAL database in short batches.
Only an explicit data export stores messages and fixes. The web server opens it only when configured for conversation search.
The same store accepts harvest rows from any band inside the queue writer's transaction.
An observation keeps the recording path, absolute sample offset and available measurements even
after a reader recognises it. This allows another reader to replay that interval. A successful
pass can replace the results of its decoder on one frequency and half-open sample interval.
Failed and superseded passes leave the last committed data alone. A repeated event is identified
by the original recording, sample, tuning, protocol and slot or frame. A reader gives simultaneous
items a stable event index. Imports without sample offsets retain their original UTC identity.

### Conversations

A successful `listen`, `listen import`, harvest or backfill rebuilds conversations before releasing
the writer. Resuming an interrupted run also picks up earlier committed batches. Search sync
updates membership in its import transaction. An unchanged sync can skip an up-to-date index.
To regroup without decoding, run `airsweeper listen conversations --database PATH` locally or
`airsweeper listen conversations --dsn-file FILE` for the search copy.
The first event key names the conversation. Earlier events added later can change that key. Membership points to local call
rows and cascades on deletion. No reader runs during grouping.

Use `--list --output FILE` with the SQLite command for ordered JSON lines with the original
times, channels, speakers, copy links and gaps. With the transcription reader installed,
`--words PHRASE --output FILE` returns all parts when one accepted transcript contains the phrase.
The search copy exposes `conversation_parts`. For a word hit in `document`, match its event ID to
`conversation_members.call` and select every part with that conversation ID in ordinal order.
Grouping itself transfers no text.

Use `--play ID --output FILE.mp3` with the SQLite command to join available clear MP3s with
FFmpeg. Playback keeps at most a second of each gap. The command leaves the originals in place.
A copy needs a different receiver, matching channel and speaker evidence, close endpoints and
substantial overlap. Prefer an audio file, then better signal to noise, level and duration.

The rule in `src/airsweeper/listen_conversations.py` uses a system and call reference first.
A group or a private pair can change channel only with a known system. Slots, access codes and
tones partition every match. DCS readings must agree on the complete set of equivalent
code and polarity pairs. Unclassified destinations stay separate. Without a network reference,
the result is an estimate. The gap limits are provisional and run from the previous end.
A control message on the same frequency alone cannot supply a missing identity.

Each rebuild counts positive pauses before applying the limits. Counts cover consecutive
transmissions on the same route, recording and channel. Overlaps and recording boundaries
cannot establish silence. Use `airsweeper listen conversations --database PATH --gaps`
to inspect half-second bins by mode and reason. Each upper bound is inclusive. A null bound
counts gaps above one minute. Rebuilding replaces the histogram so retries do not inflate it.
Once there are enough short exchanges and long pauses to distinguish them, use
`--gap dmr=5` (an example in seconds) in place of `--gaps` to save a limit and regroup.
Repeat the option for more modes. The search copy keeps its own settings, so repeat with
`--dsn-file FILE` in place of `--database PATH` there.

### Browser snapshots

An append-only harvest commits each recording with its calls. The optional
[page feed](../web-page.md#browse-a-growing-call-store) takes a recording ID high water
mark and closes each bounded read before sleeping, decoding audio or writing locally.
It walks the frequency and time index only over call windows. Observations stay in the
source. A single writer stages the previous snapshot, appends new recordings, refreshes
transcripts and regroups locally when calls may have changed. An atomic rename publishes
the closed file. Requests already reading the old file can finish on that version.
Start a fresh snapshot if recordings are replaced or decoded again.

For a shared harvest the [shared feed](../web-page.md#browse-a-shared-harvest)
takes accepted attempts from the job ledger. A sealed folder can survive a lost lease,
so directory order cannot select the winner. Recording and message IDs are local to
each result. The feed assigns new IDs and keeps the original event keys unique.
A separate transcript source joins the staged calls by those keys without changing
which result supplies the audio. It groups across recording boundaries locally.
Optional listening copies live outside the sealed results and follow the accepted
original's path, not a call ID or a bare filename. The player and listings check
this private directory on demand, without republishing the snapshot. If either
media mount is absent, search still works from the published snapshot.

The shared publisher records how much of its last accepted list is published
and how much is still waiting. These counts do not describe the full harvest
plan. They move with the snapshot, so a failed run leaves the last good state
visible. Conversations checks this metadata without opening the job ledger or
repeating a search. Only changed results prompt a refresh; listening continues
until the user chooses to refresh.

The optional [Messages snapshot](../web-page.md#messages) has a separate publication
step and file. The publisher reads completed harvest runs or the same accepted shared
sources as the call feed. It joins positions before leaving the source and checks the
reader, frame, protocol and integrity check together. Only selected numeric values and
picture references cross that boundary. Rebuilding and replacing this file atomically
keeps private reports out of the call snapshot and avoids changing the reader builds.
The page opens no harvest database for Messages. Pictures need a separate private mount.

### Listening in the browser

Set `conversation_database` under `[web]` to the private SQLite file, or set
`conversation_dsn_file` to a private connection file for ParadeDB with the search extra
installed. Paths are absolute or relative to the data folder. Set `conversation_audio` to
the directory containing the original MP3 files. It defaults to the database directory for
SQLite and is required for playback with ParadeDB. Keep the default loopback address.
The server has no login and anyone who can reach it can read the enabled store.

Open Conversations in `airsweeper web`. All filters apply to the same transmission.
From includes its UTC start and Until excludes it. A phrase in a transcript or a checked
message returns the whole conversation. Messages must fall within a transmission on the
same recording and frequency, with matching slots when known. The page shows the first
100 messages. SQLite shows local transcripts when available. The private search copy receives
automatic transcripts during sync. Grouping does not copy transcripts.
The player joins clear clips on demand with FFmpeg and omits duplicate receptions.

## Sigfox uplink

The offline `sigfox` mode takes a 250 kHz channel centred on 868.13 MHz.
A bank of 25 Hz bins locates narrow carriers across the 192 kHz uplink band.
The reader checks the [uplink frame](https://github.com/Jeija/renard-spec/blob/master/tex/uplink.tex)
at 100 baud, reversing the code of the second and third copies before CRC-16.
Each connected ridge of equal maxima counts once. If more than 128 in-band
peaks remain, the reader warns even for an empty result and marks every
checked frame in that window with `candidate_limit_reached`.
It saves the header and carrier offset. Simultaneous carriers use the offset
as the event index. The check detects radio errors and leaves the MAC unverified.

## Local speech transcription

### Automatic transcripts for search

Point the transcription service at the harvest SQLite database. It reads completed clear
MP3s through the same calls table as an offline listen run. The harvest continues while
the listener works. Run the command below once to catch up, or use the watcher for new
calls. The following profile chooses Cohere for all calls and also asks a local ATC
server for the listed airband protocols. It loads no verifier.

```toml
[speech]
python = "/opt/speech/runtime/bin/python"
directory = "/opt/speech/cohere"
version = "local-revision"
batch_size = 24

[speech.airband]
endpoint = "http://127.0.0.1:9000/v1/audio/transcriptions"
model = "atc"
version = "local-revision"
protocols = ["airband-am", "military-am"]

[gpu]
lock = "/opt/speech/batch.lock"
```

Use the pinned GPU interpreter described below and expose the device to the service.
A worker loads Cohere for one batch, processes up to six clips at once and exits before
the GPU lock is released. The automatic watcher queues behind other GPU users so
it gets a turn even when the card is continuously busy. A one-off command defers
immediately on contention. Longer calls use successive 28 second pieces. The ATC server
takes one MP3 per request. The watcher starts no further requests in a turn after
15 seconds or one configured batch. The server operator controls its lifetime.

Each call, model and version has its own row in `automatic_transcripts`. Change the
version when replacing weights or changing a model's settings. A new version adds a
reading. Earlier readings stay searchable until the recording is replaced. A failure
uses the same three-attempt policy as the verified profiles, separately for each model.
Empty readings have no searchable text. No-speech detection and verification in the
other profiles do not apply here.

The local conversation page and command use `automatic_document` to show one entry per
call. Airband readings appear first, then general readings. Within each group the latest
run appears first. Each text carries its model and version. The warning “automatic, may
contain mistakes” applies to all of them. The optional private search sync copies this
combined automatic text to one transcript document per call, so either reading can match
without duplicating the call. Earlier verified-only readings stay local. Embeddings still
use messages only.

Quality is a model score, not a probability that the text is right. For Cohere it is
the lowest generated token probability, or zero for an incomplete span. For ATC use
the lower of the geometric mean token probability and one minus the no-speech probability.
Keep the lowest segment score. Empty results and missing scores have no quality value.
Do not compare raw scores across models.

### Verified profiles

Run `airsweeper listen transcribe --database calls/listen.db --config speech.toml`.
Add `--call 42` to process only row 42 of `calls`. Use FFmpeg and a local OpenAI-compatible
transcription server that accepts MP3 and returns verbose JSON with timed segments.

```toml
[speech]
endpoint = "http://127.0.0.1:9000/v1/audio/transcriptions"
model = "general"
version = "1"
verifier = "second"
verifier_version = "1"
```

Use two distinct model names and change their versions when replacing weights. The client
accepts only numeric loopback HTTP addresses with an explicit port. It ignores proxies and
refuses redirects. Keep both models local and disable request and response logging.

In the verified profiles each clear MP3 gets one row in `call_transcripts`. The reader checks the rhythm, frequency
content and level changes before sending speech to either model. It also checks each segment.
It withholds text on weak scores, stock replies or disagreement about the language or words.
The trust score is the minimum of the geometric mean token probability and the complement
of the no-speech probability across both models' segments. It cannot prove a word is correct.
Segment times are seconds from the start of the MP3.

The `transcript_document` view exposes accepted text locally. The search copy and embedding
job do not read this view. A `no_speech` or `speech_not_understood` row has no text.
These results count as complete too. Each call commits separately. Rerun after an error to
resume. Changing either model version replaces each result on success.

The queue tries each failed call once per pass, up to three automatic attempts for the
same recording and model settings. The local `transcript_failures` table records the count
and a reason without any response body. A failed call does not block later calls. Use
`--call` to retry it explicitly after a repair. New audio or a model version change
allows fresh attempts. Success clears the failure. Missing models and configuration
errors stop the command. An older watcher skips calls handled by a newer run.

### Continuous transcription

Use the user unit in `deploy/airsweeper-transcribe.service` with the paths of your private
database, installed executable and settings. It checks every 15 seconds. Restart it after
changing settings. The unit has no visible CUDA devices. For an external speech server
set its own memory limit too. Add a `[gpu]` section with `lock` set to the path shared by
all batch jobs on a single NVIDIA card. The watcher requires this for HTTP. It takes the
lock for one call and defers work if another job holds it or less than 6 GiB is free.

For a CPU-only service install `sherpa-onnx` in the same environment and use this configuration
instead. The directory holds the local Parakeet TDT integer export with the encoder, decoder
and joiner named `encoder.int8.onnx`, `decoder.int8.onnx` and `joiner.int8.onnx`, plus its
token list. No model is downloaded by the service.

```toml
[speech]
directory = "/opt/speech/parakeet"
version = "v3-int8"

[speakers]
model = "/opt/speech/wespeaker.onnx"
version = "1"
threshold = 0.55
```

This profile assumes English. For speech of up to 30 seconds it compares a first reading with
a second at a slightly different speed. The lowest token probability in either reading sets
the trust score. Longer speech and uncertain readings stay without text. The MP3 is unchanged.
Only aggregate counts and timings go to job telemetry. Set the usual OTLP environment variables
and install the telemetry extra to export them.

When conversation membership exists, the worker numbers speakers in transmission order
within each conversation. It uses the source radio first. For analogue or anonymous calls
the optional WeSpeaker model needs Sherpa ONNX metadata. One transmission is treated as
one turn. A short or ambiguous voice can stay unlabelled. The worker discards the acoustic
vectors at the end of the conversation. The local `transcript_speakers` table records the
label, method, speaker profile and a fixed reason for an unknown voice. Changing the model
path, version or match threshold (0.35 to 1), or removing the model, refreshes anonymous
labels and preserves radio numbers. Increment the version when replacing weights in place.
A missing or unreadable MP3 leaves that turn unknown and processing continues.

### Batched local transcription

Install the `speech` extra for CPU verification. Install the pinned dependencies at the
top of `src/airsweeper/cohere_batch.py` in a separate Python 3.12 environment with CUDA.
The listener uses the following settings for short English calls. Point the unit at a
visible GPU by overriding `CUDA_VISIBLE_DEVICES` in its service environment.

```toml
[speech]
python = "/opt/speech/runtime/bin/python"
directory = "/opt/speech/cohere"
version = "local-revision"
parakeet = "/opt/speech/parakeet"
verifier_version = "v3-int8"
batch_size = 16

[gpu]
lock = "/opt/speech/batch.lock"
```

The GPU process reads local weights offline and exits before releasing the shared lock
after each batch of up to 32 calls. It limits the Torch allocator to 48% of the device.
CUDA context memory is additional. The decoder allows 12 new tokens per second plus eight
for overhead. It withholds incomplete results. It bounds one segment per call using the
first and last non-blank frames of the timestamp head, padded by two frames on each side.
This gives approximate speech bounds in seconds. Calls over 30 seconds remain unclear.

The listener compares normal and slightly faster speech and checks the words against
Parakeet. The confidence is the lowest token probability across both GPU passes. Set
`minimum` in `[speech]` to a value above zero and at most one after measuring the filter
against labelled local calls. Without it, the listener withholds every transcript.
Disagreement gives an `uncertain` row. Its private segment holds `text` and `verifier_text`,
while the searchable view excludes the row. Changing the threshold, speech endpoint, weight
paths or model versions reprocesses the calls. The reader version includes a digest of the
settings, excluding batch size. Earlier rows refresh once. When one recording causes a
timeout, invalid batch response or GPU memory error, the worker splits the batch to process
the other calls. Memory pressure defers the affected recording without using an attempt.

## Optional private search

The `listen sync` command reads one SQLite snapshot per source and transaction. It compares digests
in batches, copies changed rows to staging tables and removes missing events after a complete scan.
The original event key stays in the search copy. Its first 128 bits identify the event in PostgreSQL.
The import replaces affected events and their dependent rows together. Typed tables link parties,
measurements, positions, calls and unread signals. Text search indexes the document table. Hourly
counts are recalculated for affected hours. Indexes follow the initial load.

The independent `listen embed` process reads selected messages from the search copy. It shares one
embedding across identical texts per model and dimension. A dry run counts tokens locally. Sending
text needs an explicit flag. The two processes report counts and timing through the job telemetry
module. Neither runs in the recording or analysis process.

## Where the build differs

The rest of this page is the design as approved. Version 0.1 differs from it as follows.

*   **Local band plans.** A local file replaces the selected pack's frequency ranges, not its reference tables.
    Local and bundled files use the same validation. The supervisor and analyser pass the selected file to their
    children, and the page loads it at startup.
*   **Outside programs.** Only `rtl_433` is used. FLEX, the tone systems and the trunking channels have detectors of
    their own instead of going through multimon-ng, so the image does not carry it.
*   **Sources.** There is no file source: `import` does that job. Each driver, not the survey, skips the first 50 ms after
    tuning.
*   **Lost samples.** A steady clock checks every driver, and Airspy's own count is used as well. Only a delay that never
    goes away again counts as loss, so nothing is said about the last second. The metadata holds the total and each known
    place, and the page shows them. A rate that is more than 10% off is an error. A radio may be asked for a rate that it
    does not list. Samples wait in memory for a slow disk, which does not help against losses inside the driver.
*   **More modules.** `examine.py` runs the detectors over one recording, `storage.py` watches the disk, `maintain.py` holds
    import, cut, export and reanalyse, `merge.py` joins observations into signals, `report.py` lists the detectors,
    `trial.py` is shared by the tests and the benchmark, `demo.py` runs the demo, and `reference.py` handles the register.
*   **Burst search.** The threshold is set for 0.03 false patches in a recording, not one, with a saddle-point formula in
    place of the chi-squared distribution: neighbouring bins behind a Hann window are not independent.
*   **Burst map.** It is made from two sets of transforms, the second half a step later, because the window hides a pulse
    that falls between two transforms. The waterfall still uses the first set alone. Prepare leaves the burst map out.
*   **Scan.** A third search looks for signals too weak or too short for a single cell. It takes the mean power in boxes
    of many lengths (2 ms to 6.4 s) and widths (1 to 150 kHz) and compares each box with the 490 kHz around it at the
    same moment, so a change of gain cancels out. Each bin is first divided by its median over the recording. The scan
    leaves out what the other two searches found, wants more beside a steady line, and drops the skirts of a much
    stronger signal. Peak hold, a 99.9% level and spectral kurtosis were tried on real recordings and were worse.
*   **Timing.** `folding.py` looks for a clock in the times of bursts, and `detectors/timing.py` reports what it finds. For
    repeats it takes the strongest 1.5% of the moments of every column of the burst map, whatever their level, and asks
    whether they fall on one interval. That finds bursts far weaker than the search can. A hopper is found by five
    or more channels that repeat at one interval, or else by strong bursts that come back to the same channel. Then the
    whole recording is folded on that cycle, which shows the weak channels, the slots and the order. A cycle without
    slots is no hopper: several devices of one model share an interval too. The channels of a hopper are listed as one
    signal. Each result must be one that scattered bursts would give in fewer than 1 recording in 100. A type marked
    `timing` gives way to any other.
*   **Quiet slices.** `quiet.py` averages the power over the floor of all recordings of a slice, weighted by their length,
    and looks for lines of 1 to 16 bins that stand 7 sigma out. It also works out the least level at which a steady
    carrier, a steady 12.5 kHz signal and one 10 ms burst would have been found. In trials with generated signals, 80 of
    80 steady signals and 20 of 20 bursts at that level were found, and noise gave no line in 440 slices. The burst level
    does not fall with more recordings, so a slice is never called empty.
*   **Made in the receiver.** `receiver.py` compares the slices of one radio. It marks unknown or only likely signals that
    keep one offset from the tuned centre in at least four slices, and steady lines on multiples of one clock from 5 to
    100 MHz. Chance must give such a result in fewer than 1 catalogue in 1,000. Offsets a multiple of 200 kHz away are
    the comparison, because channels on a raster repeat there too. `analyse` does this when it is idle, and at most
    every ten minutes while it works. The mark is a doubt beside the name, not a type.
*   **Rare signals.** A signal that is on air for less than 5% of the time, but is clear when it is, sets the level from its
    strongest moments. Before, noise around it counted as many short bursts.
*   **Two tones.** A signal that is much wider than a stronger neighbour, but within 10 dB of it, is not a piece of it. The
    search often splits one tone off a two-tone signal, and wireless M-Bus was then hidden behind its own tone.
*   **Floor.** The wide neighbourhood decides only where the raised part begins or ends with a step. Without that rule, a
    floor that slopes counted as a wide signal and swallowed the narrow ones on it.
*   **Weak lines.** A bin that stands 0.8 dB over its neighbours in the mean of the whole recording is a hit as well. It
    finds Morse code, PSK31 and FT8 at 12 dB, which are far narrower than a bin.
*   **Overload.** When a whole slice rises for a moment, the narrow signal that caused it is taken out as a candidate.
    Without that, a strong device close by was lost in a candidate 8 MHz wide.
*   **One signal, one name.** `Evidence.covers` lets a detector say which other candidates belong to its signal. Pieces that
    are on air only when a stronger neighbour is are dropped as its companions, by a binomial test.
*   **General types.** `data`, `fsk-device` and other types marked `general` give way to any exact one.
*   **The band plan** suggests a name only where the band has a channel raster, the type is not general, and no detector
    said anything.
*   **Errors.** An analysis stores which detectors failed, and the page shows them.
*   **One more artefact, `spill`:** the skirt beside a signal that is at least 30 dB stronger.
*   **Weak unknowns.** An unknown signal under 10 dB is listed as "too weak to name", and is left out of the first view.
*   **Quality** is stored for each family. Only a name given wrongly in more than 1% of trials makes a type
    experimental. Finding fewer than 90% at 15 dB is a separate mark, "misses some", and does not lower the certainty of
    the names that are given. CI compares wrong names with their limit by a binomial test, since its runs are short.
*   **Several radios.** `run` tells its recorders what each radio can do, because one that is in use cannot be asked.
*   **Benchmark.** `--trials`, `--type`, `--jobs` and `--shard` were added. CI runs four parts side by side. Scenes for the
    search alone hold one short burst, a hopping signal, a sloping floor or a drifting gain, and are judged on what is
    found, not on its name. Scenes with nothing in them count false findings.
*   **Demo.** It keeps to `demo/` in the data folder, with its own settings. `--check` makes it a test, which CI runs in the
    image on both processor types.
*   **Register.** Only transmitters from 24 MHz to 6 GHz are kept. Licences held by a person are left out, and a name that
    is not plainly an organisation's is blanked together with its position.
*   **Tests.** Survey, candidate and channel tests are in `test_signal_path.py` and those of the program in
    `test_program.py`.

### Packet radio with forward error correction

The packet detector checks IL2P header and payload blocks and the outer FX.25 codeword.
The HDLC reader checks the inner AX.25 frame. Only frame counts reach the result.
The aviation and packet receivers use the same Reed-Solomon correction algorithm with
different fields and starting roots. The synthetic encoders are separate from the receivers.

### Packet and interference detectors

The band plan reads the minimum preamble duration from the type list. It compares that duration with the
longest continuous burst. The paging detectors can still identify a partial transmission from a run of
checked words. Adding the durations of separate hops would let a hopper take a pager name.

The packet reader estimates one symbol period per burst from the spacing of tone changes. It searches
within the format's clock tolerance before reading any frame. The reader tries at most four sampling
phases at that period, so clock recovery adds no checksum attempts.

A checksum can be tried many times in one burst. For example, rtl_433 tests each possible
bit offset as the length field in both Elster formats. The detector and offline reader
require a second checked transmission of the same model and sender at least 1 ms apart
in one pass for formats that often reach a check on noise. A type-1 Elster beacon can
stand alone when its length, flags and four-byte broadcast destination all match.
An isolated message from another such sender may be missed, especially near a window edge.
The six-wheel Truck format accepts positions 0 to 6 and pressures up to 12 bar.

For sensor clips shorter than 100 ms below 1 Msample/s, the general reader
also tries the native rate without padding. Each pass must satisfy all
checks on its own. The two block sizes can give the same report
different times. Keep the original times and add only reports beyond the
first pass's count for each identical set of fields.
For a reported tone pair on these clips,
its midpoint must be within 20% of the original sample rate of the tuned
centre on both passes. This excludes pairs with only one tone near the centre.

On mixed channels, the harvest can add a 95 kHz pass at the measured centre with
`packet-tyre-rtl433` alongside the broad `packet-sensor-rtl433` pass. The separate key lets the
harvest keep both widths. The narrow pass accepts only Toyota and BMW-GEN5, with the same
integrity and protection checks as the broad pass. Toyota uses the whole window. The reader
scales short BMW bursts separately at 500 ksample/s so a louder neighbour cannot set their level.

The short-range detectors share their burst search across X3D, RAMSES II, Toyota-type tyre sensors,
Si443x packets and the unnamed CRC-8 sensor. The same search supplies the following packet formats.
These checks run in process and have synthetic tests. None needs another program.

*   For offline CRC-8 telemetry the reader estimates background power in quarter-millisecond
    blocks. A louder short transmission can otherwise hide the sensor. Only spans long enough
    for the carrier, preamble and Manchester data reach clock recovery. The reader checks the
    tone spacing and centre to reject shifted copies that wrap around the sampling band.
*   The 19,200 baud paired-tone reader measures background power so a nearby short burst does not
    hide the packet. It compares energy at the two tones, checks an alternating lead and fixed size,
    then verifies CRC-16/IBM-3740. It discards the prefix and body.
*   For sub-GHz Zigbee the marker and channel give a measurement. The reader checks the uncoded
    SUN-FSK physical header, removes PN9 whitening and verifies CRC-16/KERMIT before reporting a
    decoded frame. Only the private `listen` reader interprets the checked octets in LSB-first
    order. It reads IEEE 802.15.4 addressing, auxiliary security and header elements. A Wi-SUN
    unicast timing element supplies its frame type and schedule index. A shared physical layer
    alone cannot establish which network sent the frame. Payloads stay out of the result.
*   `listen --mode lorawan` requires the public sync word, a valid LoRa body CRC and a complete
    public header. It reads join and rejoin requests and the clear fields of data frames.
    The frame counter is the low 16 bits only. The reader checks no network authentication
    code and exports no protected body. Generic `lora` also reports header-only measurements.
*   KNX RF Ready shares the S-mode Manchester clock and block checks with wireless M-Bus.
    The private meter reader recognises the KNX control and address prefix before trying
    meter fields. It requires every block to pass, preserves serial or domain scope on
    addresses and stops at the application control field. Use `knx-rf` to select these alone.
*   The private `enocean` mode checks the inverted ERP1 envelope and the inserted inverse
    bits and end marker of every codeword. The status bit chooses CRC-8 or the legacy sum.
    Only fixed-length RPS, 1BS and 4BS subtelegrams are supported. Their data bytes do
    not establish a sensor profile or a unit without more information.
*   The E9CA decoder sets its clock from the separation of the two tones before removing PN9 whitening
    and checking the length and radio CRC. The 76,800 baud format uses the same whitening and
    CRC. It requires a repeated non-trivial sync word and checks that the carrier falls after the
    frame when there are enough samples. A shorter valid check inside a longer packet is insufficient.
*   The 2400 baud paired tones must dominate in turn during training and sync. The twelfth byte
    must match the low byte of the sum of the first eleven.
*   For the 100,000 baud pattern with prefix 2504, the reader checks the alternating training
    sequence, frame size and three related bits. That is a measurement. It has no known checksum.
*   The 23,000 baud hopper decoder aligns to 64 alternating bits and Si443x sync. It keeps the clock
    running across the long low tone. The length in the header and CRC-16/ARC over the body must agree.
*   The V.23 decoder demodulates FM and distinguishes 1300 Hz from 2100 Hz. It checks the idle marks,
    the start and stop bits of each serial character and CRC-16/KERMIT over the data.
*   The 2400 baud EN 13757 decoder checks mode N sync and the first format A block. It then checks
    each remaining block separately, including a short last block. Missing blocks count towards
    the expected total. Mode N format B uses a different sync word at 2400 or 4800 baud.
    In modes C and N a format B frame up to 128 bytes long has one CRC. A longer frame has
    a CRC after the first 126 bytes and another after the remaining data. The length includes
    both CRCs, so a second block needs at least 131 bytes in the complete frame.

The telemetry reader uses the same clock estimate on longer bursts. For Wize LD1200 it checks every
parity block before the frame CRC. It makes no error corrections. A run of idle flags distinguishes
the continuous four-level telemetry channel from a chance HDLC checksum match. The HDLC reader takes
bits after line decoding, so packet radio and telemetry can share the stuffing and checksum checks.
The PN9 test pattern shares its marker with mode N. Only a match across the long sequence earns a
measured name. The telemetry reader recognises 1200 baud FFSK by its two audio tones, alternating
lead and 3B28 marker. It also measures twelve-cell pulse trains that repeat unchanged at least
four times on a common grid. These two structures do not prove a protocol or verify a message.
None of these readers reports readings or identities.

A narrow sensor can appear twice in the search, once as a carrier and once as a burst. A checked
packet can account for both. The analyser keeps findings on its component tones but drops general
guesses about those tones from the names. Repeated FSK bits also outweigh a guess from pulse lengths.

The steady comb detector compares the line powers in the survey with the calculated 100BASE-TX idle
spectrum. When a link is idle for only part of the recording, the detector checks for steady lines
during their shared interval. An Ethernet trial needs a wider slice than the usual 2.4 MS/s. A generator can set
`min_rate_hz` for this, and the trial raises its sampling rate to match.

The burst map resolves frame and mains rates within an active train, keeping the gaps between pulses.
For display timing the detector tunes the samples while both lines are active. Their measured line
and frame rates must give a recognised number of lines per frame. Mains pulses need harmonics
and a short duty cycle to distinguish them from hum. Drifting harmonics need simultaneous sweeps
with matching fractional slopes at integer multiples of a common frequency. The catalogue keeps
even a single pulsing line separate from a radio observation at the same frequency.

## Overview

airsweeper sweeps a wide stretch of radio spectrum with one or more software-defined radios (SDRs), keeps the raw
samples, works out what every signal is, and shows the result on a built-in web page. It is a public, MIT-licensed
product that ships as a container. A user without a radio can try it on a synthetic recording that comes with it.

The repository is `rknightion/airsweeper`; the container image, the Python package and the command are also called
`airsweeper`. It replaces a private prototype that did the same job for one radio model and one machine. This document
records the structure of the product: its parts, the data that passes between them, how a signal gets its name, and how
we measure whether the names are right.

Words used throughout:

*   **IQ samples**: the raw output of an SDR, pairs of numbers that describe the radio signal around a centre frequency.
*   **Recording**: IQ samples from one radio, at one centre frequency, over one stretch of time (60 seconds or less).
*   **Slice**: the part of the spectrum one recording covers, for example 8 MHz.
*   **Candidate**: a patch of frequency and time in a recording where there is more energy than the noise.
*   **Detector**: a plug-in that looks at a candidate, or at a whole slice, and reports evidence about what it is.
*   **Evidence**: one detector's statement: a signal type, how sure it is, and the measurements behind it.
*   **Observation**: a candidate after naming: one signal heard in one recording.
*   **Signal**: the same thing heard over several recordings, merged.
*   **SigMF**: an open file format for recordings: a sample file plus a JSON description.

## The Problem

A person with an SDR can look at one signal at a time and guess what it is. We found no open tool that covers a wide
range unattended, keeps the samples, and names what it heard with a stated certainty. SDRangel, SDRTrunk and
trunk-recorder decode chosen families live on channels the user sets up. rtl_433 and readsb each cover one family.
FISSURE is a laboratory framework built on GNU Radio. inspectrum shows a saved file and leaves naming to the user.

The prototype showed that the idea works, and also where it fails:

*   Recording and analysis in one process ran a 31 GB machine out of memory.
*   Naming was one long function of ordered `if` statements. Adding a type meant editing it, and an early rule could
    hide a better later one. The page showed a name but not why.
*   Interference made by nearby electronics (rows of evenly spaced lines, and groups that pulse together) was named as
    voice until a test for it was added.
*   A fixed 8-bit scale clipped strong bursts, and buried the quiet floor on other slices.
*   Bursts on air for a fraction of a second vanished in 100 ms averages.
*   Many families (TETRA, airband, ACARS, VDL2, AIS, GSM, ADS-B, television) were named from shape and place alone.
*   Radio serial numbers, paths, antenna names and one radio model were written into the code. There were no tests.

A study of the prototype's saved recordings shaped several choices here. The figures themselves are private; the lessons
are these:

*   Many clear signals had no name, and many signals heard several times changed name between visits.
*   Short bursts were seen but never measured, because measuring needed a strong 100 ms average.
*   Sync lines without a checksum produced false "decoded" names. A decoder fed with other signal types prints such
    lines often.
*   An outside decoder that **crashed** was read as "no hits", which hid a second fault in how its samples were cut.
*   Several decoders did work on channels cut from wide recordings stored in 8 bits.
*   One wide mobile carrier produced a long list of separate marks.

## Goals

1.  **Recognise many kinds of signal.** This is the main point of the product. In version 1 every tier 1 family in the
    coverage table meets the bar set under "Benchmark". Every tier 2 family has a detector too, marked experimental
    where it misses the bar.
2.  **Say how sure it is, and why.** Each signal shows its type, one of four certainty levels, and the evidence.
3.  **Measure detection.** A repeatable benchmark on generated signals reports hits and false names per type, and a
    small version runs in CI on every change.
4.  **Keep every sample of a recording by default,** so a signal missed today can be found later by better code. Samples
    may be stored with fewer bits only where that costs less than 0.1 dB of signal-to-noise ratio (see "Storing
    samples").
5.  **Run within stated limits.** Memory and disk use are bounded and estimated before a run starts.
6.  **Let a contributor add a detector** by adding files (a detector, a generator and their data), with no change to the
    core.
7.  **Start from nothing in Docker** in a few commands, with or without a radio.
8.  **Work with one or many radios,** starting with the Airspy R2 and RTL-SDR.

## Non-Goals

*   Listening live, audio playback, or acting as a scanner.
*   Decrypting anything, or following a conversation between channels.
*   Showing message contents by default. See "Content and the law".
*   Transmitting.
*   Direction finding or locating a transmitter.
*   A public multi-user service. The page is for the owner's own network and has no login.
*   Running one catalogue across several machines. Recordings can be moved between machines as files instead.
*   A trained classifier in version 1 (see Alternatives).

## Open Questions

*   **Airspy drop counts.** The recorder reads libairspy's count of dropped samples. That path can only be proved on a
    real Airspy R2, which is available later in the build.
*   **RTL-SDR** cannot be tested on hardware by us. It ships marked "experimental: untested on hardware" until someone
    reports a test.
*   **Thresholds** come from generated signals and one site. They need trying elsewhere, which users can do with the
    local benchmark profile.

## Critical User Journeys (CUJs)

### CUJ 1: Try it with no radio

*   **Given**: a computer with Docker and no SDR.
*   **When**: the user runs the image with the `demo` command and opens the page.
*   **Then**: after recording and analysis, the page shows a spectrum, a waterfall and a list of named signals, and says
    in plain view that the data is synthetic. With default demo settings in Docker, recording and analysis took 134 seconds
    on an 8-core Arm Neoverse N2 with 62 GiB of RAM.

### CUJ 2: Sweep with one radio

*   **Given**: an RTL-SDR or Airspy on USB, and a data folder.
*   **When**: the user runs `airsweeper plan`, reads the time, memory and disk it will need, then runs `airsweeper run`.
*   **Then**: recordings appear, are analysed in the background, and the page fills in as it goes. If the disk reaches
    its limit, recording pauses and the page says so. By default nothing is deleted.

### CUJ 3: Go back to an unknown signal

*   **Given**: a signal marked unknown.
*   **When**: the user opens it.
*   **Then**: they see its measurements, similar unknown signals, every recording that covers its frequency, and a
    button that downloads just that signal as a SigMF file for another tool.

### CUJ 4: Add a detector

*   **Given**: a contributor who knows a signal type.
*   **When**: they add a detector, a generator, a type file and a test, then run `bench --update-quality`, which writes
    the quality file.
*   **Then**: the new type has a row in the benchmark table, and CI fails if it causes false names for other types.

### CUJ 5: Improve old results

*   **Given**: recordings analysed by an older version.
*   **When**: the user runs `airsweeper reanalyse`.
*   **Then**: results are replaced from the kept samples. The radio is not needed.

## Technical Plan (Architecture)

### Shape of the system

Three kinds of process share one data folder. They do not call each other.

```text
 radio(s)                         data folder                              browser
    |                                                                          |
    v             recordings/*.sigmf-data + .sigmf-meta                        v
 +--------+  ---> +----------------------------------+  <--- +---------+   +-------+
 | record |       | recordings/   samples (SigMF)    |       | analyse |   |  web  |
 | 1 per  |  ---> | catalogue.db  SQLite, WAL mode   |  <--> | 1 child |   | read- |
 | radio  | state | spectra/      one .npz per rec.  |       | per job |   | only  |
 +--------+       | reference/    fetched registers  |  ---> +---------+   +-------+
      \           +----------------------------------+                         /
       \                         ^        \________________________________/
        +---- run (supervisor: starts the three, restarts one that dies) ----+
```

*   **record** has one process per radio. It captures to `<name>.part`, checks the length and the dropped-sample count,
    completes the recording as described under "Order of writing". It never imports analysis code.
*   **analyse** works through two kinds of job, each in its own **child process** with a memory limit and a time limit.
    When a child ends, all its memory is returned. If it is killed, only that recording is affected.
    *   **prepare** makes the survey and archives the samples. Prepare children run beside the examine child, never
        behind it: one per radio, up to the number of processor cores less one, and at least one. So raw samples do not
        wait for examine. If prepare still cannot keep up, a radio pauses when three of its raw recordings are waiting,
        and the page says so. This applies only while `analyse` is running; `record` alone stops only for disk space.
        `plan` counts those three.
    *   **examine** does everything else, from the archived file. It runs in one child.
*   **web** opens the catalogue read-only and serves JSON and static files.
*   **run** is a small supervisor for the usual case. Each part can also be run alone, for example `record` on a small
    computer and `analyse` on a larger one after copying the recordings across and running `airsweeper import`.

The samples are the source of truth. The catalogue can be rebuilt from them with `import` and `reanalyse`.

### Checking known channels across recordings

The `harvest` command reads existing SigMF without adopting or archiving it. It gives
one sequential reader to each worker. The overlap-save bank shares each forward
transform and reuses the candidate channel filter. Every requested detector on the
same centre and width receives the same cut. The detector registry, evidence rules
and optional process telemetry are shared with the rest of the application.

For recordings with many independent sensor channels, set
`AIRSWEEPER_SENSOR_WORKERS` to the number of concurrent `rtl_433` readers
per recording (one by default, up to eight). Budget for these readers
across all active recordings. They share the same forward transform and
staged input. Only a standalone sensor tuning can run ahead, with a
bounded queue. Shared tunings, protected bands, gated passes and saved
cuts keep their usual handling. Each thread uses its own connection to
the same checkpoint journal. The writer consumes results in bank order,
so a restart may use a different number of readers.

The Python runner accepts a memory estimate in MiB for each input
(`memory_mib`) and a shared `budget_mib`. Give it both or neither.
It validates the entire set before claiming work. The next input waits
until both its estimate and a worker slot fit. It keeps the caller's
order, so interleave small inputs with large ones to use spare capacity.
Allow for idle processes, the writer and system work outside the budget.
The operating system still enforces the hard memory limit.

Use `gate_sensors=True` on `harvest.run` to skip the external sensor
reader on quiet windows while still observing the channel. On both serial
and parallel paths, read windows shorter than 100 ms and those with
a 5 ms peak at least 3 dB above the estimated noise. Saved cuts and
audit samples always reach the reader. A weaker packet can still fall
below the threshold, so the default reads every window.

For managed runs, the pinned worker count remains the ceiling.
`service.control` accepts an optional `worker_limit` on start or
resume. Pause before changing the limit on a live run. When it thaws,
active recordings finish normally and new work waits for a free slot
below the limit. A lower limit persists across stop and resume. Ordinary
resume checks the pinned code, command and settings.

To change a reader during a managed harvest, stop the unit and keep
both releases. Call the new package's `service.upgrade` with its launch
arguments and the previous package directory, command, source list and
`decode.build` values for the readers already in the database. The plan,
tools and settings must match. Approval records the change in the launch
manifest and leaves the service stopped. Resume with the new command.
Completed inputs stay in place. Open inputs start again with a separate
checkpoint directory. Join the `run` column of messages, calls and
observations to `harvest_releases.run` for their launch pin. The rows
also keep their individual reader builds.

Each harvest worker has its own result pipe and reports completed windows
on a shared monotonic clock. This lets the parent stop a stalled worker
while other recordings finish. A managed pause freezes all of the unit's
processes and the run clock. With checkpointing enabled, a private SQLite
journal holds completed batches until the main transaction commits.
Replaying the bank reconstructs ownership and joins any open calls from
their original PCM. The reader build, input, tuning and guard samples
determine whether a saved batch can be reused.

An energy burst can share a window with a completely different message.
The harvest waits for joined calls and delayed packets before removing
fallback measurements. Only a timed result on the same centre covers a
burst. The energy measurement uses five-millisecond bins, so the comparison
allows one bin for rounding. A detector's search window or a pager's
timing uncertainty cannot account for every burst in that window.
When a checked packet takes the place of a burst on a predicted track,
a signal replay still needs the adjacent cuts for Doppler correction.
It reads the pass as context and writes only the selected samples.
A DMR data packet belongs to the cut containing its header sync. That cut can
read a bounded stretch of contiguous samples beyond its end to finish checking
the body. Adjacent saved cuts supply the same context without owning the result.
A gap cannot complete a packet.
For the LoRa and Sigfox packet readers, the onset owns the result even when
its checksum needs samples from a later cut. The bank queues this extra context
only on the requested tunings. Other readers keep their original window sizes,
and a saved-cut replay uses its neighbours as context without replacing them.

The catalogue tracks analysis of a recording as a whole. Harvest needs a separate
claim for each requested passband and detector. Its private SQLite file
uses the listen schema alongside the queue. The writer claims outstanding
requests for one input together. It publishes the completed results, active
interval index and optional content in one transaction. Content-addressed
audio and optional channel files are private and published before the database rows.
The index records the parent stream digest in the same read as the channel bank.
IQ caching requires an explicit reader or type and a shared byte limit.
A crash can leave an unreferenced file. Replaying a saved interval has a
separate checkpoint. Cache-only replay never opens the original recording.
Backfill groups selected SQLite or search replica events by their source
window. It uses the local interval index to locate a retained SigMF pair,
a compatible full-length slice or an original recording. Each completed
source and reader commits its output and sample ranges together. It can
therefore resume after interruption without treating a partial backfill
as a full pass. A failed detector remains
retryable alongside the completed requests. No recording moves or changes state
in the catalogue. See [operations](../operations.md#check-known-channels).

### Optional job telemetry

Readers can pass `version`, `build` and `results` to `Job.stage` with a registered decoder.
The integer version and SHA-256 build digest distinguish summaries in traces and linked logs.
The `radio.job.results` counter counts returned records separately from checks and omits
build and version labels. A zero means the reader ran and returned no records.
Omit the count when it is unknown. Never send the records themselves.

Install the `otel` extra and set `OTEL_EXPORTER_OTLP_ENDPOINT` to the HTTP collector.
A signal-specific endpoint enables that signal alone when the general endpoint is unset.
Set `OTEL_SDK_DISABLED=true` to switch it off. The SDK stays out of the default install.
Set a stable `service.instance.id` alias in `OTEL_RESOURCE_ATTRIBUTES` for a fixed worker pool.
Each role gets its own suffix. Without an alias each process uses a fresh UUID.

Call `airsweeper.telemetry.init` after spawning each process. The process owns one set of
providers. Threads keep the job returned by `start` and pass its JSON token as `parent` to
a worker. A parent can have several live jobs. Give each a distinct job object and call
`finish` exactly once, including on failure. If the child logged the exception, the parent
passes `reported=True` to mark its own failure without logging it twice. Pass a fixed
registry of decoder names to `init`. Only recording jobs increment file counts.

The dispatcher batches work away from decoding. Under overload the bounded queue can
drop events. The loss gauge counts local dispatch losses, not remote delivery failures.
Shutdown waits at most 850 ms, or 2.5 seconds during cold imports. A starved process
can lose its last batch and prints a warning if the deadline passes.
A phase span shows the interval observed by the program. A decoder span summarises
the timer readings for that recording and decoder. Read
`radio.duration` for their total. Its timestamp is the summary time because stages
can overlap. Only the basename of a recording may appear in logs and spans. Omit it
if names could identify people. Never pass decoded values as service or worker labels.

For a program without hooks, run `python -m airsweeper.telemetry -- PROGRAM ARGS...`.
The wrapper preserves the exit code, forwards output locally and reports only approved
diagnostics. It sees the child lifetime. Internal stage timings require application hooks.

### Recording states

```text
 ready --prepare--> prepared --examine--> done
   |                   |
   +---- 3 failures ---+--> failed     (samples kept; "reanalyse" puts it back)
```

Only one `analyse` process may run per data folder; it holds a file lock. So a job is claimed with a plain `UPDATE`, and
jobs that were running when it stopped are put back at the next start.

**Order of writing.** Files come first and rows second. The `.sigmf-meta` file names its sample file, and replacing it
is the moment a change takes effect:

1.  `record` writes samples to `<name>.part`, flushes, renames it to `.sigmf-data`, writes `.sigmf-meta` through a
    temporary name, and then adds the row in state `ready`.
2.  `prepare` writes and checks `.sigmf-data.zst`, replaces `.sigmf-meta` with one that names it, updates the row, and
    deletes `.sigmf-data`.

At start, `analyse` trusts the metadata files. A recording without a row gets one, a row is corrected to match its
metadata, and a sample file that no metadata names is deleted if the recording has another. `record` deletes its own
radio's `.part` files, which are captures that never finished. Tests kill the process between each pair of steps.

**A detector that crashes** must not cost the rest of the results. Python errors are caught per detector, and external
programs already run apart. What is left is a native crash, a hang or a memory kill in our own code, which should be
rare. The child writes the name of its current step to a small file. The parent ends a child whose step has not changed
for 120 seconds. If the step was a detector, examine runs again with that detector off for this recording, and the page
says so. If it was a core step, that is a failure; after three, the recording is `failed` and its samples stay.

### Sources

A source is a small class with two methods: `describe()` (tuning range, sample rates, usable width, gain steps, sample
format) and `capture(centre_hz, rate_hz, seconds, gain, path)`, which returns the sample count, the dropped-sample count
(or "unknown") and the start time. The sample count is also compared with the time that passed. If the shortfall
plus counted drops exceeds 0.1% of the requested samples, the recorder makes up to three attempts and keeps the best.
It reports known gaps even when the loss is too small to cause a retry.

| Source | How it reads the radio | Why | Proof planned for version 1 |
| --- | --- | --- | --- |
| Airspy R2/Mini | libairspy (BSD) through ctypes | `airspy_rx` exits 0 after a short write and never reports dropped samples | a real R2 |
| RTL-SDR | `rtl_sdr` as a subprocess; it reports no drops, so only the clock tells | librtlsdr is GPL, so it stays outside our process | none on hardware: marked experimental |
| File | any SigMF recording | import, and re-running old data | tests in CI |
| Synthetic | the generators in this repository | demo, tests, benchmark | tests in CI |

SoapySDR would open many more radios. Its Python binding is built only for the system Python, so it needs a second
Python and a helper process, and we have no such radio to test. It is left for after version 1, as one more source
class.

Gain is picked per radio and slice with short test captures at several settings: the lowest gain that is within 1 dB of
the best signal-to-noise ratio without clipping. A fixed gain can be set in the configuration.

### Passes and planning

A **pass** is a named list of frequency ranges, a dwell time, how many times to visit each slice, and a gain rule
(measured or fixed). The default is two passes: `quick` (10 seconds a slice over everything the radio reaches) and
`dwell` (60 seconds a slice). A slice is as wide as the part of the radio's spectrum that is flat and free of aliases (8
MHz of 10 on an Airspy R2, 2 MHz of 2.4 on an RTL-SDR). Slices overlap by 100 kHz, so a signal narrower than that is
whole in at least one of them. Wider ones are joined later (see "Signals wider than a slice"). Dwells longer than 60
seconds are several recordings. With several radios, each slice goes to a radio whose configured range covers it. Slices
that more than one radio covers are dealt out in turn, in frequency order, so each radio can work out its own share from
the configuration.

Settings live in one file, `config.toml` in the data folder: the radios (a label, a driver, optional serial number,
optional range), the passes, the country pack, storage limits, an optional location, and the `[content]` list. With no
file, airsweeper uses every radio it finds, the default passes and the `generic` pack. While that pack is in use,
`plan`, `run` and the page say so and name the command line and setting that choose another, such as `--country uk`.

`airsweeper plan` prints the number of slices, hours, peak disk before compression, final disk, and memory. `run` prints
the same and refuses to start if the disk cannot hold one recording above the free-space reserve. It warns if the whole
plan will not fit. When the reserve or the size limit is reached, recording pauses, and starts again when 5% more space
is free. `airsweeper remove` deletes chosen recordings and keeps their results. Automatic deletion of the oldest samples
exists only as an explicit setting.

**Continuing a pass.** `record` looks for an unfinished pass with the same name and settings, and adds one if there is
none. A slice is done when the pass has a recording for that radio, centre, visit and part, so a restart continues where
it stopped. When all slices are done the pass is marked finished and `record` ends; `run` keeps analysing and serving.

### Analysis of one recording

```text
 prepare:  samples --> 1 survey --> 2 archive
 examine:  3 candidates --> 4 slice detectors --> 5 channels --> 6 channel detectors --> 7 naming --> 8 merge and group
```

1.  **Survey.** Read the file in blocks. Compute a spectrum with bins of about 1.2 kHz. Keep three things: the noise
    floor per bin, a waterfall with one row per 100 ms, and a **burst map** with one row per 2 ms and bins of about 5
    kHz. The noise floor and waterfall are kept in `spectra/` (about 5 MB a recording at 10 MS/s). The burst map is
    about 60 MB, so it is not kept: examine makes it again from the samples.
2.  **Archive.** Samples are packed and compressed, read back and compared, and only then replace the raw file.
3.  **Candidates.** Three searches feed one list. The steady search looks at averages against the floor. The burst search
    looks for connected patches in the burst map that are above a threshold set for one false patch or fewer per
    recording in pure noise. The scan looks for weak bursts by averaging over many lengths and widths. Each candidate has
    edges in frequency, a list of times on air, and a signal-to-noise ratio.
4.  **Slice detectors** see the whole survey and all candidates. Interference combs and wide signals (television, DAB,
    mobile networks) can only be recognised here. They attach evidence to candidates or add candidates of their own. Two
    rules follow: candidates that lie inside a wide signal are kept and marked "inside" it, and are examined only if
    they stand 10 dB above it; and all teeth of a comb become one candidate that lists its teeth.
5.  **Channels.** A channeliser reads the file once more and cuts each candidate out at a sample rate that suits its
    width. Samples come from the times on air first, up to a fixed budget per candidate. Total memory for channels is
    capped; if the list does not fit, it is processed in batches with one more read per batch.
6.  **Channel detectors** see one channel. Shared measurements (envelope, frequency, demodulated audio, symbol-rate
    lines) are computed once per channel when first asked for.
7.  **Naming** turns evidence into one name. See below.
8.  **Merge and group.** Observations at the same frequency and width join one signal. Unknown signals are grouped.

**Signals wider than a slice.** Television, LTE and NR carriers can be wider than the usable part of a slice, and then
no quiet floor is visible. Cyclic-prefix tests do not need one, so they run on every slice. A wide type's entry in the
type list gives its possible widths. Merging joins observations of the same wide type in neighbouring slices into one
signal up to that width. From a 2 MHz slice these types can be recognised as a family (LTE or NR, DVB-T), but their
exact width and edges are only as good as the slices around them.

Channels are examined in a fixed order: strongest first, but every fourth place goes to a weak or short candidate, and
candidates already measured as interference go last. If the time limit is near, the rest are stored as "not examined"
and the page shows the count. A repeat with a larger `analysis.time_factor` reaches them.

**Re-analysis** has two forms. `reanalyse` does everything again from the samples, and makes the survey again only if
the survey code's version has changed. `reanalyse --names` applies new naming rules or a new band plan to stored
evidence and reads no samples. Both take a filter (frequency range, type, or date).

### Detectors

A detector implements this interface:

```python
class Detector(Protocol):
    name: str                       # "dmr"
    version: int                    # raised when results would change
    scope: Literal["slice", "channel"]
    types: tuple[str, ...]          # type ids it may report, from data/types/*.toml
    needs: tuple[str, ...]          # external programs, empty for our own code
    facts: Mapping[str, Fact]       # the measurements it may report, each with a unit and a range, or a list of words
    def wants(self, candidate) -> bool: ...
    def examine(self, subject, context) -> Iterable[Evidence]: ...

@dataclass(frozen=True)
class Evidence:
    type: str                       # type id
    certainty: Certainty            # DECODED, MEASURED or LIKELY
    score: float                    # 0 to 1, orders evidence of equal certainty
    facts: Mapping[str, float | int | bool | str]   # measurements, shown on the page
    candidate: Candidate | None = None               # slice detectors say which one, or give a new one
    content: tuple[str, ...] = ()   # decoded text; dropped unless the user opted in for this type
```

*   `wants` is a cheap filter on width, duration and signal strength. It may use frequency to save time only where the
    signal is defined by frequency (for example ADS-B at 1090 MHz). It is not given the band plan.
*   `context` gives the recording's centre, rate and length, and `run_tool` for external programs. It never holds the
    band plan.
*   A detector that raises an exception is recorded as an error for that candidate. The others still run.
*   A detector whose `needs` are not installed is skipped, and the page lists it as unavailable.
*   Detectors and generators are found by scanning the modules in `detectors/` and `synth/`. A module lists its objects
    in a tuple named `DETECTORS` or `GENERATORS`; no registry in the code changes. A new type also needs an entry in a
    type file and in its quality file. The objects passed to `examine` are `Channel` or `SliceSubject`. Their full
    definitions, and `Context` and `Generator`, are under "Fixed interfaces". Loading detectors from other packages can
    come later; it would be a promise to keep the interface stable, and it is too early for that.

**External programs** run as subprocesses through one wrapper. It applies a time limit and an output limit, runs in a
temporary folder with plain file names, and never logs output. A crash, a time-out or a non-zero exit is an **error**,
never "no hits". Each adapter asks for its own channel at the rate and level the program needs (for rtl_433: 250 kHz
wide at 433 MHz, 1 MHz at 868 MHz, with automatic level), and turns output into counts and declared facts.

**Our own code comes first.** Sync words, cyclic-prefix lags, symbol rates and checksums are published for most digital
types, and numpy and scipy are enough to test them. That keeps the core MIT, makes the result explainable, and works on
amd64 and arm64. Each family has one main route. External programs run in the product only where they add types that we
would not write: **rtl_433** (hundreds of sensors) and **multimon-ng** (FLEX and selective-calling variants). Others
(dsdcc, readsb, direwolf) are used only in tests, to check our generators and detectors against code written by someone
else.

### Certainty and naming

| Level | Meaning | Rule for detector authors |
| --- | --- | --- |
| decoded | a protocol check passed | a checksum or error-correcting code passed, often enough that noise would do it less than once in a million recordings. A sync word alone is never enough |
| measured | the waveform matches | structure that does not depend on frequency: a sync word repeated at the protocol's spacing, symbol rate with modulation, cyclic prefix, chirp, tone pair, comb spacing |
| likely | shape and place fit | the band plan expects it here, **and** width, timing and at least one property of the waveform agree (carrier present, constant envelope, on-off keying and so on) |
| unknown | nothing proved | kept, measured and grouped. If only the band plan and width fit, the page says "unknown; this band is used for ..." |

Naming is a short, fixed procedure. It knows about certainty, parents and interference, but no signal type:

1.  Add band-plan evidence. A band lists its expected types; the type list gives each one's width and waveform
    properties. The first type whose width, channel spacing and waveform all fit is reported as `likely`, never higher.
    If only width fits, it is stored as a hint and the observation stays unknown.
2.  A measured receiver image wins even over a decoded name because the copy can decode too. Otherwise cap
    evidence for experimental types at `likely` and take the highest certainty.
3.  **Interference usually wins a tie.** A measured or decoded signal beats a bare carrier and keeps its own
    name and row on a comb line. The comb keeps a separate row listing its teeth. Only steady lines establish
    a steady comb, including idle Ethernet. A broken line can join it if it is less than 3 dB above the
    strongest steady tooth.
4.  Among signals at equal certainty, a type beats its own parent ("DMR" beats "4,800 baud digital voice"). Then the
    detector's score decides. A score is the margin of the deciding measurement above its threshold: 0 at the threshold
    and 1 at 10 dB or more above it, or for counted checks such as repeated sync words, 0 at the required count and 1 at
    ten times that count. Scores from different detectors are only roughly comparable, which is why they come last.
    One exception goes the other way: a type with `settings = true` differs from its parent only in its settings, as
    MeshCore does from LoRa. When the parent wins, such a type takes its place at its own, lower certainty. The parent's
    evidence stays in the list. The same holds when visits are merged: a visit with such a name also counts as a visit
    of its parent, as certain as the parent's evidence was, and only the parent is ranked against other types.
5.  The observation is marked **disputed**, and the page shows both names, when a losing type has the same certainty and
    is neither a parent nor a child of the winner.
6.  All evidence is stored, including the losers.
7.  The observation keeps what its name rests on: the band plan, a checksum when the evidence was `decoded`, or else the
    word that the type list gives under `told_by`, such as a start marker, a symbol rate or a decoder program.

A **merged signal** can carry several types, because channels are shared. Each type that was `measured` or `decoded` in
any visit is kept with its count, certainty and last date. The signal's main name is the one with the highest certainty,
then the most visits; the others are listed as "also heard as". A name therefore survives a visit when the signal was
too weak, and a single decode does not hide a different type heard many times. Examine jobs save observations without
rebuilding signals or groups, so they hold the catalogue write lock for less time. The analyser rebuilds both from all
observations in frequency and time order at startup, when work drains, and at short intervals while busy. This catches
results left unmerged after a stop, keeps the result independent of the order of analysis, and means new signals may take
a short time to appear. Matched signals keep their ids across rebuilds, but ids can differ when jobs are batched.

**data/types/*.toml** holds one file per family. Together they list each type once: id, label, family, parent, a
sentence of description, whether it is a signal, interference or a receiver artefact, and `recognition` (`"detector"`,
or `"none"` for a type that is listed but cannot be recognised yet). Detectors, generators, the benchmark and the page
all use these ids. A test fails if a detector names a type that is not in the list, or a type has no detector and is not
marked `recognition = "none"`.

### Coverage

"Own" is our code. "Aim" is the best level version 1 aims for. **Tier 1** families must meet the benchmark bar before
the first release. **Tier 2** families must all have a detector in the first release; one that misses the bar is marked
experimental. The generated table in `docs/detectors.md` shows what was reached and what each detector was tested
against.

| Tier | Family | Types | How | Aim |
| --- | --- | --- | --- | --- |
| 1 | Interference | steady comb, pulsed comb, broadband pulses, bare carrier | own | measured |
| 1 | Receiver artefacts | centre spike, image, overload | own | measured |
| 1 | Analogue voice | AM, narrow FM, CTCSS and DCS tones; SSB | own | measured; SSB likely |
| 1 | Broadcast FM | WFM, stereo pilot, RDS | own (RDS block check) | decoded |
| 1 | Digital voice | DMR, P25 phase 1, YSF, D-STAR, M17; dPMR, NXDN, P25 phase 2 | own sync words, then header codes | decoded for the first five; others measured |
| 1 | TETRA | downlink, uplink | own: symbol rate and training sequences | measured |
| 1 | Pagers | POCSAG; FLEX | own (BCH check); multimon-ng | decoded |
| 1 | Aviation | airband AM, ACARS, ADS-B and Mode S; VDL2, VOR, ILS, DME | own | decoded for ACARS and Mode S; others measured |
| 1 | Marine and packet | AIS, AX.25 at 1200 and 9600, APRS; DSC; VHF voice | own | decoded; voice likely |
| 1 | Short-range devices | OOK and FSK sensors and remotes | rtl_433; own burst measurements | decoded; else likely |
| 1 | Low-power networks | LoRa and Meshtastic; MeshCore and LoRaWAN by their settings | own | measured; the last two likely |
| 1 | Mobile and broadcast | GSM and GSM-R, LTE, NR, DAB, DVB-T, DVB-T2 | own: FCCH tone and timing, sync signals, cyclic prefix, null symbol | measured |
| 2 | Trunking control | DMR Tier III, P25 control, MPT1327, EDACS, SmartNet | own | decoded where a code is published; else measured |
| 2 | Signalling tones and old pagers | DTMF, ZVEI, CCIR, EEA; ERMES | multimon-ng; own | measured |
| 2 | Low-power networks | Sigfox, Z-Wave, Wireless M-Bus | own | measured; decoded by checksum for the last two; offline Sigfox RC1 uplink by CRC-16 |
| 2 | Weather balloons | RS41; DFM, M10 and M20, iMet, LMS6, Meisei | own frame headers | decoded for RS41; others measured |
| 2 | Amateur | CW, RTTY, PSK31, FT8, SSTV | own | measured |
| 2 | Satellite | Meteor LRPT, Inmarsat STD-C, Iridium, 406 MHz beacons, amateur | own: symbol rate, burst timing | measured or likely |
| 2 | Other | UAT, wireless microphones, L-band radar | own | UAT decoded, radar measured, microphones likely |
| none | DECT, GSM 1800, and others listed in the type files | listed, not yet recognised | | |

The DAB cyclic-prefix lag can also be strong where there is no DAB, so DAB also needs its null symbol every 96 ms.

GNSS sits below the noise and needs a special antenna, so version 1 only labels the band.

### Unknown signals

An unknown observation stores a **signature**: width, time on air, burst length, repeat period, envelope variation,
frequency deviation, number of frequency levels and strongest symbol-rate line. Two signatures match when each value is
within the tolerances given under "Core methods". A new unknown joins the nearest matching group or starts one. The page
lists groups by size. A signal too wide for a channel gets a simpler signature from a short stretch of full-rate
samples. Grouping only sorts; it never gives a name.

The page and `airsweeper cut` export any frequency range from any recording as a small SigMF file. It holds an
annotation for each time on air of each signal found there: its edges, name and certainty, how it was found and what its
name rests on. `airsweeper export` does the same for a whole recording. The annotations keep to the
range and time that the file really holds.

### Storing samples

New recordings are written as the radio gives them (Airspy 16-bit, RTL-SDR unsigned 8-bit). The archive step compresses
them with zstd at level 1, in independent one-second frames with an index, so any second can be read without the rest.

A 16-bit recording is also scaled to 8 bits when that loses almost nothing. The scale is chosen so that the quiet floor
has a standard deviation of 6 steps; if more than 1 sample in 10,000 would clip in the worst 50 ms, 3 steps are tried.
If that still clips, or the original floor is already under 3 steps, 16 bits are kept. At 3 steps, rounding adds a noise
power of 1/12 to a noise power of 9, which raises the floor by 0.04 dB. Scaling keeps every sample, at every time and
frequency, but not every bit. The scale and the reason are in the metadata. `[storage] lossless = true` always keeps 16
bits.

In a trial, a minute at 10 MS/s took about 720 MB in 8 bits and 1,630 MB in 16 bits. One 60-second pass over 24 to 1,766
MHz is therefore about 160 GB, against 360 GB without scaling. That difference is why scaling is the default.

Metadata follows SigMF 1.2, with an `airsweeper` extension for gain, scale, dropped samples and pass name. It holds no
radio serial number, no location, and no host name. Radios have a user-chosen label. The compressed file ends
`.sigmf-data.zst`, which is not part of the SigMF standard, so `airsweeper export` writes a standard pair.

### Catalogue

SQLite in WAL mode, with a schema version and forward migrations. Writers keep transactions short.

| Table | One row for | Main columns |
| --- | --- | --- |
| radio | a configured radio | label, driver |
| pass | one run of a pass | name, settings, started, finished |
| recording | one capture | radio, pass, centre, rate, start, length, format, gain, dropped, state, attempts, path, bytes |
| analysis | the current analysis of a recording | code version, floor, clipping, time taken, count not examined, detectors turned off after a crash |
| observation | one candidate | recording, signal, edges, ratio, time on air, bursts, type, certainty, disputed, measurements |
| evidence | one statement by one detector | observation, detector, version, type, certainty, score, facts |
| signal | a merged signal | centre, width, main type, certainty, first and last heard, group |
| signal_type | one type heard on a signal | signal, type, certainty, visits, last heard |
| unknown_group | a group of unknowns | signature, size |
| content | decoded text, only if switched on | observation, detector, text |

An analysis writes in one transaction that first deletes the rows it replaces, so a repeat cannot double anything.

### Kinds of content

A type often says what a signal is but not what it carries. Two facts are shared by all detectors: `carries` (voice,
data, control, paging, position, idle or mixed) and `encrypted` (true or false). They come from headers and structure,
for example a DMR slot type or a P25 algorithm field, never from the message. The page can filter on both. Sensor
detections also give the protocol's name from rtl_433's own list, such as a make of weather station, but never the
device's number.

### Content and the law

In the UK, section 48 of the Wireless Telegraphy Act 2006 makes two things an offence, without lawful authority:
**using** radio apparatus with intent to obtain the contents, sender or addressee of a message that is not meant for
you, and **disclosing** such information. So turning content on is not harmless just because nothing is shared. Other
countries differ. The product is built to answer "what kind of signal is this?" and nothing more:

*   By default nothing from inside a message is stored: no text, speech, call signs, addresses, aircraft or ship
    identities, positions, telephone or radio identities.
*   Identities are often plain numbers, so a rule about text is not enough. A detector may report only the `facts` it
    declares, each with a unit and a range or a word list. The code that calls the detector drops anything else.
    Reviewers check declarations: an identity may not be declared.
*   `content` is dropped in one place, right after a detector returns, unless its type is named in `[content]
    store_for`, which is empty by default. It exists for messages a user may read: their own sensors, amateur packets,
    broadcast data. The setting cannot be changed from the page. The page shows stored content only for those types. A
    test sends messages with known text **and known numbers** through every detector and searches the data folder and
    logs for both.
*   The documentation explains this and tells users to check their own law. It is not legal advice.

Raw samples do hold whatever was on air. The documentation says so where it describes sharing files.

### Country packs and reference data

A **country pack** is a folder of data files: `bandplan.toml` (ranges, services, channel spacing, expected types) and
optional reference tables. Version 1 ships `uk` and a small `generic` pack for anywhere else.

"Who might this be?" is a lookup in reference tables by frequency, type and, only if the user configured a location,
distance. Its results are listed as possible users, never used as evidence for a name.

| Data | In the pack | Basis |
| --- | --- | --- |
| Ofcom Wireless Telegraphy Register | compact snapshot: frequency, width, emission, licence type, power, height, position to 0.01 degrees, organisation | Ofcom's open data page lists the current file under its open licence (Open Government Licence v3) |
| Full register | `airsweeper fetch-register` downloads it from Ofcom to the user's machine | user's own copy |
| Ofcom frequency allocation table | yes, with its notice | permission notice inside the file |
| Fixed channel lists (PMR446, AIS, ACARS and so on) | written by us from published standards | facts with a cited source |
| RadioReference, RepeaterBook, SigID wiki, UK AIP | no | their terms do not allow it |

The licence does not cover personal data. The build step drops the surname and first-name columns and every row that
uses them, the licence number and the exact grid reference. It keeps a company name only if it has a company or
public-body word (the full list is in the plan), and blanks the rest. Rows with a blank name lose their position.
One-person companies can still appear, because they are on the register as organisations. The snapshot has its own
licence notice, date and attribution, and is not covered by MIT.

### Web page

Python serves it with Starlette and uvicorn. The front end is plain JavaScript modules and canvas, with no build step
and nothing loaded from other sites. The JSON interface is read-only: `/api/status`, `/api/signals`,
`/api/signals/{id}`, `/api/groups`, `/api/recordings`, `/api/recordings/{id}`, `/api/bands`, `/api/slices`,
`/api/quiet/{recording}`, `/api/spectrum`, `/api/waterfall/{recording}`, `/api/detectors` and `/api/cut`.
Views: progress and disk, the whole spectrum with signals marked, a sortable and filterable signal list, recordings
with gain, gaps and waterfall even when nothing was found in them, one signal with every measurement, all its evidence
and its history, what the country pack says about its band and channel, groups of unknowns, and the detector list with
test status.

It has no login. The documentation publishes the port on 127.0.0.1 and explains how to open it to a home network. The
`Host` header must be `localhost`, an IP address or a name listed in the configuration; this stops a hostile web site
from reaching the page through the user's browser. Raw samples hold whatever was on air, so `/api/cut` answers only a
connection from the same machine, unless `[web] share_samples = true`. The address of the connection decides, because
anyone can write any `Host` header. In Docker that address can be the bridge for everybody, so there a cut always needs
the setting. The documentation says not to open the port to a network that is not trusted. A cut is
limited to 100 MB, one at a time. The page does not show the configured location.

### Benchmark

Each type has a **generator** that builds its waveform from the published standard, separate from the detector's file. A
**scene** is a slice of noise with several signals placed at known frequencies and times, plus negative scenes: noise
only, steady combs, pulsed combs, carriers, and strong neighbours. Negative scenes are placed in the busiest planned
bands (airband, business radio, 433 and 868 MHz). Each signal is made at several signal-to-noise ratios with random
frequency error, timing, filtering and content. Scenes go through the whole analysis, not through single detectors.

For each type and ratio the report gives: found at all, named correctly, level reached, wrong name, and how many times
other things were given this name. "Named correctly" means the type itself or one of its children. It is written to
`docs/benchmark.md`.

**The bar**, at 15 dB in the signal's own width: a detector that aims for `decoded` or `measured` is right in at least
90% of trials, its type is given to other signals in at most 1% of trials, and it gives no `decoded` or `measured` name
in a negative scene. A type that misses the bar is **experimental**. That status, the CI floor and the CI false-name
limit for each type live in `data/quality/<family>.toml`, which ships with the program. The naming step reads it and
caps evidence for an experimental type at `likely`; the page says when a cap was applied.

*   **CI profile**: small slices at 2.4 million samples a second, two ratios (10 and 20 dB) and fixed random seeds.
    CI runs four trials per type and ratio, or eight for types with a positive floor below 90%. Types that need more
    than 10 seconds of signal, such as FT8, run in the full profile only. CI uses the [benchmark floor rule](../benchmark.md)
    to reject too few right names. It also fails if wrong names are too frequent for the false-name limit in the quality
    file, any negative scene yields a `decoded` or `measured` signal name, or `likely`
    signal names in negative scenes exceed 1 in 20 candidates. `bench --update-quality` writes both numbers for a new
    type from a measured run; the file is reviewed like code. A type without an entry fails.
*   **Local profile**: `bench --background FOLDER` adds generated signals to the user's own recordings, so that real
    interference is part of the test. Only totals per type are printed. Its results are not published with small counts,
    because those could hint at what is on air locally.
*   **Full profile**: 0 to 30 dB in 5 dB steps, 40 trials, and some scenes at 10 million samples a second. It runs
    weekly and before a release, and writes the published table.

A generator and a detector written by the same person can share a mistake. So where an independent decoder exists
(multimon-ng, rtl_433, readsb, direwolf, dsdcc), a test feeds it our generated signal. The benchmark table says which
types have that check. Real recordings are used only on the owner's machine; the documentation states which detectors
were tried on them, with no details.

### Container

One image, for amd64 and arm64, based on the Debian slim Python 3.15 image. It adds Debian's packages of rtl-sdr,
libairspy, multimon-ng and rtl_433. Most are GPL, run as separate programs, and keep their own licences: the image
carries the licence texts and a third-party list, and each release publishes the matching source packages. The image is
not described as MIT as a whole. It runs as a non-root user; the documentation shows how to pass a USB device.
Dependencies that Debian does not package are left out of version 1.

## Alternatives Considered

### Alternative A: one process with threads

*   **Pros**: least code, no queue.
*   **Cons**: a leak or a large slice stops recording as well. This happened in the prototype.
*   **Reason for Rejection**: Rejected by author: lost recording time cannot be recovered, while late analysis can.

### Alternative B: a message broker or PostgreSQL

*   **Pros**: several machines could share work.
*   **Cons**: more services for a home user to run and back up.
*   **Reason for Rejection**: Rejected by author: the queue holds tens of items, and SQLite's atomic update is enough.
    Copying files covers a second machine.

### Alternative C: build on GNU Radio

*   **Pros**: many existing blocks and decoders.
*   **Cons**: GPL, large, tied to the system Python, and awkward to run over saved files with random access.
*   **Reason for Rejection**: Rejected by author: the core would have to become GPL and each detector a flowgraph, which
    raises the bar for contributors.

### Alternative D: wrap existing decoders only

*   **Pros**: quick, and each is well tested by others.
*   **Cons**: almost none can report type without content; many need fixed rates; they say nothing about types they do
    not know, and running all of them on every candidate is slow.
*   **Reason for Rejection**: Rejected by author as the main method: used only where they add types that we would not
    write, and in tests.

### Alternative E: a trained classifier

*   **Pros**: could put a name to waveforms with no written rule.
*   **Cons**: published work ([O'Shea and others, 2018](https://arxiv.org/abs/1712.04578)) reports 64 to 80% on
    over-the-air signals after training on synthetic data, against 95.6% when trained over the air. Those classes are
    modulations, not services. The best-known dataset is licensed for non-commercial use only. We have no labelled real
    data that may be published.
*   **Reason for Rejection**: Rejected by author for version 1: the benchmark will show which types rules miss. If one
    is added it is a detector like any other and may report no more than `likely`.

### Alternative F: results as JSON files

*   **Pros**: simple, easy to inspect.
*   **Cons**: the prototype kept JSON and a database built from it, and had to rebuild one from the other on each start.
*   **Reason for Rejection**: Rejected by author: one store of results is enough, and samples allow a rebuild.

## Non-Functional Requirements

*   **Memory**: a record process stays under 200 MB while the disk keeps up, and holds up to 512 MB more when it does not. The
    prepare child is limited to 1 GB and each examine child to 2 GB by default (`analysis.memory_mb`), and they size their blocks and channel
    batches to fit. With one of each, the whole program needs about 4 GB.
*   **Speed**: a trial of the survey transform in numpy, on one core of an arm64 cloud server, took about 0.4 seconds
    per second of 10 MS/s samples and 0.04 at 2.4 MS/s. zstd took under 0.04. Targets on one core, per second recorded:
    prepare takes at most 0.8 seconds at 10 MS/s; examine takes at most 1 second at 2.4 MS/s and 3 seconds at 10 MS/s.
    So examining a 10 MS/s sweep falls behind, by design, and finishes after the recording does.
*   **Disk**: raw 10 MS/s 16-bit samples take 40 MB a second until prepared, and about 12 MB a second after. One
    60-second pass from 24 to 1,766 MHz in 8 MHz slices is about 220 recordings and 160 GB, up to 360 GB if every slice
    needed 16 bits. It takes 3.7 hours of listening, plus a few seconds a slice for tuning and gain tests. `plan` shows
    the range.
*   **Failure**: power loss can lose the capture in progress and no finished recording. See "Order of writing".
*   **Privacy**: no telemetry and no outbound network access, except the fetch command when the user runs it.
*   **Compatibility**: before 1.0 the catalogue may need a `reanalyse` after an upgrade. Recordings stay readable.

## Risks

| Risk | What we do |
| --- | --- |
| False names from local interference | interference detectors run on every slice; negative scenes gate CI |
| A generator repeats a detector's mistake | independent decoder checks; status per detector is public |
| Breadth leads to many shallow detectors | first-tier families must meet the bar; a detector that misses it is capped at `likely` and marked experimental |
| A user breaks the law by reading messages | content is off, named per type, and explained; speech transcription requires a separate offline command |
| The page is exposed: it has no login | local by default, `Host` check, samples only to localhost, read-only interface |
| Hostile input: imported files, or radio signals crafted to break a decoder | import checks sizes and types and never unpickles; decoders run in a child with limits, as a non-root user with no added rights |
| Examine falls far behind on a 10 MS/s sweep | expected and shown on the page; it does not hold raw samples or stop recording |
| Disk fills | estimated before the start, recording pauses, nothing is lost |
| A country pack leaks personal data | the build step allow-lists columns and names; a test checks the shipped file |
| A decoder prints message text | one wrapper, output never logged, marker-string test |
| A slow or crashing detector blocks the queue | ended after 120 seconds without progress, and turned off for that recording |

## Related work

We will write our own small SigMF reader and writer, because the reference library is LGPL and does not read compressed
data. TorchSig (MIT) generates training signals but needs PyTorch and has no protocol framing. The signal lists of SigID
wiki and Artemis have no open licence, so the page links to them and copies nothing.

## Future Improvements

*   SoapySDR as a source, and detectors loaded from other packages.
*   Retuning by a known offset to tell receiver artefacts from real signals.
*   Extra visits to slices where an earlier pass heard most.
*   More country packs. Detectors for bands above 1766 MHz.

## Detailed Implementation Plan

The work lands in phases. Each leaves `just check` green. From Phase 5 on the program runs end to end. All files are new
except `README.md`, which is replaced. Python product modules are written relative to `src/airsweeper/`; every other
path is relative to the repository root. Runtime dependencies are numpy, scipy, starlette and uvicorn. zstd comes from
the standard library (`compression.zstd`, Python 3.14 and later; the project uses 3.15). Development dependencies are
pytest, httpx, ruff and ty.

`just check` runs formatting, ruff, ty, pytest and the leak scan. `just bench` runs the CI benchmark profile. `just
image` builds the image.

**A family** is a group of related types with one owner. Its name fixes its files: `detectors/<family>.py`,
`synth/<family>.py`, `data/types/<family>.toml`, `data/quality/<family>.toml` and `tests/detectors/test_<family>.py`. So
a contributor adds up to five files and edits none.

### Fixed interfaces

These names are frozen at the end of Phase 6, after five families have used them on synthetic and file sources. Until
then a change is made in the same commit as every use. Candidate edges, centres, and a recording's centre and rate are
integers in Hz. Other frequencies and rates are floats in Hz. Times are seconds from the start of the recording. Levels
are dB relative to full scale. A signal-to-noise ratio is signal power over noise power inside the candidate's own
width.

```python
# model.py
class Certainty(IntEnum): UNKNOWN = 0; LIKELY = 1; MEASURED = 2; DECODED = 3
@dataclass(frozen=True)
class Span: start: float; stop: float
@dataclass(frozen=True)
class Candidate:
    id: int                                         # position in the list; the core numbers new ones from slice detectors, which pass -1
    low_hz: int; high_hz: int; centre_hz: int
    snr_db: float; peak_db: float; duty: float      # duty: share of the recording on air
    spans: tuple[Span, ...]                         # times on air in 2 ms steps; beyond 2,000 the closest are merged
    origin: Literal["steady", "burst", "scan", "fold", "detector"]    # how the search came to it
    teeth: tuple[int, ...] = ()                     # for a comb: the centre of each line
@dataclass(frozen=True)
class Fact:                                         # exactly one of the three forms
    unit: str = ""; low: float | None = None; high: float | None = None    # a number in a range
    flag: bool = False                                                     # true or false
    words: frozenset[str] = frozenset()                                    # one of these words
@dataclass(frozen=True)
class Measurements:                                 # made by the core for every examined channel; stored; used by the band-plan step and by grouping
    occupied_hz: float; burst_s: float; repeat_s: float | None; envelope_cv: float; carrier_fraction: float
    deviation_hz: float; levels: int; line_hz: float | None; line_db: float
    waveform: frozenset[str]                        # of "carrier", "constant_envelope", "on_off", "noise_like", "sidebands"
@dataclass(frozen=True)
class Evidence: ...                                 # as in "Detectors"

# survey.py
@dataclass
class Survey:
    centre_hz: int; rate_hz: int; seconds: float; usable_hz: int; clip: float
    freqs: NDArray[float64]          # bin centres, absolute Hz
    mean_db: NDArray[float32]; floor_db: NDArray[float32]; max_db: NDArray[float32]
    waterfall_db: NDArray[float16]   # rows of 100 ms by freqs
    row_s: float; burst_row_s: float # true lengths of a waterfall row (about 100 ms) and a burst row (about 2 ms)
    averages: float                  # independent transforms in one burst row
    bursts: NDArray[uint8] | None    # rows of burst_row_s by groups of 4 bins; half-dB steps from 10 dB under the floor; None when loaded from disk
    burst_freqs: NDArray[float64]

# channel.py
class Channel:
    candidate: Candidate; rate_hz: int; iq: NDArray[complex64]; times: tuple[Span, ...]; noise_power: float
    # computed on first use, then kept
    envelope: NDArray[float32]                      # |iq|
    phase_step_hz: NDArray[float32]                 # instantaneous frequency, one shorter than iq
    active: NDArray[bool_]                          # samples on air
    active_iq: NDArray[complex64]                   # iq[active]
    measurements: Measurements
    def audio_fm(self, rate_hz: float) -> NDArray[float32]          # discriminator output in Hz of deviation, zero when off air
    def audio_am(self, rate_hz: float) -> NDArray[float32]          # envelope less its mean, divided by its mean
    def resampled(self, rate_hz: float) -> NDArray[complex64]
    def line(self, kind: Literal["envelope", "transition"], hz: float, tol_hz: float) -> float
        # height in dB, over the local median, of a spectral line in |iq|^2 or in |change of phase_step_hz|

# detectors/base.py
class ToolError(Exception): ...                                      # argv[0], and "crash", "timeout", "exit" or "missing"
class SliceSubject:
    survey: Survey; candidates: tuple[Candidate, ...]
    def read(self, start_s: float, seconds: float) -> NDArray[complex64]                      # full-rate samples
    def tune(self, centre_hz: float, width_hz: float, start_s: float, seconds: float, rate_hz: float) -> NDArray[complex64]
class Context:
    centre_hz: int; rate_hz: int; seconds: float
    def run_tool(self, argv: Sequence[str], data: bytes, suffix: str, timeout: float) -> bytes
        # writes data to input<suffix> in a new folder, puts its path where argv has "{input}", returns at most 4 MB of stdout

# synth/base.py
class Generator(Protocol):
    type: str; rate_hz: float; width_hz: float; band_hz: tuple[int, int]; min_seconds: float
    markers: tuple[str, ...]                                           # text and numbers placed inside the message, for the privacy test
    def make(self, rng: numpy.random.Generator, seconds: float) -> NDArray[complex64]   # unit power while on air, zero elsewhere

# sources/base.py
@dataclass(frozen=True)
class RadioInfo: driver: str; low_hz: int; high_hz: int; rates: tuple[int, ...]; usable: float; gains: tuple[float, ...]; format: str
@dataclass(frozen=True)
class Capture: samples: int; dropped: int | None; start: datetime; elapsed: float; gaps: tuple[tuple[int, int], ...]   # place in the file, samples missing there
class Source(Protocol):
    def describe(self) -> RadioInfo: ...
    def capture(self, centre_hz: int, rate_hz: int, seconds: float, gain: float, path: Path) -> Capture: ...
```

**Channel rates.** A channel's rate is the smallest of 25, 50, 100, 250 and 500 kHz, 1 MHz and 2.4 MHz that is at least
twice the candidate's width, or the recording's own rate if that is lower. Candidates wider than 1.2 MHz get no channel;
only slice detectors see them, and the core makes their `Measurements` from 0.5 seconds of full-rate samples. At rates
up to 50 kHz at most 20 seconds are kept, otherwise at most 4 million samples.

**The band-plan step** is a function in `naming.py`, not a detector: `bandplan_evidence(candidate, measurements, plan,
types) -> Evidence | Hint | None`. No detector is given the band plan.

### Core methods and starting values

Values marked * are starting points. They are tuned in Phase 6 on generated scenes, then on real recordings with the
local profile, and every change goes with a benchmark run.

| Step | Method |
| --- | --- |
| Transform | Hann window, no overlap, size = the power of two nearest rate / 1,220 Hz. A full-scale tone reads 0 dB. The first 50 ms after tuning are skipped. A burst row is the whole number of transforms nearest 2 ms and a waterfall row the whole number of burst rows nearest 100 ms; the survey stores the true lengths, and all times use them |
| Floor | per bin, the median over the 100 ms rows; then the 25th percentile over 401 neighbouring bins; corrected so that pure noise reads within 0.3 dB of its true level. Where that is 3 dB over the 10th percentile of 4,001 bins, and a step of 1 dB* in 100 kHz bounds the raised part, the lower value counts |
| Steady search | a bin is hit when its mean is 3 dB* over the floor, or the mean of its strongest 1% of rows (at least 3) is 5 dB*. Hits less than 5 bins apart join. A join wider than 20 kHz is split where the profile dips 8 dB* between peaks |
| Burst search | a cell is hit above the level that pure noise passes once per recording, taken from the chi-squared distribution for the number of averages. It grows into neighbours above 4 dB*. Patches whose centres are within a quarter of their width or 5 kHz join as one candidate with several spans |
| Scan | a box is hit 9 standard deviations* of its noise above the 490 kHz around it, and 2.5 times* that beside a steady line. Noise alone reaches about 6. Of boxes that touch, the one furthest over its limit stays |
| One list | a burst patch that overlaps a steady candidate by half its width adds its spans to it; otherwise it is a new candidate |
| Order | strongest first; every fourth place goes to the weakest or shortest left; interference last |
| Channeliser | overlap-save with blocks of about one million samples and 10% overlap, pass band 1.4 times the candidate's width with raised-cosine edges, phase continuous across blocks. At most 512 MB of channels at a time |
| Steady comb | 8 or more steady narrow candidates (under 60 kHz, on air over 85%) at one spacing between 20 and 320 kHz, each within 4 kHz of its place, no two missing in a row. Spacings within 125 Hz of 6.25, 12.5, 25, 50, 100 or 200 kHz are left alone |
| Pulsed comb | 8 or more candidates whose on-air patterns match (correlation 0.8* or more) over at least 1 MHz, with three or more bursts |
| Repeats | at least 5 bursts and half of those expected, 0.25 s or more apart, in boxes of 3 to 55 ms and 5 to 40 kHz. The chance is binomial, times the number of pairs, columns and boxes tried. Bursts that come in bunches, or at a faster rate, do not count |
| Hopping | 5 or more channels with repeats at one interval (within 0.5%), or 12 or more bursts of about one length on 5 or more channels. For those bursts the cycle is the lag at which they return to their channel more often than if the channels were dealt out at random (Poisson). A channel must show in the even and in the odd cycles, and the channels must share slots. If there is no cycle, a shared clock is enough (Rayleigh test) |
| Merge | centres within a quarter of the smaller width or 1.5 kHz, whichever is larger, and widths within a factor of two. Wide types join across slices when their edges meet within 200 kHz. Combs join when spacings agree within 0.5% |
| Unknown groups | equal `levels` and `waveform`; width, burst length and deviation within a factor of 1.5; repeat within 1.2; envelope variation within 0.1; line within 1%. A value missing on both sides matches |
| Gain | five settings spread over the radio's range, 0.4 seconds each; clipping under 1 in 10,000; the lowest within 1 dB of the best ratio on the 40 strongest bins; the middle setting if nothing is heard |

### File formats

```toml
# config.toml (every key, with its default)
country = "generic"
[storage]
reserve_gb = 20          # free space always left
limit_gb = 0             # 0 means no limit
lossless = false
delete_oldest = false
[analysis]
memory_mb = 2048
time_factor = 10         # examine may take this many times the recording length, and at least 5 minutes
[web]
listen = "127.0.0.1"     # the image sets 0.0.0.0 through AIRSWEEPER_LISTEN
port = 8080
hosts = []               # extra names accepted in the Host header
share_samples = false
[content]
store_for = []           # type ids
[location]               # optional; used only to sort possible users
latitude = 0.0
longitude = 0.0
[[radio]]                # none listed: use every radio found
label = "main"
driver = "airspy"        # airspy or rtlsdr
serial = ""
rate_hz = 0              # 0 means the driver's best
gain = "auto"            # or a number
low_hz = 0
high_hz = 0
[[pass]]                 # none listed: quick (10 s) then dwell (60 s)
name = "quick"
ranges_mhz = []          # none: everything the radio reports
seconds = 10
visits = 1
gain = ""                # "" follows the radio's setting; "auto" or a number wins over it
```

```toml
# data/types/fourfsk.toml
[dmr]
label = "DMR"
parent = "digital-voice"
kind = "signal"              # signal, interference or artefact
recognition = "detector"     # or "none"
description = "Digital two-way radio with two time slots."
widths_hz = [7000, 14000]    # smallest and largest
waveform = ["constant_envelope"]
wide = false

# data/quality/fourfsk.toml (written by "bench --update-quality")
[dmr]
experimental = false
floor = 0.9                  # smallest share named correctly in the CI profile
false_limit = 0.01
tested = "synthetic"         # or "real" or "untested"
crosscheck = "dsdcc"         # or ""

# data/packs/uk/bandplan.toml
[[band]]
low_hz = 446000000
high_hz = 446200000
name = "PMR446 walkie-talkies"
types = ["nfm-voice", "dmr", "dpmr"]
raster_hz = 6250
offset_hz = 0
source = "Ofcom IR 2009"
```

A recording is named `<UTC start as YYYYMMDDTHHMMSSmmmZ>_<centre in kHz>_<radio label>`. Its metadata has the standard
SigMF fields plus `airsweeper:gain`, `airsweeper:scale` (stored = round(original × scale)), `airsweeper:scale_reason`,
`airsweeper:dropped`, `airsweeper:gaps` (place in the file and samples missing there), `airsweeper:pass`, `airsweeper:file` (the sample file's name), `airsweeper:synthetic` and
`airsweeper:removed`. The archive is a series of zstd frames of one second each; `airsweeper:frames` lists their byte
offsets. `spectra/<name>.npz` holds `freqs`, `mean_db`, `floor_db`, `max_db` and `waterfall_db` as half-dB `uint8`, and
the survey version.

### Catalogue schema

```sql
PRAGMA user_version = 3;      -- raised by the numbered statements in CHANGES in catalogue.py
CREATE TABLE radio(id INTEGER PRIMARY KEY, label TEXT NOT NULL UNIQUE, driver TEXT NOT NULL);
CREATE TABLE pass(id INTEGER PRIMARY KEY, name TEXT NOT NULL, settings TEXT NOT NULL, started TEXT NOT NULL, finished TEXT);
CREATE TABLE recording(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, radio INTEGER NOT NULL REFERENCES radio, pass INTEGER REFERENCES pass,
  centre_hz INTEGER NOT NULL, rate_hz INTEGER NOT NULL, usable_hz INTEGER NOT NULL, start TEXT NOT NULL, seconds REAL NOT NULL, format TEXT NOT NULL,
  gain REAL, dropped INTEGER, state TEXT NOT NULL CHECK(state IN ('ready','preparing','prepared','examining','done','failed','removed')),
  attempts INTEGER NOT NULL DEFAULT 0, error TEXT, bytes INTEGER NOT NULL, synthetic INTEGER NOT NULL DEFAULT 0, scale REAL,
  visit INTEGER NOT NULL DEFAULT 0, part INTEGER NOT NULL DEFAULT 0, UNIQUE(pass, radio, centre_hz, visit, part));
CREATE TABLE analysis(recording INTEGER PRIMARY KEY REFERENCES recording ON DELETE CASCADE, code_version TEXT NOT NULL, survey_version INTEGER NOT NULL,
  finished TEXT NOT NULL, took_s REAL NOT NULL, floor_db REAL NOT NULL, clip REAL NOT NULL, not_examined INTEGER NOT NULL, turned_off TEXT NOT NULL DEFAULT '[]');
CREATE TABLE signal(id INTEGER PRIMARY KEY AUTOINCREMENT, centre_hz INTEGER NOT NULL, width_hz INTEGER NOT NULL, type TEXT, certainty INTEGER NOT NULL,
  first TEXT NOT NULL, last TEXT NOT NULL, visits INTEGER NOT NULL, best_snr_db REAL NOT NULL, disputed INTEGER NOT NULL, unknown_group INTEGER REFERENCES unknown_group,
  suspect TEXT);      -- new in 3: why it was perhaps made in the receiver, as in receiver.py
CREATE TABLE signal_type(signal INTEGER NOT NULL REFERENCES signal ON DELETE CASCADE, type TEXT NOT NULL, certainty INTEGER NOT NULL,
  visits INTEGER NOT NULL, last TEXT NOT NULL, PRIMARY KEY(signal, type));
CREATE TABLE observation(id INTEGER PRIMARY KEY AUTOINCREMENT, recording INTEGER NOT NULL REFERENCES recording ON DELETE CASCADE, signal INTEGER REFERENCES signal ON DELETE SET NULL,
  low_hz INTEGER NOT NULL, high_hz INTEGER NOT NULL, centre_hz INTEGER NOT NULL, snr_db REAL NOT NULL, peak_db REAL NOT NULL, duty REAL NOT NULL, bursts INTEGER NOT NULL,
  type TEXT, certainty INTEGER NOT NULL, disputed INTEGER NOT NULL, hint TEXT, examined INTEGER NOT NULL, inside INTEGER NOT NULL DEFAULT 0, capped INTEGER NOT NULL DEFAULT 0, measurements TEXT, teeth TEXT, spans TEXT NOT NULL,
  found TEXT, basis TEXT);      -- new in 2: how it was found and what its name rests on, as in model.py; empty when an older version analysed it
CREATE TABLE evidence(id INTEGER PRIMARY KEY, observation INTEGER NOT NULL REFERENCES observation ON DELETE CASCADE, detector TEXT NOT NULL, version INTEGER NOT NULL,
  type TEXT, certainty INTEGER, score REAL, facts TEXT NOT NULL, error TEXT);
CREATE TABLE content(observation INTEGER NOT NULL REFERENCES observation ON DELETE CASCADE, detector TEXT NOT NULL, text TEXT NOT NULL);
CREATE TABLE unknown_group(id INTEGER PRIMARY KEY, signature TEXT NOT NULL, size INTEGER NOT NULL);
CREATE TABLE status(part TEXT PRIMARY KEY, state TEXT NOT NULL, detail TEXT NOT NULL, updated TEXT NOT NULL);   -- what each radio and job is doing
CREATE INDEX recording_state ON recording(state, start); CREATE INDEX observation_centre ON observation(centre_hz);
CREATE INDEX observation_signal ON observation(signal); CREATE INDEX observation_recording ON observation(recording);
CREATE INDEX evidence_observation ON evidence(observation); CREATE INDEX signal_centre ON signal(centre_hz);
```

Foreign keys are on. Ids are never used twice. JSON columns hold objects with the field names used above.

### JSON interface

All are `GET`. Errors are `{"error": "<text>"}` with 400 for a bad parameter, 403 for a refused host or cut, 404 for an
unknown id and 409 while another cut runs.

| Path | Parameters | Returns |
| --- | --- | --- |
| `/api/status` | | version, synthetic, parts (from `status`), recordings by state, disk used and free, current pass and slices done |
| `/api/signals` | `low`, `high`, `type`, `certainty`, `kind`, `group`, `found`, `basis`, `sort`, `limit` (500, at most 5,000), `offset`, `prefix` | total and signal rows with label, family, kind, band and "also heard as"; with `prefix=1`, ordered-id checks for joining pages |
| `/api/signals/{id}` | | the signal, its observations with measurements and evidence, covering recordings, neighbours, band and channel, possible users, and content for the types switched on |
| `/api/groups` | `limit`, `offset` | unknown groups with size, signature and signal ids |
| `/api/recordings` | `state`, `low`, `high`, `limit`, `offset` | total and a page of recordings: times, gain, scale, dropped samples, state, counts, whether samples are still kept |
| `/api/recordings/{id}` | | one recording with the same fields as a list entry, even when it is outside the first page |
| `/api/bands` | `low`, `high` | the pack's bands, allocations and channel names |
| `/api/slices` | | per centre and radio: visits, seconds, floor, gain, clipping, not examined, detectors turned off |
| `/api/quiet/{recording}` | | the slice of that recording: how many recordings were averaged, what was found, and the levels above which nothing else was |
| `/api/spectrum` | `low`, `high`, `points` (2,000) | frequency, highest and mean level over the floor, by radio |
| `/api/waterfall/{recording}` | `low`, `high`, `columns` (800) | rows of half-dB levels in base64, and the gaps in seconds |
| `/api/detectors` | | per type: label, detector, available, experimental, tested, benchmark numbers |
| `/api/cut` | `recording`, `low`, `high`, `start`, `seconds` | a tar with a SigMF pair, 100 MB at most |

The Spectrum list refreshes its whole prefix until it reaches the page limit. It then appends only when `prefix.before`
for the new page matches `prefix.through` from the last page for the same filters and sort. The checks cover the order
and membership of the rows, not changes to their details. If they do not match, or `prefix` is null because the offset
is past the end, the list restarts at the first page. Each response uses one read transaction; the server keeps no snapshots.

### Commands

Every command takes `--country PACK`, `--data FOLDER` (default `/data` in the image, else `./airsweeper-data`) and
`--config FILE`. Exit code 0 is success, 1 a failure, 2 a usage or configuration error.

| Command | Options | Does |
| --- | --- | --- |
| `plan` | `--pass NAME` | prints slices, hours, disk (low and high), memory |
| `run` | `--pass NAME` | supervisor for record, analyse and web |
| `record` | `--radio LABEL`, `--pass NAME` | captures |
| `analyse` | `--once` | works through jobs; `--once` stops when none are left |
| `web` | | serves the page |
| `demo` | `--seconds N` | makes or copies the synthetic recordings, analyses them, serves the page |
| `import` | `PATH...`, `--move` | checks and copies SigMF recordings in |
| `reanalyse` | `--names`, `--low`, `--high`, `--type`, `--since` | puts recordings back, or renames from stored evidence |
| `cut` | `--low`, `--high`, `--out`, `--start`, `--seconds` | writes that range from every recording that covers it |
| `export` | `RECORDING`, `--out` | writes a standard, uncompressed SigMF pair |
| `remove` | `--before DATE`, `--low`, `--high`, `--yes` | deletes samples and keeps results: metadata is marked removed first, then the row, then the file |
| `detectors` | `--markdown` | lists types, detectors and status; writes `docs/detectors.md` |
| `bench` | `--profile ci\|full\|local`, `--family`, `--background FOLDER`, `--update-quality`, `--out` | benchmark |
| `fetch-register` | | downloads the current Ofcom file, applies the same filter as the bundled snapshot, and stores the result in `reference/`, where it replaces the snapshot |
| `doctor` | | reports radios found, programs missing, disk speed and free space |

### Detector specifications

Each row gives what the detector looks for. Constants are taken from the source named, not from memory; where a standard
and a program disagree, the standard wins and the test names it. "Rule" is what gives the aimed level. Sync words are
correlated in both polarities. Each lane adds its declared facts from the last column.

| Family | Types | Constants and source | Rule | Facts |
| --- | --- | --- | --- | --- |
| timing | hopping, repeating | no standard; the clock is measured | measured: see "Core methods" | cycle, hop time, slots, channels, spacing, order; interval, bursts heard and expected |
| interference | comb-steady, comb-pulsed, pulses, carrier | see "Core methods" | as there; carrier: over 85% on air, and no modulation: 99% of power within 10 Hz of the centre over 1 second, no line in the envelope within 30 dB of the carrier | spacing, teeth, repeat rate |
| artefact | centre-spike, image, overload | the recording's own centre and rate | spike: within 2 bins of the centre in every row; image: a mirror at least 25 dB weaker, measured when its conjugate modulation matches; overload: clipping over 1 in 1,000 | level |
| analogue | am-voice, nfm-voice, ssb-voice, with tones | CTCSS list and DCS 134.4 bit/s, 23-bit Golay (ETSI TS 103 236) | AM: carrier with matching sidebands and speech-like envelope over 300 to 3,000 Hz; FM: constant envelope with speech-like audio; a tone held for 0.7 s confirms | tone, code, deviation |
| broadcast | wfm, rds | pilot 19 kHz, RDS 57 kHz, 1,187.5 bit/s, block syndromes (IEC 62106) | wfm measured by pilot; rds decoded by 5 blocks in sequence | stereo, blocks |
| fourfsk | dmr, dpmr, nxdn, p25-1, p25-2, ysf, dstar, m17 | sync words from ETSI TS 102 361-1, TS 102 658, TIA-102 and the M17 specification; rates 2,400, 4,800 and 6,000 a second | measured: 3 syncs at frame spacing with at most 2 symbol errors. decoded: DMR slot type (Golay) and CSBK checksum, P25 NID (BCH), YSF FICH, D-STAR header and M17 LSF checksums | rate, deviation, slots, colour code |
| tetra | tetra-down, tetra-up | 18,000 symbols/s, training sequences (ETSI EN 300 392-2, 9.4.4) | line at 18 kHz of 15 dB, width over 15 kHz, and a training sequence in 10% of slots | slots used |
| trunking | dmr-tier3, p25-control, mpt1327, edacs, smartnet | ETSI TS 102 361-4, TIA-102, MPT 1327 (1,200 bit/s, 1,200 and 1,800 Hz) | repeated control frames, or three checked MPT traffic words | rate |
| paging | pocsag, flex, ermes | POCSAG sync 7CD215D8, BCH(31,21), 512, 1,200 and 2,400 bit/s (ITU-R M.584); FLEX through multimon-ng; ERMES ETS 300 133-4 | POCSAG needs sync and eight checked words, or at 512 bit/s four exact words by tone energy (five for a damaged sync) | rate, batches |
| tones | dtmf, zvei, ccir, eea | through multimon-ng | a valid sequence of 3 or more | digits counted, never which |
| aviation | acars, vdl2, vor, ils, dme, uat | ICAO Annex 10; ARINC 618 | ACARS decoded by checksum; VDL2 by its 16-symbol start; VOR by 30 Hz and 9,960 Hz; ILS by 90 and 150 Hz; DME by pulse-pair spacing | messages, tone depth, pair spacing |
| modes | mode-s, ads-b | preamble and CRC-24 (ICAO Annex 10 vol IV) | decoded by 3 frames with a good checksum | frames, strongest level |
| hdlc | ais, ax25-1200, ax25-9600, aprs | HDLC flag and CRC-16; ITU-R M.1371; AX.25 2.2 | decoded by one good frame of 10 bytes or more | frames |
| dsc | dsc-vhf | 1,300 and 2,100 Hz, 1,200 baud, 10-bit symbols (ITU-R M.493) | phasing sequence and symbol check | calls |
| sondes | rs41, dfm, m10, m20, imet, lms6, meisei | frame headers from published sonde research | measured by two headers at frame spacing; RS41 decoded by block checksum | frames |
| lora | lora, meshtastic, meshcore, lorawan | chirps with bandwidths 62.5, 125, 250 and 500 kHz, factors 5 to 12 | measured by six equal up-chirps and the down-chirps, with a checked explicit header required for weak chirps. Meshtastic by its sync word and presets; MeshCore and LoRaWAN likely, by channel, bandwidth, factor and sync word together | bandwidth, factor, sync word, payload length, coding rate, CRC flag |
| srd | sigfox, zwave, wmbus, x3d, paired-fsk, zigbee-subghz, ook-device, fsk-device | ITU-T G.9959; EN 13757-4; the X3D notes in rtl_433; Zigbee 05-3474-23 annex D.12 | sync word; for smart meter Zigbee also the channel plan; checksum for decoded; plain OOK and FSK by pulse timing, likely | rate, deviation, kind of message (X3D) |
| sensors | the rtl_433 groups: weather, tyre, remote, meter, alarm, other | through rtl_433 at 250 kHz (433 MHz) and 1 MHz (868 MHz) with `-Y minsnr=5` and a `minlevel` set to the noise, or lower for a weak signal | decoded by a protocol with its own checksum | events, group, protocol |
| cellular | gsm, gsm-r, lte, nr | 3GPP TS 45.002 (tone at +67.7 kHz, frames of 4.615 ms), 36.211, 38.211 | GSM by its tone at frame spacing; LTE and NR by cyclic prefix, then primary sync signal | spacing, sync period |
| ofdm | dab, dvb-t, dvb-t2 | ETSI EN 300 401, 300 744, 302 755 | cyclic prefix 8 times* its surroundings; DAB also needs its null symbol every 96 ms | prefix ratio, mode |
| amateur | cw, rtty, psk31, ft8, sstv | 45.45 baud and 170 Hz; 31.25 baud; Costas array; 1,900 and 1,200 Hz | the named structure, for 5 seconds or more | speed, shift |
| satellite | lrpt, inmarsat-c, iridium, beacon-406 | 72 and 80 ksymbol/s; 1,200 symbol/s; 25 ksymbol/s bursts; 400 bit/s | symbol-rate line or burst timing | rate |
| radar | radar-l, radio-mic | pulse length and repeat rate; width and pilot | equal pulses at a steady interval; microphones likely | pulse length, repeat rate |

### Phases

| Phase | Files | Proof |
| --- | --- | --- |
| 1 Repository | `pyproject.toml`, `uv.lock`, `.python-version`, `justfile`, `LICENSE`, `README.md`, `CONTRIBUTING.md`, `AGENTS.md`, `SECURITY.md`, `renovate.json`, `.gitignore`, `.github/workflows/ci.yml`, `codeql.yml`, `dependency-review.yml`, `scorecard.yml`, `.github/zizmor.yml`; from the public repository rknightion/agent-history, unchanged: `bin/leak-scan`, `bin/leak-terms-hash`, `bin/test_leak_scan.py`, `hooks/pre-commit`, `hooks/commit-msg`, `hooks/pre-push`, `leak-patterns.public.txt` | `just check` passes; a planted private term is refused |
| 1 Core types | `__init__.py`, `__main__.py`, `model.py`, `taxonomy.py`, `config.py`, `packs.py`, `data/packs/uk/bandplan.toml`, `data/packs/generic/bandplan.toml` | `tests/test_config.py`: unknown key, wrong type, no file. `tests/test_taxonomy.py`: parents exist, no cycles, no gaps or overlaps in the band plan |
| 2 Storage | `sigmf.py`, `catalogue.py`, `schema.sql` | `tests/test_sigmf.py`: round trip of four formats; the scaling rule on both sides of each limit; one-second random access. `tests/test_catalogue.py`: states, one-transaction replace, migration |
| 3 Signals | `synth/base.py`, `synth/scene.py`, `synth/analogue.py`, `synth/interference.py`, `synth/fourfsk.py`, `synth/ofdm.py`, `survey.py`, `candidates.py`, `channel.py` | `tests/test_survey.py`: floor within 0.3 dB. `tests/test_candidates.py`: 20 noise scenes give at most 20 burst patches; a 5 ms burst at 12 dB is found; two carriers 25 kHz apart stay two. `tests/test_channel.py`: a tone keeps its phase across blocks |
| 4 Naming | `detectors/__init__.py`, `detectors/base.py`, families interference, artefact, analogue, fourfsk, ofdm; `naming.py`, `merge.py` | `tests/test_naming.py`: each rule, an interference tie, a cap, a dispute, a fact that was not declared. `tests/test_merge.py`: two types on one channel, a wide signal over three slices, order does not matter |
| 5 Program | `analyse.py`, `sources/__init__.py`, `sources/base.py`, `sources/file.py`, `sources/synthetic.py`, `plan.py`, `record.py`, `supervise.py`, `cli.py`, `web/__init__.py`, `web/app.py`, `web/queries.py`, `web/static/index.html`, `app.js`, `charts.js`, `style.css` | `tests/test_jobs.py`: a kill between each pair of steps in "Order of writing"; a detector that kills the child; a corrupt file. `tests/test_record.py`: short capture, retry, pause at the reserve. `tests/test_web.py`: every path, a foreign host, a cut from another address. `tests/test_demo.py`: the demo lists its known signals |
| 6 Benchmark | `bench.py`, `data/quality/*.toml` for the families so far, `tests/test_privacy.py`, the `bench` job in `ci.yml` | CI profile passes; its run time is measured and the trial count set from it. Peak memory and time per recorded second are printed and compared with the targets. **The interfaces freeze here** |
| 7 Breadth | the five files of each remaining family, in parallel lanes: broadcast and cellular; tetra and trunking; paging and tones; aviation and modes; hdlc, dsc and sondes; lora, srd and sensors; amateur, satellite and radar. Also `tests/crosscheck/Dockerfile` and `tests/crosscheck/test_crosscheck.py` | each lane: its test file, its benchmark rows, and the cross-check where an independent decoder exists |
| 8 Radios | `sources/airspy.py`, `sources/rtlsdr.py` | `tests/test_sources.py` with a stand-in library and program. On an Airspy R2: 60 seconds with no dropped samples, and final disk use within the range that `plan` printed. This gate does not block phase 7 |
| 9 Reference data | `reference.py`, `data/packs/uk/register.csv.zst`, `allocations.json`, `channels.toml`, `NOTICE.md`; possible users added to `web/queries.py` and `app.js` | `tests/test_reference.py`: only allowed columns, every name passes the word list, no position on a blanked row |
| 10 Release | `Dockerfile`, `compose.yml`, `.dockerignore`, `THIRD_PARTY.md`, `.github/workflows/release-please.yml`, `publish.yml`, `release-please-config.json`, `.release-please-manifest.json`; `docs/index.md`, `getting-started.md`, `radios.md`, `configuration.md`, `detectors.md`, `benchmark.md`, `adding-a-detector.md`, `country-packs.md`, `law-and-privacy.md`, `operations.md` | the image builds on amd64 and arm64, runs `demo`, and lists the expected signals; the published image is pulled and run |

**Finding what is missing.** Phase 7 starts with a list of every signal type known to be used from 0 to 6 GHz, taken
from public signal catalogues and the UK frequency table. Types with no detector are entered with `recognition = "none"`
and a reason, so the page and documentation can say "we know of this and cannot name it yet". Early entries are HFDL,
NAVTEX, DRM, WSPR, Orbcomm, Inmarsat Aero, NB-IoT, TETRAPOL, amateur television and DECT.

**Getting started** covers, in Docker only: pull the image, run the demo and open the page; make a data folder; pass a
USB radio through; choose a country; read `plan`; run a first sweep; update; remove everything. Each command is run as
written before release, including a sample download through the published port.

A type file is added with its detector, so the test that every type has a detector holds in every phase. `bench
--update-quality` runs the full profile, with the experimental cap turned off, to set `experimental` (15 dB) and
`false_limit`; it then runs the CI profile to set `floor`, less a margin of 0.1. Types that run only in the full profile
have `floor = -1`, which CI skips. After lanes merge, one run of `bench --update-quality` on the combined tree rewrites
the quality files, because a new detector can change another type's false names.

**Register lookup.** `reference.py build INPUT.csv OUTPUT` reads the columns frequency, station type, channel width, ERP
and its unit, antenna height, emission code, company, product description, latitude and longitude, and uses the surname
and first-name columns only to drop rows. A company name is kept if one of its words, ignoring case and full stops, is:
ltd, limited, plc, llp, cic, council, university, college, school, academy, nhs, trust, hospital, police, fire,
ambulance, constabulary, authority, airport, port, harbour, railway, network, bbc, corporation, company, association,
society, club, ministry, agency, department, government. `possible_users(centre_hz, type, location) -> list` returns at
most 20 rows within 3 kHz (half a channel at 25 kHz spacing or more), nearest first when a location is set, then by
emission that fits the type.

### Verification Plan

*   **Every change**: `just check` and the CI benchmark profile.
*   **Detectors**: each type that has a detector and is not experimental is named at its aimed level at 20 dB, and noise
    gives no name.
*   **Privacy**: marker text and marker numbers from every generator appear nowhere in the catalogue, spectra, logs or
    JSON.
*   **Limits**: a prepare child stays under 1 GB and an examine child under 2 GB on a 60-second recording at 10 MS/s;
    both speed targets are checked in the full profile.
*   **Before release**: the full profile, the cross-checks, the leak scan over the whole history, and CUJ 1 to 5 by hand
    on the published image.


### Personal collection

The optional offline collection uses its own SQLite file. The survey database can still be rebuilt independently.
Sighting keys prevent repeat imports from adding counts. Entry aliases and user edits are separate from the automatic observations.
The database owns the media and the static site is a disposable copy. A SQLite backup captures both in one snapshot.
The web server never exposes the collection automatically. See [operations](../operations.md#keep-a-personal-signal-collection).

## Optional distributed harvest

The original harvest runs with SQLite alone. A distributed plan needs the search
extra, PostgreSQL with the search extensions, a dedicated empty search schema
`radio`, a private local spool per node and a common result mount. Each child
owns a single SQLite writer. Its local save never waits for another writer or a
search index. The queue and replica share a database so a load and its mark
commit together. One plan owns the replica. A [release move](../operations.md#move-a-shared-harvest-to-another-release)
keeps the original plan and ordinal as the source key even for a replacement.
The additional tables in `harvest/move_schema.py` separate the proposed reader
selection from the published winners. The supervisor filters requests before
starting a child. Each new attempt still seals a separate directory. Temporary
SQLite views select each reader from exactly one authenticated source and
keep its audio path. The replica importer and browser rebuild use those same
views. A recording replacement can change local event ids but not the source
key. The browser index records reader ownership even when a reader found
nothing. Reverting selects the original sources without decoding.

### Queue and replica

`harvest/leases.py` installs the queue at seed time. All times come from the
server. An empty node label controls the plan. The following is the DDL used
by the queue and the additional source table created by `harvest/replica.py`
after the ordinary search tables.

```sql
CREATE TABLE IF NOT EXISTS radio.harvest_control(
 plan text, node text, mode text NOT NULL CHECK(mode IN ('resume','pause','drain','stop')),
 hold_load boolean NOT NULL DEFAULT false,
 PRIMARY KEY(plan,node));
CREATE TABLE IF NOT EXISTS radio.harvest_transcript(
 event_key text PRIMARY KEY, body text NOT NULL, body_hash uuid NOT NULL);
CREATE TABLE IF NOT EXISTS radio.harvest_job(
 plan text, ordinal int CHECK(ordinal>0), cost double precision NOT NULL,
 memory_mib int NOT NULL CHECK(memory_mib>0), threads int NOT NULL CHECK(threads>0),
 only_node text, resume_node text, seconds double precision NOT NULL DEFAULT 0,
 fetched bigint DEFAULT 0, published bigint DEFAULT 0, accepted timestamptz,
 state text NOT NULL CHECK(state IN ('kept','ready','running','done','error')),
 node text, attempt bigint NOT NULL DEFAULT 0, heartbeat timestamptz, expires timestamptz,
 load_error text, crashes int DEFAULT 0,
 digest text, error text, loaded timestamptz, legacy_id bigint, artifact bigint,
 PRIMARY KEY(plan,ordinal),
 CHECK ((state='done')=(digest IS NOT NULL)),
 CHECK ((state='running')=(expires IS NOT NULL)));
CREATE INDEX IF NOT EXISTS harvest_available ON radio.harvest_job(plan,ordinal)
 WHERE state IN ('ready','running');
CREATE INDEX IF NOT EXISTS harvest_load ON radio.harvest_job(plan,ordinal)
 WHERE state='done' AND loaded IS NULL;
CREATE TABLE radio.harvest_source(
 source text PRIMARY KEY,
 recording_id int UNIQUE NOT NULL REFERENCES radio.recording ON DELETE CASCADE,
 digest text NOT NULL);
```

The control modes from least to most restrictive are resume, drain, pause and
stop. The stricter of the global and node rows wins. A load hold is independent.
Each autocommit supervisor uses short transactions. `claim(pg, plan, cfg, active,
takeover=False)` locks the controls for share and picks one eligible job with
`FOR UPDATE SKIP LOCKED`. A claim increments the attempt, sets running and returns
a `Lease(ordinal, attempt, memory, threads)`. Work stopped here takes priority,
then work tied to this node, then plan order. Skip jobs that can never fit this
node. Wait for the next eligible large job if it will fit once other jobs end.
Charge the entire local budget for a job that must run alone here.

`heartbeat(pg, plan, cfg, active)` renews all matching running attempts in one
statement. The supervisor polls at most every half second while busy and renews
even when paused. No transaction spans decoding. A late heartbeat or publication
can succeed until a replacement claims the job or the operator releases it.
Taking over another node's expired job requires an uninterrupted connection for
a lease period. After a database outage this gives each node time to renew.
`finish(pg, plan, node, ordinal, attempt, digest=...)` accepts only the current
owner or a repeat of the identical committed receipt. The winning attempt is
stored in artifact. Reject clears the mark, artifact and digest and returns the
job to ready. A later claim always gets a higher attempt.

### Inputs and settings

Use UTF-8 JSON lines in plan order, one distinct original metadata path per
recording. Ordinals start at one. This example is synthetic.

```json
{"metadata":"/input/example.sigmf-meta","channels":["200000000:15000:listen-am"],"memory_mib":512,"seconds":20,"cost":4.5,"sensor_workers":1,"fetch_bytes":0}
```

The first three fields are required. The channel list uses the ordinary harvest
syntax. Optional fields give radio seconds, estimated processing seconds, an
integer thread charge from one to eight, and expected transferred bytes.
`only_node` pins local inputs to a node. A `timing` of `parent-only` takes the
start from `parent_start`. Other plan fields pass through to the reader.
The plan key is the lowercase SHA-256 of the non-empty release string in UTF-8,
one zero byte and the exact plan bytes. Use the verified digest of the deployed
code, native decoders, hooks and common decoder settings as the release.
Provisioning must check that inventory before launch. A release label alone
cannot check the binaries.

```json
{
  "node":"west", "release":"synthetic",
  "plan":"/config/input.jsonl", "dsn_file":"/config/writer.dsn",
  "spool":"/local/spool", "results":"/shared/results",
  "workers":2, "threads":4, "copy_slots":1, "budget_mib":2048,
  "lease_seconds":60, "floor_bytes":100000000, "result_floor_bytes":500000000,
  "reserve_bytes":25000000, "timeout_seconds":3600, "idle_seconds":1500,
  "nodes":{"west":{"budget_mib":2048,"threads":4}}
}
```

Use absolute paths and a regular DSN file owned by the process user with no
group or other access. Node labels match `[a-z][a-z0-9_-]{0,23}`. The positive
integer limits count simultaneous children (up to 64), total charged threads,
copy slots, memory in MiB and lease seconds (at least five). Local and shared
floors are non-negative bytes. Optional `reserve_bytes` reserves estimated space
per open child at admission. Enforce hard limits separately. The optional
`nodes` object lists the capacities seed and retry may use, defaulting to this
node. Optional wall and idle limits above show the defaults in seconds.
An optional `env` maps strings to child environment values. Arithmetic settings
must be exported before Python starts. The distributed worker hides CUDA.
Set `reference_plan` and `reference_results` together to gate joining.

`input` and `processor` are optional trusted module:callable strings.
`input(entry, cfg)` returns a context manager making the original paths available.
The default reads them in place. A fetcher limits concurrent copies using
`HARVEST_SLOTS`, checks free space and length, and preserves metadata and sample
modification times to the nanosecond. For processor-side staging, keep the
original path for identity and use the temporary file only for sample reads.
`recording.prepare(cfg, entry, folder)` sets `HARVEST_PLAN` to the one-line
input file, `HARVEST_OUTPUT` to the private result, `HARVEST_SLOTS` to copy slots,
`AIRSWEEPER_SENSOR_WORKERS` to the row charge and `AIRSWEEPER_HARVEST_NODE` to
the node. `recording.record(cfg, entry, folder, target, journal=None)` uses
`store.claim(db, source, requests, 0, False, False, folder, True, False, meta=meta)`.
`processor(work, trace_token)` defaults to `decode.scan` and returns rows, errors,
seconds and checksum. The decoder gets a copy of work with checkpoint enabled
and the persistent journal as its folder. The original goes to `store.finish`.
This keeps completed windows through a local retry. Another node starts afresh.

### Result and recovery protocol

`cluster.setup` creates `spool/PLAN/ORDINAL-ATTEMPT/` with `input.jsonl` and
`attempt.json` containing settings, slot, lease and destination. The separate
process runs `python -m airsweeper.harvest.recording DIRECTORY`. It inherits the
supervisor's exclusive node lock. A second lock protects
`spool/PLAN/marks/ORDINAL/result` and its window checkpoints. The 16-byte
`clock` holds two native doubles for progress time and completed windows.
The parent monitors progress with a monotonic clock and excludes time paused.
Pause sends SIGSTOP to the whole child process group, resume sends SIGCONT and
stop or timeout sends SIGKILL and waits. Publication can wait for storage after
sealing. A child reports an exception class in `error.json`. This means error
immediately. A SIGKILL with an increased cgroup v2 oom_kill counter also means
error unless stopped deliberately. Use an isolated cgroup and disable group
kills. The counter alone cannot distinguish simultaneous independent kills.
Other unreported exits count towards three crashes, including timed out decodes.
A sealed publisher retries the same attempt. On the third crash the job waits
for an operator.

The result contains a closed `harvest.db` and any `audio/`, `marks/` and `checks/`
files. Before sealing, rewrite non-null calls.mp3 paths to the final absolute
`results/PLAN/ORDINAL/ATTEMPT/audio/BASENAME`. Every named MP3 must exist and
be non-empty. Encrypted calls need no audio. Unknown status retains its audio.
Check SQLite quick_check, foreign keys, work and run success. Flush files and
directories. `manifest.json` contains a files map from relative name to lowercase
SHA-256 and an arithmetic map of numerical library and CPU settings. The manifest
digest covers its exact bytes. Copy under a hidden sibling, set private modes,
flush and rehash, rename atomically, then sync the parent. Require a filesystem
that supports those operations. A directory alone never establishes acceptance.

A child writes `receipt.json` with digest, fetched and published bytes after
publication. On restart the supervisor reconciles receipts, republishes sealed
attempts and requeues unfinished work. It removes accepted local copies only
after acknowledgement. A losing sealed copy is checked and kept in
`results/PLAN/ORDINAL/holding/ATTEMPT` after a winner exists and the node is
idle. Keep the spool and immutable directories through outages. An interrupted
transfer may leave a hidden directory. Never select results by directory order.

`bundles.audit_hash` compares table name and row values for indexed_input,
recordings, recording_identity, work, result, intervals, metadata_only,
interval_work, messages, calls, observations, packet_checks, amateur_rejections
and decoder_passes. Read in id order where present, otherwise SQLite scan order.
Omit id, recording, run and work.attempts. Keep the first three stamp elements
and omit mtime and metadata from work.settings. Compare each referenced MP3 by
basename and SHA-256. Append positions joined to the message event key in message
id order. Exclude run bookkeeping, derived groups, auxiliary files and SQLite
page layout. There is no numeric tolerance.

### Loading and identity

`replica.consume` checks a local private copy (directory 0700, file 0600) against
the authenticated manifest before opening SQLite immutable. This works across
mounts that map user IDs. Keep snapshots local, closed and owned by the loader.
Recheck the winning digest and hold under a job row lock. In that transaction
`listen_search.sync(pg, path, recording=..., owner=..., part="events", digest=...)`
imports only calls and messages and commits the loaded mark. Failure rolls back
that recording and records load_error separately. Continue with the next one.

The source key hashes UTF-8 `recording:PLAN:ORDINAL` or `clips:PLAN:SQLITE_ID`
with SHA-256. The job's attempt and the directory never enter that key.
One source owns a recording. The ordinary importer may share an event among
several source files and still needs import_source and origin_by_event. The
dedicated importer writes neither per event. Its event_uid index is unique on
(recording_id, uid). Event foreign keys use the bigint identity. External links
must use event_key because a replacement allocates new numeric ids. Preserve
transcripts by event_key, restore matching eligible calls, keep absent transcripts
hidden and retain embeddings by text hash. Rebuild conversations after replacement.
The typed inserts in `listen_fill.sql` are shared. Count batches from ready,
skip global cleanup and defer hourly activity until finalisation. Observations
remain in the immutable results.

### Operator commands

Run `python -m airsweeper.harvest.cluster NODE.json ACTION`. Commands exit zero
on success, one on refusal or failure and two on argument syntax errors. The
loader and supervisor report per-job failures in status and can exit zero with
errors pending. Check status even after a normal exit. N is a one-based ordinal.
Control commands default to the configured node. Restart an exited supervisor
after resuming. Do not run two supervisors with the same label or spool.

| Action and options | When and effect |
| --- | --- |
| `reference-build` | Idle node, fresh reference directory. Publish reference answers once. |
| `reference-check` | Idle node. Match every answer and arithmetic setting. Record the answer digest under the plan in the spool. |
| `seed [--kept FILE or --legacy DB]` | New plan. Validate capacities and install paused. FILE contains plan and an ordinals array. A closed DB directly adopts completed work. |
| `adopt --legacy DB` | With kept rows. Match paths, identities and covered channels. Adopt completed work and release incomplete reservations atomically. |
| `status` | Seeded plan. Return JSON totals, controls, errors and node counts. |
| `run` | Seeded plan. Check any required reference receipt, recover and supervise until stopped, drained or complete. |
| `pause [--all or --node NAME]` | Seeded plan. Freeze children while renewing leases. |
| `resume [--all or --node NAME]` | Seeded plan. Clear only the selected control. |
| `drain [--all or --node NAME]` | Seeded plan. Finish open jobs, claim nothing and exit. A pause at another scope still wins. |
| `stop [--all or --node NAME]` | Seeded plan. End children, reserve unfinished jobs for this node and exit. |
| `release --node NAME` | Dead node. Fence running attempts and free stopped work. Input restrictions remain. |
| `retry --ordinal N [--memory-mib M] [--node NAME]` | Error only. A memory kill needs a larger estimate or explicit node. |
| `reject --ordinal N or --node NAME` | Completed non-legacy results. Keep files and queue a replacement for each match. |
| `hold-load [--node NAME]` | Seeded plan. Withhold future loads from this producer. |
| `allow-load [--node NAME]` | Seeded plan. Remove the load hold. |
| `audit --ordinal N [--legacy DB]` | Idle compatible node. Repeat another node's accepted job or compare a closed old store offline. A mismatch drains and holds the producer for investigation. |
| `verify [--legacy DB] [--ordinal N]` | Completed results. Check accepted digests. Supply the frozen snapshot for inherited rows. |
| `load [--legacy DB] [--ordinal N]` | Load eligible completed results, inherited ones first. Supply the frozen snapshot for them. |
| `load --clips DB` | Closed single-machine clip store. Import each recording under its own source key. |
| `conversations` | At any point after seed. Rebuild call groups on the partial replica. |
| `finalise [--legacy DB] [--clips DB]` | Once loaded. Check per-recording calls and messages against all supplied sources, build hourly counts and regroup. |

Schedule load every five minutes and conversations hourly. A long load also
regroups between recordings after an hour. Telemetry keeps the existing names
with a bounded `radio.node` label. Node gauges include open work, accepted radio
seconds, errors, crashes, expired claims, oldest heartbeat age, accepted fetch
and publication bytes, free spool bytes and oldest load delay. Plan totals are
repeated on each node. Use a maximum for those totals. The fetch figure uses
the plan's byte estimate for accepted work and excludes repeated transfers.

Synthetic tests cover lease races, carry-over, replacement, checked audio,
partial loads, controls and a single machine without a PostgreSQL driver.
They do not establish parity for real recordings or remote mount semantics.
