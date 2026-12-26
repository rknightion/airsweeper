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

# Run the ParadeDB tests with Docker and FFmpeg
[group('check')]
test-search:
    TEST_PARADEDB=1 OPENBLAS_NUM_THREADS=1 uv run --locked --extra search python -m pytest -q -n 0 \
        tests/test_listen_search.py tests/test_leases.py \
        tests/test_harvest_cluster.py tests/test_listen_automatic.py \
        tests/test_harvest_move_pg.py tests/test_harvest_move_repair.py

# Everything that must pass before a commit
[group('check')]
check: fmt-check lint typecheck test leak

# Run the CI benchmark profile
[group('check')]
bench *ARGS:
    uv run --locked airsweeper bench {{ ARGS }}

# Measure examine cost per candidate on a fixed synthetic busy slice
[group('check')]
bench-busy *ARGS:
    uv run --locked python tools/bench_busy.py {{ ARGS }}

# Measure a family of detectors in the image, which has rtl_433 as CI does, and write its quality file
[group('check')]
quality family: image
    #!/usr/bin/env bash
    set -euo pipefail
    data=/opt/airsweeper/lib/python3.15/site-packages/airsweeper/data/quality
    docker run --rm --user "$(id -u):$(id -g)" --volume "$PWD/src/airsweeper/data/quality:$data" airsweeper:dev \
        bench --family {{ family }} --profile full --update-quality

# Link a standalone Linux launcher from a trusted local DSD-FME build
[group('build')]
decoder-pool directory output:
    python3 tools/build_dsd_pool.py "{{ directory }}" "{{ output }}"

# Link both Linux readers with an isolated copy of mbelib-neo
[group('build')]
decoder-neo directory prefix output:
    python3 tools/build_voice.py "{{ directory }}" "{{ prefix }}" "{{ output }}"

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

# Run the tests that need rtl_433, inside the image
[group('build')]
image-test tag="airsweeper:dev":
    #!/usr/bin/env bash
    set -euo pipefail
    docker run --rm --user root --volume "$PWD/tests:/work/tests:ro" --workdir /work --entrypoint bash {{ tag }} -ec '
        if ! command -v rtl_433 >/dev/null; then
            echo "image-test: rtl_433 is not on PATH in the image" >&2
            exit 1
        fi
        /usr/local/bin/python -m ensurepip >/dev/null
        /usr/local/bin/python -m pip install --quiet --root-user-action=ignore --target /tmp/dev pytest==9.2.0
        PYTHONPATH=/tmp/dev:/opt/airsweeper/lib/python3.15/site-packages:/work python -m pytest -q -p no:cacheprovider \
            tests/detectors/test_sensors.py tests/test_listen_home.py tests/test_listen_sensors.py tests/test_listen_devices.py
    '

# Fetch the Debian source packages of the programs in an image, for a release
[group('release')]
image-sources tag="airsweeper:dev":
    #!/usr/bin/env bash
    set -euo pipefail
    mkdir -p dist
    docker run --rm --user root --entrypoint bash {{ tag }} -euo pipefail -c '
        sed -i "s/^Types: deb$/Types: deb deb-src/" /etc/apt/sources.list.d/debian.sources
        apt-get update -qq >&2
        apt-get install -y -qq --no-install-recommends dpkg-dev >&2
        mkdir /tmp/sources && cd /tmp/sources
        dpkg-query -W -f "\${source:Package}=\${source:Version}\n" rtl-433 rtl-sdr librtlsdr0 libairspy0 libsoapysdr0.8 libusb-1.0-0 tini |
            sort -u | xargs apt-get source -qq --download-only >&2
        tar -c .' > dist/debian-sources.tar
    tar -tf dist/debian-sources.tar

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
