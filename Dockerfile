# syntax=docker/dockerfile:1

# Uma imagem para os três processos (api, worker, migrate): o compose escolhe o comando.

FROM python:3.14-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependências primeiro, só a partir do lockfile: esta camada fica em cache enquanto o
# lockfile não mudar, mesmo com o código mudando.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project
COPY src ./src
# --no-editable: o pacote é instalado dentro do .venv, então a imagem final não precisa
# do código-fonte nem do uv.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

FROM python:3.14-slim AS runtime
RUN useradd --system --uid 10001 --no-create-home app
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER app
EXPOSE 8000 8001
CMD ["classificador-api"]
