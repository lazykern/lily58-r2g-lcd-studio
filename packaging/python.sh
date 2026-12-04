#!/bin/sh
# Prints the interpreter to run the studio with: the project's .venv (uv sync) if there is one, else python3.
root=$(cd "$(dirname "$0")/.." && pwd)
if [ -x "$root/.venv/bin/python" ]; then echo "$root/.venv/bin/python"; else command -v python3; fi
