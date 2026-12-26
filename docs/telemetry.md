---
description: Send optional traces, metrics and logs to an OpenTelemetry receiver.
kind: guide
reader: operator
---

# Watch a command with OpenTelemetry

Telemetry is off by default. Install `airsweeper[otel]` in your Python environment and set an OTLP HTTP endpoint to enable it. In a source checkout, use `uv run --locked --extra otel` before the command. Leaving the endpoint unset keeps the SDK out of the command. Set `OTEL_SDK_DISABLED=true` to turn off all three signals even if an endpoint is set.

## Try it on this computer

Save this as `collector.yaml`. It accepts OTLP over HTTP and prints counts. It has no exporter to another service.

```yaml
receivers:
  otlp:
    protocols:
      http:
        endpoint: 0.0.0.0:4318
exporters:
  debug:
    verbosity: basic
service:
  pipelines:
    traces:
      receivers: [otlp]
      exporters: [debug]
    metrics:
      receivers: [otlp]
      exporters: [debug]
    logs:
      receivers: [otlp]
      exporters: [debug]
```

Publish the port on the loopback address. In one terminal run

```sh
docker run --rm -p 127.0.0.1:4318:4318 \
  -v "$PWD/collector.yaml:/etc/otelcol/config.yaml:ro" \
  otel/opentelemetry-collector:0.167.0 --config=/etc/otelcol/config.yaml
```

In a second terminal run

```sh
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 airsweeper detectors
```

The collector should print counts for traces, logs and metrics. Stop it with Ctrl+C. For one signal alone, leave the general endpoint unset and set the full URL, for example `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=http://127.0.0.1:4318/v1/traces`.

## Find a slow recording

Start with a command span. For analysis, each recording has a child span. Follow its worker spans to see preparation and examination. Each process owns its providers. Jobs carry the trace context to the child, so simultaneous jobs remain distinct. A stage span summarises the work at the end of the job. Read `radio.duration` for total seconds spent in the stage.

- Compare `radio.job.files.done`, `radio.job.seconds.done` and `radio.job.speed`. A speed of 2 means two seconds of recording processed per second of elapsed time in that process.
- Group `radio.job.stage.duration` by `radio.phase` and `radio.decoder`. Timings can overlap. `capture` covers recording new samples, while `process` tracks work on a saved recording.
- `radio.job.checks` counts passed and failed checks by decoder. A detector that finds nothing can give no checksum verdict.
- Look for `radio.job.errors` and follow the trace to the failure log. The report keeps the exception class and stack locations. It withholds message text, arguments and child output.
- `radio.job.lost` counts local queue losses. An unavailable collector or a process that runs out of time to flush at shutdown can also lose telemetry. Check the collector for receipt.

If you use the telemetry wrapper with `--phase record`, replace it with `--phase process` for work on a saved recording or `--phase capture` for recording new samples. The wrapper rejects `record` before running the command. To follow new captures in a dashboard or alert, filter `radio.phase` on `capture` rather than `process`.

Keep the collector private. Recording file names can contain a frequency, a time or a radio label. They may appear in spans and logs. Use plain names for imported recordings. File names and frequencies never become metric labels. Leave endpoint credentials out of command arguments, file names and service settings. The [privacy rules](law-and-privacy.md) also apply to exported diagnostics.

## Metrics and events

Metric names below are OpenTelemetry names. A Prometheus receiver can add unit and counter suffixes. Metrics have `radio.program` and `radio.role` attributes. Depending on the measurement they also have `radio.phase`, `radio.decoder`, `radio.outcome`, `radio.command` or `radio.slot`. The resource has `service.name`, `service.namespace`, `service.version` and `service.instance.id`. The instance is generated per process unless a valid `service.instance.id` is supplied in `OTEL_RESOURCE_ATTRIBUTES`, in which case the role is appended.

| Metric | Meaning |
| --- | --- |
| `radio.job.paused` | Whether the job is paused. |
| `radio.job.queue.oldest` | Age in seconds of the oldest waiting work. |
| `radio.job.files.done`, `radio.job.files.open`, `radio.job.files.waiting` | File counts for completed, open and waiting work. Harvest includes open files in its waiting count. |
| `radio.job.seconds.done`, `radio.job.seconds.waiting` | Input seconds processed and waiting. |
| `radio.job.speed` | Input seconds processed per elapsed second. |
| `radio.job.input.wait` | Time waiting for input in seconds. |
| `radio.job.finish.time` | Estimated finish time as a Unix timestamp in seconds. |
| `radio.job.elapsed` | Elapsed seconds of the longest active job. |
| `radio.job.active` | Active job count. |
| `radio.job.heartbeat` | Last heartbeat as a Unix timestamp in seconds. |
| `radio.job.memory` | Resident process memory in bytes where available. |
| `radio.job.phase` | Active job count by phase. |
| `radio.job.lost` | Locally lost telemetry events. |
| `radio.job.stage.duration` | Histogram of stage time in seconds. |
| `radio.job.reader.calls` | Reader outcomes: `found`, `empty` or `error`. |
| `radio.job.reader.elapsed` | Age in seconds of an active reader. |
| `radio.job.worker.last_progress` | Last progress as a Unix timestamp in seconds, adjusted to exclude pauses. A retired worker slot reports zero. |
| `radio.job.child.calls`, `radio.job.child.duration`, `radio.job.child.restarts` | Child program calls, accumulated seconds and restarts. |
| `radio.job.results`, `radio.job.checks`, `radio.job.errors`, `radio.job.rows` | Results, checks, errors and committed rows. |

Structured log event names start with `radio.`. They include `start`, `phase`, `progress`, `slow`, `retry`, `skip`, `failure`, `file_done`, `finish`, `child`, `queue`, `reader` and `reader_error` when applicable. Reader summaries can carry `radio.decoder.version`, `radio.decoder.build`, `radio.results`, `radio.duration`, `radio.calls`, `radio.checks.passed` and `radio.checks.failed`. Child events include an allowlisted program name, duration and exit status. Errors omit message text and command arguments. A recording name can still appear in `radio.recording`.

The [job dashboard](job-dashboard.md) shows queues, reader outcomes and traces. Transcription, search and conversation jobs also report progress when telemetry is enabled. Transcription sends aggregate counts and timings, not transcript text.

## Profile CPU use on Linux

Run the [OpenTelemetry eBPF profiler](https://github.com/open-telemetry/opentelemetry-ebpf-profiler) on the host under its own permissions. Check its kernel and Python support first. It samples stacks across processes, so use it only where you have permission to profile every process it covers. Send profiles to a separate profile receiver. The collector example above accepts only the three application signals.

Run the same synthetic benchmark with and without profiling. Compare elapsed time, then look for the functions using CPU during the slow stage. No profiler library is installed in airsweeper.

The collector example was checked with the detector list. The process and error tests use synthetic recordings and a local receiver. Host profiling has not been tested here.
