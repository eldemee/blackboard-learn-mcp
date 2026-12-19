#!/bin/sh
set -e

origen="${BLACKBOARD_MCP_ORIGEN:-https://github.com/eldemee/blackboard-learn-mcp/releases/download/v1.3.1/blackboard_learn_mcp-1.3.1-py3-none-any.whl}"

if ! command -v uv >/dev/null 2>&1; then
    echo "Preparando la instalación..."
    export PATH="$HOME/.local/bin:$PATH"
    if ! curl -LsSf https://astral.sh/uv/install.sh | sh || ! command -v uv >/dev/null 2>&1; then
        echo "No se pudo instalar uv. Comprueba tu conexión e inténtalo de nuevo." >&2
        exit 1
    fi
fi

echo "Instalando el conector de Blackboard..."
if ! uv tool install --force --python 3.12 --from "$origen" blackboard-learn-mcp; then
    echo "No se pudo instalar el conector de Blackboard. Comprueba tu conexión e inténtalo de nuevo." >&2
    exit 1
fi

programa="$(uv tool dir --bin)/blackboard-learn-mcp"
if [ -c /dev/tty ] && ( : </dev/tty ) 2>/dev/null; then
    "$programa" instalar --comando "$programa" </dev/tty
else
    "$programa" instalar --comando "$programa" --sin-preguntas
fi
