set shell := ["bash", "-euo", "pipefail", "-c"]

# List the recipes
default:
    @just --list

# Create the dev virtualenv and install the leak-gate git hooks
setup: hooks
    uv sync --locked --group dev

# Format Python and this file
[group('dev')]
fmt:
    uv run --locked ruff format .
    just --fmt

# Check the formatting
[group('check')]
fmt-check:
    uv run --locked ruff format --check .
    just --fmt --check

# Lint Python and check that the page's scripts parse
[group('check')]
lint:
    uv run --locked ruff check .
    for f in src/airsweeper/web/static/*.js; do node --check "$f"; done

# Check the types
[group('check')]
typecheck:
    uv run --locked ty check src tests

# Run the tests
[group('check')]
test:
    OPENBLAS_NUM_THREADS=1 uv run --locked python -m pytest -q -n auto
    python3 -m unittest discover -s bin -p 'test_leak_scan.py'

# Everything that must pass before a commit
[group('check')]
check: fmt-check lint typecheck test leak

# Run the CI benchmark profile
[group('check')]
bench *ARGS:
    uv run --locked airsweeper bench {{ ARGS }}

# Build the container image for this machine
[group('build')]
image:
    docker build --tag airsweeper:dev .

# Run the demo in the image and check that every expected signal is found
[group('build')]
image-demo tag="airsweeper:dev":
    #!/usr/bin/env bash
    set -euo pipefail
    docker run --rm {{ tag }} demo --no-web --check

# Install the leak-gate git hooks
[group('dev')]
hooks:
    #!/usr/bin/env bash
    set -euo pipefail
    if [ -n "$(git config --get core.hooksPath || true)" ]; then echo "core.hooksPath is set; unset it" >&2; exit 1; fi
    dir="$(git rev-parse --git-path hooks)"
    mkdir -p "$dir"
    for hook in pre-commit commit-msg pre-push; do install -m 0755 "hooks/$hook" "$dir/$hook"; done

# Scan the tree and the history for things that must not be public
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
