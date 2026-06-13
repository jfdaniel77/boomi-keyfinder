# syntax=docker/dockerfile:1

# ---------- build stage: produce a wheel from the source ----------
FROM python:3.14-slim AS build

WORKDIR /src
# Build backend only — no dev/test extras are needed to produce the wheel.
RUN pip install --no-cache-dir build>=1.2

# Copy just what the build needs first, so the wheel layer caches well.
COPY pyproject.toml README.md ./
COPY boomi_keyfinder ./boomi_keyfinder
RUN python -m build --wheel --outdir /dist

# ---------- runtime stage: minimal image with the CLI installed ----------
FROM python:3.14-slim AS runtime

# Don't write .pyc files or buffer stdout/stderr (cleaner container logs).
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install the wheel (and its runtime deps) into the system environment, then
# drop the wheel so it doesn't linger in the image.
COPY --from=build /dist/*.whl /tmp/
RUN pip install --no-cache-dir /tmp/*.whl && rm -rf /tmp/*.whl

# Run as a non-root user — the tool never needs elevated privileges.
RUN useradd --create-home --uid 10001 appuser
USER appuser

# `docker run ... boomi-keyfinder find --key-prefix <p>` works out of the box;
# default args show the help text.
ENTRYPOINT ["boomi-keyfinder"]
CMD ["--help"]
