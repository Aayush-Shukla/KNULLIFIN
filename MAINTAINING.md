# Maintaining KNULLIFIN

## Layout

```
src/userdata/system/jellyfin/   jellyfin.py (sync + player), manager.py (on-screen menu), play.sh, config.ini.example
src/userdata/roms/ports/        Jellyfin.sh  (the Ports launcher)
scripts/build.py                builds dist/jellyfin-knulli-vX.Y.Z.zip + .sha256
tests/                          unit + end-to-end tests (mock Jellyfin server, fake mpv, fake gamepad)
VERSION                         the one place the version number lives
```

Plain Python 3 standard library only, so nothing has to be installed on the handheld.
The zip never contains `config.ini`, so installing or updating can't overwrite a user's login.

## First-time GitHub setup

1. Create the repo (e.g. `YOUR-USER/jellyfin-knulli`), push this folder to `main`.
2. Replace `YOUR NAME` in `LICENSE` and `YOUR-USER` in `README.md`. (The release build writes the real
   `owner/name` into the zip from `GITHUB_REPOSITORY`; that is where the in-app updater looks.)
3. Settings > Actions > General: workflow permissions "Read repository contents" is enough; the release
   workflow asks for `contents: write` itself.
4. Protect the project (see *Security* below) before publishing the first release.

## Everyday development

```
python -m unittest discover -s tests -v      # ~25 s
python scripts/build.py --repo YOUR-USER/jellyfin-knulli   # try a build locally -> dist/
```

Work on a branch, open a pull request, let CI (`ci.yml`) pass, merge to `main`.

## Releasing a new version

1. Pick the number (`MAJOR.MINOR.PATCH`): PATCH = fixes, MINOR = new features, MAJOR = changes that need
   user action (e.g. a changed config format).
2. Edit `VERSION` and add a `## [X.Y.Z] - date` section at the top of `CHANGELOG.md`
   (it becomes the release text and the "what's new" shown on the handheld).
3. Commit, then tag and push: `git tag vX.Y.Z && git push origin main vX.Y.Z`
4. `release.yml` checks the tag equals `VERSION`, runs the tests, builds the zip and creates the GitHub
   Release with `jellyfin-knulli-vX.Y.Z.zip` and `jellyfin-knulli-vX.Y.Z.zip.sha256`.
5. Before announcing, install it on a real handheld **over the previous release using Updates > Check for
   updates**, then walk the checklist: sync, play a movie, play a channel, change a setting, restart the app,
   Remove from menu, sync again.

Only plain `vX.Y.Z` tags publish. The handheld offers GitHub's *latest* release only (drafts and pre-releases
are never offered).

## How updating works on the handheld

Updates > Check for updates asks `api.github.com` for the latest release of the repo named in `app.json`,
compares versions, shows the release notes and waits for A to confirm. Then it:

1. downloads the zip and the `.sha256` from the release (HTTPS only, and only from this repository's release
   downloads) and refuses if the SHA-256 differs;
2. checks the zip: no absolute or `..` paths, no links, bounded size, only `userdata/system/jellyfin/*` and the
   `Jellyfin.sh` launcher are used, `app.json` version equals the release version, every `.py` file parses;
3. backs up the files it replaces (`backup/<old version>/`, last two kept) and then replaces them one by one;
4. restarts the app. *Updates > Restore version X* puts the backup back.

`config.ini`, `token.json`, `buttons.json` and `state.json` are never touched. The check at start-up can be
switched off (Options > Check for updates); it only sends an anonymous request to the GitHub API.

## Security: what this does and does not protect

The updater runs code from GitHub as root on the device, so **whoever can publish a release on this repository
controls every handheld that updates**. The checksum catches a damaged or swapped download, but it is published
next to the zip, so it does not protect against a stolen account. Therefore:

* Turn on 2FA (passkeys / security key) for every account with write access.
* Branch protection or a ruleset on `main`: require pull requests and passing CI, block force-pushes.
* Tag ruleset for `v*`: only maintainers can create or delete release tags.
* Keep workflow `permissions:` minimal (as they are) and let Dependabot update the pinned actions weekly;
  for extra safety pin each action to a full commit SHA.
* Never commit `config.ini`, tokens or passwords (`.gitignore` covers them); the build script refuses to
  ship them.
* Enable "immutable releases" (repository settings) so a published release can't be edited later.
* Optional next step: add build provenance attestation (`actions/attest-build-provenance`) and have the app
  verify a signature, which would also protect against a compromised account.

If a bad release goes out: delete the release and tag at once (so nobody else updates to it), fix the problem
and publish a **higher** version. Handhelds that already installed it can use Updates > Restore previous
version, then update again when the fix is out. The updater never downgrades by itself.

## User data and privacy

* The Jellyfin password is stored in plain text in `config.ini` on the SD card (exFAT has no file permissions),
  and the Knulli network share is open on the local network. Tell users to create a limited, non-admin Jellyfin
  user for the handheld. A login token is cached in `token.json` and refreshed automatically.
* Stream URLs contain the access token (the Jellyfin API needs it) and appear in `mpv.log` on the device.
* The app talks only to the user's Jellyfin server and, for updates, `api.github.com` / `github.com`.

## Compatibility notes

* Tested against Jellyfin 12.4. Jellyfin 12 removed the old `api_key` URL parameter; the app detects `ApiKey`
  vs `api_key` itself, so older servers should keep working (untested).
* The player uses the `sdl` video output because the Knulli mpv build has no `drm` output.
* EmulationStation hides folders unless *Show folders* is set to *Always* for the system; the README explains it.
  If you learn the `batocera.conf` key for it, `sync` could set it automatically.
