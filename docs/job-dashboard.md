---
description: Follow recording jobs and decoder checks in Grafana.
kind: guide
reader: operator
---

# Follow jobs in Grafana

Use a Grafana installation that accepts the v2 dashboard resource with tabs. In **Dashboards**, choose **New**, **Import**, then upload [the dashboard JSON](https://github.com/rknightion/airsweeper/blob/main/deploy/airsweeper-jobs.json) from your checkout. Select your Prometheus, Loki, Tempo and Pyroscope data sources in the dashboard selectors. Save those selections as defaults.

Install the optional SDK and set the HTTP base URL of your OpenTelemetry receiver in the environment of each process. For example, with a local collector, run this from a checkout.

```sh
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318
uv run --extra otel python -m airsweeper.telemetry --service airsweeper -- python -V
```

The wrapper measures one command. Programs using the recording API also report individual phases and check counts. Without a configured endpoint the module stays idle. Keep recording names and diagnostic logs in a private backend.

Forward OTLP metrics with standard Prometheus unit and counter suffixes. Preserve the `radio_program` and `radio_role` labels and copy the resource attribute `service.instance.id` to the `service_instance_id` metric label. Each process needs a distinct instance ID. Leave the SDK default in place to generate one automatically. Route logs to Loki with service name and namespace labels and structured metadata, and traces to Tempo. For profiles, configure a separate profiler such as Alloy with the same service name. Profiles are matched by service and time window. Unconfigured signals leave their panels empty.

Choose a program, then check its heartbeat and queue in **Overview**. The two help boxes explain each phase and column. Use **Stages and decoders** to find slow work and **Logs and traces** to investigate failures. A worker that does not count input time has no speed reading.
