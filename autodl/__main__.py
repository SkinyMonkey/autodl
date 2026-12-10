"""autodl <playlist url>: download exact versions, run Mixed In Key, import into rbxport."""

import argparse
import csv
import json
import re
import shutil
import sys
from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import mutagen

from . import finish, providers
from .sources import Track, release_date, tracks_for

WORKERS = 4
NEW_RELEASE = 30  # days: a missing track younger than this is likely just not shared yet


@dataclass
class Result:
    track: Track
    status: str  # downloaded | missing | already
    provider: str = ""
    file: Path | None = None
    reason: str = ""
    released: str | None = None


def safe(name: str) -> str:
    return re.sub(r'[/\\:*?"<>|\x00-\x1f]+', " ", name).strip(" .")[:150] or "untitled"


def unique(path: Path) -> Path:
    n, candidate = 2, path
    while candidate.exists():
        candidate = path.with_stem(f"{path.stem} ({n})")
        n += 1
    return candidate


def fill_tags(path: Path, track: Track) -> None:
    """Title/artist from the playlist only where the file has none; other tags untouched."""
    try:
        f = mutagen.File(path, easy=True)
        if f is None or not hasattr(f, "add_tags"):
            return
        if f.tags is None:
            f.add_tags()
        if not f.tags.get("title"):
            f.tags["title"] = track.title
        if not f.tags.get("artist"):
            f.tags["artist"] = ", ".join(track.artists)
        f.save()
    except (mutagen.MutagenError, KeyError, TypeError):
        pass  # easy tags unsupported for this format (e.g. WAV): rbxport falls back to the filename


def fetch(track: Track, staging: Path, folder: Path) -> Result:
    reasons = []
    for provider in providers.PROVIDERS:
        try:
            got = provider(track, staging)
        except providers.Miss as miss:
            reasons.append(str(miss))
            continue
        except Exception as e:  # one flaky peer/API call must not kill the whole playlist
            reasons.append(f"{provider.__name__}: {type(e).__name__}: {e}")
            continue
        if got:
            final = unique(folder / f"{safe(track.label)}{got.suffix.lower()}")
            shutil.move(got, final)
            fill_tags(final, track)
            print(f"  ✓ {track.label}  [{provider.__name__}]")
            return Result(track, "downloaded", provider.__name__, final)
    print(f"  ✗ {track.label}: {'; '.join(reasons) or 'no provider for this source'}")
    return Result(track, "missing", reason="; ".join(reasons))


def write_report(folder: Path, results: list[Result]) -> None:
    with open(folder / "autodl-report.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["artist", "title", "status", "provider", "file", "released", "reason", "url"])
        for r in results:
            w.writerow([", ".join(r.track.artists), r.track.title, r.status, r.provider,
                        r.file.name if r.file else "", r.released or "", r.reason, r.track.url])


def note_new_releases(results: list[Result]) -> None:
    """Tag tracks we couldn't get that came out recently: retrying in a few days usually works."""
    today = date.today()
    for r in results:
        if r.status == "missing" and r.released is None:
            r.released = release_date(r.track)
            if r.released and (age := (today - date.fromisoformat(r.released)).days) < NEW_RELEASE:
                retry = date.fromisoformat(r.released) + timedelta(days=NEW_RELEASE)
                r.reason = f"new release ({age} days old), likely shared more widely by {retry}; {r.reason}"


def main() -> None:
    if sys.argv[1:2] == ["new-account"]:
        ap = argparse.ArgumentParser(prog="autodl new-account",
                                     description="Create a Soulseek login and make autodl use it.")
        ap.add_argument("name", nargs="?", help="username (default: autodl-<random>)")
        user = providers.new_account(ap.parse_args(sys.argv[2:]).name)
        print(f"Done: autodl now logs in as {user} (password in Keychain item autodl-soulseek).")
        return
    ap = argparse.ArgumentParser(prog="autodl", description=__doc__,
                                 epilog="Also: autodl new-account [name]  (create a Soulseek login and use it)")
    ap.add_argument("url", help="YouTube Music, SoundCloud or Spotify playlist URL")
    ap.add_argument("--out", type=Path, default=Path.home() / "Music/autodl", help="library root (default ~/Music/autodl)")
    ap.add_argument("--download-only", action="store_true", help="skip Mixed In Key and rbxport")
    ap.add_argument("--no-mik", action="store_true", help="skip Mixed In Key (also skipped when it isn't installed)")
    args = ap.parse_args()

    use_mik = not (args.no_mik or args.download_only) and finish.has_mik()
    if not (args.no_mik or args.download_only or use_mik):
        print(f"note: {finish.MIK_APP} isn't installed, so files go to rbxport without it (rbxport detects keys).")
    if not args.download_only:
        finish.preflight(use_mik)

    name, tracks = tracks_for(args.url)
    folder = args.out / safe(name)
    folder.mkdir(parents=True, exist_ok=True)
    manifest = folder / ".autodl.json"
    done = json.loads(manifest.read_text()) if manifest.exists() else {}
    todo = [t for t in tracks if t.id not in done]
    print(f"{name}: {len(tracks)} tracks, {len(todo)} to fetch → {folder}")

    results = [Result(t, "already", done[t.id]["provider"]) for t in tracks if t.id in done]
    if todo:
        staging = args.out / ".staging"
        slskd = providers.start_slskd(staging)
        try:
            with ThreadPoolExecutor(WORKERS) as pool:
                results += pool.map(lambda t: fetch(t, staging, folder), todo)
        finally:
            providers.stop_slskd(slskd)
            shutil.rmtree(staging, ignore_errors=True)

    new = [r for r in results if r.status == "downloaded"]
    # "finished" = through Mixed In Key (if used) and into rbxport; a --download-only run leaves it False.
    done.update({r.track.id: {"provider": r.provider, "file": r.file.name, "finished": False} for r in new})
    manifest.write_text(json.dumps(done, indent=1))
    note_new_releases(results)
    write_report(folder, results)

    missing = [r for r in results if r.status == "missing"]
    print(f"\n{len(new)} downloaded, {len(missing)} missing (see {folder / 'autodl-report.csv'})")
    pending = [e for e in done.values() if not e["finished"] and (folder / e["file"]).exists()]
    if args.download_only or not pending:
        return
    if use_mik:
        finish.mik([folder / e["file"] for e in pending], folder)
    finish.rbxport_import(folder)
    for e in pending:
        e["finished"] = True
    manifest.write_text(json.dumps(done, indent=1))


if __name__ == "__main__":
    main()
