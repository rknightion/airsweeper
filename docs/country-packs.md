---
description: Write, check and use your own band plan without changing the installed package.
kind: guide
reader: operator
---

# Band plans and country packs

Use a local band plan to name frequency ranges that the bundled plans do not cover. You can use the same file for sweep planning, analysis and the page.

## Write a plan

Copy the [commented template](https://github.com/rknightion/airsweeper/blob/main/docs/examples/bandplan.toml) to a file outside the installed package, such as `plans/local.toml` in your data folder. Its labels and ranges are invented, not allocations.

Each `[[band]]` table has these settings. Bands can touch but must not overlap. Gaps are fine.

| Setting | Default | Meaning |
| --- | --- | --- |
| `low_hz` | required | Inclusive lower bound in whole Hz, at least zero. |
| `high_hz` | required | Exclusive upper bound in whole Hz, greater than `low_hz`. |
| `name` | required | Non-blank name of the band. |
| `types` | `[]` | Expected type IDs from `airsweeper detectors`. |
| `raster_hz` | `0` | Channel step in Hz; zero means no fixed step. |
| `offset_hz` | `0` | Shift of the channel grid in Hz. A non-zero value requires a positive `raster_hz`. |
| `source` | `""` | Source of the band information. |

With no fixed channel step, the plan can give a hint, but not a likely name on its own. A positive `raster_hz` lets it suggest a likely name when the measured waveform also fits. A plan never gives a measured or decoded name.

## Check and use it

From the folder that contains the file you want to check, run:

```sh
airsweeper check-bandplan --bandplan local.toml
```

This lists the ranges and their names without opening a radio or writing to the catalogue. If a band is wrong, the message names the file, the entry and the reason. A syntax error gives its position when available.

To keep using the file, put it in your data folder as `plans/local.toml` and add this above any tables in `config.toml`:

```toml
bandplan = "plans/local.toml"
```

A relative setting is read from the **data folder**, even if `--config` points elsewhere. `--bandplan FILE` overrides that setting for one command and resolves relative paths from the working directory. Leave both unset to use the band plan in the `country` pack. An external plan replaces its bands, not its channel names, allocation table or licence register.

`airsweeper plan` shows the local bands that overlap the sweep. `airsweeper analyse` uses the selected plan for new results, and the page shows its bands. Restart the running processes after editing the file. To apply new naming hints to evidence already in the catalogue, run `airsweeper reanalyse --names` with the same settings.

### Under Compose

Keep the file under `/data` in the container, or add a read-only bind mount to the `airsweeper` service's existing `volumes` list:

```yaml
- ./plans:/plans:ro
```

With that mount, a file at `./plans/local.toml` on the host is `/plans/local.toml` inside the container. Make sure the container can read it, then check and select the **container** path:

```sh
docker compose run --rm airsweeper check-bandplan --bandplan /plans/local.toml
```

Set `bandplan = "/plans/local.toml"` in the `config.toml` under `/data` and restart the service. Host paths that are not mounted into the container are not visible to it.

## Contribute a plan

Cite the source for each band and confirm that its terms allow redistribution. Use published documents and omit personal data. Do not copy from a database whose terms forbid it, such as RadioReference.

A bundled country pack is a folder under [`src/airsweeper/data/packs/`](https://github.com/rknightion/airsweeper/tree/main/src/airsweeper/data/packs). Its `bandplan.toml` uses the same schema as your local file. Before proposing a pack, check that file with `check-bandplan` and add a `NOTICE.md` explaining its sources and terms. Channel names, allocations and licence registers are separate reference files; you do not need them to contribute a band plan.
