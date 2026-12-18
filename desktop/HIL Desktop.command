#!/usr/bin/env bash
# Double-click in Finder: opens HIL Desktop (hilgui.py) in the browser. The first time, it makes the desktop venv
# (.venv) and installs requirements.txt into it; again whenever requirements.txt changes. Keep the Terminal window
# open while you use the page; closing it (or Ctrl-C) quits.
set -euo pipefail
cd "$(dirname "$0")"

stamp=.venv/.requirements-installed
if [[ ! -x .venv/bin/python ]]; then
  py=$(command -v python3 || true)
  [[ -n $py ]] || { echo "No python3. Install it (https://www.python.org/downloads/ or: brew install python), then try again."; read -r -p "Press Return to close."; exit 1; }
  echo "First start: making the Python environment in $(pwd)/.venv ..."
  "$py" -m venv .venv
fi
if [[ ! -f $stamp || requirements.txt -nt $stamp ]]; then
  echo "Installing the Python packages (a minute or two) ..."
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -r requirements.txt
  touch "$stamp"
fi
exec .venv/bin/python hilgui.py "$@"
