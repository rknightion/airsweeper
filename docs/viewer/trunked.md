---
description: Follow a trunked channel, talkgroup or radio into the items that make up its counts.
kind: guide
reader: user
---

# Trunked radio

Start in Overview to see the busiest channels and groups for the chosen period. A channel is a frequency on one system, not a guess at which network used that frequency. Open a talkgroup's timeline to see calls and control activity together, or open its Frames list for the breakdown by frame type. Choose a radio in Handsets to include the items that name it as a sender or recipient as well as its calls and registrations.

Set a time range before investigating a busy network. The start is included and the end is not. Dates, system and signalling filters apply to every count in the view, not just the visible rows. Signalling filters match recorded metadata, and are useful only on systems that provide the selected field. Talkgroups on different systems or with different system scopes are separate identities, while public rankings combine the networks of one scheme and value; a full scoped identity address narrows a view to one network. Radios keep an explicit network where a reader supplies one.

**Whole period** means the ranks include every matching item in the selected dates. When the viewer is still counting recordings, **Refresh counts** checks whether they are ready. Until then, the ranks can change.

The viewer counts one frame once when several nearby tunings of the same recording have matching bytes and timing. It lists the lowest tuning that matches all the filters. Different recordings still count separately.

A long search runs in sections before the first refresh or when it needs the original signalling fields. It can also use sections when a time, frequency or identity filter could select a different tuning. **Older activity** replaces the rankings with the previous section. A link from a ranking keeps the same section and ignores later imports. Use **Search the whole period** to leave the section, or **Start again** on a ranking to include new imports.

Frames and timelines load rows separately from counts. **At least** marks a partial total. Choose **Count further** to add earlier results to the total and breakdown, or keep paging without waiting for the count.

Enter a radio number and choose **Apply filters**. If more than one system uses it, choose the radio you mean. The **Calls** figure for a talkgroup opens just its calls. Back returns to the previous filters.

Who talks to whom is directional. It does not guess a pair when a frame has no clear sender or names several possible recipients. The date columns show the first and last matching items for that direction and type, not the lifetime of either identity.

**Affiliations** shows the last group each unit addressed in your selection. This does not confirm current membership.

Open an item's time to use the same detail panel as Search. Calls can show a transcript excerpt and a **Play** button for stored audio. Encrypted items are marked and can still be counted. The Workbench link carries the public item key and recording together, so two recordings of the same item can be told apart.

## Follow an incident

Use **Talkgroup** to match a group number across systems. Narrow it with **System** if needed. Choose an activity count such as **Grant** to see just those items.

**Timeline** plots the loaded calls by frequency and slot. Open a bar to inspect a call, or choose **Timeline as a table**. A grant can mention a channel number without giving its frequency. The chart places a grant on a possible voice call's frequency only when one call in the same recording starts within two seconds and matches the unit, group and any granted slot. This is a lead, not proof. Other grants stay in the activity list.

On a talkgroup card, use **Name** or **Rename** beside the talkgroup to label that scoped identity; the dialog shows the network it applies to. **Play talkgroup** plays the stored calls from the latest matching page, oldest first. **Open in Calls** keeps the group and dates, not the signalling filters.

For several groups, open **Scanner wall**. Choose **Show more** to include older calls. **Hold** limits playback to the groups you hold. **Avoid** excludes a group. **Play incident** replaces the player queue with the selected stored calls. **Priority** groups play first, then the rest, oldest first in each set. Changing a control affects the next queue, not the one playing.

A frame list or timeline keeps its original loading marker as you page. New imports, even those with older times, do not appear in the list until you refresh it. A recording that is replaced can lose rows from an open list. This is the [viewer paging rule](../designs/viewer.md#pages).