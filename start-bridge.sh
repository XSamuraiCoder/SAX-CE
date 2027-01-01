#!/bin/sh
# SAX-CE Bridge: opens the bridge window (python/saxce.py).
cd "$(dirname "$0")/python" || exit 1
# a private Python with Tk, if one was set up, for systems whose python3 has none
PY="$HOME/.local/share/SAX-CE/venv/bin/python"
[ -x "$PY" ] || PY=python3
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "Python 3.10+ is needed (and python3-tk for the window)."
  exit 1
fi
"$PY" -c "import serial" 2>/dev/null || "$PY" -m pip install --user -r requirements.txt
# just added to dialout (the calculator's port) but not logged in again since:
# run with the group now
if [ $# -eq 0 ] && ! id -nG | grep -qw dialout && id -nG "$(id -un)" | grep -qw dialout \
   && command -v sg >/dev/null 2>&1; then
  exec sg dialout -c "exec '$PY' saxce.py"
fi
exec "$PY" saxce.py "$@"
