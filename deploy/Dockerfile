# One image for every Python service. Pick the process with the command:
#   combined: uvicorn combined:app --app-dir deploy --host 0.0.0.0
#   cases:    uvicorn recoup_cases.main:app --host 0.0.0.0
#   gateway:  uvicorn recoup_gateway.main:app --host 0.0.0.0
#   worker:   python -m recoup_worker
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app
COPY . .
RUN uv sync --frozen --no-dev
ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000
CMD ["uvicorn", "combined:app", "--app-dir", "deploy", "--host", "0.0.0.0", "--port", "8000"]
