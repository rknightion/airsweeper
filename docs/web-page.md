---
description: A tour of the web page, the signal collection and what each view shows.
kind: guide
reader: user
---

# The web page

airsweeper serves its own page, on port 8080 unless you change it. To look round without a radio, start the [demo](getting-started.md). Every picture here shows invented signals, calls and messages.

## Spectrum

The first view charts everything heard, with a mark under the chart for each signal. Drag across the chart to look closer.
When new results arrive, the view waits to refresh while you use the chart, have a control or link focused, or have scrolled down. It refreshes when you return to the top and leave the view idle.

![The spectrum view, with totals above a chart of all signals heard](images/spectrum.png)

Below the chart, every signal is listed with its frequency, name, certainty, width, strength and band.

![The list of signals with their names and how sure each name is](images/signals.png)

## One signal

Select a signal to see what it is, how it was found, what its name rests on and its waterfall.
Each observation links to its recording.

![The page of a DMR signal, with its facts above a waterfall](images/signal.png)

For an observation with samples still kept, enter **From (s)** as the time since the start of its
recording and **Length (s)** as the duration to keep. **Download these samples** saves a SigMF pair
in a tar archive. The page starts with the whole recording where it fits, and says when it has
shortened the length to fit the 100 MB cut limit. See [Settings](configuration.md) for who may download samples.

## Recordings

The list includes recordings even when nothing was found in them. If the list is cut off, it tells you how many
recordings it shows and how many there are in total. Links from observations still open recordings outside the list.

![The list of recordings with their ranges, lengths and counts of signals](images/recordings.png)

## Conversations

This view groups calls that you exported with [`airsweeper listen`](listen.md). Search by words, time, frequency, type, talk group or radio ID. Each conversation shows its audio, any transcript and the messages sent during it. The demo does not fill this view.

![The conversations view, with a list of calls beside the transcript and messages of one](images/conversations.png)

To turn it on, name the call database in `config.toml`. Paths start at the data folder.

```toml
[web]
conversation_database = "calls/listen.db"
conversation_audio = "calls"   # optional: the folder that holds the MP3 files
```

Read [law and privacy](law-and-privacy.md) first. The page has no login, so keep it inside your own network.

## Messages

Messages is off by default, even if you use Conversations. Read [law and privacy](law-and-privacy.md)
first. The page has no login. Anyone who can reach it can see the enabled reports, including
positions. Keep the server on loopback. Use only your own trusted harvest and pictures that
you may lawfully read.

Choose a separate output in a private folder outside the results. After a local harvest
with retained data finishes, publish its Messages snapshot:

```sh
python -m airsweeper.web.message_feed local /private/export/harvest.db /private/page/messages.db
```

For a [shared harvest](#browse-a-shared-harvest), use the complete accepted list and result
folders instead. Keep the frozen `harvest.db` in `LEGACY` for carried recordings. After a
release move, substitute the reader index `INDEX.json` for `INDEX.csv`.

```sh
python -m airsweeper.web.message_feed shared INDEX.csv /private/page/messages.db ROOT LEGACY
```

Each run replaces the whole snapshot. Keep one publisher per file. Set `AIRSWEEPER_MESSAGES`
to the output path in the environment of `airsweeper web`, then restart the server. Never
point it at a live database. An older calls-only snapshot shows no reports. To enable the
gallery, also set `AIRSWEEPER_PICTURES` to the private folder of saved satellite PNGs.
Use real paths without links. The server user must own the folders and files. Give only
that user access (folders `0700`, files `0600`). Missing pictures leave the readings available.
Unset both variables and restart to turn the view off.

Filter by exact protocol, UTC time (from inclusive, until exclusive) and frequency in Hz.
Messages shows up to 50 checked, clear reports and eight pictures, newest first. It includes
selected readings from radiosondes, GEOSCAN satellite telemetry, ORBCOMM and Inmarsat-C
signalling and LRPT or HRPT weather images. It omits free text, raw frames and reports
without a recognised reader and check. Tests used generated reports and pictures only.

## What it knows

This view lists every signal type, how well it is recognised, what it was tested against and how often it was heard.

![The table of signal types with their state and test evidence](images/types.png)

## Signal collection

The collection is a separate set of files that you open in a browser. It keeps examples of each kind of signal over time. [How to build it](operations.md#keep-a-personal-signal-collection).

![The signal collection, with a small spectrogram for each entry](images/collection.png)

Each entry has its identification, its measurements and examples to look at, play or download.

![An entry for APRS with two spectrograms and an audio player](images/collection-entry.png)

## Browse a growing call store

For an append-only export that commits one whole recording at a time, give the browser
its own small SQLite file. Install the optional Python package `soundfile` in the feed
environment. In a private folder, run the following command again after each save or on
a timer. Use a fresh output path for each new export.

```sh
python -m airsweeper.listen_feed /private/export/listen.db /private/page/calls.db /private/export/audio
```

Point `conversation_database` at the page file and `conversation_audio` at the original
audio folder. Reload Conversations to see the last successful refresh and the sum of
recording durations. Overlapping recordings count separately. Search covers checked clear
messages during calls and available transcripts. A separate transcription writer can use
a copy of the listen database with the same call IDs and event keys. Pass that copy to the
feed with `--transcripts PATH`.

Calls shorter than 0.7 seconds or with a peak below −50 dBFS are hidden until you tick
the box above the filters. If several receivers heard the same transmission, the page
prefers a visible reception for its transcript and audio. It plays only one reception,
even with the box ticked. The player uses listening copies from `listen enhance` where
available. Choose **Play original** to hear the input files.

## Browse a shared harvest

Start with a private copy of the final browser snapshot for the carried recordings.
Keep the original as a seed. Give the shared feed its own output file and stop any
other writer to that file. Set `conversation_database` to the copy and
`conversation_audio` to the read-only result root. Put the carried audio under
`LEGACY/audio` within that root. Use the same mount paths for the feed and server.
Keep the browser snapshot outside the result root. If your snapshot is inside it,
move it outside and update `conversation_database`; publication otherwise fails.

For a harvest moved between releases, use the [reader index and private rebuild](operations.md#publish-or-go-back)
instead of CSV. A single plan cannot name all the winning recordings and readers.

Export the complete accepted list for **one** plan as headerless CSV in this order.
Use a read-only account with access to these job columns only.

```sql
SELECT plan, ordinal, artifact, legacy_id, digest
FROM radio.harvest_job
WHERE plan = $1 AND state = 'done'
ORDER BY ordinal
```

After a successful export run
`python -m airsweeper.listen_shared INDEX.csv PAGE.db ROOT LEGACY`.
Each run adds up to 20 new recordings. Increase `--limit` to catch up.
The feed checks the accepted manifest digest and trusts the sealed files on the
private mount. It reads the call rows and matching checked text directly from
each closed database. It skips previously accepted jobs. A withdrawn or replaced
attempt requires a new copy of the seed. The previous page survives a failed run.
Conversations shows the published count and the number waiting from the last
accepted list, not the whole harvest plan. When changed results are available,
choose **Refresh results** to load them with the applied filters. Listening and
the selected conversation remain in place until you refresh.

Keep optional listening copies in an existing private directory (mode `0700`)
owned by the user running the enhancement tool and web server, separate from the
result root. Run the enhancement tool with the published snapshot,
not with the accepted bundle database:

```sh
airsweeper listen enhance --shared PAGE.db --results ROOT --copies COPIES --model MODEL --python MODEL_PYTHON
```

Set `conversation_copies` under `[web]` to `COPIES` and use the same result mount
path for the tool and server. Copies follow the accepted original's full path, so
identical file names from different results stay separate. Neither creating a copy
nor checking for one writes to the sealed results. Do not move older sibling copies
into a seal or remove them from one. The shared player ignores them; to keep hearing
cleaned audio after upgrading, generate copies in the private directory instead.

Reload Conversations to see new copies without importing the recordings again.
Choose **Play original** to bypass them. If a private copy is absent or unavailable,
the player uses the accepted original. Ordinary exports still use sibling copies.

To refresh later text, pass `--transcripts PATH` to `airsweeper.listen_shared`.
Use a separate private SQLite listen store containing the calls that the text
belongs to. The feed reads it without changing it, even when no recordings are
added. It matches exactly by call event key, not by the store's numeric IDs.
Point it at the text for the accepted calls. It does not take audio from this store.

A call in the transcript source replaces any earlier text for that key. If the
source has no accepted document for the call, the feed removes its older text.
Calls outside the source keep their text. Encrypted calls keep metadata only.
Omitting the option preserves the text already in the CSV snapshot. A release
rebuild starts from its frozen seed each time, so supply the source again to
include later text. If a supplied source cannot be read, the previous page stays
available.
