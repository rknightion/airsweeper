---
description: The five files that teach airsweeper a new signal, and the rules for each.
kind: guide
reader: contributor
---

# Add a detector

A family of signals has five files, and nothing else has to change:

| File | Holds |
| --- | --- |
| `src/airsweeper/data/types/<family>.toml` | what each type is called and is |
| `src/airsweeper/detectors/<family>.py` | the detectors, listed in `DETECTORS` |
| `src/airsweeper/synth/<family>.py` | generators for test signals, listed in `GENERATORS` |
| `tests/detectors/test_<family>.py` | the tests |
| `src/airsweeper/data/quality/<family>.toml` | the measured quality, written by the benchmark |

`paging` is a good family to read first.

## The detector

```python
class Example:
    name = "example"
    version = 1                      # raise it when the results can change
    scope = "channel"                # or "slice", to see the whole recording
    types = ("example",)
    needs: tuple[str, ...] = ()      # outside programs
    facts = {"frames": Fact("", 1, 1e6)}

    def wants(self, candidate: Candidate) -> bool:
        return 8_000 < candidate.width_hz < 30_000

    def examine(self, subject: Channel, context: Context) -> Iterator[Evidence]:
        frames = count_frames(subject.resampled(48_000))
        if frames:
            score = score_count(frames, 1)
            yield Evidence("example", Certainty.DECODED, score, {"frames": frames})
```

`wants` is a quick look at width and timing, never at a name. `subject.iq` is the signal at 0 Hz, filtered, at a rate that suits its width. `examine` yields nothing when it recognises nothing.

## The rules

- **Decoded** needs a checksum or an error-correcting code that noise passes less than once in a million recordings. A sync word alone is **measured** at best. What only fits is **likely**.
- **Never look at the band plan.** A detector must find a signal where nobody expects it.
- **Facts are measurements.** Only those declared in `facts` are kept. A call sign, address, number or position is never a fact. Message text goes in `content`, which is dropped unless the user asked for it.
- **A type that only says when a signal is on air** gets `timing = true` in its types file. Any other type is then a better name.
- **Say what a name rests on.** Each type has `told_by` in its types file, one of the words in `NAMED_BY` in `model.py`, such as `marker` or `rate`. The page shows it. When a checksum passes, the page says that instead.
- **A type told from its parent only by its settings**, such as a network on LoRa, gets `settings = true` and is **likely**. Report the parent as well. The page then shows the network, as likely.
- **Never log.**
- **A program that fails is an error**, never "nothing heard". `context.run_tool` sees to that.
- **Take constants from the standard**, and name it at the top of the module. If all you have is another decoder, say so.

## The generator

It returns samples for a number of seconds, with a mean power of 1 while on air. Write it from the standard, not from your detector: a mistake made twice does not show. Put any text or number in the message in `markers`, so that a test can prove that it does not reach the database.

## Measure it

```sh
uv run airsweeper bench --family example
just quality example
```

The first is what CI runs. The second writes the quality file. It runs in the container image, because rtl_433 changes the names that other types get, and a machine without it measures other figures than CI. `bench --update-quality` refuses to write anything when a program is missing. A type that is given wrongly in more than 1% of trials is marked experimental, and its name is then shown as "likely" at most. One that is right in fewer than 90% of trials at 15 dB is listed as "misses some".

To try it among your own real signals, without printing anything about them:

```sh
uv run airsweeper bench --family example --profile local --background FOLDER
```

## Before you open a pull request

Say what you tested with: real recordings, synthetic ones, or nothing. Never attach a recording made off air.
