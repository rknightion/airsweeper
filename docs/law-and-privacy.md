---
description: Why messages are not stored by default, and what the law says in the UK.
kind: explanation
reader: operator
---

# Law and privacy

This page is not legal advice.

## Listening and telling

In the United Kingdom, [section 48 of the Wireless Telegraphy Act 2006](https://www.legislation.gov.uk/ukpga/2006/36/section/48) makes two things an offence without lawful authority:

- using a radio to find out what a message says, who sent it or who it is for, when it is not meant for you;
- telling anyone what such a message said, who sent it or who it was for.

Broadcasts, radio amateurs and other messages meant for everyone are a different matter. Ofcom explains the difference in its "Guidance on Receive-Only Radio Scanners".

Other countries draw the line elsewhere. In some, owning a receiver for certain bands needs a licence. Check your own law before you sweep.

## What airsweeper does about it

- **By default it stores types, counts and measurements.** It may say "AIS, decoded, 40 packets". It does not store which ships.
- **To prove a type, a detector may check a message.** It counts the checksums that were right and throws the message away. Names, addresses, call signs, radio numbers and positions are never stored as facts.
- **Storing messages is off until you turn it on**, for each type, with `store_for` under `[content]`. If you do, what you may do with the result is up to your law and to you.
- **It does not break encryption.** TETRA, DMR and others are named from the parts that are always sent in the open.
- **The recorder, analyser and web page leave voice as samples.** Running [listen](listen.md) is a separate, explicit choice to export speech and identifying information. It does not change the content settings of a sweep. Use it only where you have lawful authority. It skips calls marked as encrypted.

The export can identify people through file names, times, voices, source and destination numbers, and locations. Keep the whole folder private, including its CSV and position files. Only give the reader trusted recordings. The decoder runs locally and may create temporary files containing these details. Deleting a recording leaves your exports in place.

## The samples hold everything

Recordings contain whatever was on air, messages included. Anyone who has the file can decode it with other programs. So:

- Do not publish recordings, or attach them to an issue.
- The page gives samples to a browser on the same computer only, and in a container to nobody, unless you set `share_samples`. With it on, anyone who can open the page can download them.
- Deleting is simple: see [free the disk](operations.md#free-the-disk).

A sweep also says something about you: what is on air at your home, how strongly, and which devices you own. Think before you share a screenshot.

## What leaves your computer

Nothing. The page loads nothing from elsewhere, and airsweeper sends no statistics. The one command that uses the internet is `fetch-register`, which downloads a public file from Ofcom.
