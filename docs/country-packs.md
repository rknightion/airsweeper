---
description: What a country pack holds and how to add one.
kind: guide
reader: contributor
---

# Country packs

A pack is a folder in `src/airsweeper/data/packs/`. Its name is what goes after `--country`. Only the first file is needed.

| File | Holds |
| --- | --- |
| `bandplan.toml` | who uses which frequencies, with the types to expect |
| `channels.toml` | names of single channels, such as marine channel 16 |
| `allocations.json` | the national table of allocations |
| `register.csv.zst` | a reduced public licence register |
| `NOTICE.md` | where each file comes from and its terms |

## The band plan

```toml
[[band]]
low_hz = 156_000_000
high_hz = 162_050_000
name = "Marine VHF"
types = ["nfm-voice", "ais", "dsc"]
raster_hz = 12_500
source = "ITU Radio Regulations, Appendix 18"
```

Bands must not overlap. `types` are ids from `airsweeper detectors`. `raster_hz` is the channel step, and is what lets the plan suggest a name for a signal that no detector recognised. Leave it out where channels have no fixed step. Such a name is never more than "likely".

`source` names the public document. Do not copy from a database whose terms forbid it. That rules out RadioReference.

## Check it

```sh
just test
uv run airsweeper demo --country NAME
```

A pack must not hold anything about people. If you add a register, leave out every licence that is held by a person.
