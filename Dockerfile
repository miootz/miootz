FROM ghcr.io/astral-sh/uv:python3.14-trixie

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked
ENV PATH="/app/.venv/bin:$PATH"

COPY . .

CMD ["python", "-m", "uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
