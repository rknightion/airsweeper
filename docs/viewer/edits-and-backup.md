---
description: Set up the tables for tags, notes, names and corrections in the airsweeper viewer, back them up, restore them, and learn what undo does.
kind: guide
reader: operator
---

# Edits and backup

The viewer keeps tags, favourites, notes, names, corrections, saved searches, automatic rules, catalogue entries and collections in its own PostgreSQL schema, `viewer`. You can drop and rebuild the search copy without losing them. They exist nowhere else, so back them up.

Edit an item in its detail panel or tag a result list. A tag can have up to 120 characters. If you paste a longer name, shorten it before saving. Tags and rules has the History, Names, Corrections, Automatic rules, Saved searches and Needs a look tabs. History, the Undo notice and the `u` shortcut use the same history. The addresses for clients are described in `/api/v1/openapi.json`.

## Set it up

1. Create a second database user. It reads the search copy and owns the edits. It cannot change the search copy.

    ```sql
    CREATE ROLE viewer_edit LOGIN PASSWORD '<password>';
    GRANT CREATE ON DATABASE search TO viewer_edit;
    GRANT USAGE ON SCHEMA radio TO viewer_edit;
    GRANT SELECT ON ALL TABLES IN SCHEMA radio TO viewer_edit;
    ```

2. Write its connection string to a private file, such as `edit.dsn`, and name the file in `viewer.toml`.

    ```toml
    [viewer]
    read_dsn_file = "read.dsn"
    edit_dsn_file = "edit.dsn"
    ```

3. Create the tables. This also lets the reading user see them.

    ```sh
    airsweeper viewer migrate --config viewer.toml
    ```

4. Start the viewer again. It now runs one worker process beside the server.

If an upgrade changes the viewer tables, run `migrate` with the new version before starting the viewer and worker. Bring the search copy up to date with the matching loader first. The optional [startup upgrade](deploy.md#apply-the-last-load-change-at-viewer-start) handles only approved changes with matching checksums; other migrations of the viewer's own tables need `migrate`.

!!! note "After a rebuild of the search copy"
    Dropping the `radio` schema also drops the rights on it. Grant `USAGE` and `SELECT` again to both users.

## Review possible names

Open **Tags and rules**, then **Names**. A link marked **Possibly** in an item's edits or on an identity page opens that suggestion. The list starts with the most calls and messages at import time. Frame counts break ties. These numbers come from the file. Repeated receptions can raise them.

Select a row to see the source, its version and the evidence for and against. Select another candidate to compare. **Accept** saves the displayed proposal. **Edit** lets you change it before saving. Check the scope first. A channel name applies to its protocol and frequency. A radio or talkgroup name follows that identity across channels. A talkgroup scope can be named separately; an unscoped name still applies where no scoped name is set.

- In the list, press Up or Down to move, Home or End to jump, and Left or Right to compare candidates. Enter opens the name for editing. Enter again saves. Escape cancels.
- **Refuse** hides that candidate for the same evidence in every browser. Press R then Enter to refuse from the list. A refusal is permanent for that evidence. A change to the reasons on either side can bring a candidate back. A new version, source label, rank, capitalisation, spacing or order of the same reasons cannot.
- Saved names appear in History. While a name exists, its other suggestions stay hidden. Undo or remove the name to see the open suggestions again. Refusals stay in place.

### Import a private review

Keep the file on the owner's machine, outside the project and outside any served folder. Use only sources you may keep and display. Anyone with access to this viewer can read suggestions. Backups include the evidence and refusals. Leave sensitive data out of every field, including the reasons. Use `null` for a withheld name and omit all identifying details. The importer cannot detect private text.

After [setting up edits](#set-it-up), give the command a UTF-8 JSON file. These examples are invented.

```json
{
  "version": 1,
  "suggestions": [
    {
      "channel": {"protocol": "dmr", "hz": 451000000},
      "tunings": [{"protocol": "dmr", "hz": 451000400}],
      "uses": 12,
      "frames": 62,
      "candidates": [
        {
          "name": "EX Lantern",
          "source": "Example notebook",
          "version": "1",
          "for": ["Same shift", "Same channel"],
          "against": ["A shared channel"]
        },
        {
          "name": null,
          "source": "Example comparison",
          "version": "2",
          "for": ["Same signalling"],
          "against": ["Another site also uses this code"]
        }
      ]
    },
    {
      "identity": "dmr-group::EX-TG7",
      "uses": 4,
      "candidates": [
        {
          "name": "EX Lamps",
          "source": "Example log",
          "version": "3",
          "for": ["The same group checked in twice"],
          "against": ["The network is unknown"]
        }
      ]
    }
  ]
}
```

```sh
chmod 600 /private/suggestions.json
airsweeper viewer import-suggestions /private/suggestions.json --config viewer.toml
```

The file must belong to you and fit in 32 MiB. The command validates the whole file before it replaces each listed target's candidates in order. An empty candidate list clears that target. Targets left out, refusals and saved names stay as they were. Importing never saves a name.

- Give each target once. Use either a channel with a lower-case protocol and a positive whole number of Hz, or an [identity](identities.md) copied from the viewer, such as `dmr-radio::EX-101`. Only a channel may list extra exact protocol and frequency pairs in `tunings`. The item panel checks those pairs too. It never rounds to a nearby frequency.
- `uses` counts calls and messages. Optional `frames` counts signalling frames. Both are non-negative whole numbers.
- Give each candidate a name of up to 120 characters or null, source text of up to 200 characters and version text of up to 80. Each side needs 1 to 32 reasons of up to 500 characters each. Use non-empty single lines. Set `context_only` to true for background that cannot be accepted or edited. A withheld name always has this restriction.

### Read and decide from an app

`GET /api/v1/edits/suggestions` returns `writable` and an ordered `suggestions` list. `possible` is a proposal, never a saved name. Repeat the `match` parameter to look up exact identities and tunings together. A match can include a saved `name`. A channel subject looks like `channel:dmr:451000000`. Use `subject` alone for one open target with its candidates and their current IDs.

Send `{"action":"accept"}` or `{"action":"refuse"}` to `POST /api/v1/edits/suggestions/{id}` as JSON from the viewer's origin. An optional `value` on acceptance supplies the edited name. Acceptance returns the normal change with its undo ID. Refusal returns `{"refused":true}`. Refresh after a 409. Another browser may have decided first or an import may have replaced the list.

## Back up

```sh
airsweeper viewer backup /backups --config viewer.toml
```

This writes one dated file with your edits and their history. It leaves out the search copy and the temporary replies kept for repeated requests. The file gets its name only when it is complete. The command never deletes old files. Nothing runs it for you, so add it to your scheduler.

The file holds your notes and names in plain text. Keep it private.

## Restore

```sh
airsweeper viewer restore /backups/viewer-20250101T030000000000Z.zip --config viewer.toml
```

The database must have no edits yet. The restore applies viewer upgrades and grants read access in the same transaction. If a step fails or the database needs a newer release, nothing is restored. The search copy may be loaded before or after. A job that was unfinished at the time of the backup comes back as failed. Its history shows what it had done.

## What undo does

Undo works on each item, not on the change as a whole.

- It removes only what that change added. An item that had the tag before keeps it.
- It leaves an item alone if the same value was changed later. The history then says, for example, "8 of 9 undone". Undo the later change first, then try again.
- Redo touches only the items that were undone.
- It leaves an item alone if that item is not in the search copy now. Try again when it is back.

The decoded original is never changed. A correction is stored beside it.

If two windows edit the same note, name or correction, the second save is refused. The reply holds both versions.

## Following

Choose **Follow** on a filtered list in Calls, Search or an identity, or beside a saved search. The viewer keeps the filters, including dates, even if you later remove the saved search. Leave dates open to include future calls. Go to **Home** and open **Following** to check for matches.

Only **Mark all as seen** advances the read position. It covers the whole result, not just the newest items shown. All browsers share it. A recording loaded afterwards but heard before the snapshot appears as imported late. The chart counts matches by day heard, including late imports. New participants are senders not seen in previous matches.

The queue takes the latest hundred unseen calls with sound, including late ones. It uses the preferred reception. Calls without sound still count but never take up queue places. It does not mark anything as seen. **Stop following** forgets the read position but does not delete any saved search. See [Alerts](#alerts) for what happens to the alert. The backup includes both follows and their read positions.

## Alerts

To check new results automatically, choose **Create alert** in Search or **Create alert from item** in the details panel. You can also start beside a saved search or automatic rule. In **Following**, **Set up alerts** adds a condition to that follow. Its queue and read position stay separate.

1. Name the alert and choose what should trigger it. To start without a search, go to **Alerts** and choose **New alert**.
2. Check the search conditions. Remove an end date or a recording filter if you want future recordings too. Exact and fuzzy searches keep their filters. A meaning search opens as an exact search because sending words needs separate permission.
3. Choose **Preview**. Check how many transmissions would have matched and open any of the five examples. If indexing is still running, more matches can appear later.
4. Choose **Save alert**. If the matches changed, preview again. Saving remembers existing matches quietly. A broad preview or save can time out. Narrow the search and try again.

| Condition | What counts |
| --- | --- |
| Every matching transmission | A result that matches the search, including automatic tags after the worker has applied them |
| New talkgroup, identifier or protocol | The first item in the archive with that group, identity or named protocol. The first item must match the search. With no search, this includes control frames. An older import cannot make a known identity new again. |
| Rare signal type | One alert per named protocol per UTC day, for the first signal that matches your search. The protocol must have been heard on at most two of the preceding 30 UTC days, counting all recordings. A later import for the same day cannot trigger another alert for that protocol. Missing recordings can make a type look rare. |
| Word | A whole word or phrase, ignoring case, in a message or transcript. The worker checks new speech even if the recording has already loaded. Encrypted calls can match public details such as the channel or identities. Their content never counts. |
| Activity after a pause | With one full identity such as `id:dmr-radio::EX-101`, the gap since its previous appearance on any channel. Otherwise the gap is between starts on the same frequency. The first sighting does not count. A gap can include time without a recording. |
| Similar unknown signal | Start from a burst or choose **Alert on similar signals** in [Unknown signals](signal.md). Membership follows the viewer's group, including hand moves. |

The number beside **Alerts** counts rules with unread matches. The viewer checks about once a minute. Open **Unread** for one summary per rule, even after a large load. Its total counts transmissions, or protocol and day pairs for rare signal types. It keeps up to five examples. The viewer uses [reception choices](receptions.md) and groups other tunings. A reload with the same item keys cannot repeat an alert. A new decode can change an item key.

**Edit alert** lets you preview a new condition without losing the unread or seen summary. For a standalone alert you can also rename it or replace the search. If you still follow the search, Following sets the name and scope. Saving keeps the rule on or off as before and sets aside existing matches.

**Snooze for 1 hour** skips matches the worker checks during that hour, even with the browser closed. The worker remembers them so they do not appear on a later check. It resumes automatically, or choose **Resume now**. Snoozing clears pending counts for this rule but cannot recall a digest already queued for delivery.

**Mark seen** moves the displayed summary to **Seen** on all browsers. Each rule keeps the last summary marked seen. If another match has arrived, refresh and check it first. **Turn off** pauses the rule. Open **Off** and preview again to resume without a backlog. **Remove alert** under **Rule details** forgets the alert and its matches. It keeps the original follow if you still follow it. Stopping a follow keeps its alert and alert history. Alerts and follows share a limit of 50 and the same backup.

### Local webhook

The webhook is off by default. To enable it, set [`viewer.alert_webhook`](../configuration.md) and restart the viewer with editing enabled. Use an HTTP or HTTPS URL with a literal loopback, private IPv4 or unique local IPv6 address and a path. Names, credentials, query strings, fragments and redirects are refused.

For more listeners, add a `[[viewer.alert_targets]]` table per destination. Set `url` to the exact local endpoint. To authenticate, put the whole Authorization header value on one line in an owner-only file (mode 600) and set `authorization_file` to its path. Use HTTPS for credentials. The browser never sees these settings. Choose at most eight distinct URLs in total.

For a private ntfy topic, set `url` to the topic URL and `ntfy_viewer` to the viewer's local base URL. This sends a plain count with a fixed title, normal priority and a Click link to Alerts instead of JSON. Keep the ntfy server and its notifications local. In Alerts choose **Test delivery** to queue a zero count for each configured listener. Refresh to see how many deliveries are pending and how many of those are retrying.

About once a minute the worker combines new matches across rules into a single JSON POST per ordinary listener. Retries can arrive separately. A transmission matching two rules counts once for each. The listener resolves the link against the viewer's address. No rule name, search, identifier or received text is sent.

```json
{"title":"airsweeper alerts","count":3,"link":"/#/alerts"}
```

Marking a summary seen or turning it off clears matches that the worker has not yet queued. Once queued, a count survives changes to the inbox and restarts. If the listener fails, the worker retries after one to two minutes. The delay doubles up to an hour. Clearing the setting pauses delivery. Queued counts wait for the same URL, including the path, to be enabled again.

A listener can receive the same count twice if its reply is lost, the worker stops before recording success or you restore a backup with queued counts. Treat the notification as a prompt to check the inbox, not a running total.

## Shared tags

In **Tags and rules**, choose **Rename**, **Merge** or **Delete** beside a tag. Check the number of affected items and saved references before confirming. An item with a rule exclusion counts even if it no longer carries the tag. Refresh and preview again if someone changed the tag in the meantime.

Renaming keeps the same tag. Merging keeps the destination tag and brings across hand edits, automatic sources and exclusions. An item with both tags keeps a single copy from each source. Exact tag conditions in rules, follows, alerts and saved searches change with the tag. Ordinary words do not. Review any separate export settings that refer to tag names.

Deletion removes the tag from all its items. Change any rule or saved search that uses it first, including follows and alerts. Otherwise removing a condition could widen a search without your knowledge. History records the owner's action and when it happened. You cannot undo a shared change one item at a time or through History.

## Automatic rules

Try an exact or fuzzy search, then choose **Make a rule** with no individual items selected. Name it, choose a tag and preview it. The preview checks all current matches, not just the page you saw. Select a count to inspect its items. Changing a condition clears the preview. Save checks the rule version, conditions and the whole list again, including items on later pages. If they changed, preview again.

A rule records its own tag even if another rule or a hand edit already supplied it. In the item panel each automatic tag shows its rule and version. Removing that copy tells the rule to leave that tag off this item, even after a rule change. Undo the removal in History to allow it again. Choose **Turn off** and confirm the preview to stop a rule. Other sources keep their tags. Once the rule is off, **Remove rule** takes it out of the list. Undo the removal in History to bring it back with its exclusions, still turned off.

Saving checks existing items in one transaction. Broad rules can hold up loads and edits, so narrow the search first. The worker checks each loaded recording after building its search rows. Its first pass checks existing recordings too. A run that changes nothing adds no history. Undoing a run affects its changes, not future loads. Undoing the save of a rule also undoes its definition, subject to the same checks for later edits.

If one rule searches for a tag supplied by another, the worker follows the whole chain on each loaded recording. Rule names do not decide the order. A loop of rules cannot start itself or keep itself going after its original match disappears. As in Search, you can require several tags together but cannot exclude a tag with a minus sign.

Preview counts items, not individual tag changes. After a partial undo, one item can have several old tags from the same rule. It appears once in the removal list. History records each tag separately so you can undo the run.

## Large changes

A bulk edit runs as a job. The confirmation shows the filters and the exact size of the frozen list, so items that arrive later are not touched. If the worker stops, the job goes on from its last complete step, at the latest about 30 seconds after a worker is back. Cancelling a job keeps what it has done, and you can undo that part.

A job leaves a note or correction alone if somebody saved another one after the list was fixed. It also cannot change an item that is missing from the search copy when its turn comes. The history lists both as failed, with the reason and the value that is there now. You can try those items again.

## When an item moves

A better decoder can place an item at a slightly different time, which gives it a new key. The worker looks for this after each load, and every edit, undo and redo checks its own items first. It moves the edits only if there is one item of the same type within a quarter of a second, on the same recording and frequency, and at the last check there was nothing similar close by. The history shows the move, and you can undo it.

The worker checks within about a minute of a load. If a similar item appears and the edited one goes away between two checks, the viewer cannot tell this from a move, so the edits follow.

Any other edit goes on the "Needs a look" list and stays as it is until you decide. An item that is not in the search copy cannot be edited in any other way, so an old page cannot change it. An item whose recording is not loaded is left alone.
