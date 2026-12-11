# Remote processing only; the local API/frontend continue to run natively.
FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libsndfile1 libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.9.17 /uv /usr/local/bin/uv
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-default-groups --group ml --no-install-project
COPY backend/src ./src
COPY config /app/config
RUN uv sync --frozen --no-default-groups --group ml
ENV PATH="/app/backend/.venv/bin:$PATH" \
    EMOTION_CLIPS_HOME=/app \
    EMOTION_CLIPS_DATA_DIR=/workspace/data \
    OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
ENTRYPOINT ["python", "-m", "emotion_clips.worker.remote"]
