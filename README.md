# KNULLIFIN
## Jellyfin for Knulli

Watch your [Jellyfin](https://jellyfin.org) movies, shows, recordings and **Live TV** on a Knulli handheld
(built for the Anbernic RG35XX-H). Everything is managed from an on-screen menu, no computer needed.

* One **Jellyfin** entry in the main menu, with folders for Movies, Shows, Recordings, Live TV and Favorites
* Posters, descriptions, resume where you left off, subtitle and audio-track switching, channel up/down for Live TV
* The Jellyfin server does the heavy lifting: it shrinks video to the handheld's screen
* Updates itself from this repository's GitHub releases (you confirm each one)

## Install

1. Download `jellyfin-knulli-vX.Y.Z.zip` from the [latest release](../../releases/latest).
2. Unzip it into the `userdata` share of your handheld (`\\KNULLI\share`), merging folders when asked.
3. Restart EmulationStation (or reboot). Open **Ports > Jellyfin**.
4. Follow the prompts: press each button when asked, type your server address and login, then **Sync library**.
5. If the Jellyfin menu shows one flat list instead of folders: in EmulationStation open the system's
   **View customization** and set **Show folders** to **Always**.

Requires Knulli with `mpv` (included) and network access to your Jellyfin server (developed and tested against Jellyfin 12.4; older servers should work but are untested).
Use a dedicated, non-admin Jellyfin user for the handheld.

## Using it

**Ports > Jellyfin** opens the manager: Sync library, Server settings, Options, Button setup, Updates, Remove Jellyfin.
Re-run **Sync library** whenever you add media or change channels; the menu reloads by itself.

While playing:

| Button | Action |
|---|---|
| A / Start | Pause / resume |
| B (twice) | Stop |
| Left / Right | Seek 10 s (hold for 30 s, then 60 s). Live TV: volume |
| Up / Down | Seek 1 min. Live TV: next / previous channel |
| L1 / R1 | Seek 5 min. Live TV: previous / next channel |
| X / Y | Subtitles / audio track |
| Select | Help and position |
| L2 / R2 | Volume |

Settings live in `/userdata/system/jellyfin/config.ini` (the manager edits it for you).

## Remove

**Ports > Jellyfin > Remove Jellyfin**: *Remove from menu* deletes the synced lists and keeps the app and your login;
*Uninstall everything* also deletes the app and its settings.

## Troubleshooting

Logs are in `/userdata/system/jellyfin/` (`manager.log`, `run.log`, `mpv.log`, `sync.log`).
Black screen when playing: try `vo = gpu` under `[playback]` in `config.ini`. Update check fails with a certificate
error: check the handheld's date and time.

## For developers

See [MAINTAINING.md](MAINTAINING.md) for the code layout, tests and how to publish a release.
