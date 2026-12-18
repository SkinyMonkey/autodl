"""Download providers: fn(track, staging_dir) -> Path, or None when the provider
doesn't apply. Raise Miss(reason) when it applies but finds nothing acceptable.
Add a provider: write the function and put it in PROVIDERS, in priority order."""

import hashlib
import io
import json
import platform
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from collections import Counter
from pathlib import Path

import imageio_ffmpeg
import mutagen
import yt_dlp
from mutagen.mp3 import MP3, BitrateMode

from .match import accept, base_text, check, first_artist, near, plain, rank
from .sources import Track

HOME = Path.home() / ".local/share/autodl"
# slskd 0.20+ (.NET 8) needs macOS 12. On older macOS (e.g. a 2014 MacBook Pro, Big Sur at most) we
# run 0.19.5, the last on .NET 7: its own folders, so upgrading macOS later switches to the latest.
OLD_MAC = sys.platform == "darwin" and int(platform.mac_ver()[0].split(".")[0] or 99) < 12
SLSKD_OLD = "0.19.5"
SLSKD_OLD_SHA256 = {  # computed from the GitHub downloads (GitHub publishes no digest for 2023 assets)
    "osx-x64": "710b32e3135987a49ecde424fbfe5be764f3153a1c404c86617150e289db7afd",
    "osx-arm64": "a5ef2d5acf66570589c42e00fc9d2eec8a413f173d620a768ba3b0972715107a",
}
SLSKD_DIR = HOME / (f"slskd-{SLSKD_OLD}" if OLD_MAC else "slskd")
SLSKD_BIN = SLSKD_DIR / "slskd"  # downloaded on first run: the latest release, or SLSKD_OLD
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
TRIES = 8  # peers per track
MAX_QUEUE = 500  # peers with a longer upload queue are skipped
PARALLEL = 3  # candidates downloading at once (different peers); the first good one wins
QUEUE_WAIT = 5 * 60  # seconds a peer may keep us queued before we try someone else
STALL = 60  # seconds a started transfer may go without progress
LOSSLESS = (".flac", ".wav", ".aif", ".aiff")
TRACK_CAP = 15 * 60
PREFER_FLAC = False  # set by --flac: lossless first, kept as FLAC; otherwise MP3 320 only
LOWER_QUALITY = False  # set by --lower-quality: no 320/lossless copy -> best lower-bitrate MP3 of the exact track
AUDIO = LOSSLESS + (".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma")
STRIKES = 2  # files a peer failed to deliver before we drop it for the run (Sockseek's rule)

_key = ""
_search_lock = threading.Lock()
_failed_users: set[str] = set()  # ranked last: refused, queued us too long, or failed once
_strikes: dict[str, set[str]] = {}  # user -> files that came back bad or that their client failed
_full_users: set[str] = set()  # answered "Too many files": their per-user queue cap is reached
_last_search = 0.0
low_quality: dict[Path, int] = {}  # downloaded file -> its kbps, when LOWER_QUALITY had to step down
STOP = threading.Event()  # set when the user stops the run: searches and downloads give up


class Miss(Exception):
    """The provider applies to this track but found nothing exact."""


class Waiting(Miss):
    """Nothing arrived yet, but a slow peer holds one copy in its queue (`parked`)."""

    def __init__(self, reason: str, parked: dict):
        super().__init__(reason)
        self.parked = parked


# --- Keychain ---------------------------------------------------------------

def keychain(service: str) -> tuple[str, str] | None:
    """(account, password) stored under `service`, or None."""
    r = subprocess.run(["security", "find-generic-password", "-s", service, "-w"], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    attrs = subprocess.run(["security", "find-generic-password", "-s", service], capture_output=True, text=True).stdout
    m = re.search(r'"acct"<blob>="(.*)"', attrs)
    return (m.group(1) if m else ""), r.stdout.rstrip("\n")


def store_keychain(service: str, account: str, password: str) -> None:
    """Through `security -i` stdin, so the password never shows in argv / ps."""
    def q(v: str) -> str:
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    cmd = f"add-generic-password -U -s {q(service)} -a {q(account)} -w {q(password)}\n"
    subprocess.run(["security", "-i"], input=cmd, text=True, capture_output=True, check=True)


def delete_keychain(service: str) -> None:
    subprocess.run(["security", "delete-generic-password", "-s", service], capture_output=True)


def new_account(name: str | None) -> str:
    """Make a Soulseek login and switch autodl to it. Soulseek registers a new name on its
    first login, so a successful slskd login proves the account works. The previous login
    stays in Keychain as `autodl-soulseek-previous`; on failure it stays in use."""
    user = name or f"autodl-{secrets.token_hex(3)}"
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,30}", user):
        raise SystemExit("Pick a name of 3-30 letters, digits, '.', '_' or '-'.")
    old = keychain("autodl-soulseek")
    delete_keychain("autodl-soulseek")
    store_keychain("autodl-soulseek", user, secrets.token_urlsafe(18))
    print(f"Logging in to Soulseek as {user}…")
    try:
        stop_slskd(start_slskd(Path(tempfile.mkdtemp(prefix="autodl-"))))
    except SystemExit as e:
        delete_keychain("autodl-soulseek")
        if old:
            store_keychain("autodl-soulseek", *old)
        raise SystemExit(f"Couldn't log in as {user}, so the previous account stays in use. Reason: {e}") from None
    if old:
        store_keychain("autodl-soulseek-previous", *old)
    return user


# --- slskd ------------------------------------------------------------------

def _api(method: str, path: str, body=None):
    req = urllib.request.Request(
        SLSKD + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 **({} if not _key else {"Authorization": f"Bearer {_key}"} if OLD_MAC else {"X-API-Key": _key})},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    return json.loads(data) if data else None


SLSKD_LATEST = "https://api.github.com/repos/slskd/slskd/releases/latest"


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "autodl", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def install_slskd() -> None:
    """Fetch the latest slskd release for this Mac (SLSKD_OLD before macOS 12) into SLSKD_DIR;
    refuse it unless it matches the SHA-256 GitHub publishes (or ours, for SLSKD_OLD).
    ponytail: a future slskd that changes its v0 API or env vars would break us; pin again if so."""
    arch = {"arm64": "osx-arm64", "x86_64": "osx-x64"}.get(platform.machine()) if sys.platform == "darwin" else None
    if not arch:
        raise SystemExit(f"slskd not found at {SLSKD_BIN}: unzip your platform's build from "
                         "https://github.com/slskd/slskd/releases there.")
    if OLD_MAC:
        tag, digest = SLSKD_OLD, SLSKD_OLD_SHA256[arch]
        url = f"https://github.com/slskd/slskd/releases/download/{tag}/slskd-{tag}-{arch}.zip"
    else:
        try:
            release = fetch_json(SLSKD_LATEST)
        except OSError as e:
            raise SystemExit(f"Couldn't reach GitHub to download slskd: {e}") from None
        asset = next((a for a in release["assets"] if a["name"].endswith(f"-{arch}.zip")), None)
        tag, digest = release["tag_name"], ((asset or {}).get("digest") or "").removeprefix("sha256:")
        if len(digest) != 64:
            raise SystemExit(f"slskd {tag} has no checksummed {arch} build; not installing it.")
        url = asset["browser_download_url"]
    print(f"Installing slskd {tag} into {SLSKD_DIR}…", flush=True)
    with urllib.request.urlopen(url, timeout=300) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit("The slskd download doesn't match its published checksum; not installing it.")
    SLSKD_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extractall(SLSKD_DIR)
    SLSKD_BIN.chmod(0o755)
    if subprocess.run(["codesign", "-v", str(SLSKD_BIN)], capture_output=True).returncode:
        # SLSKD_OLD's arm64 build is unsigned, and Apple Silicon only runs signed code: sign it ad hoc.
        subprocess.run(["codesign", "--force", "-s", "-", str(SLSKD_BIN)], check=True, capture_output=True)


def start_slskd(staging: Path) -> subprocess.Popen:
    """Start slskd logged in with the Keychain's `autodl-soulseek` account. Caller stops it."""
    global _key
    creds = keychain("autodl-soulseek")
    if not creds or not creds[0] or not creds[1]:
        raise SystemExit("No Soulseek username/password in Keychain. Run: "
                         "security add-generic-password -U -s autodl-soulseek -a <username> -w")
    if not SLSKD_BIN.exists():
        install_slskd()
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", 5030)) == 0:
            raise SystemExit("Something already listens on 127.0.0.1:5030 (another slskd?); stop it first.")
    _key = secrets.token_urlsafe(32)  # fresh per run, never written anywhere
    web_password = _key
    SHARED.mkdir(exist_ok=True)
    (staging / ".incomplete").mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "SLSKD_SLSK_USERNAME": creds[0],
        "SLSKD_SLSK_PASSWORD": creds[1],
        # SLSKD_OLD has neither: it listens on all interfaces, behind a per-run web password.
        **({"SLSKD_USERNAME": "autodl", "SLSKD_PASSWORD": web_password} if OLD_MAC else
           {"SLSKD_API_KEY": _key, "SLSKD_HTTP_IP_ADDRESS": "127.0.0.1"}),
        "SLSKD_NO_HTTPS": "true",
        "SLSKD_DOWNLOADS_DIR": str(staging),
        "SLSKD_INCOMPLETE_DIR": str(staging / ".incomplete"),
        "SLSKD_SHARED_DIR": str(SHARED),
        "SLSKD_NO_VERSION_CHECK": "true",
        "SLSKD_NO_LOGO": "true",
    }
    log = open(HOME / "slskd.log", "a")
    data_dir = HOME / f"{SLSKD_DIR.name}-data"
    proc = subprocess.Popen([str(SLSKD_BIN), "--app-dir", str(data_dir)], env=env, stdout=log, stderr=log)
    if OLD_MAC:
        _key = ""  # replaced by a session token once the web API is up
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise SystemExit(f"slskd exited ({proc.returncode}); see {HOME / 'slskd.log'}")
        try:
            if OLD_MAC and not _key:
                _key = _api("POST", "/session", {"username": "autodl", "password": web_password})["token"]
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
    if STOP.is_set():
        raise Miss("stopped")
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


def dropped(user: str) -> bool:
    return len(_strikes.get(user, ())) >= STRIKES


def _strike(c: dict) -> None:
    """One bad file can be a stale share; the same peer failing a second file is the peer."""
    _failed_users.add(c["user"])
    _strikes.setdefault(c["user"], set()).add(c["file"]["filename"])


def pick(ranked: list[dict]) -> tuple[list[dict], list[dict]]:
    """Best copy per peer, split into peers that can deliver now and peers whose upload queue
    is too long for that (DJ pools queue 5,000-70,000 requests; flooding them earns
    "Too many files"). Peers dropped after repeated failures are left out."""
    picked, huge, seen = [], [], set()
    for c in ranked:
        if c["user"] not in seen and not dropped(c["user"]):
            seen.add(c["user"])
            (huge if c["queue"] > MAX_QUEUE else picked).append(c)
    return picked, huge


def _transfers() -> dict:
    """Latest download transfer per (user, remote filename)."""
    out = {}
    for user in _api("GET", "/transfers/downloads"):
        for d in user.get("directories", []):
            for t in d["files"]:
                key = (user["username"], t["filename"])
                if key not in out or t["requestedAt"] > out[key]["requestedAt"]:
                    out[key] = t
    return out


def _cancel(c: dict) -> None:
    if c.get("t"):
        try:
            _api("DELETE", f"/transfers/downloads/{urllib.parse.quote(c['user'], safe='')}/{c['t']['id']}?remove=true")
        except OSError:
            pass  # already gone


def _start(c: dict, staging: Path) -> dict | None:
    """Ask the peer for the file, into its own staging folder. None if slskd refused the request."""
    dest = f"t-{secrets.token_hex(6)}"
    try:
        if OLD_MAC:  # no per-download folder: the file lands in staging/<remote folder>/<file>
            # ponytail: two peers' copies with the same folder and file name can swap; finish() still checks it.
            _api("POST", f"/transfers/downloads/{urllib.parse.quote(c['user'], safe='')}",
                 [{"filename": c["file"]["filename"], "size": c["file"]["size"]}])
            dest = Path(*[p.replace("\0", "_") for p in re.split(r"[\\/]", c["file"]["filename"])][-2:])
        else:
            _api("POST", "/transfers/downloads/batches", {
                "username": c["user"],
                "files": [{"filename": c["file"]["filename"], "size": c["file"]["size"]}],
                "options": {"destination": dest},
            })
    except OSError:
        _failed_users.add(c["user"])
        return None
    now = time.monotonic()
    return {**c, "dest": staging / dest, "since": now, "moved": now, "bytes": 0, "t": None}


def _ended(a: dict, t: dict, finish) -> Path | None:
    """A transfer completed one way or another: the checked file, or None (and note why)."""
    exc = t.get("exception") or ""
    if "Too many" in exc:
        _full_users.add(a["user"])
    dest = a["dest"]  # a folder of its own, or (OLD_MAC) the file itself
    got = ([dest] if dest.is_file() else [p for p in dest.rglob("*") if p.is_file()]) if "Succeeded" in t["state"] else []
    path = finish(got[0], a) if got else None
    if path:
        return path
    if got or "failed by remote" in exc:  # bad file, or the peer's client can't send what it lists
        _strike(a)
    else:  # refused or connection dropped: says little about the peer
        _failed_users.add(a["user"])
    return None


def _download_first(candidates: list[dict], staging: Path, finish, parked: list | None = None) -> Path | None:
    """Download up to PARALLEL candidates at once, best first, each into its own folder.
    The first that completes and passes `finish(path, candidate)` wins; the rest are
    cancelled. A started transfer may stall STALL. A peer that keeps us queued past
    QUEUE_WAIT stops counting against PARALLEL but stays queued in case it starts; if
    nothing wins, the best of those is handed back in `parked` (when given) instead of cancelled."""
    waiting, active, started = list(candidates[:TRIES]), [], time.monotonic()

    def running():
        return [a for a in active if not a.get("parked")]

    while (waiting or running()) and time.monotonic() - started < TRACK_CAP and not STOP.is_set():
        busy = {a["user"] for a in active}
        # A peer that just refused or failed (e.g. "Too many files") goes behind everyone else.
        waiting = sorted((c for c in waiting if not dropped(c["user"])), key=lambda c: c["user"] in _failed_users)
        for c in [c for c in waiting if c["user"] not in busy][:PARALLEL - len(running())]:
            waiting.remove(c)
            busy.add(c["user"])
            if a := _start(c, staging):
                active.append(a)
        time.sleep(2)
        transfers, now = _transfers(), time.monotonic()
        for a in list(active):
            t = a["t"] = transfers.get((a["user"], a["file"]["filename"])) or a["t"]
            state = t["state"] if t else ""
            if "Completed" in state:
                active.remove(a)
                if path := _ended(a, t, finish):
                    for other in active:
                        _cancel(other)
                    return path
                continue
            if t and t["bytesTransferred"] > a["bytes"]:
                a["bytes"], a["moved"] = t["bytesTransferred"], now
            if a["bytes"] and now - a["moved"] > STALL:
                active.remove(a)
                _cancel(a)
                _failed_users.add(a["user"])
            elif not a["bytes"] and not a.get("parked") and now - a["since"] > QUEUE_WAIT:
                a["parked"] = True
                _failed_users.add(a["user"])
    keep = [a for a in active if a.get("parked") and not a["bytes"]][:1] if parked is not None and not STOP.is_set() else []
    for a in active:
        if a not in keep:
            _cancel(a)
    if parked is not None:
        parked += keep
    return None


def check_parked(items: list[dict]) -> list[tuple[dict, Path | None]]:
    """Refresh parked transfers; return the ones that ended, with the checked file or None."""
    transfers, ended = _transfers(), []
    for a in items:
        t = a["t"] = transfers.get((a["user"], a["file"]["filename"])) or a["t"]
        if t and "Completed" in t["state"]:
            ended.append((a, _ended(a, t, a["finish"])))
    return ended


def place(a: dict) -> int | None:
    """Our place in the peer's upload queue, freshly asked (None if it won't say)."""
    try:
        r = _api("GET", f"/transfers/downloads/{urllib.parse.quote(a['user'], safe='')}/{a['t']['id']}/position")
    except (OSError, TypeError, KeyError):
        return None
    return r if isinstance(r, int) else (r or {}).get("placeInQueue")


cancel = _cancel


def is_320_cbr(path: Path) -> bool:
    info = MP3(path).info
    return info.bitrate == 320000 and info.bitrate_mode != BitrateMode.VBR


def _convert(src: Path, suffix: str, codec: list[str]) -> Path | None:
    """ffmpeg (bundled by imageio-ffmpeg) src -> src.<suffix>, keeping tags and cover art when it copies."""
    out = src.with_suffix(suffix)
    for cover in (["-map", "0:v?", "-c:v", "copy"], []):  # retry without cover art if it won't embed
        cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-loglevel", "error", "-y", "-i", str(src),
               "-map", "0:a", *cover, "-map_metadata", "0", *codec, str(out)]
        if subprocess.run(cmd, capture_output=True).returncode == 0:
            src.unlink()
            return out
    return None


def to_mp3_320(src: Path) -> Path | None:
    return _convert(src, ".mp3", ["-id3v2_version", "3", "-c:a", "libmp3lame", "-b:a", "320k"])


def to_flac(src: Path) -> Path | None:
    """WAV/AIFF -> FLAC (same audio, smaller, proper tags); a FLAC is kept as it is."""
    return src if src.suffix.lower() == ".flac" else _convert(src, ".flac", ["-c:a", "flac"])


def search_query(artists: list[str], title: str, accents: bool = False) -> str:
    """'artist title' as Soulseek peers match it best (search-only tests, Nov 2026):
    first artist only, no version/feat words (they cut results to 0 while the exact
    file was there), punctuation -> space, no 1-letter words ("can't" -> "can"),
    lowercase, accents stripped unless asked, server-banned words wildcarded."""
    q = f"{first_artist(artists)} {base_text(title)}".lower()
    if not accents:
        q = plain(q)
    words = [w for w in re.sub(r"[^\w\s]|_", " ", q).split() if len(w) > 1]
    for banned in BANNED:
        if all(b in words for b in banned):
            words = ["*" + w[1:] if w == banned[0] else w for w in words]
    return " ".join(words)


def soulseek(track: Track, staging: Path) -> Path | None:
    # Plain, then with accents, then other artists, then the title alone: each only if the
    # previous found nothing exact (Sockseek's fallback order). The artist check still applies.
    others = [search_query([a], track.title) for a in track.artists[1:3]]
    title_only = search_query([""], track.title)
    queries = [search_query(track.artists, track.title), search_query(track.artists, track.title, accents=True),
               *others, *([title_only] if len(title_only.split()) >= 2 else [])]
    queries = [q for q in dict.fromkeys(queries) if q]
    if not queries:
        raise Miss("Soulseek: nothing to search for")
    candidates, lower, near_misses, files, why = [], [], {}, 0, {}
    for query in queries:  # stop at the first query that finds an exact match
        responses = _search(query)
        for r in responses:
            for f in r["files"]:
                files += 1
                name = re.split(r"[\\/]", f["filename"])[-1]
                ext = os.path.splitext(name.lower())[1]
                if ext not in AUDIO:
                    continue  # cover art, .nfo, .cue...
                lossless = ext in LOSSLESS  # kept as FLAC with --flac, else converted to MP3 320
                parsed, reason = check(track.artists, track.title, track.duration, f["filename"], f.get("length"))
                c = parsed and {"user": r["username"], "file": f, "length": parsed.length,
                                "lossless": lossless, "free": r["hasFreeUploadSlot"],
                                "speed": r["uploadSpeed"], "queue": r["queueLength"],
                                "failed": r["username"] in _failed_users,
                                "bitrate": 320 if lossless else f.get("bitRate"), "secs": f.get("length")}
                if parsed and (lossless or (ext == ".mp3" and f.get("bitRate") in (None, 320))):
                    candidates.append(c)
                    continue
                if parsed:
                    reason = f"right track at {f['bitRate']} kbps" if ext == ".mp3" else f"right track as {ext}"
                    if ext == ".mp3":
                        lower.append(c)
                elif near(track.artists, track.title, track.duration, f["filename"], f.get("length")):
                    near_misses[name] = f.get("length")
                why[(r["username"], f["filename"])] = reason
        if candidates:
            break
    queries = queries[:queries.index(query) + 1]  # for the report: what was actually searched
    low = not candidates and LOWER_QUALITY and bool(lower)
    if low:  # best bitrate first, then the usual order
        candidates = sorted(rank(lower), key=lambda c: -c["bitrate"])
    if not candidates:
        counts = Counter(why.values()).most_common(4)
        rejected = "; rejected: " + ", ".join(f"{n}× {w}" for w, n in counts) if counts else ""
        hint = "; near: " + " | ".join(f"{n} ({s}s)" for n, s in list(near_misses.items())[:3]) if near_misses else ""
        raise Miss(f"Soulseek: no exact MP3 320 or lossless match in {files} files for '{' / '.join(queries)}'{rejected}{hint}")
    bad = Counter()  # files that arrived but failed the re-check, by reason

    def finish(path: Path, c: dict) -> Path | None:
        if c["lossless"]:
            path = (to_flac if PREFER_FLAC else to_mp3_320)(path)
        # Re-check with what the file really is: peers often report no bitrate/length.
        # ponytail: an upsampled fake FLAC passes; a spectral check is the upgrade path.
        audio = mutagen.File(path) if path else None
        real = path and audio and (path.suffix == ".flac" or (low and isinstance(audio, MP3)) or is_320_cbr(path))
        if real and accept(track.artists, track.title, track.duration, c["file"]["filename"], audio.info.length):
            if low:
                low_quality[path] = audio.info.bitrate // 1000
            return path
        bad["not a real 320 CBR" if path and audio and not real else "wrong length" if real else "unreadable"] += 1
        if path:
            path.unlink()
        return None

    picked, huge = pick(rank(candidates, prefer_lossless=PREFER_FLAC))
    parked = []
    got = _download_first(picked, staging, finish, parked)
    if got:
        return got
    if STOP.is_set():
        raise Miss("stopped")
    if not parked:  # leave one request in the shortest long queue that still takes ours
        slow = sorted((c for c in huge if c["user"] not in _full_users), key=lambda c: c["queue"])
        parked = [a for a in map(lambda c: _start(c, staging), slow[:1]) if a]
    if parked:
        a = {**parked[0], "finish": finish}
        raise Waiting(f"Soulseek: queued with {a['user']} (upload queue {a['queue']:,})", a)
    if huge and not picked:
        queues = ", ".join(f"{c['user']} {c['queue']:,}" for c in huge)
        raise Miss(f"Soulseek: {len(candidates)} exact matches, all with peers whose queue is too long or full ({queues}); retry another day")
    files_bad = ", ".join(f"{n} {w}" for w, n in bad.items())
    raise Miss(f"Soulseek: {len(candidates)} exact matches, none downloaded: tried {min(len(picked), TRIES)} peers, "
               f"{files_bad or 'no file arrived'} (the others refused, failed or stalled)")


# --- SoundCloud -------------------------------------------------------------

def soundcloud_original(track: Track, staging: Path) -> Path | None:
    """The uploader's original file, when they enabled downloads. Never a stream rip."""
    if track.source != "soundcloud":
        return None
    if not keychain("autodl-soundcloud"):
        raise Miss("SoundCloud: no oauth token in Keychain (autodl-soundcloud), original not tried")
    out = staging / f"sc-{secrets.token_hex(6)}"
    # In-process, so the token never shows in `ps` and it works inside the app bundle.
    opts = {"format": "download", "username": "oauth", "password": keychain("autodl-soundcloud")[1],
            "outtmpl": str(out / "%(title)s.%(ext)s"), "quiet": True, "no_warnings": True, "noprogress": True}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info(track.url, download=True)
    except yt_dlp.utils.DownloadError:
        shutil.rmtree(out, ignore_errors=True)
        raise Miss("SoundCloud: uploader did not enable downloads") from None
    files = [p for p in out.rglob("*") if p.is_file()]
    if not files:
        raise Miss("SoundCloud: uploader did not enable downloads")
    return files[0]


PROVIDERS = [soulseek, soundcloud_original]
