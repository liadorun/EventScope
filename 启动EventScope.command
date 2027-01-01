#!/bin/bash
cd "$(dirname "$0")" || exit 1
for py in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if "$py" -B -S -c 'import sqlite3, sys, zoneinfo; sys.exit(sys.version_info[:2] < (3,9))' >/dev/null 2>&1; then
    exec "$py" -B -S -X utf8 run.py "$@"
  fi
done
echo '请安装 Python 3.9 或更高版本。'
