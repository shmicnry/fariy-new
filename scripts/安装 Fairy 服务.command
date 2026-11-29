#!/bin/sh
set -eu
root="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
python_path=''
for candidate in /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12; do
  if [ -x "$candidate" ]; then python_path="$candidate"; break; fi
done
if [ -z "$python_path" ]; then
  printf '%s\n' '需要 Homebrew Python 3.12。安装后重新打开此文件。'
  exit 1
fi
if [ -f "$root/FairyService/scripts/fairy_local.py" ]; then
  setup="$root/FairyService/scripts/fairy_local.py"
else
  setup="$root/fairy_local.py"
fi
"$python_path" "$setup" install "$@"
open 'http://127.0.0.1:8010/'
