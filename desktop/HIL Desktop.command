#!/usr/bin/env bash
# Double-click in Finder: opens HIL Desktop (hilgui.py) in the browser. The first time, it makes the desktop venv
# (.venv) and installs requirements.txt into it; again whenever requirements.txt changes or a package is missing.
# Keep the Terminal window open while you use the page; closing it (or Ctrl-C) quits.
set -euo pipefail
cd "$(dirname "$0")"

stamp=.venv/.requirements-installed
if [[ ! -x .venv/bin/python ]]; then
  py=$(command -v python3 || true)
  [[ -n $py ]] || { echo "No python3. Install it (https://www.python.org/downloads/ or: brew install python), then try again."; read -r -p "Press Return to close."; exit 1; }
  echo "First start: making the Python environment in $(pwd)/.venv ..."
  "$py" -m venv .venv
fi
# Reinstall too when a package has gone missing from the venv (the page's Setup list says which).
have_all() {
  .venv/bin/python -c 'import importlib.util as u, sys
sys.exit(any(u.find_spec(m) is None for m in ("serial", "pytest", "hid", "pygame", "bleak", "esptool")))'
}
if [[ ! -f $stamp || requirements.txt -nt $stamp ]] || ! have_all; then
  echo "Installing the Python packages (a minute or two) ..."
  .venv/bin/python -m pip install --quiet --upgrade pip
  # A package whose files went missing but whose metadata stayed counts as installed to a plain `pip install`:
  # reinstall them all then.
  force=()
  have_all || force=(--force-reinstall)
  .venv/bin/python -m pip install --quiet ${force[@]+"${force[@]}"} -r requirements.txt
  if ! have_all; then
    echo "Some Python packages are still missing after installing them. Delete $(pwd)/.venv and try again."
    read -r -p "Press Return to close."
    exit 1
  fi
  touch "$stamp"
fi
exec .venv/bin/python hilgui.py "$@"
