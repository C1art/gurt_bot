FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.26 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

FROM python:3.13-slim
# update.sh uses this label to clean up old images.
LABEL org.opencontainers.image.source=https://github.com/C1art/gurt_bot
ENV PATH=/app/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin gurtbot
WORKDIR /app
COPY --from=build /app/.venv .venv
COPY alembic.ini pyproject.toml ./
COPY migrations migrations
COPY gurtbot gurtbot
USER gurtbot
CMD ["python", "-m", "gurtbot"]
