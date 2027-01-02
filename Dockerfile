# syntax=docker/dockerfile:1
# Runs the `ask` command without installing Python: see "Run it with Docker" in README.md.
# The daily digest doesn't use this; it runs on GitHub Actions.

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /bin/
# Bytecode is compiled now so the command starts faster; files are copied because uv's cache is on
# another filesystem, where linking isn't possible.
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Dependencies first and on their own: they change rarely, so editing the code reuses this layer.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra ask --no-install-project

COPY README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra ask --no-editable

# The search model goes into the image, so search works offline from the first run. load_model()
# picks the pinned revision. The cache mount saves downloading 470 MB again after a code change.
RUN --mount=type=cache,target=/hf-cache \
    HF_HOME=/hf-cache .venv/bin/python -c "from news_summariser.embed import load_model; load_model()" \
    && mkdir /opt/hf && cp -a /hf-cache/hub /opt/hf/

FROM python:3.12-slim
# Not root: the container can write to the data folder mounted from your computer.
RUN useradd --create-home --uid 1000 app
WORKDIR /app
COPY --from=build /opt/hf /opt/hf
COPY --from=build /app/.venv ./.venv
COPY config ./config
COPY prompts ./prompts
# Offline, because the model is already here: otherwise each run would ask Hugging Face for updates.
ENV PATH=/app/.venv/bin:$PATH HF_HOME=/opt/hf HF_HUB_OFFLINE=1 PYTHONUNBUFFERED=1
USER app
ENTRYPOINT ["python", "-m", "news_summariser", "ask"]
CMD ["--help"]
