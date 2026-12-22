set shell := ["bash", "-euo", "pipefail", "-c"]

# List the recipes
default:
    @just --list

# Create the dev virtualenv and install the leak-gate git hooks
setup: hooks
    uv sync --locked --group dev

[group('dev')]
fmt:
    uv run --locked ruff format .
    just --fmt

[group('check')]
fmt-check:
    uv run --locked ruff format --check .
    just --fmt --check

[group('check')]
lint:
    uv run --locked ruff check .

[group('check')]
typecheck:
    uv run --locked ty check src tests

[group('check')]
test:
    uv run --locked python -m pytest -q
    python3 -m unittest discover -s bin -p 'test_leak_scan.py'

[group('check')]
check: fmt-check lint typecheck test leak

# Run the CI benchmark profile
[group('check')]
bench *ARGS:
    uv run --locked airsweeper bench {{ ARGS }}

# Build the container image for this machine
[group('dev')]
image:
    docker build --tag airsweeper:dev .

[group('dev')]
hooks:
    #!/usr/bin/env bash
    set -euo pipefail
    if [ -n "$(git config --get core.hooksPath || true)" ]; then echo "core.hooksPath is set; unset it" >&2; exit 1; fi
    dir="$(git rev-parse --git-path hooks)"
    mkdir -p "$dir"
    for hook in pre-commit commit-msg pre-push; do install -m 0755 "hooks/$hook" "$dir/$hook"; done

[group('check')]
leak:
    #!/usr/bin/env bash
    set -euo pipefail
    if [ -n "$(git config --get core.hooksPath || true)" ]; then echo "core.hooksPath is set; unset it" >&2; exit 1; fi
    dir="$(git rev-parse --git-path hooks)"
    for hook in pre-commit commit-msg pre-push; do
      cmp -s "hooks/$hook" "$dir/$hook" && [ -x "$dir/$hook" ] || { echo "hook $hook missing or stale; run just setup" >&2; exit 1; }
    done
    flag=()
    if [ "${LEAK_SCAN_PUBLIC_ONLY:-}" = "1" ]; then flag=(--public-only); fi
    python3 bin/leak-scan --path . ${flag[@]+"${flag[@]}"}
    python3 bin/leak-scan --history ${flag[@]+"${flag[@]}"}
