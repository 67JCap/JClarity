#!/usr/bin/env bash
# Starts JClarity (hot reload ON): ./run.sh [--open] [--port 8420] [--no-reload]
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || { echo "Run ./install.sh first."; exit 1; }
[ -d .tools/slang/bin ] && export PATH="$PWD/.tools/slang/bin:$PATH"
exec .venv/bin/python run.py "$@"
