# autodl

`autodl <playlist url>`: YouTube / YouTube Music / SoundCloud / Spotify playlist → exact versions as MP3 320 from Soulseek
(SoundCloud: uploader's original as fallback) → Mixed In Key → rbxport playlist named after the source.

Never takes a near-match: "Song" never matches "Song (X Remix)", and "X Remix" never matches
"X Flip" or "X Remix VIP". An Extended Mix of the same version is preferred. Misses are listed in
`<folder>/autodl-report.csv`. Re-running a URL only fetches what's still missing.
With **Prefer FLAC** (`--flac`), lossless copies come first and are kept as FLAC (WAV/AIFF converted);
MP3 320 is the fallback. Off, it's MP3 320 only (lossless downloads converted to MP3 320).

## The app (no install needed)
1. Download from the latest [Release](https://github.com/SkinyMonkey/autodl/releases/latest):
   `autodl-macos-arm64.dmg` for Apple Silicon Macs (macOS 12+), `autodl-macos-intel.dmg` for
   Intel Macs (macOS 11 Big Sur+, e.g. a 2014 MacBook Pro).
2. Open it and drag **autodl** into Applications.
3. The first time, right-click autodl › **Open** › Open (it isn't notarized by Apple).

Paste a playlist link and press **Run**. The window shows each track as it goes, the report, and
your past playlists (**Run again** fetches what's still missing). The first launch creates a random
Soulseek account for you. Python and ffmpeg are inside the app; slskd and rbxport (if it isn't
installed) are downloaded on first use, latest version. Mixed In Key is optional.

Releases are built by `.github/workflows/release.yml`: push a tag `v*` to publish one, or run the
workflow by hand for a test build. `./build-app.sh` builds the same `.dmg` locally.
Not yet: Windows/Linux, a custom icon.

Slow peers: when a track's only copies sit with peers whose upload queue is huge (DJ pools) or who
keep us queued past 5 minutes, autodl leaves one request in a queue and finishes everything else.
At the end it lists those tracks with our place in each queue and asks whether to keep running until
they arrive (each one then goes through Mixed In Key and rbxport as it lands; Ctrl-C stops waiting).
A peer that fails two different files is dropped for the rest of the run. Missing tracks released in
the last 30 days are marked "new release" in the report: re-running a few days later usually finds them.

## Setup (once)
```sh
autodl new-account [name]     # creates a Soulseek login, checks it, stores it in Keychain
security add-generic-password -s autodl-soundcloud -a oauth -w               # optional: soundcloud.com oauth_token cookie
uv tool install -e .
```
- slskd in `~/.local/share/autodl/slskd/`: the latest release, installed on first run and checked against
  the SHA-256 GitHub publishes. Delete that folder to get a newer one. Before macOS 12 (which the
  latest slskd needs) it's slskd 0.19.5 in `slskd-0.19.5/` instead, checksum pinned in `providers.py`;
  that version can't listen on 127.0.0.1 only, so its web API sits behind a random per-run password. autodl starts and stops
  it per run, on 127.0.0.1 only, sharing `~/Soulseek Downloads` (`SHARED` in `providers.py`). Log: `~/.local/share/autodl/slskd.log`.
- rbxport 1.11.0 or later (it has the AppleScript `import` command). If it isn't installed, autodl
  downloads the latest from rbxport's update feed into /Applications, only if Apple confirms it is
  notarized and signed by rbxport's developer. Preferences: **Analyze key off** when using Mixed In Key (keeps its keys), **Protect Library off**,
  **Auto Analysis on** (BPM/grid; rbxport never reads TBPM), folder-drop clash **Replace**.

## Use
```sh
autodl 'https://music.youtube.com/playlist?list=…'
autodl 'https://soundcloud.com/<user>/sets/<set>'
autodl 'https://open.spotify.com/playlist/…'   # public playlists, first 100 tracks
autodl --download-only <url>       # skip Mixed In Key + rbxport
autodl --no-mik <url>              # skip Mixed In Key (automatic when it isn't installed)
autodl --flac <url>                # prefer lossless (kept as FLAC), MP3 320 when there's none
autodl ui                          # the window, from source
uv run pytest                      # matcher rules
```

## Extending
- Source: a function `url -> (name, [Track])` in `autodl/sources.py` plus a `SOURCES` entry.
- Download provider: a function `(track, staging) -> Path | None` (raise `Miss(reason)`) in
  `autodl/providers.py`, inserted into `PROVIDERS` in priority order.
