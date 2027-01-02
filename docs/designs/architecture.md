---
kind: design
reader: contributor
design_status: built
---

# airsweeper: architecture

This page records the design of airsweeper. See [Getting started](../getting-started.md) for the current workflow.
The separate server over the search copy has its own page, [the viewer's server](viewer.md).

*   **Author:** Rob Knight
*   **Status:** Approved by a non-interactive EGM pass (a panel of fresh-context design reviewers) on 22 December 2026
*   **Date:** 2026-12-22

--------------------------------------------------------------------------------

## Optional offline readers

Explicit offline modes can run a local helper on a single channel. They use the
same private output path as other data modes but are not part of the harvest
registry. Installing a helper does not change which decoder reads an existing
mode. A failed helper is an error, not an empty observation. See the
[listen guide](../listen.md#choose-an-offline-decoder-explicitly).

The [decoder program registry](../../src/airsweeper/decoder_programs.py) owns
external program names, their reader relationships and local lookup rules.
The inventory command and harvest preflight share those rules. Program
availability does not change which reader handles a mode.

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
Private `listen` and `harvest --retain` use the three-tier protection model. Clear traffic is kept
in full. Verified BLE, 802.15.4, DECT, ERMES, Wize, MSF/DCF77/TDF162, DGPS and Inmarsat-C frames are
promoted to `decoded` only when an analytical union bound over the whole recording keeps the noise
false-pass rate below one in a million; otherwise their check remains `measured`. Obfuscation, weak voice scramblers, DMR RAS access marks and ciphers using published or
factory-default keys carry `protection`, `key_source` or `access_restricted` fields and never
`encrypted=True` once decoded; their readings, `frame_hex` and audio are retained. Only an unknown
non-default secret key is `encrypted=True`, which withholds ciphertext and garbled audio while
clear outer headers stay scoped by slot, frequency and a finite time. DMR RAS blocks with zero
BPTC errors are unpacked without a non-default word, a keyring word keeps the received check bytes
with the decoded frame, and `dsd-fme` receives `-F` when a non-default keyring is configured.
Viewer content, device totals and telemetry replay keep decoded weak-protection rows visible.
The viewer projects each item into one of six protection tiers (`clear`, `default_key`,
`obfuscated`, `scrambled`, `access_restricted` or `encrypted`) and keeps clear outer headers for
header-only encrypted rows, while keeping `encrypted` as the boolean for the last tier only.
The adapter reports sample offsets on the 48 kHz channel clock. The exporter dates these from SigMF
capture times and recorded gaps. Neither the catalogue nor a detector fact receives the exports.
`listen.decode_channel` accepts a contiguous voice channel at 48 kHz, except for mono
broadcast FM at 240 kHz. The explicit `rds` data mode uses the same wide channel without
exporting audio. Its checkpoint includes the RadioText choice so a later opt-in can read
an interval already processed for metadata. Device readers use their own rates or an explicit `channel_rate`.
Analogue modes use the same bank and call writer.
They run squelch, demodulation and tone measurements in process. The command passes a memory
map. An offline worker can pass samples straight from a channel bank. Both get the same batch of
calls, checked positions, messages and retry offsets. The caller publishes audio before saving the batch.
With SQLite output selected, listen_store writes a separate private WAL database in short batches.
Only an explicit data export stores messages and fixes. For narrow FM the command also reads
calling tones from the channel before discarding the working file. DTMF and five-tone messages
have no checksum and do not qualify as checked frames. The MDC1200 and FleetSync readers share
their frame checks with the sweep, which keeps counts only. The catalogue web server does not open this database.
The same store accepts harvest rows from any band inside the queue writer's transaction.
For broadcast FM, the `metadata-wfm` and `metadata-rds` harvest readers keep checked
RDS station names (PS) and RadioText by default, alongside the other public service fields.
These are private harvest observations, not detector facts, audio, or a change to the
separate `listen` content setting. DAB harvest reads only the Fast Information Channel.
GSM harvest reads only Synchronisation and System Information Type 3 broadcasts, never
subscriber or traffic data. A checked broadcast observation and a declared passband use
distinct event indices so the search copy cannot attribute a passing check to a declaration.
For one tuning, `metadata-rds` takes precedence over `metadata-wfm` and the legacy
`broadcast-fm` detector. The other readers do not repeat its RDS examination or save
another checked observation.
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
rows and cascades on deletion. A surviving copy loses its link to a removed
primary, not its membership. No reader runs during grouping.

In PostgreSQL each changed recording marks its old and new conversation
spans for regrouping. Overlapping recordings and gaps within the protocol's
pause limit form one window. The writer compares the new groups and their
members with the old rows in that window. It replaces only groups that
changed, so a distant call does not rewrite an earlier conversation.
A change to the pause limits or grouping version reconsiders every window.
The source observations remain separate from these derived decisions.

The viewer applies hand edits when reading those groups, not when rebuilding them.
A boundary belongs to the later call. A join also names the earlier call by key and
recording, so a late arrival cannot take its place. The edit history orders overlapping
decisions. Missing calls suspend a decision without erasing it. Cards, filtered lists
and playback share this membership, separate from the checks on each call's sound.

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

For an explicit [local channel map](../listen.md#match-control-grants-to-calls),
`listen_trunk` reads checked messages in UTC order alongside the calls. A recent grant can
supply a route, never a native call identifier. The group stays uncertain. The private export
uses the conversation key as the inferred call reference so a reused address cannot join
separate conversations. Neither the map nor the inferred references change the original events.

Each rebuild counts positive pauses before applying the limits. Counts cover consecutive
transmissions on the same route, recording and channel. Overlaps and recording boundaries
cannot establish silence. Use `airsweeper listen conversations --database PATH --gaps`
to inspect half-second bins by mode and reason. Each upper bound is inclusive. A null bound
counts gaps above one minute. Rebuilding replaces the histogram so retries do not inflate it.
Once there are enough short exchanges and long pauses to distinguish them, use
`--gap dmr=5` (an example in seconds) in place of `--gaps` to save a limit and regroup.
Repeat the option for more modes. The search copy keeps its own settings, so repeat with
`--dsn-file FILE` in place of `--database PATH` there.

### Shared harvest media

The separate [media worker](../viewer/clip-format.md#prepare-media-after-a-shared-harvest) reads the accepted job and its committed search recording. It uses the harvest's existing input staging and checks the capture identity again before sealing. The viewer worker imports the resulting clip sets, with no change to the harvest lease, loader or viewer database layout. A restart finds pending work by comparing loaded jobs with sealed sets on disk.

### Prepared survey media

For recordings already in the search copy, the viewer can also read [prepared survey media](../viewer/signal.md) from a mapped clips root. A clip set takes precedence. Without one, bounded cuts of the original archive pass the same whole-band sample policy before the viewer reads any samples. Only a timed SigMF download from an original reads the survey catalogue. It opens the catalogue read only, when present, to recover burst spans for the matching visit. Previews and whole clips do not need it.

### Live recordings in the search copy

A live service with a loader connection keeps a publication mark per part in the recording's state file. It runs the channel detector and observation reader in a child process, then passes the sealed result to `listen_search.sync` with a stable source key. Only a committed part gets a mark. The viewer finds the public recording IDs by capture pass, without knowing a file path. The separate survey analyser still owns the catalogue queue. See [automatic publication](../viewer/live.md#publish-saved-items-automatically).

### Listening in the browser

Only the [private viewer](../viewer/replacing-old-pages.md) reads the search copy for
calls, reports and pictures. The catalogue does not open a listen database, page snapshot,
private media root or connection file. Old screen bookmarks open static instructions and
old media requests get a fixed answer without an item lookup. Recording visits show the
UTC and frequency interval for finding possible matches without sending it elsewhere.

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

Choose a local reader with `speech.backend`. The transcription command shares
batch admission and retry rules across SQLite and the PostgreSQL replica. Each
store rechecks ownership before saving a result. The local decoder reads an MP3
once at 16 kHz per attempt. The speech gate uses a resampled copy, never the
other way round. A separate speaker labelling job can read the recording again.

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
immediately on contention. Local readers share a window planner. A local TEN VAD
model can place joins in pauses. Overlap protects words at joins even when
there is no pause. Analogue voice export adjusts gain over neighbouring
quarter seconds after measuring reception. It does not run a denoiser. The ATC server
takes one MP3 per request. The watcher starts no further requests in a turn after
15 seconds or one configured batch. The server operator controls its lifetime.

Each call, model and version has its own row in `automatic_transcripts`. Change the
version when replacing weights or changing a model's settings. A new version adds a
reading. Earlier readings stay searchable until the recording is replaced. A failure
uses the same three-attempt policy as the verified profiles, separately for each model.
Empty readings have no searchable text. No-speech detection and verification in the
other profiles do not apply here.

The local conversation command uses `automatic_document` to show one entry per
call. Airband readings appear first, then general readings. Within each group the latest
run appears first. Each text carries its model and version. The warning “automatic, may
contain mistakes” applies to all of them. Earlier verified-only readings stay local.
The embedding sender can read individual completed transcripts with permission.

The private search copy keeps each model's own reading. `listen_transcripts.py` loads it and
`listen_transcripts.sql` holds the tables.

| Object | What it holds |
| --- | --- |
| `transcript` | One row per call key and model: version, state, text, language, timed segments, score, failure, attempts, settings, the start of the model run and the time it was loaded |
| `transcript_model` | The models that the latest automatic transcription run was set to use, and for which types |
| `call_transcript` | A view with one row per call and model, and one state |
| `document` with part `transcript` | The joined text of a call for search, with the warning, model names and versions |

The state is `waiting`, `done`, `no speech`, `failed` or `not allowed`. No speech means that the
model returned no words. Not allowed has a reason: encrypted, no audio or bad audio. The view
works out `waiting` and `not allowed` when it is read, so they are right as soon as a call loads.

- Models that disagree are both kept. The joined text puts them in a fixed order. No score is
  used to choose, order or combine readings.
- A newer version replaces its model's row and no other. A newer version that failed does not
  hide an earlier reading. SQLite still has every version.
- Settings hold the batch size or the protocols, and a digest of the whole configuration. Paths
  and addresses stay out.
- Database triggers apply two rules, so that no loader can skip them. An encrypted call keeps no
  transcript, and the joined text always follows the models' rows.
- A transcript never changes an event, call or message row. The first sync after an upgrade
  imports each call that has a transcript once more, because its text is no longer part of the call.
- A reading goes when its store still has the call but no longer the reading, for example
  because the audio changed.

Quality is a model score, not a probability that the text is right. For Cohere it is
the lowest generated token probability across non-empty spans. Incomplete
readings and decoder loops are rejected. For ATC use
the lower of the geometric mean token probability and one minus the no-speech probability.
Keep the lowest segment score. Empty results and missing scores have no quality value.
Do not compare raw scores across models.

### Transcription from the search copy

The optional speech queue reads the replica after conversation grouping. Each
group of clear receptions needs one reading of its preferred original MP3. A
stored decision to separate the receptions takes precedence. The queue skips a
group if any member is protected. It uses the ATC model for airband and military
AM and Cohere for the other supported voice protocols.

The existing transcript table holds progress, including empty results and failed
attempts. A later copy can reuse a successful reading. Its searchable row records
the source call key and transcript digest in settings. A hash of the stored MP3
path detects replacements for these readings. Older readings lack this hash and
remain current. The writer rechecks the group and its audio under the loader
lock before committing the reading and its copies together. Inference runs
outside that transaction.

OpenVINO and NVIDIA workers share the same routing and retry budget. The
model register records backend versions in settings. The transcript itself
names the backend and version that read the audio. Switching cards does not
invalidate a reading. NVIDIA leaves ATC work for OpenVINO.

Each worker reserves all the reception keys for one call with PostgreSQL
session locks, then checks that the call is still waiting. The session stays
idle during inference. Its idle timeout releases the locks if the worker stops
responding. The worker must save on that same session, so it cannot write a
late answer after expiry. No claim needs a migration or survives a restore.
A shared lock excludes older workers which expect sole use of the queue.

The viewer worker recounts speech progress on a timer, not on the loader or speech write path. It publishes one aggregate in `viewer_derived.archive_total` and a matching generation of call references in the same transaction. A timeout leaves the previous count and its original time intact. The reference list takes no locks on source rows and has no foreign keys to them. It holds no text, failure detail, scores or audio. Calls checks the current family, state and privacy verdict before showing a row from that list. This lets source writers continue during a count without serving yesterday's privacy decision.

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

This profile assumes English. For each window it compares a first reading with
a second at a slightly different speed. The lowest token probability in either reading sets
the trust score. Uncertain readings stay without text. The MP3 is unchanged.
Only aggregate counts and timings go to job telemetry. Set the usual OTLP environment variables
and install the `otel` extra to export them.

When conversation membership exists, the worker numbers speakers in transmission order
within each conversation. It uses the source radio first. For analogue or anonymous calls
the optional WeSpeaker model needs Sherpa ONNX metadata. A local TEN VAD model can
limit comparison to speech regions. The worker compares adjacent windows within each
region, then clusters the turns across the conversation by their normalised centroids.
A short or ambiguous voice can stay unlabelled. The worker discards acoustic vectors at
the end of the conversation. The local `transcript_speakers` table keeps one summary per
call. Mixed calls have no single label. Inspecting timed turns recomputes them locally.
Changing the model path, version, match threshold (0.35 to 1) or exclusions refreshes
anonymous labels and preserves radio numbers. Increment the version when replacing
weights in place. See [speaker settings](../listen.md) for the local controls.
A missing or unreadable MP3 leaves that turn unknown and processing continues.

The separate `listen speakers` pass uses the same clustering on the private PostgreSQL
copy. It reads original calls through the viewer audio gate and checks membership again
before writing. It does not copy model paths or audio into search documents. Timed
labels live in `radio.voice_turn`, not `conversation_members.speaker`, which exports
read. Only the conversation reply joins the private profile names.

`radio.voice_profile` holds one normalised half-precision exemplar per profile. The
HNSW cosine search is restricted to the same frequency, protocol and model. A protocol
is a conservative vocoder boundary. Short turns never alter an exemplar. The viewer
and file settings have separate exclusions in `radio.voice_policy`. A policy change
or deletion increments its revision, so the writer discards in-flight results. Each match records its source recording and time range in `radio.voice_source`,
independent of replaceable call rows. Deleting a profile clears its links in the
same transaction. The `radio.voice_forgotten` view exposes only these ranges.
Matching skips overlapping calls even when the recording is processed again. There is no voice data in the text embedding queue.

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
for overhead. It withholds incomplete results. Without word alignment it bounds each window using the first and last non-blank
frames of the timestamp head, padded by two frames on each side. This gives approximate
speech bounds in seconds. With alignment enabled, the processor uses the same
encoder output to time each word. The window containing the word's midpoint owns
it at an overlap. Word segments retain the window confidence, not an invented
word probability. Every window must agree for a verified reading.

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

The viewer's optional [local MCP adapter](../viewer/api.md#connect-a-local-mcp-client) uses the viewer's browse grant and reads the search copy through existing handlers in process. Only projected metadata goes back to the client. The adapter opens no connection to a model or radio.

The viewer also reads [saved sweeps](../viewer/sweep.md). An importer writes a separate
snapshot to the viewer's derived schema. A unique digest makes a repeat import reuse
that snapshot. Every observation keeps its recording's plan position, even if another
peak represents the visit. Recording positions and merged signal keys have meaning only
within that snapshot. The viewer reads search events independently by frequency, so reloading
the search copy cannot attach an old identification to a different event.

PostgreSQL upgrades use [one runner](https://github.com/m7kni/airsweeper/blob/main/src/airsweeper/viewer/migrate.py) but two writers.
The loader upgrades `radio` and, if provisioned for it, `control` together. The loader needs
no right to create schemas. For a separate `control` schema, grant the viewer reader usage
and permission to read `control.migration` and `control.agent`. The existing harvest queue stays in `radio`.

### Radio operations

On a fresh cluster the loader owns `control`. For a separate viewer editor, grant usage on
that schema, select on `control.agent` and update on only its `mode` and `revision` columns.
Run the loader before starting the viewer. To try the synthetic source, run
`airsweeper agent --synthetic --control-dsn-file FILE --slot 1` with a private connection file
for a disposable database. The agent needs schema usage and select, insert and update on
`control.agent`. Nothing starts or connects by default.

In Recordings, choose Operations. Pin channel holds the invented stream at 100 MHz.
Resume sweep cycles through three centres. Refresh radios shows the last tuning the agent
confirmed, not merely the requested mode. A replacement session fences the previous one.
A silent agent goes offline after ten seconds.

To give Operations control of a physical receiver, replace `--synthetic` with
`--configured --radio LABEL --centre-hz HZ`. Use a separate slot: the agent inherits its
last assignment. Choose an Airspy with a supported `rate_hz` in its radio settings.
The agent explicitly switches antenna power off and rejects `bias_t = true`.
Check that you may receive at the chosen centre and at 48 and 96 kHz above it.
Pin holds the first centre. Resume cycles through all three. The viewer cannot choose
other frequencies. This mode discards samples and does not accept `--spool`.
A planned recording takes priority. Restart the agent after it yields the receiver or
reports a connection or input failure. See the [Airspy R2 viewer checks](../radios.md#airspy-r2-viewer-checks)
for the configured agent's assignment evidence and its limits.

The Queues panel counts work across the viewer, harvest, transcription and embedding stores.
It can pause and resume a viewer job between committed steps. A pause puts the job back in
waiting with a private marker in its input, so older clients still see a waiting job. Upgrade
all workers before using pause. A failed local clip reading can start again from its inputs.
This does not retry edits, send text or change a harvest plan.

To exercise ingest, add `--spool DIRECTORY` to the synthetic agent command. Use a private
local directory per slot and a disposable database with loader rights. Set both the prefix
and folder of `viewer.roots.audio` to that absolute directory for playback on the same machine.
This test mode produces a short FM tone burst per pinned step. It needs FFmpeg. Stop it with
Ctrl+C when finished: every step keeps its SigMF recording, MP3 and result database.

The agent commits a local SQLite WAL queue entry before acknowledging the capture. Each
flush uses the normal search importer, with the sealed result as the source. The PostgreSQL
transaction sends `NOTIFY airsweeper_pinned` without a payload when it adds an event. Only
then can the local queue entry go. If the connection fails, the agent keeps the last pinned
tuning until its heartbeat expires and retries queued events after reconnecting. The viewer
can search and play imported calls immediately. A subscriber can use `LISTEN airsweeper_pinned`
as a hint to repeat its search. This is not a speech, hardware or sustained load test.

### Viewer upgrades

The edit role runs `viewer migrate` for `viewer` and `viewer_derived` in one transaction.
Neither writer needs permission to migrate the other writer's tables.

The [optional viewer startup upgrade](../viewer/deploy.md#apply-the-last-load-change-at-viewer-start)
takes the loader and viewer migration locks in that order. The short-lived upgrade
connection commits radio and control first. The edit connection then takes the same
locks, checks the ledgers again and applies any approved viewer and derived changes.
Both execute only explicitly approved, schema-qualified SQL with a matching digest.
Keep reloads, large index builds and irreversible changes offline. Readiness checks the
committed result with the ordinary service roles. An older viewer or worker refuses a
newer ledger, so update the pair together.

For each migration, state in the pull request whether it runs automatically online or
requires a manual upgrade. Explain how it starts on the previous commit's database
and which services must restart together. Describe how to recover after a failed
upgrade. Include the commands and results that prove compatibility and recovery on a
throwaway database with invented data.

Start with a new database, not one with untracked tables or a name-only migration history.
Keep the original database, recordings and sidecars separate. Run the loader, then the viewer
migration before starting an editable viewer. On later releases, add numbered SQL files in
`viewer/sql` under `radio`, `control`, `edit` or `derived`. Do not change a shipped file,
including the loader SQL files in the radio baseline. Each schema records the full name and
SHA-256 of each file in `migration`. Readiness compares these with the installed release.
A search-only viewer does not need the edit or summary tables. A missing file or different
checksum calls for checking the installed release, not editing the history.

A loader that has the original SigMF sidecar and samples can attach them with
`listen_capture.ingest`. A result alone needs neither. Each named pass needs a stable
key for that run. An asset path is relative to its tier root. Replaying the import checks
the sample digest and refuses a different file. Recording spans use UTC and exclude the
end. A party's network comes from the reader when supplied. Otherwise talkgroups derive a
deterministic scope from their system, colour and frequency, RAN, NAC or WACN, MCC and MNC, or
system where present; radios stay unscoped without an explicit network. A full
`scheme:network:value` address selects one scope, while public views combine networks into the
unscoped identity and prefer a scoped name before an unscoped fallback.

The `listen sync` command reads one SQLite snapshot per source and transaction. It compares digests
in batches, copies changed rows to staging tables and removes missing events after a complete scan.
A recording or transcript change leaves a revision in `radio.dirty_recording`.
The viewer records the revisions it has scheduled in its own schema. The worker
listens for `viewer_load` and also checks for missed work on its ordinary tick.
Clients can follow `GET /api/v1/events` for changes to alerts, jobs and recordings.
The events carry hints, not recording or message content. After a break in the
stream, read the current state rather than trying to reconstruct missed changes.

The viewer stores an identity's roles together so one item can have several
roles without counting twice. Directed pairs are the unambiguous subset of
meetings. Trunked totals use the stable identity numbers of the hourly rows,
not the temporary party numbers in one search copy. Frequency coverage comes
from recordings. Day pages keep local calendar boundaries, verified position
counts and old dates needed to withdraw a recording.

PostgreSQL stores each full key in `event_key_bytes` and computes `event_key` in hex on read.
Its first 128 bits identify the event within a recording. Links and exports keep their original keys.
The import replaces affected events and their dependent rows together. Typed tables link parties,
measurements, positions, calls and unread signals. Text search indexes the document table. Hourly
counts are recalculated for affected hours. Indexes follow the initial load.

A private message can carry `fields.partial_decode`. The writer validates this marker
before storing the event and the loader checks it again against the SQLite columns.
Its `reason` is `check_failed` for `passed=false`, or `repeat_only`, `no_check` or
`truncated` for `passed=null`. These become `failed` and `none` respectively, never
`passed`. The optional `corrected` counts corrections. The optional `fields` lists
readable names in `decoded`. Without that list the whole reading is in doubt.
Confidence is at most measured. Readers must leave missing characters missing and
never supply protected content. Clear text, digits, addresses and positions stay in
`decoded` with the marker, not in a text index, party, measurement or position row.
A reader may keep the original clear frame in `decoded.frame_hex` for replay. The loader
checks those bytes against the raw column. Isolated partial rows may also carry clear
`*_hex` byte fields, `bytes`, `readings`, `callsigns` and `text` in `decoded`; the validator
allows those fields only inside the marked partial payload and still rejects a nested
`frame_hex` or any protected content. Raw bytes alone do not turn a failed check into a
success. A checked event at the same sample has a different key and cannot upgrade a partial.
An absent marker preserves the original rules. Paging, AX.25, ACARS and the
checked VDL2 link reader can keep narrowly defined near misses on explicit
private data reads. Repeated Eurochron-compatible pulse trains in the generic
sensor reader carry a model hint, not an identity or a reading. These rows do
not count as successful packet checks.

The independent `listen embed` process reads checked messages and, with permission, individual completed transcripts. It shares one
embedding across identical texts per model and dimension. A dry run counts tokens locally. Sending
text needs an explicit flag. Each request first commits its hashes, token count and cost in the search copy. The daily and lifetime limits include failed attempts. The two processes report counts and timing through the job telemetry
module. Neither runs in the recording or analysis process.

### Monthly telemetry on a dedicated replica

The [monthly migration](https://github.com/m7kni/airsweeper/blob/main/src/airsweeper/viewer/sql/radio/0090_monthly-frames.sql)
registers `radio.install_monthly()` for a fresh dedicated replica. The loader
initialises the radio schema and capture tables first, then creates the
dedicated indexes and harvest tables. `replica.initialise` calls the installer
after `evidence.migrate`, in the same transaction, before grants or the first
load. Restarting the loader leaves existing partitions in place.
An ordinary search copy and a populated replica are not conversion targets.
Keep all original recordings, sidecars and worker results.

The loader already serialises changes and allocates event IDs from one sequence.
It writes through `radio.event`, which now reads hot events and frame partitions
without exposing a second copy. Only frames with dependent rows need a small
parent in the hot table for the existing foreign keys. A parent has neither
frame JSON nor raw bytes. The loader checks recording and event keys across
both stores under its transaction lock. Do not insert directly into a leaf.

Control filters use typed columns on `radio.frame`. The trigger follows the
same rules as `listen_frames.frame_columns`: nested decoded values win unless
null and invalid numeric codes stay in the original JSON. The JSON index
covers only non-frame events. A filter on the raw JSON is not a substitute
for using the typed control index.

A recording prepares the UTC months it covers and one extra month before the
burst copy starts. This native fallback also handles out of order recordings
without a scheduler. For a result outside the declared interval the loader can
call `radio.ensure_telemetry_month` with the observation time before copying.
A missing month aborts the load rather than discarding evidence. The viewer
replica tests use this layout through the same loader as a dedicated replica.

#### Exporting closed months

Install the optional `archive` extra. Keep a private directory on durable storage
(mode 0700) and a private loader connection file. Run this while loading is idle:

```console
airsweeper archive detach-partitions --dsn-file loader.dsn --directory exports --before 2025-02-01
```

Only complete UTC months ending by the cutoff qualify. Without `--detach`
the command exports a new private folder and verifies it without removing rows.
Check the destination and keep a backup. Adding `--detach` explicitly authorises
a fresh export, verification and removal of those frame and burst partitions.
There is no automatic expiry. Do not detach a month still receiving recordings:
a sealed month cannot be reopened by a later import. Recordings and original
result files are never removed.

Each Zstd Parquet row carries the full PostgreSQL row as JSON alongside time,
recording, decoder and frequency. The command syncs files and directories,
rereads the manifest and every row, then checks SHA-256, counts, time bounds
and frequency totals. It holds the loader lock throughout. The archive ledger
and partition removal commit together. Failed runs can leave files but do not
commit a partial detach. An export alone is not proof of detachment: compare
the manifest hash with `radio.archived_month`. Calls, messages, positions,
measurements, transcripts and existing summaries stay in the database.

For optional historical counts, mount one verified export folder read only
on a separate PostgreSQL server with `pg_duckdb`. Use a private connection
file for that server, not the loader. The query runs in a read-only
transaction and reports `[recording_id, decoder_id, count]` for each group
in `burst` and `frame`. It does not install extensions, contact object
storage or write back to the replica.

```console
airsweeper archive counts --dsn-file analytics.dsn --directory /archive
```

`just test-archive` compares the results from a disposable analytics server
with both tables before detachment, using invented data.

## Where the build differs

The original proposal begins at [Overview](#overview). Its interface sketches, milestones and
verification plans record the approved design. For current commands and limits see [Day to day](../operations.md)
and [Settings](../configuration.md). The following notes describe departures from the original design.

*   **Live monitoring.** The optional [live service](../viewer/live.md) owns the radio and yields to planned captures.
    For local streaming the viewer relays length-prefixed binary messages over read-only WebSockets.
    The radio computes peak and mean together on the sample clock. Slow spectrum readers lose old rows rather than delaying capture.
    Commands still use the viewer's checked HTTP path. Native clients can keep using events and WAV.
*   **Local band plans.** A local file replaces the selected pack's frequency ranges, not its reference tables.
    Local and bundled files use the same validation. The supervisor and analyser pass the selected file to their
    children, and the page loads it at startup.
*   **Outside programs.** Sweep detectors use `rtl_433`. FLEX, the tone systems and the trunking channels have detectors of
    their own instead of going through multimon-ng, so the image does not carry it.
*   **Sources.** There is no file source: `import` does that job. Each driver, not the survey, skips the first 50 ms after
    tuning. The [radio configuration](../radios.md#explicit-modules) can select a SoapySDR module and RX channel.
    HackRF records native CS8 and other explicit modules record native CS16. `RadioInfo.full_scale` lets gain tests, live processing and SigMF
    readers normalise that same representation. Automatic bladeRF discovery retains CF32. A locked Soapy
    source also offers a continuous session of normalised complex samples. The SDRplay driver isolates even
    discovery in a child. A missed reply deadline ends the session rather than blocking the recorder.
    Explicit Airspy HF+, HydraSDR and ka9q sources feed bounded queues. Native callbacks copy device memory
    before returning. The RTP source only joins a configured multicast channel and never controls radiod.
    The planner treats the HF+ tuning gap and the fixed RTP centre as constraints.
*   **Receiver safety.** Only receive streams are opened. Power on a shared aerial feed can damage another
    receiver. Only [named local receivers](../radios.md#aerial-power) can opt in during reception.
    Airspy and RTL-SDR request off on open. SDRplay and HackRF
    must accept an explicit off write and report off before use, including after reopening. HackRF also
    needs a positive acknowledgement from the module because the stock module can cache a failed write.
    Setting its receive gain by stage keeps the amplifier off. These checks are not a voltage measurement.
*   **Paired acquisition.** A local RSPduo defaults to one tuner (`ST`). Selecting `DT` on both entries
    lets [record-duo](../radios.md#both-rspduo-tuners) use one parent service lock and one child owning
    the device. The normal supervisor would start competing recorders, so `run` and `record` reject that
    pair. Both channels share a rate and filter width. The child configures both before activating separate
    receive streams. Each reader keeps its own samples, settings, clock and gaps. This does not guarantee
    sample alignment. The parent publishes a directory of two SigMF recordings by renaming a temporary
    directory only after both finish. A failed stream or worker timeout ends the command without publishing
    the unfinished pair. Completed pairs remain outside the catalogue until [import](../operations.md#import-recordings).
    This path has no automatic retry or catalogue space management. With [viewer control](../radios.md#change-rspduo-mode-from-operations),
    the recorder closes the source after each visit and reopens it with a locally configured profile.
    The viewer reads the current and requested modes and writes only a choice for the next visit.
    A local file lock marks a running recorder. A separate lock serialises changes, each with a fresh
    revision to reject stale requests. Neither labels nor driver arguments enter this directory or API.
    The shared device is not two independent agent slots. See the [RSPduo hardware checks](../radios.md#hackrf-one-and-rspduo-hardware-checks)
    for the difference between paired capture and mode-switch evidence.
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
*   **Demo.** A fresh folder under `demo/` holds the invented survey. The viewer reads the imported sweep and recording rows from a temporary local PostgreSQL server. Its clip root points at the invented survey alone. The launcher removes the database container and volumes on exit. The image can share the temporary server's network namespace instead of using the Docker socket. The separate `--no-web --check` analysis test runs in the image on both processor types.
*   **Register.** Only transmitters from 24 MHz to 6 GHz are kept. Licences held by a person are left out, and a name that
    is not plainly an organisation's is blanked together with its position.
*   **Tests.** Survey, candidate and channel tests are in `test_signal_path.py` and those of the program in
    `test_program.py`.

### Packet reader discovery

`packet_protocols.py` declares the single-channel packet readers, their rates and their viewer metadata without importing the demodulators. Listen and harvest discover installed readers. The CLI and telemetry use those same mode lists. The viewer can still describe stored packets without the reader installed. Aviation measurements and the amateur modem profiles have separate selection rules.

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

The sweep and the corresponding packet readers load the same packaged timing and framing rules.
The body reader handles line coding, whitening, size and the terminal check. Specialised readers
still verify block boundaries, alternate header layouts and relationships between fields. The
[local packet commands](../listen.md#test-a-local-packet-rule) reuse those body, pulse-train and
repeated-header tests without installing rules. They use one centred clip, not the survey's
channel search. Only aggregate measurements leave that test. The viewer accepts the version 1
length rule only.

*   For offline CRC-8 telemetry the reader estimates background power in quarter-millisecond
    blocks. A louder short transmission can otherwise hide the sensor. Only spans long enough
    for the carrier, preamble and Manchester data reach clock recovery. The reader checks the
    tone spacing and centre to reject shifted copies that wrap around the sampling band.
*   The 7812.5 bit/s Manchester reader needs an alternating lead, a mark that breaks the pair rule and
    thirteen fixed bits. The end of the pairs gives the length, so the CRC-8 gets one trial. The
    private reader keeps the checked frame and payload bytes; the sweep keeps their number only.
*   The 19,200 baud paired-tone reader measures background power so a nearby short burst does not
    hide the packet. It compares energy at the two tones, checks an alternating lead and fixed size,
    then verifies CRC-16/IBM-3740. It discards the prefix and body.
*   For sub-GHz Zigbee the marker and channel give a measurement. The reader checks the uncoded
    SUN-FSK physical header, removes PN9 whitening and verifies CRC-16/KERMIT before reporting a
    decoded frame. Only the private `listen` reader interprets the checked octets in LSB-first
    order. It reads IEEE 802.15.4 addressing, auxiliary security and header elements. A Wi-SUN
    unicast timing element supplies its frame type and schedule index. A shared physical layer
    alone cannot establish which network sent the frame. Unsecured checked frames keep their
    bytes in `frame_hex`; frames with the Security Enabled bit set keep only parsed MAC headers.
*   `listen --mode lorawan` requires the public sync word, a valid LoRa body CRC and a complete
    public header. It reads join and rejoin requests and the clear fields of data frames.
    The frame counter is the low 16 bits only. The reader checks no network authentication
    code, keeps clear checked join, rejoin and empty or 1.0.4 FOpts-only data frames in
    `frame_hex`, and withholds frames carrying encrypted payloads or ambiguous FOpts.
*   Generic `lora` retains `frame_hex` and LoRa PHY header fields for frames whose LoRa PHY
    CRC-16 passes, including SF5 where no sync word is identified, when nothing marks the frame
    as encrypted. It parses clear LoRa APRS reports (`<\xff\x01`) and leaves undocumented
    payloads unread rather than guessing fields. It also reports header-only measurements when
    the body CRC fails.
*   `meshtastic` reads the 16-byte plaintext header and decodes published application records
    (`POSITION_APP`, `TEXT_MESSAGE_APP`, `TELEMETRY_APP`, `NODEINFO_APP`, `STORE_FORWARD_APP`)
    with the published default channel key (`AQ==`, `d4f1bb3a20290759f0bcffabcf4e6901`) only
    when the channel hash matches a default preset channel, the decrypted payload parses
    completely as the published protobuf message for a supported port, and any text is valid
    UTF-8. Custom channels, other ports and any frame that fails parsing stay opaque.
*   `meshcore` reads the MeshCore v1 packet header, verifies Ed25519 signatures on clear
    `ADVERT` broadcasts (node name, public key and position) and decodes `#Public` group text
    (`GRP_TXT`) with the published public channel key (`izOH6cXN6mrJ5e26oRXNcg==`) only when
    the channel hash and two-byte HMAC-SHA256 match and the decrypted body is valid UTF-8.
    Clear broadcasts and decoded `#Public` frames keep `frame_hex`; private channels and
    encrypted packet types stay opaque. The sweep detector still drops content by default.
*   KNX RF Ready shares the S-mode Manchester clock and block checks with wireless M-Bus.
    The private meter reader recognises the KNX control and address prefix before trying
    meter fields. It requires every block to pass, preserves serial or domain scope on
    addresses, keeps clear checked frames in `frame_hex`, and withholds KNX Data Secure
    (APCI `0x03F1`) frames. Use `knx-rf` to select these alone.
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
lead and 3B28 marker. The separate FFSK packet reader checks each block without correction,
joins the valid bytes and checks CRC-16/XMODEM before returning a message. It keeps an unchecked
burst as a measurement. The telemetry detector also measures twelve-cell pulse trains that
repeat unchanged at least four times on a common grid. Neither the marker nor the pulse
pattern alone verifies a message.
None of these readers reports readings or identities.

The QAM packet reader finds a burst by the changes between its known training symbols, so a tuning
error does not hide it. It then fits the carrier and requires the sync word on its own, because most
of the training is a steady carrier that other keyed signals share. A QPSK frame counts as decoded
only if every codeword passes its BCH(127,71) check with at most four repairs, fewer than the nine
that the code allows. Uncoded 16QAM and 64QAM frames count as decoded when CRC-16/X-25 passes. At
least three bursts without a passing frame give a measurement. The sweep drops frame bytes by
default; the private reader keeps verified bytes in `frame_hex` without assigning them a meaning.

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

The repository is `m7kni/airsweeper`; the container image, the Python package and the command are also called
`airsweeper`. It replaces a private prototype that did the same job for one radio model and one machine. This document
records the structure of the product: its parts, the data that passes between them, how a signal gets its name, and how
we measure whether the names are right.

Words used throughout:

*   **IQ samples**: the raw output of an SDR, pairs of numbers that describe the radio signal around a centre frequency.
*   **Recording**: IQ samples from one radio, at one centre frequency, over one stretch of time (60 seconds or less when a pass records it).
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

*   **Airspy drop counts.** The Mini reported no dropped samples. That does not test a real loss or prove recording on the R2.
*   **RTL-SDR** passed the clock check on [two sticks](../radios.md). Short gaps can escape that check because the receiver supplies no drop count.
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
*   **When**: the user queues recordings with `airsweeper reanalyse` and runs the analyser.
*   **Then**: results are replaced from the kept samples. The radio is not needed.

## Technical Plan (Architecture)

### Shape of the system

Three kinds of process share one data folder. They do not call each other.
[From recording to search](../workflow.md) shows how their results reach a shared harvest and the viewer.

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
    completes the recording as described under "Order of writing". It leaves analysis to a separate process.
*   **analyse** works through two kinds of job, each in its own **child process** with a memory limit and a time limit.
    When a child ends, all its memory is returned. If it is killed, only that recording is affected.
    *   **prepare** makes the survey and archives the samples. By default one preparer runs alongside one examiner.
        If prepare still cannot keep up, a radio pauses when three of its raw recordings are waiting,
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
The [optional Linux voice pool](../listen.md#reuse-the-decoder-on-linux) belongs to
one scan, not the worker process. It can reuse the loaded reader across tunings
without sharing a socket between recording jobs.

The planner and worker pack tunings by the highest output rate their readers
need. The narrow tunings share one pass because their combined rate sets
the window length. Each pass starts a fresh bank and finishes its calls.
Only the first feeds the full-band observer and establishes the source
identity. Every later retained pass checks the stored bytes against that
digest before the worker accepts the pass.
An accelerated burst observer spools batches privately until its backend
finishes. On a backend failure the worker discards the failed attempt and
restarts on the CPU. The worker checks coverage across passes before it
decides what to publish and commits one recording result.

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
On a multi-pass input it also holds each completed pass, including the
last, with its share of the recording's bounded neighbour traces. These
private batches let a worker restart the join without reading the input
again. The join replaces the provisional rows and removes the traces in
one transaction. Replaying an interrupted
bank reconstructs ownership and joins any open calls from
their original PCM. The reader build, input, tuning and guard samples
determine whether a saved batch can be reused.

An energy burst can share a window with a completely different message.
The harvest waits for joined calls and delayed packets before removing
fallback measurements. Only a timed result on the same centre covers a
burst. The energy measurement uses five-millisecond bins, so the comparison
allows one bin for rounding. A detector's search window or a pager's
timing uncertainty cannot account for every burst in that window.

A neighbouring tuning can explain an unknown burst without removing it.
After filtering restricted rows, the worker compares the same samples of
both frequency traces inside a checked data slot or paging frame. It
discards the traces and saves only the reason, timing, tuning and degree of
agreement in `facts.association`. The observation stays unknown and the
association is only likely. A search window, the rounding margin above or
a chain of links through other bursts cannot supply a check. Replacing a
checked interval withdraws its old associations.

The viewer keeps a second, wider explanation apart from the harvest. A
strong packet shows in every channel cut at the same time, so energy that
starts and stops with a checked packet beside it needs no search of its
own. The limits belong to the packet's type and count from its centre. The
packet's own length gives its time on air, and energy on the air before or
after the packet is not explained. The key, reason and offset stay in the
viewer's derived tables, which it can rebuild without the rule.

AX.25, FX.25 and IL2P frames have no stored length either. For the direct
overlap their octets at their own speed give the least time they can take.

A line that never stops and carries no data has no item to name. Its stored
values are also those of a beacon or an idle transmitter, so the viewer
asks for a second sign: the place of the line must fit a common clock or
the receiver's own sample rate. It then says which clock fits, and never
that the line is interference. A steady line that fits none, or lies
beside a checked signal in the recording or one of its linked clips, stays unknown.

A line that keeps breaking off gets the same treatment when at least three
others, spread over 100 kHz, stop and start at the same moments. Separate
transmitters do not do that. One device can, and so can a gap in the
recording, so the viewer says only that the lines break off together.

For narrow `observe` cuts, the worker can also keep evidence from the
individual burst in `facts.fragment`. A whole DMR base data sync fits
in five milliseconds. It says nothing about the slot type without the
symbols on either side. FLEX needs its mode, sync and frame information.
A FLEX frame whose first block says that no address follows is no fragment: the paging reader
gives it as a checked idle frame, even when the transmitter stops there.
The respective packet readers use the same fragment checks on leftover
energy. Neither path creates a message from a fragment.

For timing measurements, request a separate narrow cut for each carrier.
A line in the power can be a beat between carriers. A line in frequency
changes can be a harmonic. The worker records them separately under
`facts.periodicity` and leaves the symbol rate open. Even a steady carrier
with a power ripple tied to the recording clock gets only a likely
explanation under `facts.clock`. These measurements use synthetic tests.

The [satellite planning command](../operations.md#plan-satellite-passes) uses
station coordinates in memory to predict passes. Its recorder and attachment
writer project only the frequency, mode, catalogue ID, seconds on the sample
clock and Doppler curve into `airsweeper:passes`. Harvest reads that field or
a private manifest and retains the selected route for repeat reads.
Without a pass curve, whole-band Iridium is planned once per recording and
harvest spools the band across cuts to read it once, keeping each burst
frequency. Unplanned LEO tunings carry a mode Doppler allowance in scan and
harvest, while geostationary Inmarsat-C and terrestrial readers keep their widths.

When a checked packet takes the place of a burst on a predicted track,
a signal replay still needs the adjacent cuts for Doppler correction.
It reads the pass as context and writes only the selected samples.
A DMR data packet belongs to the cut containing its header sync. That cut can
read a bounded stretch of contiguous samples beyond its end to finish checking
the body. Adjacent saved cuts supply the same context without owning the result.
A gap cannot complete a packet.
For the LoRa, Sigfox, pulse-train and FFSK burst packet readers, the onset owns
the result even when its checksum or its end needs samples from a later cut. The
bank queues this extra context only on the requested tunings. Other readers keep
their original window sizes, and a saved-cut replay uses its neighbours as
context without replacing them.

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

### Optional RF health metrics

`record` and `analyse` can publish local gauges independently of OTLP job telemetry. See
[RF health metrics](../telemetry.md#monitor-rf-health) for setup and metric names.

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

Recorder readings use the same dispatcher, with an explicit public alias rather than a
configured radio label. The [harvest snapshot publisher](../telemetry.md#relay-harvest-snapshots)
has its own bounded queue so a node without the SDK can write gauges to shared storage.
Each snapshot contains one observation time, a node alias, a digest of the plan key and
numeric readings from a fixed list. Publish it by atomic rename. A single trusted relay
validates the schema and approved aliases before building OTLP points with the original
time. Direct delivery uses the same conversion. Never relay arbitrary OTLP payloads or
accept routing details from a worker.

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
2.  `prepare` writes and checks `.sigmf-data.zst` without overwriting an existing archive. It updates the local
    sidecar, keeping annotations and extension fields. `airsweeper:staging` records the raw format, SHA-512 and
    whether the operator chose to keep the raw file. The parent updates the catalogue before releasing staging.

At start, `analyse` reconciles the catalogue with the sidecars. Normal completion and recovery use the same
check before releasing staging. They verify the raw and compressed file hashes, sample count and frame index.
Every frame must read back with the SHA-512 of the original samples or their expected scaled values. The archive,
sidecar and directory must be synced to disk. A missing receipt, failed check or failed sync leaves both files in
place and reports the original by name. A removal marker is not permission to delete a restored file. `record`
cleans up its own radio's unfinished `.part` files.

**A detector that crashes** must not cost the rest of the results. Python errors are caught per detector, and external
programs already run apart. What is left is a native crash, a hang or a memory kill in our own code, which should be
rare. The child writes its current step to a small file. The parent ends a child whose step has not changed
for 120 seconds. During parallel work only the main thread writes progress, as each detector finishes. If the
child dies in this step, the parent retries once on one thread with every selected detector still enabled.
Only a failure that identifies one detector turns it off for this recording. The page lists such detectors.
A core step failure counts towards the three attempts after which the recording is `failed` and its samples stay.

### Sources

`airsweeper agent --synthetic` uses an invented radio. By default it opens neither a device nor a
network socket. Only [radio operations](#radio-operations) connects this source to PostgreSQL.
It reads one command per line. `read 2` advances the sample clock by two chunks. `record`, `read 3`
and `stop` save three more chunks plus available history to a SigMF pair in the recordings folder.
`--pre-trigger-s` defaults to 30 seconds, limited by `--history-bytes` per stream. `tune HZ` and
`gain DB` clear history when the setting changes. Stop a recording before either change. `quit` or
end of input finishes the last clip. The clock does not advance while waiting for commands.

For a fixed centre, add `--pinned A_HZ B_HZ RECORD_HZ`. Each overlap-save window feeds one
forward FFT. Its bins supply the waterfall, two independent narrow FM receivers and a 32 kS/s
IQ recording. Each line of output contains peak levels in dBFS and two base64 blocks of signed
16-bit little-endian mono sound at 16 kHz. The last line names the recording. `--chunks` bounds
this invented run. This is a synchronous bus, not a guarantee of real-time throughput.

`--packed-real` simulates a real ADC at twice the requested complex rate, with the wanted centre
at a quarter of the ADC rate. Each even sample and the negated odd sample form one complex input.
The forward FFT separates the two real sequences, clears ADC DC and shifts the positive half to
baseband. The filter bank and recording format are unchanged. No device mode is switched on.

For a finite invented sweep, use `--roving watch.toml` instead. Each `[[tuner]]` has a label and
antenna tag. A `[[watch]]` sets `centre_hz`, `rate_hz` and `chunks` (16,384 samples each). Its
optional `radios` list and `antenna` tag restrict every attempt, including retries. Its `gain`
overrides the tuner's gain. The agent asks for available tuners between attempts, excludes pinned
and reserved tuners, and retries a failed slice elsewhere. No eligible tuner means an error.
`--synthetic` uses the file's invented inventory. It does not change `run` or `record`.

`airsweeper agent --configured --discover` probes only radios explicitly listed in the settings.
It reports their labels and availability, not their serials. Use `--configured --radio LABEL`
to stream a selected receiver. The sample clock then runs between commands. End of input releases
it. Combine `--pinned` with `--roving` to run a watchlist on other radios at the same time.
The pinned label, planned recordings and other live users take precedence. The roving pool checks
presence and claims again for each slice and retries a failed slice on a different eligible radio.
A configured antenna cannot be overridden by its watchlist tag. These command-line paths were exercised
with invented inputs and a stand-in library. The [Airspy R2 viewer checks](../radios.md#airspy-r2-viewer-checks)
cover Operations assignments for a configured agent.

Streaming drivers return an iterator from `start(config)`. One owner reads it and applies controls
between chunks. An index jump signals loss, not silence. The recording wrapper refuses to publish
a clip across a gap. The live holder reads streaming drivers continuously through a bounded queue.
Starting or stopping a clip does not restart the input. It keeps up to `pre_trigger_s` seconds
(default 30) and `history_bytes` bytes (default 512 million) per radio. History counts towards
the requested duration, up to half of it, so the existing disk reservation is sufficient. The
holder drains history alongside new samples. File-only drivers use an anonymous pipe, tested with
invented IQ. See the [RSPduo hardware checks](../radios.md#hackrf-one-and-rspduo-hardware-checks) for
limited live recording evidence.

A file capture source is a small class with two methods: `describe()` (tuning range, sample rates, usable width, gain steps, sample
format) and `capture(centre_hz, rate_hz, seconds, gain, path)`, which returns the sample count, the dropped-sample count
(or "unknown") and the start time. The sample count is also compared with the time that passed. If the shortfall
plus counted drops exceeds 0.1% of the requested samples, the recorder makes up to three attempts and keeps the best.
It reports known gaps even when the loss is too small to cause a retry.

| Source | How it reads the radio | Why | Recording evidence |
| --- | --- | --- | --- |
| Airspy R2/Mini | libairspy (BSD) through ctypes | `airspy_rx` exits 0 after a short write and never reports dropped samples | Mini and [R2](../radios.md#airspy-r2-recording-checks) on hardware |
| RTL-SDR | A receive subprocess owns one handle for serial checks, power and samples. Only the clock detects loss. | librtlsdr is GPL, so it stays outside the main process | new receiver tested with a stand-in only |
| bladeRF | SoapySDR 0.8 C API through ctypes | receive only, with the Debian bladeRF module | generated IQ through a stand-in, untested on a real radio |
| HF+ and HydraSDR | native libraries | separate receiver controls and tuning ranges | stand-ins only |
| HackRF and SDRplay | SoapySDR modules | native integer samples and receiver-specific controls | [HackRF One and local RSPduo hardware checks](../radios.md#hackrf-one-and-rspduo-hardware-checks) |
| Other SoapySDR modules | explicit module selection | avoid probing arbitrary devices and networks | stand-ins only |
| ka9q | existing radiod channel | tuning stays with the sender | generated samples only |
| File | supported SigMF recordings | import, and re-running old data | tests in CI |
| Synthetic | the generators in this repository | demo, tests, benchmark | tests in CI |

`open_source()` is the only way to open a radio, and it takes the radio's lock from `sources/lock.py`. A planned use
leaves a claim, waits up to 5 seconds for a live user, stops the live process if it has to, and goes on whatever
happened. A live user gets a radio only while nobody claims it, and gives it up when somebody does. Without a usable
lock a plan starts and live use is refused. The locks are kernel file locks, so a crash leaves none behind.
`airsweeper live` holds each radio in a process of its own, so that a driver that hangs can be stopped. That process
runs below a guard (`live/guard.py`), which has the lock too, stops whatever a driver started and goes last. Every
program started there inherits the lock, so it stays taken while one of them is left. A plan stops only processes that
the kernel shows to share the lock. What the lock file says is a hint for messages, and only its owner can write it.
See [Use live radio](../viewer/live.md).

Debian's SoapySDR Python binding needs the system interpreter. The C API lets the recorder use the library already
in the image without a second Python. [Local discovery](../radios.md#explicit-modules) names specific modules
so the native drivers keep their radios. The default bladeRF path normalises its 12-bit samples to floating point. It reports an overflow on the next read without a
count, so the recorder checks one extra sample and rejects the attempt on overflow.

Gain is picked per radio and slice with short test captures at several settings. For a scalar control, the aim is the lowest gain within 1 dB of the best signal-to-noise ratio without clipping. [SDRplay](../radios.md#sdrplay-gain-reductions) instead tries pairs of RF and IF reductions and rejects probes that are too loud even below clipping. The recorder writes applied SDRplay stages to the private SigMF receiver settings, not to the scalar gain field.

### Passes and planning

A **pass** is a named list of frequency ranges, a dwell time, how many times to visit each slice, and a gain rule
(measured or fixed). The default is two passes: `quick` (10 seconds a slice over everything the radio reaches) and
`dwell` (60 seconds a slice). A slice is as wide as the part of the radio's spectrum that is flat and free of aliases (8
MHz of 10 on an Airspy R2, 2 MHz of 2.4 on an RTL-SDR). A driver can give a width for a specific sample rate
instead of its usual fraction. At 3 MS/s the Airspy Mini loses sensitivity sooner on the high side, so the planner
and live tuner use the middle 1.9 MHz. Slices overlap by at least 100 kHz, so a narrower signal
is whole in at least one of them. Wider ones are joined later (see "Signals wider than a slice"). Dwells longer than 60
seconds are several recordings. Overlapping requested ranges are swept as one range on each visit. With several
radios, each slice goes to a radio whose configured range covers it. Slices that more than one radio covers are dealt
out in turn, in frequency order, so each radio can work out its own share from the configuration.

An aviation detector needs the whole channel in one recording. That recording can come from any radio in the pass.
An ordinary pass adds one centred slice for each missing UAT or Mode S channel when possible. It reports any requested
DME channels that still lack 200 kHz on each side in one recording, without adding DME slices.

An [aviation pass](../configuration.md#aviation-passes) also covers the DME channels in the intersection of the pass
and radio ranges. The planner can move a slice to avoid splitting a channel. For the gaps that remain, it groups
channels whose allowed tuning ranges intersect. UAT and Mode S take precedence over the smaller DME margin, since
one of their recordings can cover nearby DME channels too. A radio only adds a slice for a gap that no planned
recording already fills. The commands warn about channels still missing. Time and space estimates include every
extra recording.

Settings live in one file, `config.toml` in the data folder: the radios (a label, a driver, optional serial number,
optional range), the passes, the country pack, storage limits, an optional location, and the `[content]` list. With no
file, airsweeper uses every radio it finds, the default passes and the `generic` pack. While that pack is in use,
`plan`, `run` and the page say so and name the command line and setting that choose another, such as `--country uk`.

`airsweeper plan` prints the number of slices, hours, peak disk before compression, final disk, and memory. `run` prints
the same and requires space above the reserve for the estimated raw backlog and current writes across all radios.
It warns if even the low final estimate plus that allowance exceeds the available space.
When the reserve or the size limit is reached, recording pauses, and starts again when 5% more space
is free. `airsweeper remove` deletes chosen recordings and keeps their results. Automatic deletion of the oldest samples
exists only as an explicit setting.

**Long visits.** A visit longer than 60 seconds becomes several recordings, so that each one fits the memory limits
of the analysis and a crash costs at most the file in progress. The radio keeps running while the writer starts the next file, so no sample is
lost between them. `airsweeper:follows` in the metadata names the recording that a file continues from the very next
sample. A clock time cannot show this, because it is rounded to a millisecond.
The recorder saves a file about two seconds after it is whole, once the clock can tell a late block from a lost one.
It notes losses inside a long visit instead of recording that file again, because a second try would stop the radio.
A visit in progress does not wait for the analysis to catch up. It ends early only when the disk is nearly full.
The link is then missing from the next file. An SDRplay's worker process writes the files itself and reports each one when it is finished.
The two tuners of an RSPduo each have their own files and links under one reception, and a pair is published when both are finished.
The radio still restarts for each file on an SDRplay with antenna power on, or an
RTL-SDR with antenna power on, which has to prove that the power is off again.
`listen` reads linked files as one stream without a copy and gives each result to the file that holds its first sample.
Readers hold a whole channel in memory, so a stream ends at the last whole file within 28.8 million channel samples.
It does not read past that end: several outside decoders only say that a message was somewhere in their input, so an
overlap would count such a message twice. If one file is damaged, the others are read on their own.
Harvest still reads each recording alone. Its queue, leases, source checks, coverage and replacement of old results all
belong to one recording, and two workers can hold two parts of one visit. Use `airsweeper join`, which writes linked
recordings as one file, and plan the joined file in place of its parts to harvest a message that crosses a join.

**Continuing a pass.** `record` looks for an unfinished pass with the same name and settings, and adds one if there is
none. The recorder omits the default `aviation = false` from the saved settings so older passes still match.
A slice is done when the pass has a recording for that radio, centre, visit and part, so a restart continues where
it stopped. When all slices are done the pass is marked finished and `record` ends; `run` keeps analysing and serving.

### Analysis of one recording

A loss marker starts a new run at the named stored sample. The survey measures
the floor and clipping across the capture, but each continuous run gets its own
detector input and clock. Results return to the stored sample clock. Runs too
short for three waterfall rows count as skipped. A loss count without a position
warns of missing samples without inventing a boundary.

When clipping crosses the overload threshold, each other observation carries
a warning that it may be an overload product. This applies even if the artefact
detector is off. It does not change a check result or assign a new signal type.

```text
 prepare:  samples --> 1 survey --> 2 archive
 examine:  3 candidates --> 4 slice detectors --> 5 channels --> 6 channel detectors --> 7 naming --> 8 merge and group
```

1.  **Survey.** Read the file in blocks. Compute a spectrum with bins of about 1.2 kHz. Keep three things: the noise
    floor per bin, a waterfall with one row per 100 ms, and a **burst map** with one row per 2 ms and bins of about 5
    kHz. The noise floor and waterfall are kept in `spectra/` (about 5 MB a recording at 10 MS/s). The burst map is
    about 60 MB, so it is not kept: examine makes it again from the samples.
2.  **Archive.** Samples are packed and compressed, read back and compared. Unless `storage.keep_raw` is on,
    the checked archive replaces the staging file.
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
6.  **Channel detectors** see one channel. On large batches one helper thread can check independent formats on a
    narrow channel while the main thread checks the others. The speed gain needs a spare core. A process confined
    to one core runs serially. The examiner prepares the shared sample arrays once before starting both groups.
    Only the main thread uses the audio and spectral line caches. Both groups finish before the examiner collects
    their findings in detector order and checks the time limit. Slice detectors and external programs run separately.
7.  **Naming** turns evidence into one name per observation. A patch wider than 18 kHz and up to 35 kHz
    can contain several digital voice channels. The voice detector filters the existing samples on the
    12.5 kHz grid and returns separate candidates only for checked decodes. These can replace an unknown
    or narrow FM voice label. An existing observation of the same mode and channel takes precedence.
8.  **Merge and group.** Observations at the same frequency and width join one signal. Unknown signals are grouped.

**Signals wider than a slice.** Television, LTE and NR carriers can be wider than the usable part of a slice, and then
no quiet floor is visible. Cyclic-prefix tests do not need one, so they run on every slice. Wide visits that agree on
place can join even when their names or certainties differ. The tightest width limit of their types still applies. A
small gap is not enough to join neighbouring channels: measured pieces of the same type can cross it when they end at
facing slice edges. From a 2 MHz slice these types can be recognised as a family (LTE or NR, DVB-T), but their exact
width and edges are only as good as the slices around them.

Channels are examined in a fixed order: strongest first, but every fourth place goes to a weak or short candidate, and
candidates already measured as interference go last. If the time limit is near, the rest are stored as "not examined"
and the page shows the count. A repeat with a larger `analysis.time_factor` can reach those candidates.
The examiner also counts 30 kbaud packet windows below the reader's minimum rate in `not_examined_windows`.
It marks an unresolved candidate as not examined and logs a `SampleRateError` skip once per such candidate.
More time cannot restore missing samples. Other formats still run on the original channel.

**Re-analysis** has two forms. `reanalyse` queues selected finished or failed recordings for the analyser.
It reuses an existing survey when the archive is indexed. `reanalyse --names` runs immediately across the
whole catalogue, ignores filters and uses stored evidence without reading samples.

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
    candidate: Candidate | None = None               # a slice target or a checked channel inside a wider patch
    content: tuple[str, ...] = ()   # decoded text; dropped unless the user opted in for this type
```

*   `wants` is a cheap filter on width, duration and signal strength. It may use frequency to save time only where the
    signal is defined by frequency (for example ADS-B at 1090 MHz). It is not given the band plan.
*   `context` gives the recording's centre, rate and length, and `run_tool` for external programs. It never holds the
    band plan.
*   A detector that raises an exception is recorded as an error for that candidate. The others still run.
*   The 30 kbaud length format reports framing measurements on each channel. The offline examiner collects distinct
    complete checks across all channels and windows, including failures. It applies the [recording-wide test](../listen.md#how-much-does-a-30-kbaud-match-tell-you)
    once before naming. It discards the temporary packet set even if the run fails.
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
amd64 and arm64. The sweep calls **rtl_433** for sensors and checks FLEX and selective calling itself.
Offline FLEX export uses **multimon-ng**. Other programs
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
3.  **Interference usually wins a tie.** Measured modulation rules out a centre spike, even if the signal's
    displayed certainty is capped. Without measured modulation, a centre spike is a more specific explanation
    than a bare carrier. A measured or decoded signal beats a bare carrier and keeps its own name and row on a
    comb line. The comb keeps a separate row listing its teeth. Only steady lines establish a steady comb,
    including idle Ethernet. A broken line can join it if it is less than 3 dB above the strongest steady tooth.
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
then the most visits; the others are listed as "also heard as". The list and detail also show equally certain,
unrelated rivals from disputed visits when they were measured or decoded. These extra names do not change the
ranking, counts for ranked names or filters. A name therefore survives a visit when the signal was too weak, and a
single decode does not hide a different type heard many times. The merged name is disputed when an
unrelated type ties on both certainty and visits, or a visit disputes the name at its winning certainty. A general
wide name such as OFDM is not a rival to an exact name based on the same measurement, but both names are kept. A name
told by settings still carries disputes at its parent's winning rank. Examine jobs save observations without rebuilding
signals or groups, so they hold the catalogue write lock for less time. The analyser rebuilds both from all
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
| 1 | Digital voice | DMR, P25 phase 1, YSF, D-STAR, M17, NXDN, dPMR, P25 phase 2 | own sync words, then header codes | decoded for the first six, measured for the last two |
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
| none | types without a separate detector | see [current coverage](../detectors.md), including the distinction between GSM and a particular band | | |

The DAB cyclic-prefix lag can also be strong where there is no DAB, so DAB also needs its null symbol every 96 ms.

GNSS sits below the noise and needs a special antenna, so version 1 only labels the band.

### Unknown signals

An unknown observation stores a **signature**: width, time on air, burst length, repeat period, envelope variation,
frequency deviation, number of frequency levels and strongest symbol-rate line. Two signatures match when each value is
within the tolerances given under "Core methods". A new unknown joins the nearest matching group or starts one. The page
lists groups by size. A signal too wide for a channel gets a simpler signature from a short stretch of full-rate
samples. Grouping only sorts; it never gives a name.

The viewer can also [compare narrow clips](../viewer/signal.md#find-similar-waveforms). Its worker centres a short
cut and sends a spectrum to a separate local CPU process. It combines the returned projection with four physical
measurements. A vector belongs to one model and one sealed clip set. A new model or a replacement set invalidates it.
Only the worker runs the model. A page request checks that the clips are still available and returns neighbours,
not vectors. This index never changes the survey, group membership or detector results.

The page and `airsweeper cut` export any frequency range from any recording as a small SigMF file. It holds an
annotation for each time on air of each signal found there: its edges, name and certainty, how it was found and what its
name rests on. `airsweeper export` does the same for a whole recording. The annotations keep to the
range and time that the file really holds.

### Storing samples

New recordings use the selected source format (Airspy and SDRplay signed 16-bit, RTL-SDR unsigned 8-bit, HackRF signed 8-bit, default bladeRF 32-bit float). The archive step compresses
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
The archive hashes the compressed dataset. An export hashes the plain dataset instead. Gap markers index
the original clock without adding samples to either dataset. A collection hashes each exported metadata file,
not the source sidecar. See [Exchange recordings](../operations.md#exchange-recordings).

The [SigMF project extensions](https://github.com/sigmf/SigMF/tree/v1.2.6/extensions)
(CC BY-SA 4.0) define `antenna`, `capture_details` and `signal` version 1.0.0.
Only generic antenna types and known calibrations cross the recording boundary.
The analysis companion uses the catalogue's SNR, chronological reference numbers and
recognised standards. It never infers channel bandwidth from occupied bandwidth.
No upstream text, schema or implementation is bundled.

An optional `.iqz` copy keeps bit planes out of ordinary IQ readers. Each second of `ci16_le`
uses an independent bit shuffle and Zstd frame. A JSON footer holds the byte offsets including
the end and the metadata of the restored pair. A four-byte little-endian footer length and `IQZ1`
end the file. Import restores the ordinary pair before handing it to the usual readers.

[Retention](../operations.md#manage-wideband-copies) applies only to derived wideband copies.
The command reads finished catalogue rows, takes the analyser lock for changes and uses
`maintain.cut` to carve each analysed observation. Before removing a managed copy it checks
the original and copy against the receipt, checks both levels of the clip collection hashes,
then publishes the closed clip directory. The original recording and analysis remain the source
of truth. No change to an analysis or to its existing removal settings is implied.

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

The separate search viewer can [mirror local reference files](../viewer/local-exports.md#offline-reference-snapshots) into its catalogue. The CLI writes attributed entries. The viewer reads them without using them as detector evidence. SigIDWiki links on selected types open only on request. No wiki content is copied.

The viewer's [local exports](../viewer/local-exports.md) are explicit CLI operations, not part of recording or decoding. MQTT reads selected sensor measurements and aggregates. Cursor on Target reads an operator-selected JSON export and requires separate position permission. The only automatic integration is the [alert worker](viewer.md), which queues counts only when local listeners are configured.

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
limited to an estimated 100 MB of samples, one at a time. The page does not show the configured location.

### Benchmark

Each type has a **generator** that builds its waveform from the published standard, separate from the detector's file. A
**scene** is a slice of noise with several signals placed at known frequencies and times, plus negative scenes: noise
only, steady combs, pulsed combs, carriers, and strong neighbours. Negative scenes are placed in the busiest planned
bands (airband, business radio, 433 and 868 MHz). Each signal is made at several signal-to-noise ratios with random
frequency error, timing, filtering and content. Scenes go through the whole analysis, not through single detectors.

For each type and ratio the report gives: found at all, named correctly, level reached, wrong name, and how many times
other things were given this name. "Named correctly" means the type itself or one of its children. Use `--out FILE` to save the report.

**The bar**, at 15 dB in the signal's own width: a detector that aims for `decoded` or `measured` is right in at least
90% of trials, its type is given to other signals in at most 1% of trials, and it gives no `decoded` or `measured` name
in a negative scene. A false-name rate above 1% makes a type **experimental**. A success rate below 90%
at 15 dB gives it a separate “misses some” mark. That status, the CI floor and the CI false-name
limit for each type live in `data/quality/<family>.toml`, which ships with the program. The naming step reads it and
caps evidence for an experimental type at `likely`. The page shows the cap on each affected visit. The signal summary
explains the cap if it was applied to the name shown there.

*   **CI profile**: small slices at 2.4 million samples a second, two ratios (10 and 20 dB) and fixed random seeds.
    CI runs four trials per type and ratio, or eight for types with a positive floor below 90%. Types that need more
    than 10 seconds of signal, such as FT8, run in the full profile only. CI uses the [benchmark floor rule](../benchmark.md)
    to reject too few right names. It also fails if wrong names are too frequent for the false-name limit in the quality
    file, any negative scene yields a `decoded` or `measured` signal name, or `likely`
    signal names in negative scenes exceed 1 in 20 candidates. `bench --update-quality` writes both numbers for a new
    type from a measured run; the file is reviewed like code. A type without an entry fails.
*   **Local profile**: `bench --profile local --background FOLDER` adds generated signals to the user's own recordings, so that real
    interference is part of the test. Only totals per type are printed. Its results are not published with small counts,
    because those could hint at what is on air locally.
*   The full profile tests 0, 5, 10, 15, 20 and 30 dB with 40 trials by default.

A generator and a detector written by the same person can share a mistake. So where an independent decoder exists
(multimon-ng, rtl_433, readsb, direwolf, dsdcc), a test feeds it our generated signal. The benchmark table says which
types have that check. The documentation states which detectors were tried on real recordings, with no recording details.

### Reference samples

Ordinary tests stay synthetic and offline. Keep recordings private by default. The manual `just reference-iq`
check uses a separate private TOML manifest and cache outside the checkout. CI does not fetch recordings. A
generated signal alone cannot show that a reader works on a received signal.

The manifest keeps the existing `merbanan/rtl_433_tests` `.cu8` rows and adds local slices by path and
sample SHA-256. A local row names any registered detector, `listen` reader or `harvest` reader, with an optional
engine when the name is shared. Invariants are aggregate only: expected protocol or type names, minimum checked
and measured counts, minimum certainty, expected field keys, and optional call or audio presence. The runner
confines decoder output to a child process and prints only reader names and counts. Decoded text, identities,
positions, coordinates and raw payload hex never cross that boundary. Manifests and slice folders inside the
checkout are rejected.

`just reference-iq-extract` writes narrowband `ci16_le` slices as SigMF metadata with one-second zstd frames and
emits a matching manifest entry with the sample SHA-256 and baseline aggregate counts. It accepts a recording,
frequency, sample offset, duration and bandwidth, or a local JSON export of those items. Receiver and capture
metadata can be stripped. The format and command are documented in `docs/operations.md`; the source of truth
for accepted keys is `tools/reference_iq.py`.

The only exception for a committed recording is a small reference sample under `tests/real/`. Check the
signal, everything it can decode to and all metadata. Reject speech, message text, call signs, addresses,
radio or device numbers, positions, receiver details and capture times. A decodable identifier counts even
if nobody is named. If anything is uncertain, keep the file out.

Before committing, verify redistribution rights at the source and obtain coordinator approval for each
exact file, including each metadata file. Record the decision in `tests/real/manifest.json`, a JSON array
with one object per file:

* `path`: a plain file name starting with a lower-case letter or digit. Use lower-case letters, digits,
  underscores and hyphens before `.cu8`, `.sigmf-data` or `.sigmf-meta`. Use regular files, not links.
* `source`, `author` and `licence`: public provenance, publishable attribution and the redistribution
  licence. The gate accepts `CC0-1.0` and `CC-BY-4.0`. Meet the licence terms, including credit for changes.
* `sha256`: the lower-case hexadecimal digest of the file. A change needs fresh approval.
* `privacy_reason`: explain why the file contains no personal data. Set `coordinator_approved` to `true`
  only after approval. Reviewers must verify the decision, rights and privacy assessment. The scanner
  checks the record, not the truth of the claims.

Allow at most 1 MB per file and 20 MB in total for samples and metadata (1 MB is 1,000,000 bytes).
The leak gate checks the directory, staged snapshot and each distinct snapshot in history. Only approved
sample bytes get a binary exception. Names, the manifest and text still pass through the usual checks.

### Container

One image, for amd64 and arm64, based on the Debian slim Python 3.15 image. It adds Debian's packages of rtl-sdr,
libairspy, the SoapySDR bladeRF module and rtl_433. The GPL programs run separately. The image carries the licence
texts and a third-party list, and each release publishes the matching source packages. The image is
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
*   By default the sweep stays local. Register downloads, configured telemetry, remote databases and explicit embedding requests can use the network.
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
data. TorchSig (MIT) generates training signals but needs PyTorch and has no protocol framing. No SigIDWiki or Artemis list or media ships with the viewer.
Operators with permission can [index a local Artemis folder](../viewer/collections.md#compare-a-local-artemis-catalogue).
The viewer stores names, technical fields and local preview references, not the media.

## Future Improvements

*   Additional SoapySDR modules and detectors loaded from other packages.
*   Retuning by a known offset to tell receiver artefacts from real signals.
*   Extra visits to slices where an earlier pass heard most.
*   More country packs. Detectors for bands above 1766 MHz.

## Detailed Implementation Plan

The work lands in phases. Each leaves `just check` green. From Phase 5 on the program runs end to end. All files are new
except `README.md`, which is replaced. Python product modules are written relative to `src/airsweeper/`; every other
path is relative to the repository root. Runtime dependencies are NumPy, Pillow, SciPy, Starlette and Uvicorn. zstd comes from
the standard library (`compression.zstd`, Python 3.14 and later; the project uses 3.15). Development dependencies are
pytest, httpx, ruff and ty.

`just check` runs formatting, ruff, ty, pytest and the leak scan. `just bench` runs the CI benchmark profile. `just
image` builds the image.

**A family** is a group of related types with one owner. Its name fixes its files: `detectors/<family>.py`,
`synth/<family>.py`, `data/types/<family>.toml`, `data/quality/<family>.toml` and `tests/detectors/test_<family>.py`. So
a contributor adds up to five files and edits none.

### Proposed interfaces

These names are frozen at the end of Phase 6, after five families have used them on synthetic and file sources. Until
then a change is made in the same commit as every use. Candidate edges, centres, and a recording's centre and rate are
integers in Hz. Other frequencies and rates are floats in Hz. Times are seconds from the start of the recording. Levels
are dB relative to full scale. A signal-to-noise ratio is signal power over noise power inside the candidate's own
width.

```text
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
    packet_trials: PacketTrials | None = None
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
| Channeliser | overlap-save with blocks of about one million samples and 10% overlap, raised-cosine edges and continuous phase across blocks. A quiet signal can look narrower than its sidebands. Candidate cuts in `channel.py` allow for clock ripple on the recording grid, RDS in the broadcast band and pilots in microphone bands. Explicit continuous tunes keep their usual filter. At most 512 MB of channels at a time |
| Steady comb | 8 or more steady narrow candidates (under 60 kHz, on air over 85%) at one spacing between 20 and 320 kHz, each within 4 kHz of its place, no two missing in a row. Spacings within 125 Hz of 6.25, 12.5, 25, 50, 100 or 200 kHz are left alone |
| Pulsed comb | 8 or more candidates whose on-air patterns match (correlation 0.8* or more) over at least 1 MHz, with three or more bursts |
| Repeats | at least 5 bursts and half of those expected, 0.25 s or more apart, in boxes of 3 to 55 ms and 5 to 40 kHz. The chance is binomial, times the number of pairs, columns and boxes tried. Bursts that come in bunches, or at a faster rate, do not count |
| Hopping | 5 or more channels with repeats at one interval (within 0.5%), or 12 or more bursts of about one length on 5 or more channels. For those bursts the cycle is the lag at which they return to their channel more often than if the channels were dealt out at random (Poisson). A channel must show in the even and in the odd cycles, and the channels must share slots. If there is no cycle, a shared clock is enough (Rayleigh test) |
| Merge | centres within a quarter of the smaller width or 1.5 kHz, whichever is larger, and widths within a factor of two. Wide types join across slices when their edges meet within 200 kHz. Combs join when spacings agree within 0.5% |
| Unknown groups | equal `levels` and `waveform`; width, burst length and deviation within a factor of 1.5; repeat within 1.2; envelope variation within 0.1; line within 1%. A value missing on both sides matches |
| Gain | Try up to six settings across the radio's range for 0.4 seconds each. Stop at clipping above 1 in 10,000. Choose the lowest gain within 1 dB of the best ratio on the 40 strongest bins, or a middle setting for weak signals. |

### File formats

```toml
# config.toml (example with one radio and one pass)
country = "generic"
[storage]
reserve_gb = 20          # free space always left
limit_gb = 0             # 0 means no limit
lossless = false
keep_raw = false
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
driver = "airspy"        # airspy, rtlsdr or soapy (bladeRF)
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
```

```toml
# data/quality/fourfsk.toml (written by "bench --update-quality")
[dmr]
experimental = false
floor = 0.9                  # smallest share named correctly in the CI profile
false_limit = 0.01
tested = "synthetic"         # or "real" or "untested"
crosscheck = "dsdcc"         # or ""
```

```toml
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
`airsweeper:dropped`, `airsweeper:gaps` (place in the file and samples missing there), `airsweeper:pass`, `airsweeper:follows` (the recording before it, when no sample is missing between them), `airsweeper:file` (the sample file's name), `airsweeper:synthetic` and
`airsweeper:removed`. The archive is a series of zstd frames of one second each; `airsweeper:frames` lists their byte
offsets. `spectra/<name>.npz` stores `version`, `numbers`, `mean_db`, `floor_db`, `max_db` and
`waterfall`. The reader reconstructs frequencies and unpacks the waterfall at 1.5 steps per dB.

### Catalogue schema

The original schema below predates the `analysis.errors` column and the index on `content.observation`.
See the [current schema](https://github.com/m7kni/airsweeper/blob/main/src/airsweeper/schema.sql)
and [version 4 migration](https://github.com/m7kni/airsweeper/blob/main/src/airsweeper/catalogue.py).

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
unknown id and 409 while another cut runs. Old call MP3 and message picture URLs return 404 with directions to the viewer.

| Path | Parameters | Returns |
| --- | --- | --- |
| `/api/status` | | version, synthetic, parts (from `status`), recordings by state, disk used and free, pass and recording counts; `conversation_search` is always false |
| `/api/signals` | `low`, `high`, `type`, `certainty`, `kind`, `group`, `found`, `basis`, `radio` (label), `sort`, `limit` (500, at most 5,000), `offset`, `prefix` | total and signal rows with label, family, kind, band and "also heard as"; with `prefix=1`, ordered-id checks for joining pages |
| `/api/signals/{id}` | | the signal, its observations with radio, recording quality, measurements and evidence, covering recordings, neighbours, band and channel, possible users, and content for the types switched on |
| `/api/groups` | `limit`, `offset` | unknown groups with size, signature and signal ids |
| `/api/recordings` | `state`, `low`, `high`, `limit`, `offset` | total and a page of recordings: times, gain, scale, dropped samples, state, counts, whether samples are still kept |
| `/api/recordings/{id}` | | one recording with the same fields as a list entry, even when it is outside the first page |
| `/api/bands` | `low`, `high` | the pack's bands, allocations and channel names |
| `/api/slices` | | per centre and radio: visits, seconds, floor, gain, clipping, not examined, detectors turned off |
| `/api/quiet/{recording}` | | the slice of that recording: how many recordings were averaged, what was found, and the levels above which nothing else was |
| `/api/spectrum` | `low`, `high`, `points` (2,000) | frequency, highest and mean level over the floor, by radio |
| `/api/waterfall/{recording}` | `low`, `high`, `columns` (800) | rows of half-dB levels in base64, and the gaps in seconds |
| `/api/detectors` | | per type: label, detectors, availability, recognition, reason, quality flags, test sources and number heard |
| `/api/cut` | `recording`, `low`, `high`, `start`, `seconds` | a tar with a SigMF pair, up to 100 MB of estimated samples |

The Spectrum list refreshes its whole prefix until it reaches the page limit. It then appends only when `prefix.before`
for the new page matches `prefix.through` from the last page for the same filters and sort. The checks cover the order
and membership of the rows, not changes to their details. If they do not match, or `prefix` is null because the offset
is past the end, the list restarts at the first page. Each response uses one read transaction; the server keeps no snapshots.

### Commands

The main commands share `--country PACK`, `--bandplan FILE`, `--data FOLDER` and `--config FILE`.
The container uses `/data`. Elsewhere `--data` defaults to `AIRSWEEPER_DATA` or `./airsweeper-data`.
Separate `listen` subcommands have their own parsers. Run `airsweeper --help` for the current list.
Exit code 0 is success, 1 a failure, 2 a usage or configuration error.

| Command | Options | Does |
| --- | --- | --- |
| `plan` | `--pass NAME` | prints slices, hours, disk (low and high), memory |
| `run` | `--pass NAME` | supervisor for record, analyse and web |
| `record` | `--radio LABEL`, `--pass NAME` | captures |
| `analyse` | `--once` | works through jobs; `--once` stops when none are left |
| `web` | | serves the page |
| `demo` | `--seconds N` | makes or copies the synthetic recordings, analyses them, serves the page |
| `import` | `PATH...`, `--move` | checks and copies SigMF recordings in |
| `reanalyse` | `--names`, `--low`, `--high`, `--type`, `--since` | queues recordings, or renames the whole catalogue from stored evidence |
| `cut` | `--low`, `--high`, `--out`, `--start`, `--seconds` | writes that range from every recording that covers it |
| `export` | `RECORDING`, `--out` | writes a standard, uncompressed SigMF pair |
| `remove` | `--before DATE`, `--low`, `--high`, `--yes` | deletes samples and keeps results: metadata is marked removed first, then the row, then the file |
| `detectors` | `--markdown` | prints the type list or its Markdown reference to standard output |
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
| artefact | centre-spike, image, overload | the recording's own centre and rate | spike: a steady, narrow candidate with a dominant unmodulated line at the recording centre; a fixed width cap keeps coarser survey bins from admitting wider signals. Image: a mirror at least 25 dB weaker, measured when its conjugate modulation matches. Overload: clipping over 1 in 1,000 | level |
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
| 1 Repository | `pyproject.toml`, `uv.lock`, `.python-version`, `justfile`, `LICENSE`, `README.md`, `CONTRIBUTING.md`, `AGENTS.md`, `SECURITY.md`, `renovate.json`, `.gitignore`, `.github/workflows/ci.yml`, `codeql.yml`, `dependency-review.yml`, `scorecard.yml`, `.github/zizmor.yml`; `bin/leak-scan` with the reference sample check; from the public repository rknightion/agent-history: `bin/leak-terms-hash`, `bin/test_leak_scan.py`, `hooks/pre-commit`, `hooks/commit-msg`, `hooks/pre-push`, `leak-patterns.public.txt` | `just check` passes; a planted private term is refused |
| 1 Core types | `__init__.py`, `__main__.py`, `model.py`, `taxonomy.py`, `config.py`, `packs.py`, `data/packs/uk/bandplan.toml`, `data/packs/generic/bandplan.toml` | `tests/test_config.py`: unknown key, wrong type, no file. `tests/test_taxonomy.py`: parents exist, no cycles, no gaps or overlaps in the band plan |
| 2 Storage | `sigmf.py`, `catalogue.py`, `schema.sql` | `tests/test_sigmf.py`: round trip of four formats; the scaling rule on both sides of each limit; one-second random access. `tests/test_catalogue.py`: states, one-transaction replace, migration |
| 3 Signals | `synth/base.py`, `synth/scene.py`, `synth/analogue.py`, `synth/interference.py`, `synth/fourfsk.py`, `synth/ofdm.py`, `survey.py`, `candidates.py`, `channel.py` | `tests/test_survey.py`: floor within 0.3 dB. `tests/test_candidates.py`: 20 noise scenes give at most 20 burst patches; a 5 ms burst at 12 dB is found; two carriers 25 kHz apart stay two. `tests/test_channel.py`: a tone keeps its phase across blocks |
| 4 Naming | `detectors/__init__.py`, `detectors/base.py`, families interference, artefact, analogue, fourfsk, ofdm; `naming.py`, `merge.py` | `tests/test_naming.py`: each rule, an interference tie, a cap, a dispute, a fact that was not declared. `tests/test_merge.py`: two types on one channel, a wide signal over three slices, order does not matter |
| 5 Program | `analyse.py`, `sources/__init__.py`, `sources/base.py`, `sources/file.py`, `sources/synthetic.py`, `plan.py`, `record.py`, `supervise.py`, `cli.py`, `web/__init__.py`, `web/app.py`, `web/queries.py`, `web/static/index.html`, `app.js`, `charts.js`, `style.css` | `tests/test_jobs.py`: a kill between each pair of steps in "Order of writing"; a detector that kills the child; a corrupt file. `tests/test_record.py`: short capture, retry, pause at the reserve. `tests/test_web.py`: every path, a foreign host, a cut from another address. `tests/test_demo.py`: the demo lists its known signals |
| 6 Benchmark | `bench.py`, `data/quality/*.toml` for the families so far, `tests/test_privacy.py`, the `bench` job in `ci.yml` | CI profile passes; its run time is measured and the trial count set from it. Peak memory and time per recorded second are printed and compared with the targets. **The interfaces freeze here** |
| 7 Breadth | the five files of each remaining family, in parallel lanes: broadcast and cellular; tetra and trunking; paging and tones; aviation and modes; hdlc, dsc and sondes; lora, srd and sensors; amateur, satellite and radar. Also `tests/crosscheck/Dockerfile` and `tests/crosscheck/test_crosscheck.py` | each lane: its test file, its benchmark rows, and the cross-check where an independent decoder exists |
| 8 Radios | `sources/airspy.py`, `sources/rtlsdr.py` | `tests/test_sources.py` with a stand-in library and program. See [hardware results](../radios.md). A 60-second R2 recording and comparison with the disk estimate remain unproved. This gate does not block phase 7 |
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

**Register lookup.** The Python function `reference.build(source, target, dated)` reads the columns frequency, station type, channel width, ERP
and its unit, antenna height, emission code, company, product description, latitude and longitude, and uses the surname
and first-name columns only to drop rows. A company name is kept if one of its words, ignoring case and full stops, is:
ltd, limited, plc, llp, cic, council, university, college, school, academy, nhs, trust, hospital, police, fire,
ambulance, constabulary, authority, airport, port, harbour, railway, network, bbc, corporation, company, association,
society, club, ministry, agency, department, government. `possible_users(centre_hz, type, location) -> list` returns at
most 20 rows within 3 kHz of their centre, or within half the licensed channel width for widths of at least 25 kHz.
Named entries come first, then matching emissions, then nearer sites when a location is set.

### Verification Plan

*   **Every change**: `just check` and the CI benchmark profile, which runs in the merge queue.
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
starting a child. Each new attempt still seals a separate directory. The
replica uses `harvest/winners.py` to authenticate
the selected files. The replica reads each file separately, without attaching
SQLite databases. Its writer reuses temporary tables across recording commits.
Only changed readers lose their old rows. The winner index records ownership
even if a reader found nothing. Reverting selects the original sources without
decoding.

A move limited to named ordinals can leave unfinished recordings out of the
new queue. The plan keeps its original numbering. The move stores these gaps
and the reason after its two release inventories. The next preview accepts
only these gaps and treats them as unfinished work. Finished recordings
kept by choice retain their full reader index and existing replica rows.

### Queue and replica

For a fixed plan, `cluster-plan` resolves [channel rules](../operations.md#keep-channel-rules-in-a-file)
before the queue sees the rows. Workers read the resulting channel lists, not
an external settings file. The queue key binds the saved rules as well as the
channel lists and release.

`harvest/leases.py` installs the queue at seed time. All times come from the
server. An empty node label controls the plan. The following is the DDL used
by the queue and the additional source table created by `harvest/replica.py`
after the ordinary search tables.

```sql
CREATE TABLE IF NOT EXISTS radio.harvest_plan(
 plan text PRIMARY KEY, created timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS radio.harvest_scan(
 plan text REFERENCES radio.harvest_plan, ordinal int CHECK(ordinal>0),
 band bigint NOT NULL, rate_hz bigint NOT NULL, fetch_bytes bigint NOT NULL CHECK(fetch_bytes>0),
 entry jsonb, PRIMARY KEY(plan,ordinal));
CREATE TABLE IF NOT EXISTS radio.harvest_control(
 plan text REFERENCES radio.harvest_plan, node text, mode text NOT NULL CHECK(mode IN ('resume','pause','drain','stop')),
 hold_load boolean NOT NULL DEFAULT false,
 PRIMARY KEY(plan,node));
CREATE TABLE IF NOT EXISTS radio.harvest_transcript(
 event_key text PRIMARY KEY, body text NOT NULL, body_hash uuid NOT NULL);
CREATE TABLE IF NOT EXISTS radio.harvest_job(
 plan text REFERENCES radio.harvest_plan, ordinal int CHECK(ordinal>0), cost double precision NOT NULL,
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
a `Lease(ordinal, attempt, memory, threads)`. A claim considers only jobs
that fit both the threads and memory still available after active leases.
Work stopped here takes priority, then work tied to this node. Within each
group the highest estimated cost goes first, with ties in plan order. This
starts long recordings early without changing ordinals or transferring
ownership of the final result. Seeding stores the plan's cost once per job
(default 1 for hand-written entries). Seed and retry report the ordinal and
requirements if no eligible node can fit the job even when idle.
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

### Choosing worker capacity and comparing queue order

The recording owner runs the first pass, including the shared observer and
source checks. Its supervisor offers later passes in `radio.harvest_pass`,
a seed-owned queue under the recording lease. Workers do not connect to the
queue. They exchange private requests and receipts with their supervisor.
The owner takes banks in order and spare slots take them from the other end,
starting with the recording with most outstanding banks. A helper must match
the release, settings, reader builds, bank layout and stored sample digest.
Its receipt needs both the current parent attempt and the pass generation.
Only the owner may join, apply privacy rules and seal a recording.

Helpers publish private archives, not recording bundles. The owner checks
the digest of a local copy before restoring rows, media and bounded traces
in plan order. On restart the same node reuses its journal. A new owner can
adopt matching helper receipts after checking the first pass. A failed helper
leaves its bank for the owner. Verified readback removes the accepted private
archives with the journal. Recover a sealed result before repeating work.

Charge each active worker for the recording's largest resident pass and its threads.
For example, with 16 MS/s input and 16 MS/s of output buffered for 2.5 seconds,
allow 512 MiB plus one second of complex64 input and two copies of the
output window. That is 1,245 MiB per worker or 4,980 MiB for four such
recordings. This is an estimate, not a measured peak. Check the whole process
tree, including outside readers, against memory limits before adding slots.

Starting expensive recordings early can leave less time with workers idle.
For example, `tests/test_leases.py` replays six invented jobs on two equal
slots. With service times of 2, 2, 2, 2, 18 and 10 seconds in plan order,
the slots finish at 14 and 22 seconds. With accurate estimates both finish
at 18 seconds. Both schedules run the same 36 seconds of work and leave
omitted and previously accepted recordings alone. These are model times,
not a measured speed-up.

The first pass and final join still run in sequence. Remaining cost
counts each outstanding bank and keeps one share of the cost for the join.
The [queue observer](../telemetry.md#observe-a-running-queue) reads the same
attempt fences as the supervisor. Pass completion sets `advanced_at` so the
observer can project a finish from each open recording's own pace.
To check the gain, replay the same jobs with
the same limits and compare elapsed time, idle time, peak memory, CPU time,
bytes transferred and retries. Check that every selected recording still
has one accepted result with the same events, times, frequencies and lengths.

### Inputs and settings

[`airsweeper cluster-plan`](../operations.md#plan-a-shared-harvest) feeds
observations from the serial examiner or the read-only scan catalogue through
the detector declarations and the harvest's channel registry. The type
mapping in `harvest/readers.py` also selects content and measurement readers.
Offline sonde packet modes use the same checked IQ adapters as explicit `listen`,
not the narrow or live device routes. Harvest summary runs keep counts, not reports
or positions. Installed programs affect the preview notes only. The planner writes
the same input that a hand-written plan supplies. Only `seed` installs it.

[Deferred discovery](../operations.md#start-reading-before-all-scans-finish)
keeps the ordinal and selection policy fixed, not the list of channels. One job
lease covers one stage. A null scan entry means discovery is still due. The
supervisor checks the attempt fence and commits the selected channels and read
admission settings together. An empty selection leaves an empty object and no
job. Neither a retry nor a reconnect can replace an accepted scan. The worker
uses the same staging hook and recording lock for each stage.

Before the first scan in a 10 MHz band, budget one second per million samples
for discovery and one channel per recording second for reading. Subsequent
scans replace that channel estimate with the band's mean read cost per recording
second, including silent recordings. Scans win ties with reads. A fetching node
compares the largest waiting scan with its reads, then chooses the upload with
the greatest cost per byte and keeps the read on that node.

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
For slow mounted inputs, set `stage_dir` to a private directory on local disk.
The workers that share it also share `copy_slots` and the disk reserve in
`stage_floor_bytes` (by default `floor_bytes`). A verified SigMF pair remains
available across restarts and can be evicted under pressure only when no reader
has it open. The source files and their paths in the results do not change.
Read-ahead overlaps one eligible fetch with running readers without claiming its
job. Set `stage_read_ahead` to `false` to copy only on demand.
An optional `env` maps strings to child environment values. Arithmetic settings
must be exported before Python starts. The distributed worker hides CUDA.
Set `reference_plan` and `reference_results` together to gate joining.
An optional `share_id` lets the [pre-flight check](../operations.md#check-a-shared-harvest-node)
compare a marker on the result share before seeding. The supervisor needs
no new settings. Pre-flight reads the database in a read-only transaction
and never calls the queue or replica initialisers.

`input` and `processor` are optional trusted module:callable strings.
`input(entry, cfg)` returns a context manager making the original paths available.
Use it instead of `stage_dir` for other storage types. Without either setting,
workers read the source in place. A fetcher limits concurrent copies using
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
This keeps completed windows through a local retry. Only sealed pass receipts
can move between nodes.

### Result and recovery protocol

`cluster.setup` creates `spool/PLAN/ORDINAL-ATTEMPT/` with `input.jsonl` and
`attempt.json` containing settings, slot, lease and destination. The separate
process runs `python -m airsweeper.harvest.recording DIRECTORY`. It inherits the
supervisor's exclusive node lock. A second lock protects
`spool/PLAN/marks/ORDINAL/result` and its window checkpoints. The 16-byte
`clock` holds two native doubles for progress time and completed windows.
The parent monitors progress with a monotonic clock and excludes time paused.
Pause sends SIGSTOP to the whole child process group, resume sends SIGCONT and
stop or timeout sends SIGKILL and waits. Both deadlines still apply after
sealing. A publication error gets at most five tries with waits of one, two,
four and eight seconds. The worker holds the ordinal lock throughout.
A child reports an exception class in `error.json`. This means error
immediately. If readers failed, `readers` in that file names each one and its
error class, without any received content. A SIGKILL with an increased cgroup v2 oom_kill counter also means
error unless stopped deliberately. Use an isolated cgroup and disable group
kills. The counter alone cannot distinguish simultaneous independent kills.
Other unreported exits count towards three crashes, including timed out decodes.
A sealed publisher retries the same attempt. On the third crash the job waits
for an operator.

The result contains a closed `harvest.db` and any `audio/`, `marks/` and `checks/`
files. Before sealing, rewrite non-null calls.mp3 paths to the final absolute
`results/PLAN/ORDINAL/ATTEMPT/audio/BASENAME`. Every named MP3 must exist and
be non-empty. Encrypted calls need no audio. Unknown status retains its audio.
Encryption is decided for the whole call before audio leaves the staging folder,
because each tuning is decoded on its own and not each of them reads the flag.
`harvest/copies.py` is the only place that says which readings are of one call.
A row is an indication without a call only if the reader made it as one: checked bursts, or a whole
transmission without a time. `time_basis` alone does not say so, because a decoded call can be timed
by its header and found encrypted later. Nor does the length, because the store makes one row of a
run of headers. The harvest compares that row too, so that it and the correction always agree. The
DMR reader says in `burst` which rows are such bursts. In rows from an earlier release they are the
encrypted ones with the basis `link` and no count of headers from the speech decoder.
It sees the readings of one job, so a later backfill of another tuning does not
change what an earlier job published. The correction below finds those.
Check SQLite quick_check, foreign keys, work and run success. Flush files and
directories. `manifest.json` contains a files map from relative name to lowercase
SHA-256 and an arithmetic map of numerical library and CPU settings. The manifest
digest covers its exact bytes. Copy under a hidden sibling, set private modes,
flush and rehash, rename atomically, then sync the parent. Require a filesystem
that supports those operations. A directory alone never establishes acceptance.

A child writes `receipt.json` with digest, fetched and published bytes after
publication. On restart the supervisor reconciles receipts, republishes sealed
attempts and requeues unfinished work. A committed acknowledgement retires
the local attempt from recovery. Before removing it the supervisor locks the
completed job again and checks its producer, ordinal, attempt and digest.
It reads back the published manifest and every named file and compares them
with the local result. If a check fails, the local copy stays in the spool
with the suffix `.accepted`. Neither an expired lease nor a manifest alone
allows removal. The node and ordinal locks exclude late local writers.

Losing attempts stay local as `.stale` or `.interrupted`. They are not
removed automatically. See [Check local harvest space](../operations.md#check-local-harvest-space)
for the size list and the checks on an operator's selection. An interrupted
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
imports everything the recording holds and commits the loaded mark. Failure rolls
back that recording and records load_error separately. Continue with the next one.

`harvest/evidence.py` loads what lies beyond calls and messages. Its tables are in
`listen_harvest.sql`, and each row belongs to one recording.

| Rows | Table |
| --- | --- |
| Unidentified signals that a detector named, that have measured structure, or that reach 10 dB. `signal_shape.evidence` says which. | `event` with kind `signal`, and `signal_shape` |
| Fainter energy, and windows where no burst stood out (`empty`). Uncertain, so kept apart. | `burst` |
| Each channel and decoder searched, and its result by minute with packet checks. | `reading`, `reading_minute` |
| Noise, mean and peak level of every searched window, as one array per channel. | `channel_level` |
| Sample ranges kept as metadata only. | `metadata_range` |
| Capture, reader settings, arithmetic and gate checks. | `recording.setup` |
| Counts by hour, channel, type, kind, encryption and check. | `recording_activity`, `burst_activity` |

`result`, `packet_checks` and `amateur_rejections` already hold totals by minute, so
`reading.refused` adds up their windows, not their rows. A replay of saved windows
(`from_cache`) repeats the same minutes and is left out. `burst_activity.seconds` is
the time of the bursts, without the empty windows.

A burst has its own strength, over the band noise or the quiet level of its channel if that
is higher. Rows from an earlier release have the strength of the whole window, so every
burst in a window shares it.
The ordinary importer has no `burst` table. It keeps faint observations in `event`
and leaves their `evidence` unset, as it is for signals imported by an earlier release.
A new event does not repeat in `fields` a value that has its own column. Rows from
an earlier release still do. Calls keep all their fields for grouping.

`harvest_source.loader` holds the loader version. After any new results, `load` tops
up each recording with an older version. It adds the missing rows in one transaction
and leaves the call, message and transcript rows alone. A failed top-up keeps the
recording as it was, and the next load tries again. A trigger marks replaced rows
for another top-up. Use the loader that matches the call layout.

Migration 0100 requires an empty call table. Build a new search copy rather
than upgrading a populated one in place. Ordinary imports record both original
call observations. A conversation rebuild uses those observations, not the
outcome of the last grouping. The pause between turns runs from the latest
end of one turn to the earliest start of the next across receiver copies.
For alternative tunings of the same recording, only the primary counts.

Only the offline import of accepted results can bring in older calls without
these observations. It adds a nullable `offline_receipt` JSON column to
`radio.harvest_job` and records the selected job and result together. The
loader checks the receipt against the locked job. A historical call keeps
both observations unset and records the reason. It keeps the original
playback decision subject to the copy checks and takes no part in regrouping.
The Calls page counts these calls under the same filters as the list.

An offline load holds the replica writer lock in one transaction. It applies
the copy marks, then confirms clear copies and checks both passes again
before the calls and their load marks become visible. The hourly regroup
does not run during the load. Ordinary plans still commit each recording
separately.

The source key hashes UTF-8 `recording:PLAN:ORDINAL` or `clips:PLAN:SQLITE_ID`
with SHA-256. The job's attempt and the directory never enter that key.
One source owns a recording. The ordinary importer may share an event among
several source files and still needs import_source and origin_by_event. The
dedicated importer writes neither per event. Its event_uid index enforces
uniqueness of each recording and event identifier pair. Event foreign keys use the bigint identity. External links
must use event_key because a replacement allocates new numeric ids. Preserve
transcripts by event_key, restore matching eligible calls, keep absent transcripts
hidden and retain embeddings by text hash. The rows in `transcript` are outside the
recording, so a replacement does not touch them. `harvest_transcript` keeps only joined text
from an earlier release, until the models' rows for that call arrive. Rebuild conversations after replacement.
A clip loaded after its parent adds only new transmissions to the search copy.
The data file path names the parent plan and ordinal. The importer checks the
reader, type, frequency, time and event details against the loaded parent.
Unknown energy can repeat across readers. A packet whose message check passes only in the
clip counts as new, beside the header kept from the parent. The sealed store keeps every row.
The recording setup counts repeats by kind so finalisation can reconcile both copies.
The viewer checks the full clip key and attempt against its catalogue before using
a clip result to explain a signal in its parent.

The typed inserts in `listen_fill.sql` are shared. Count batches from
the recording's events, and skip global cleanup. Each load recounts only its own recording, then rebuilds the
hours it touches in `activity_hour` from `recording_activity`. Until every recording
is topped up, those hours count only the ones that are.

### Operator commands

Run `airsweeper cluster NODE.json ACTION`. Existing nodes can keep using
`python -m airsweeper.harvest.cluster NODE.json ACTION`. Commands exit zero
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
| `load [--legacy DB] [--ordinal N]` | Load eligible completed results, inherited ones first, then top up those an earlier release loaded. Supply the frozen snapshot for inherited ones. |
| `load --clips DB` | Closed single-machine clip store. Import each recording under its own source key. |
| `conversations` | At any point after seed. Rebuild call groups on the partial replica. |
| `indexes` | At any point after the first load. Build the missing viewer indexes without blocking loads. Run it again after an interruption. |
| `finalise [--legacy DB] [--clips DB]` | Once loaded and topped up. Check per-recording calls, messages and signals against all supplied sources, build hourly counts and regroup. |

Sealed results hold no transcripts. The transcription service works on a separate copy of the
calls. `python -m airsweeper.harvest.transcripts NODE.json STORE.db` opens that store read-only,
matches readings by call key and prints how many it read, wrote and withdrew. The service can
keep writing, and a reading can arrive before its recording. The store is known by its first run,
so it can be moved. A repeat with nothing new writes nothing. A call that has left the store keeps
its readings. Run `indexes` once after an upgrade to add the index on call keys.

Results from before the rule in `harvest/copies.py` can hold a reading of an encrypted call as clear.
They are sealed, so `python -m airsweeper.harvest.mark_copies NODE.json` corrects the database only.

| Option | Effect |
| --- | --- |
| none | List by recording what would change. Write nothing. |
| `--apply` | Mark the calls encrypted, take away the path of their audio, then recount their hours and regroup the calls. |
| `--undo` | List what an undo would change. With `--apply`, put the calls back as the last load had them. |
| `--recording UID` | Only this recording. |

- No row and no MP3 is deleted. Encryption marks leave the reader's `fields` intact.
- Use `--clear` separately to check unknown DMR readings against a directly overlapping clear
  copy at another tuning. Both parties, slot and colour must match. An encryption mark wins.
  With `--apply` this changes only the call's JSON verdict from null to false and records
  `privacy_evidence` as `stored clear copy`. Use `--clear --undo --apply` to reverse it.
  Rerun after replacing a recording. A copied verdict cannot confirm another reading.
- `encrypted_copy` holds the marked calls by recording and call key, with the state that the last
  load gave them. A trigger on `call` marks them again after each load, also one by an older release.
  The ledger belongs to the initial schema even before the first mark. If it or its trigger is
  missing, restore the database before loading or serving. An empty replacement loses decisions.
- Readers hide the transcripts of a marked call at once. The next load of that recording removes them,
  as for each encrypted call. After an undo, run `airsweeper.harvest.transcripts` to bring them back.
- An undo removes the mark, so a later `--apply` marks the call again. A repeat changes nothing.
- Run it again after loading results that an earlier release made.
- The viewer's corrections do not fit here. They change what the viewer shows, not the row that the
  audio check, counts, call groups and transcripts read.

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
