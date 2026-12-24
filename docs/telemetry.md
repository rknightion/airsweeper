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
- Group `radio.job.stage.duration` by `radio.phase` and `radio.decoder`. Timings can overlap.
- `radio.job.checks` counts accepted checks by type. A detector that finds nothing gives no checksum verdict.
- Look for `radio.job.errors` and follow the trace to the failure log. The report keeps the exception class and stack locations. It withholds message text, arguments and child output.
- `radio.job.lost` counts local queue losses. An unavailable collector or a process that runs out of time to flush at shutdown can also lose telemetry. Check the collector for receipt.

Keep the collector private. Recording file names can contain a frequency, a time or a radio label. They may appear in spans and logs. Use plain names for imported recordings. File names and frequencies never become metric labels. Leave endpoint credentials out of command arguments, file names and service settings. The [privacy rules](law-and-privacy.md) also apply to exported diagnostics.

## Profile CPU use on Linux

Run the [OpenTelemetry eBPF profiler](https://github.com/open-telemetry/opentelemetry-ebpf-profiler) on the host under its own permissions. Check its kernel and Python support first. It samples stacks across processes, so use it only where you have permission to profile every process it covers. Send profiles to a separate profile receiver. The collector example above accepts only the three application signals.

Run the same synthetic benchmark with and without profiling. Compare elapsed time, then look for the functions using CPU during the slow stage. No profiler library is installed in airsweeper.

The collector example was checked with the detector list. The process and error tests use synthetic recordings and a local receiver. Host profiling has not been tested here.
