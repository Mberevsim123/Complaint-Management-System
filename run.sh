#!/usr/bin/env bash
# Start Smart Complaint locally (macOS / Linux). Creates the virtual environment on first run.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x venv/bin/python ]; then
  python3 -m venv venv
  venv/bin/pip install --upgrade pip
  venv/bin/pip install -r requirements-dev.txt
fi
if [ ! -f .env ]; then
  cp .env.example .env
  key=$(venv/bin/python -c 'import secrets; print(secrets.token_hex(32))')
  sed -i.bak "s/^SECRET_KEY=.*/SECRET_KEY=${key}/" .env && rm -f .env.bak
fi
exec venv/bin/python run.py
