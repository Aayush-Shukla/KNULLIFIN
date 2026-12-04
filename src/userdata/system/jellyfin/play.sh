#!/bin/bash
# Launched by EmulationStation with the .strm file as $1
cd "$(dirname "$0")"
exec python3 jellyfin.py play "$1" >> run.log 2>&1
