# One image for the API and the loading job.
FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
# data/ is where the loading job puts its downloads.
RUN uv sync --frozen --no-dev --no-editable && mkdir data && chown 10001 data
USER 10001
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
CMD ["uvicorn", "rag.api:app", "--host", "0.0.0.0", "--port", "8000"]
