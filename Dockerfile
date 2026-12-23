# renovate: datasource=docker depName=python versioning=docker
FROM python:3.15-slim-trixie@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f AS build
COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src/ ./src/
RUN UV_PROJECT_ENVIRONMENT=/opt/airsweeper UV_PYTHON=/usr/local/bin/python UV_PYTHON_DOWNLOADS=never \
    uv sync --locked --no-dev --no-editable --no-cache --compile-bytecode

FROM python:3.15-slim-trixie@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f
LABEL org.opencontainers.image.source=https://github.com/rknightion/airsweeper \
      org.opencontainers.image.description="Sweeps radio spectrum and works out what every signal is"
# rtl-sdr, libairspy and rtl_433 come from Debian and keep their own licences: see THIRD_PARTY.md
RUN apt-get update && \
    apt-get install -y --no-install-recommends libairspy0 rtl-433 rtl-sdr tini && \
    rm -rf /var/lib/apt/lists/* && \
    python -m pip uninstall -y --root-user-action=ignore pip && \
    install -d -o 10001 -g 10001 /data
COPY --from=build /opt/airsweeper /opt/airsweeper
COPY LICENSE THIRD_PARTY.md /usr/share/doc/airsweeper/
ENV PATH=/opt/airsweeper/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    AIRSWEEPER_DATA=/data \
    AIRSWEEPER_LISTEN=0.0.0.0
USER 10001:10001
VOLUME /data
EXPOSE 8080
# an interrupt lets a recording that has started be put away properly
STOPSIGNAL SIGINT
ENTRYPOINT ["tini", "--", "airsweeper"]
CMD ["run"]
