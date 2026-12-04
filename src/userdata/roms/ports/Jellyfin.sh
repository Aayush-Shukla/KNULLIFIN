#!/bin/bash
# Jellyfin for Knulli - on-screen manager. Open it from Ports > Jellyfin.
cd /userdata/system/jellyfin || exit 1
python3 manager.py >> manager.log 2>&1
rc=$?
if [ -f /tmp/jf-restart-es ]; then   # a sync / removal changed the menu: reload EmulationStation
    rm -f /tmp/jf-restart-es
    ( knulli-es-swissknife --restart || batocera-es-swissknife --restart ) >/dev/null 2>&1
fi
[ "$rc" -eq 10 ] && exec bash "$0"    # 10 = the app updated itself: start the new version
exit 0
