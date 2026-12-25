FROM python:3.12-slim AS build
RUN pip install --no-cache-dir uv==0.11.23
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never
# Dependencies first, so a source change does not reinstall them.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY nope ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.12-slim
RUN useradd --create-home --uid 10001 app
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH
USER app
ENTRYPOINT ["source-monitor"]
