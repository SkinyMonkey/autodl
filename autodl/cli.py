"""autodl <playlist url>: download exact versions, run Mixed In Key, import into rbxport."""

import argparse
import csv
import json
import re
import shutil
import signal
import sys
import time
from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

import mutagen

from . import finish, providers
from .sources import Track, release_date, tracks_for

WORKERS = 4
NEW_RELEASE = 30  # days: a missing track younger than this is likely just not shared yet
WAIT_POLL = 30  # seconds between checks of the queued downloads at the end of a run
RETRY_AFTER = 120  # seconds before a second pass over missing tracks: Soulseek results vary run to run


@dataclass
class Result:
    track: Track
    status: str  # downloaded | missing | already | waiting
    provider: str = ""
    file: Path | None = None
    reason: str = ""
    parked: dict | None = None  # waiting: the queued Soulseek transfer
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


def place_file(got: Path, track: Track, folder: Path) -> Path:
    final = unique(folder / f"{safe(track.label)}{got.suffix.lower()}")
    shutil.move(got, final)
    fill_tags(final, track)
    return final


def fetch(track: Track, staging: Path, folder: Path) -> Result:
    reasons, waiting = [], None
    for provider in providers.PROVIDERS:
        try:
            got = provider(track, staging)
        except providers.Waiting as w:
            waiting = w
            reasons.append(str(w))
            continue
        except providers.Miss as miss:
            reasons.append(str(miss))
            continue
        except Exception as e:  # one flaky peer/API call must not kill the whole playlist
            reasons.append(f"{provider.__name__}: {type(e).__name__}: {e}")
            continue
        if got:
            if waiting:
                providers.cancel(waiting.parked)
            print(f"  ✓ {track.label}  [{provider.__name__}]")
            kbps = providers.low_quality.pop(got, None)
            note = f"lower quality: {kbps} kbps MP3, no 320 or lossless copy found" if kbps else ""
            return Result(track, "downloaded", provider.__name__, place_file(got, track, folder), note)
    if waiting:
        print(f"  … {track.label}: {waiting}")
        return Result(track, "waiting", "soulseek", reason="; ".join(reasons), parked=waiting.parked)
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
        if r.status in ("missing", "waiting") and r.released is None:
            r.released = release_date(r.track)
            if r.released and (age := (today - date.fromisoformat(r.released)).days) < NEW_RELEASE:
                retry = date.fromisoformat(r.released) + timedelta(days=NEW_RELEASE)
                r.reason = f"new release ({age} days old), likely shared more widely by {retry}; {r.reason}"


class Library:
    """The playlist folder, its manifest, and the finish step (Mixed In Key, rbxport)."""

    def __init__(self, folder: Path, use_mik: bool, download_only: bool):
        self.folder, self.use_mik, self.download_only = folder, use_mik, download_only
        self.manifest = folder / ".autodl.json"
        self.done = json.loads(self.manifest.read_text()) if self.manifest.exists() else {}

    def finish(self, new: list[Result], finish_step: bool = True) -> None:
        # "finished" = through Mixed In Key (if used) and into rbxport; a --download-only run leaves it False.
        self.done.update({r.track.id: {"provider": r.provider, "file": r.file.name, "finished": False} for r in new})
        self.manifest.write_text(json.dumps(self.done, indent=1))
        pending = [e for e in self.done.values() if not e["finished"] and (self.folder / e["file"]).exists()]
        if self.download_only or not finish_step or not pending:
            return
        if self.use_mik:
            finish.mik([self.folder / e["file"] for e in pending], self.folder)
        finish.rbxport_import(self.folder)
        for e in pending:
            e["finished"] = True
        self.manifest.write_text(json.dumps(self.done, indent=1))


def wait_for_queued(results: list[Result], lib: Library, ask: bool) -> None:
    """Tracks whose only copy sits in a slow peer's queue: show where we stand, and if asked,
    keep slskd running and finish each one as it arrives (Ctrl-C stops waiting)."""
    pending = [r for r in results if r.status == "waiting"]

    def collect() -> list[Result]:
        arrived = []
        for a, path in providers.check_parked([r.parked for r in pending]):
            r = next(r for r in pending if r.parked is a)
            pending.remove(r)
            if path:
                r.status, r.file, r.reason = "downloaded", place_file(path, r.track, lib.folder), ""
                print(f"  ✓ {r.track.label}  [soulseek, from {a['user']}'s queue]")
                arrived.append(r)
            else:
                r.status, r.reason = "missing", f"{r.reason}; {a['user']} refused or failed it"
        return arrived

    time.sleep(5)  # refusals ("Too many files") come back within seconds of asking
    lib.finish(collect())
    for user in sorted(providers._full_users):
        took = sum(r.parked["user"] == user for r in pending)
        print(f"note: {user} refused some requests with 'Too many files': it holds {took} of ours, its per-user cap.")
    if not pending:
        return
    print(f"\n{len(pending)} tracks are queued with slow peers:")
    for r in pending:
        where = providers.place(r.parked)
        print(f"  {r.track.label}: {r.parked['user']}, place {where if where is not None else '?'}"
              f" (their queue {r.parked['queue']:,})")
    if not ask:
        return
    print("Keep autodl running until they arrive? [y/N]", flush=True)  # a full line, so the window sees it
    if input().strip().lower() != "y":
        return
    print("Waiting; each track goes through the finish step as it lands. Ctrl-C stops waiting.")
    try:
        while pending:
            time.sleep(WAIT_POLL)
            if arrived := collect():
                lib.finish(arrived)
    except KeyboardInterrupt:
        print(f"\nStopped waiting; {len(pending)} still queued are left for the next run.")


def main() -> None:
    sys.stdout.reconfigure(line_buffering=True)  # live lines for the window reading our output
    signal.signal(signal.SIGINT, signal.default_int_handler)  # Stop works even if a parent ignored SIGINT
    if sys.argv[1:2] == ["ui"]:
        from .ui import main as ui
        return ui()
    if sys.argv[1:2] == ["new-account"]:
        ap = argparse.ArgumentParser(prog="autodl new-account",
                                     description="Create a Soulseek login and make autodl use it.")
        ap.add_argument("name", nargs="?", help="username (default: autodl-<random>)")
        user = providers.new_account(ap.parse_args(sys.argv[2:]).name)
        print(f"Done: autodl now logs in as {user} (password in Keychain item autodl-soulseek).")
        return
    ap = argparse.ArgumentParser(prog="autodl", description=__doc__,
                                 epilog="Also: autodl new-account [name]  (create a Soulseek login and use it), "
                                        "autodl ui  (the window)")
    ap.add_argument("url", help="YouTube Music, SoundCloud or Spotify playlist URL")
    ap.add_argument("--out", type=Path, default=Path.home() / "Music/autodl", help="library root (default ~/Music/autodl)")
    ap.add_argument("--download-only", action="store_true", help="skip Mixed In Key and rbxport")
    ap.add_argument("--no-mik", action="store_true", help="skip Mixed In Key (also skipped when it isn't installed)")
    ap.add_argument("--flac", action="store_true", help="prefer lossless, kept as FLAC; MP3 320 when there's none")
    ap.add_argument("--lower-quality", action="store_true",
                    help="when no MP3 320 or lossless copy exists, take the best lower-bitrate MP3 (noted in the report)")
    ap.add_argument("--ask", action="store_true", help=argparse.SUPPRESS)  # answer prompts on stdin (the window)
    args = ap.parse_args()

    use_mik = not (args.no_mik or args.download_only) and finish.has_mik()
    if not (args.no_mik or args.download_only or use_mik):
        print(f"note: {finish.MIK_APP} isn't installed, so files go to rbxport without it (rbxport detects keys).")
    if not args.download_only:
        finish.preflight(use_mik)

    name, tracks = tracks_for(args.url)
    folder = args.out / safe(name)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".autodl-source").write_text(args.url)  # lets the window re-run this playlist
    providers.PREFER_FLAC = args.flac
    providers.LOWER_QUALITY = args.lower_quality
    lib = Library(folder, use_mik, args.download_only)
    todo = [t for t in tracks if t.id not in lib.done]
    print(f"{name}: {len(tracks)} tracks, {len(todo)} to fetch → {folder}")

    results = [Result(t, "already", lib.done[t.id]["provider"]) for t in tracks if t.id in lib.done]
    staging, slskd, stopped = args.out / ".staging", None, False
    try:
        if todo:
            slskd = providers.start_slskd(staging)
            pool = ThreadPoolExecutor(WORKERS)
            batch = todo
            for second_pass in (False, True):
                futures = [pool.submit(fetch, t, staging, folder) for t in batch]
                try:
                    for f in as_completed(futures):
                        results.append(f.result())
                    missing = [r for r in results if r.status == "missing"]
                    if second_pass or not missing:
                        break
                    print(f"\nSecond try for {len(missing)} missing tracks in {RETRY_AFTER} s "
                          "(Soulseek results vary from one search to the next)…")
                    time.sleep(RETRY_AFTER)
                    results = [r for r in results if r.status != "missing"]
                    batch = [r.track for r in missing]
                except KeyboardInterrupt:  # Stop: keep what's downloaded, drop the rest within seconds
                    stopped = True
                    print("\nStopping: downloaded tracks are kept; Mixed In Key and rbxport run next time.", flush=True)
                    providers.STOP.set()
                    pool.shutdown(cancel_futures=True)
                    results += [f.result() for f in futures if f.done() and not f.cancelled()
                                and f.result() not in results]
                    seen = {r.track.id for r in results}  # stopped mid second pass: keep first-pass misses
                    results += [r for r in (missing if second_pass else []) if r.track.id not in seen]
                    break
            pool.shutdown()
            order = {t.id: i for i, t in enumerate(tracks)}
            results.sort(key=lambda r: order[r.track.id])
        note_new_releases(results)
        write_report(folder, results)
        count = {s: sum(r.status == s for r in results) for s in ("downloaded", "missing", "waiting")}
        print(f"\n{count['downloaded']} downloaded, {count['missing']} missing, {count['waiting']} queued "
              f"with slow peers (see {folder / 'autodl-report.csv'})")
        lib.finish([r for r in results if r.status == "downloaded"], finish_step=not stopped)
        if count["waiting"] and not stopped:
            wait_for_queued(results, lib, args.ask or sys.stdin.isatty())
            write_report(folder, results)
    finally:
        if slskd:
            providers.stop_slskd(slskd)
        shutil.rmtree(staging, ignore_errors=True)
