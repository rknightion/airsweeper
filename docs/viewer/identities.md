---
description: Browse observed identities, directed pairs and active frequencies in the viewer.
kind: guide
reader: user
---

# Identities and channels

Open **Identities** to see observed identities, including radios and devices you have not named. Filter by scheme, role, name status, text or dates. The dates include **From** and exclude **Before**; both are in UTC. Choose **Name** beside a row to give it a display name. **Named** also lists names not heard within the chosen time. **Entities** shows the groups you have made and lets you move or unlink members.

**Who talks to whom** ranks directed pairs across systems. An item can name several possible senders or recipients. The directory does not count a direction if the endpoints are ambiguous. These are observed roles, not confirmed deliveries.

## One radio or device

One page shows everything that one identity did, whatever its role: `#/identity?id=dmr-radio::EX-101`. The same number on two systems has two pages, and each links to the other. The directory combines observations of the same scheme and value across networks. A full `scheme:network:value` address shows the counts and search matches for just that network. Talkgroups receive a deterministic scope from their system, colour, frequency, RAN, NAC, MCC and MNC, or system, so two systems using the same talkgroup number keep separate pages and names. A name saved for one scope wins for that identity; otherwise the unscoped name applies.

`from` and `to` limit a detail page to a time. A bare number, such as `id=EX-101`, lists the systems that use it. The activity chart follows the header time zone without changing the dates in the address.

## Find and compare devices

Under **Messages and data**, open **Sensors** or **Meters**. On the card list, use **Device ID or name**, **Protocol**, **Identity scheme**, reading name, unit or time, then choose **Filter readings**. **Frequency (Hz)** and **Last reception check** apply to the latest reception in scope, not to every reading. Set **Low battery** to **Yes** to find devices whose latest report is checked, clear and complete and says the battery is low. **Stale heartbeat** depends on the observed interval and the end of the range, or now if you did not set an end. Neither badge proves the current state of a device.

Sort the cards before opening **More sensors** or **More meters**. Open a card for its recent receptions and readings. **Last heard** can be newer than **Last measured**. **Compare device trends** compares devices on the current page with the same reading name and unit. [Table downloads](export.md#download-a-table-or-page) cover that page only. **Open identity** shows the other roles of the same device. **Telemetry** groups readings without a stored identity by protocol and frequency instead.

## Group identities at one station

Choose **Group identities** on each identity page and enter the same entity name, including capitals.
The links take you between systems without merging counts. **Change entity** moves one identity.
Clear the name to unlink it. These edits have undo and are included in the viewer backup.

Open **Who talks to whom** under **Heard with** to see sent and received counts for each pair.
Unknown direction means the reported roles do not point one way. The counts describe items, not
confirmed deliveries.

## What the numbers mean

- The total counts each item once, also if the item names the identity in two roles. The numbers by role can therefore add up to more.
- Routine frames are in the total and in the table. The list keeps them folded and says how many there are. A frame that the owner edited counts as ordinary, as in the search.
- Each item is one sort of thing. A frame with a position is a position, whatever else it says. After that come registration, status and reading, and the rest are control frames.
- "Heard with" counts the items that name both identities. It does not say that they belong to one person or vehicle.
- The dates change every number on the page. The other filters change only the list.
- The numbers and the list stop at the same marker. An item that arrives later is in neither until the reader loads it. Until the worker has read a new recording, its items are in the numbers but not in the list, which then says that more may appear.

## Browse active frequencies

Open **Channels** in the sidebar to see which frequencies show activity. Choose a band from the local reference plan or set frequency limits. To combine nearby readings around nominal channel centres, choose a raster. A band label describes the reference plan, not who made a transmission.

Events count stored observations. Exact-channel airtime sums the durations already recorded for those observations where the search copy keeps those totals. The separate spectrum table groups airtime by whole MHz and can include frequencies outside the selected channel range. Do not use either total as a measure of how long a receiver was listening. Open a row in Search or Calls for matching items, in Sweep or Register for frequency context, or in Workbench for a recorded example where available.

## Addresses

All are under `/api/v1`.

| Address | Reply |
| --- | --- |
| `GET /identities/one` | The numbers of one `id`, with `from`, `to`, the `marker` of a search page, and `most` for how many others to name |
| `GET /identities` | The identities that have a name, or those with one `value`, with their totals |
| `GET /identities/item/{key}` | The identities that an item names, with their roles in it and their totals |
| `GET /identities/entities` | The owner's groups and their members |
| `GET /summary/identities`, `GET /summary/pairs` | Observed identities or directed pairs over a span of whole hours |
| `GET /summary/channels` | Frequencies and protocol activity in a half-open range |

`state` is `exact`, or `stale` if new recordings could not be read in time. The numbers are then too low.

The `parties` step of the [worker](setup.md) counts by hour. Identity detail counts parts of an hour, recordings the worker has not read yet, and explicitly network-qualified identities from the items themselves. After an upgrade the viewer can serve the directories while the worker rebuilds their summaries. Update the viewer and worker together.
