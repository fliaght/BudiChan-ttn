#!/usr/bin/env bash
# Run on this machine. The first run creates config.yaml (from config.example.yaml) and a virtual env,
# and installs the packages. Then it starts the service on the address from config.yaml (default 127.0.0.1:9010).
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f config.yaml ]; then
  cp config.example.yaml config.yaml
  echo "Created config.yaml from config.example.yaml. Edit it for your setup."
fi

if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
  .venv/bin/pip install -q --upgrade pip
fi
.venv/bin/pip install -q -r requirements.txt

exec .venv/bin/python -m app
