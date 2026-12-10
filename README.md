# autodl

`autodl <playlist url>`: YouTube Music / SoundCloud / Spotify playlist → exact versions as MP3 320 from Soulseek
(SoundCloud: uploader's original as fallback) → Mixed In Key → rbxport playlist named after the source.

Never takes a near-match: "Song" never matches "Song (X Remix)", and "X Remix" never matches
"X Flip" or "X Remix VIP". An Extended Mix of the same version is preferred. Misses are listed in
`<folder>/autodl-report.csv`. Re-running a URL only fetches what's still missing.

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
- slskd 0.26.2 (osx-arm64) in `~/.local/share/autodl/slskd/`: installed automatically on first run (checksum-verified). autodl starts and stops
  it per run, on 127.0.0.1 only, sharing `~/Soulseek Downloads` (`SHARED` in `providers.py`). Log: `~/.local/share/autodl/slskd.log`.
- rbxport with the AppleScript `import` command: merged upstream in
  [chrisle/rbxport#884](https://github.com/chrisle/rbxport/pull/884) on branch `dev`; until a release after
  1.10.0 ships, build `chrisle/rbxport` branch `dev` (`pnpm tauri build --bundles app`). Preferences: **Analyze key off** when using Mixed In Key (keeps its keys), **Protect Library off**,
  **Auto Analysis on** (BPM/grid; rbxport never reads TBPM), folder-drop clash **Replace**.

## Use
```sh
autodl 'https://music.youtube.com/playlist?list=…'
autodl 'https://soundcloud.com/<user>/sets/<set>'
autodl 'https://open.spotify.com/playlist/…'   # public playlists, first 100 tracks
autodl --download-only <url>       # skip Mixed In Key + rbxport
autodl --no-mik <url>              # skip Mixed In Key (automatic when it isn't installed)
uv run pytest                      # matcher rules
```

## Extending
- Source: a function `url -> (name, [Track])` in `autodl/sources.py` plus a `SOURCES` entry.
- Download provider: a function `(track, staging) -> Path | None` (raise `Miss(reason)`) in
  `autodl/providers.py`, inserted into `PROVIDERS` in priority order.
