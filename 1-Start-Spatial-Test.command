#!/bin/bash
set -e
trap 'echo "启动失败 / Startup failed / 起動失敗。按回车关闭 / Press Return / Enterで終了。"; read -r' ERR
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi
if ! .venv/bin/python -c 'import serial' >/dev/null 2>&1; then
  .venv/bin/python -m pip install 'pyserial>=3.5,<4'
fi
if ! .venv/bin/python -c 'import tkinter' >/dev/null 2>&1; then
  echo 'Python lacks tkinter. Use a Python installation with Tk support.'
  read -r -p 'Press Return to close.'
  exit 1
fi
exec .venv/bin/python app.py "$@"
