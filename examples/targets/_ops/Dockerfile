# Shared light image for the ops side of an example target: MiMCP, the target's MCP server and the
# asago_skill bridge. Build context is the asago-skill repository root:
#   build: { context: ../../.., dockerfile: examples/targets/_ops/Dockerfile }
# Each target's files are bind-mounted at /app by its docker-compose.yml.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git socat ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/asago-skill
COPY pyproject.toml README.md LICENSE ./
COPY src ./src

# mimcp is pinned to the revision garak-env/pyproject.toml uses.
RUN pip install --no-cache-dir \
        fastmcp mcp duckdb httpx \
        "mimcp @ git+https://github.com/hjrnunes/MiMCP.git@3a7f7af96a2c5bea303b1368beea2731ce880d99" \
    && pip install --no-cache-dir . \
    && command -v mimcp \
    && python -c "import asago_skill.bridge, mimcp"

WORKDIR /app
ENV PYTHONUNBUFFERED=1
