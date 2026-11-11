"""Download providers: fn(track, staging_dir) -> Path, or None when the provider
doesn't apply. Raise Miss(reason) when it applies but finds nothing acceptable.
Add a provider: write the function and put it in PROVIDERS, in priority order."""

import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

from mutagen.mp3 import MP3, BitrateMode

from .match import FEAT, accept, first_artist, near, rank
from .sources import Track

HOME = Path.home() / ".local/share/autodl"
SLSKD_BIN = HOME / "slskd/slskd"
SLSKD = "http://127.0.0.1:5030/api/v0"
SHARED = Path.home() / "Soulseek Downloads"  # what the account shares; peers often ban non-sharers
SEARCH_SPACING = 8.0  # seconds; the server limit is ~34 searches / 220 s (6.5 s), and at 6.5 s results dried up
# Searches containing all words of one of these return nothing (server-side filter);
# Sockseek's list. The first word gets a "*" wildcard instead: "wayne" -> "*ayne".
BANNED = [
    ["depeche", "mode"], ["beatles"], ["prince", "revolutions"], ["michael", "jackson"], ["coexist"],
    ["bob", "dylan"], ["enter", "shikari"], ["village", "people"], ["lenny", "kravitz"], ["beyonce"],
    ["beyoncé"], ["lady", "gaga"], ["jay", "z"], ["kanye", "west"], ["rihanna"], ["adele"],
    ["kendrick", "lamar"], ["romance", "bad"], ["born", "this", "way"], ["weeknd"], ["broken", "hearted"],
    ["highway", "61", "revisited"], ["west", "gold", "digger"], ["west", "good", "life"], ["hold", "my", "hand"],
    ["ymca"], ["navy", "in", "the"], ["macho"], ["west", "go"], ["hot", "cop"], ["phone", "sex", "over", "the"],
    ["minaj"], ["government", "hooker"], ["wayne", "lil"], ["mood", "4", "eva"], ["ghosts", "again"], ["purple", "rain"],
]
TRIES = 5  # candidates per track
LOSSLESS = (".flac", ".wav", ".aif", ".aiff")
STALL = 90  # seconds without progress before giving up on a peer
TRACK_CAP = 15 * 60

_key = ""
_search_lock = threading.Lock()
_failed_users: set[str] = set()
_last_search = 0.0


class Miss(Exception):
    """The provider applies to this track but found nothing exact."""


# --- Keychain ---------------------------------------------------------------

def keychain(service: str) -> tuple[str, str] | None:
    """(account, password) stored under `service`, or None."""
    r = subprocess.run(["security", "find-generic-password", "-s", service, "-w"], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    attrs = subprocess.run(["security", "find-generic-password", "-s", service], capture_output=True, text=True).stdout
    m = re.search(r'"acct"<blob>="(.*)"', attrs)
    return (m.group(1) if m else ""), r.stdout.rstrip("\n")


# --- slskd ------------------------------------------------------------------

def _api(method: str, path: str, body=None):
    req = urllib.request.Request(
        SLSKD + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"X-API-Key": _key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    return json.loads(data) if data else None


def start_slskd(staging: Path) -> subprocess.Popen:
    """Start slskd logged in with the Keychain's `autodl-soulseek` account. Caller stops it."""
    global _key
    creds = keychain("autodl-soulseek")
    if not creds or not creds[0] or not creds[1]:
        raise SystemExit("No Soulseek username/password in Keychain. Run: "
                         "security add-generic-password -U -s autodl-soulseek -a <username> -w")
    if not SLSKD_BIN.exists():
        raise SystemExit(f"slskd not found at {SLSKD_BIN} (download slskd-*-osx-arm64.zip and unzip it there).")
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", 5030)) == 0:
            raise SystemExit("Something already listens on 127.0.0.1:5030 (another slskd?); stop it first.")
    _key = secrets.token_urlsafe(32)  # fresh per run, never written anywhere
    (staging / ".incomplete").mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "SLSKD_SLSK_USERNAME": creds[0],
        "SLSKD_SLSK_PASSWORD": creds[1],
        "SLSKD_API_KEY": _key,
        "SLSKD_HTTP_IP_ADDRESS": "127.0.0.1",
        "SLSKD_NO_HTTPS": "true",
        "SLSKD_DOWNLOADS_DIR": str(staging),
        "SLSKD_INCOMPLETE_DIR": str(staging / ".incomplete"),
        "SLSKD_SHARED_DIR": str(SHARED),
        "SLSKD_NO_VERSION_CHECK": "true",
        "SLSKD_NO_LOGO": "true",
    }
    log = open(HOME / "slskd.log", "a")
    proc = subprocess.Popen([str(SLSKD_BIN), "--app-dir", str(HOME / "slskd-data")], env=env, stdout=log, stderr=log)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise SystemExit(f"slskd exited ({proc.returncode}); see {HOME / 'slskd.log'}")
        try:
            if _api("GET", "/server").get("isLoggedIn"):
                return proc
        except OSError:
            pass
        time.sleep(1)
    proc.terminate()
    raise SystemExit(f"slskd did not log in to Soulseek within 90 s; see {HOME / 'slskd.log'}")


def stop_slskd(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(20)
    except subprocess.TimeoutExpired:
        proc.kill()


def _search(text: str) -> list[dict]:
    global _last_search
    with _search_lock:  # ponytail: one global throttle; per-account limits if we ever run several
        time.sleep(max(0.0, _last_search + SEARCH_SPACING - time.monotonic()))
        search = _api("POST", "/searches", {"searchText": text, "searchTimeout": 15000, "fileLimit": 5000})
        _last_search = time.monotonic()
    sid = search["id"]
    for _ in range(60):
        if "Completed" in _api("GET", f"/searches/{sid}")["state"]:
            break
        time.sleep(1)
    responses = _api("GET", f"/searches/{sid}/responses")
    _api("DELETE", f"/searches/{sid}")
    return responses


def _download(user: str, file: dict, staging: Path) -> Path | None:
    """Fetch one remote file into its own folder under staging; None if the peer fails."""
    dest = f"t-{secrets.token_hex(6)}"
    _api("POST", "/transfers/downloads/batches", {
        "username": user,
        "files": [{"filename": file["filename"], "size": file["size"]}],
        "options": {"destination": dest},
    })
    quoted = urllib.parse.quote(user, safe="")
    started = last_move = time.monotonic()
    seen, t = -1, None
    while time.monotonic() - started < TRACK_CAP:
        time.sleep(2)
        transfers = [
            t for d in _api("GET", f"/transfers/downloads/{quoted}").get("directories", [])
            for t in d["files"] if t["filename"] == file["filename"]
        ]
        if not transfers:
            continue
        t = max(transfers, key=lambda t: t["requestedAt"])
        if "Completed" in t["state"]:
            if "Succeeded" not in t["state"]:
                return None
            got = [p for p in (staging / dest).rglob("*") if p.is_file()]
            return got[0] if got else None
        if t["bytesTransferred"] != seen:
            seen, last_move = t["bytesTransferred"], time.monotonic()
        elif time.monotonic() - last_move > STALL:
            break
    if t:
        _api("DELETE", f"/transfers/downloads/{quoted}/{t['id']}?remove=true")
    return None


def is_320_cbr(path: Path) -> bool:
    info = MP3(path).info
    return info.bitrate == 320000 and info.bitrate_mode != BitrateMode.VBR


def to_mp3_320(src: Path) -> Path | None:
    """Lossless download -> 320 CBR MP3 next to it, keeping tags (and cover art when it copies)."""
    out = src.with_suffix(".mp3")
    for cover in (["-map", "0:v?", "-c:v", "copy"], []):  # retry without cover art if it won't embed
        cmd = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src), "-map", "0:a", *cover,
               "-map_metadata", "0", "-id3v2_version", "3", "-c:a", "libmp3lame", "-b:a", "320k", str(out)]
        if subprocess.run(cmd, capture_output=True).returncode == 0:
            src.unlink()
            return out
    return None


def search_query(artists: list[str], title: str, accents: bool = False) -> str:
    """'artist title' as Soulseek peers match it best (search-only tests, Nov 2026):
    first artist only, no version/feat words (they cut results to 0 while the exact
    file was there), punctuation -> space, no 1-letter words ("can't" -> "can"),
    lowercase, accents stripped unless asked, server-banned words wildcarded."""
    base = FEAT.sub("", re.sub(r"[(\[].*?[)\]]", " ", title))
    q = f"{first_artist(artists)} {base}".lower()
    if not accents:
        q = "".join(c for c in unicodedata.normalize("NFKD", q) if not unicodedata.combining(c))
    words = [w for w in re.sub(r"[^\w\s]|_", " ", q).split() if len(w) > 1]
    for banned in BANNED:
        if all(b in words for b in banned):
            words = ["*" + w[1:] if w == banned[0] else w for w in words]
    return " ".join(words)


def soulseek(track: Track, staging: Path) -> Path | None:
    queries = list(dict.fromkeys(search_query(track.artists, track.title, accents) for accents in (False, True)))
    candidates, near_misses, files = [], {}, 0
    for query in queries:  # with accents only when the plain spelling found nothing exact
        responses = _search(query)
        for r in responses:
            for f in r["files"]:
                files += 1
                name = re.split(r"[\\/]", f["filename"])[-1]
                lossless = name.lower().endswith(LOSSLESS)  # converted to MP3 320 after download
                if not (lossless or (name.lower().endswith(".mp3") and f.get("bitRate") in (None, 320))):
                    continue
                parsed = accept(track.artists, track.title, track.duration, f["filename"], f.get("length"))
                if parsed:
                    candidates.append({"user": r["username"], "file": f, "length": parsed.length,
                                       "lossless": lossless, "free": r["hasFreeUploadSlot"],
                                       "speed": r["uploadSpeed"], "queue": r["queueLength"],
                                       "failed": r["username"] in _failed_users,
                                       "bitrate": 320 if lossless else f.get("bitRate"), "secs": f.get("length")})
                elif near(track.artists, track.title, track.duration, f["filename"], f.get("length")):
                    near_misses[name] = f.get("length")
        if candidates:
            break
    if not candidates:
        hint = "; near: " + " | ".join(f"{n} ({s}s)" for n, s in list(near_misses.items())[:3]) if near_misses else ""
        raise Miss(f"Soulseek: no exact MP3 320 or lossless match in {files} files for '{' / '.join(queries)}'{hint}")
    for c in rank(candidates)[:TRIES]:
        path = _download(c["user"], c["file"], staging)
        if path and c["lossless"]:
            path = to_mp3_320(path)
        # Re-check with what the file really is: peers often report no bitrate/length.
        if path and is_320_cbr(path) and accept(track.artists, track.title, track.duration,
                                                c["file"]["filename"], MP3(path).info.length):
            return path
        if path:
            path.unlink()
        _failed_users.add(c["user"])  # ranked last for the rest of the run
    raise Miss(f"Soulseek: {len(candidates)} exact matches, none downloaded as a real 320 CBR of the right length")


# --- SoundCloud -------------------------------------------------------------

def soundcloud_original(track: Track, staging: Path) -> Path | None:
    """The uploader's original file, when they enabled downloads. Never a stream rip."""
    if track.source != "soundcloud":
        return None
    if not keychain("autodl-soundcloud"):
        raise Miss("SoundCloud: no oauth token in Keychain (autodl-soundcloud), original not tried")
    out = staging / f"sc-{secrets.token_hex(6)}"
    # The token reaches yt-dlp through --netrc-cmd so it never shows in `ps`.
    netrc = ("printf 'machine soundcloud login oauth password %s\\n' "
             "\"$(security find-generic-password -s autodl-soundcloud -w)\"")
    r = subprocess.run(
        [sys.executable, "-m", "yt_dlp", "-f", "download", "--netrc-cmd", netrc, "--no-warnings", "--no-progress",
         "-o", str(out / "%(title)s.%(ext)s"), "--print", "after_move:filepath", track.url],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        shutil.rmtree(out, ignore_errors=True)
        raise Miss("SoundCloud: uploader did not enable downloads")
    return Path(r.stdout.strip().splitlines()[-1])


PROVIDERS = [soulseek, soundcloud_original]
