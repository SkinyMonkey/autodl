"""After download: Mixed In Key, then rbxport. Reads the user's settings, never changes them."""

import json
import os
import platform
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

MIK_APP = "Mixed In Key 10"
AUDIO = {".mp3", ".wav", ".aif", ".aiff", ".flac", ".m4a"}
SETTLE = 10  # seconds with no further writes before the batch counts as done
RBX = 'application id "com.rbxport.app"'
RBX_LATEST = "https://download.rbxport.com/latest.json"  # rbxport's own update feed
RBX_TEAM = "RN8HK4Z5LW"  # rbxport's Apple Developer ID team (Christopher Le)


def osa(script: str) -> str:
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"rbxport: {r.stderr.strip()}")
    return r.stdout.strip()


def setting(name: str) -> str:
    return osa(f'tell {RBX} to get value of setting "{name}"')


def has_mik() -> bool:
    return subprocess.run(["open", "-Ra", MIK_APP], capture_output=True).returncode == 0


def rbxport_path() -> Path | None:
    r = subprocess.run(["osascript", "-e", f"POSIX path of (path to {RBX})"], capture_output=True, text=True)
    return Path(r.stdout.strip()) if r.returncode == 0 else None


def _get(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "autodl"})  # the site refuses Python's default
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def install_rbxport() -> Path:
    """Download the latest rbxport from its update feed into /Applications (~/Applications when
    that isn't writable). Installed only if Apple confirms it is notarized and signed by rbxport's
    developer."""
    key = {"arm64": "darwin-aarch64", "x86_64": "darwin-x86_64"}[platform.machine()]
    try:
        latest = json.loads(_get(RBX_LATEST))
    except OSError as e:
        raise SystemExit(f"rbxport isn't installed and its download site can't be reached: {e}") from None
    print(f"rbxport isn't installed: downloading rbxport {latest['version']}…", flush=True)
    tmp = Path(tempfile.mkdtemp(prefix="autodl-rbxport-"))
    (tmp / "rbxport.tar.gz").write_bytes(_get(latest["platforms"][key]["url"], timeout=300))
    subprocess.run(["tar", "-xzf", str(tmp / "rbxport.tar.gz"), "-C", str(tmp)], check=True)
    app = tmp / "rbxport.app"
    signed = subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], capture_output=True)
    team = subprocess.run(["codesign", "-dv", str(app)], capture_output=True, text=True).stderr
    notarized = subprocess.run(["spctl", "--assess", "--type", "exec", str(app)], capture_output=True)
    if signed.returncode or f"TeamIdentifier={RBX_TEAM}" not in team or notarized.returncode:
        raise SystemExit("The rbxport download isn't signed by rbxport's developer and notarized by Apple; "
                         "not installing it. Get it from https://rbxport.com instead.")
    dest = Path("/Applications")
    if not os.access(dest, os.W_OK):
        dest = Path.home() / "Applications"
        dest.mkdir(exist_ok=True)
    subprocess.run(["ditto", str(app), str(dest / "rbxport.app")], check=True)
    subprocess.run(["rm", "-rf", str(tmp)])
    print(f"Installed rbxport {latest['version']} in {dest}.", flush=True)
    return dest / "rbxport.app"


def preflight(use_mik: bool) -> None:
    """Stop before downloading anything if rbxport can't take the import afterwards."""
    app = rbxport_path() or install_rbxport()
    if 'code="RbxpImpt"' not in (app / "Contents/Resources/rbxport.sdef").read_text():
        raise SystemExit(f"{app} is too old for autodl (no `import` command): update it to 1.11.0 or later "
                         "(rbxport › Check for Updates).")
    for _ in range(30):  # a just-launched rbxport has no settings until its window loads
        if osa(f"tell {RBX} to count settings") != "0":
            break
        time.sleep(1)
    if osa(f"tell {RBX} to get rekordbox running") == "true":
        raise SystemExit("Quit rekordbox first: rbxport can't edit the library while it runs.")
    if setting("advanced.protectLibrary") == "true":
        raise SystemExit("rbxport › Preferences › Advanced › Protect Library is on: turn it off to allow the import.")
    if use_mik and setting("analysis.detectKey") == "true":
        raise SystemExit("rbxport › Preferences › Analysis › Analyze key is on: turn it off or it replaces Mixed In Key's keys.")
    if setting("analysis.auto") == "false":
        print("note: rbxport Auto Analysis is off, so BPM, beat grid and waveforms wait until you analyse.")
    if setting("advanced.folderDropClash") != "replace":
        print("note: rbxport's folder-drop clash isn't 'Replace', so re-running a playlist makes a second copy.")


def mik(files: list[Path], folder: Path) -> bool:
    """Hand files to Mixed In Key and wait until it has rewritten each one's tags.

    MIK keeps results in memory and saves Collection10.mikdb much later, so the
    files are the only live signal: it writes TKEY/title/EnergyLevel in place,
    which bumps their mtime. The folder is scanned because MIK may rename files.
    """
    start = time.time()
    subprocess.run(["open", "-a", MIK_APP, *map(str, files)], check=True)
    deadline = start + 180 + 30 * len(files)
    print(f"Mixed In Key: analysing {len(files)} files (press Analyze in MIK if it doesn't start)…")
    done = 0
    while time.time() < deadline:
        time.sleep(5)
        touched = []
        for p in folder.iterdir():
            try:
                if p.suffix.lower() in AUDIO and (mtime := p.stat().st_mtime) > start:
                    touched.append(mtime)
            except FileNotFoundError:
                pass  # renamed by MIK mid-scan; seen under its new name next pass
        if len(touched) != done:
            done = len(touched)
            print(f"  {done}/{len(files)} analysed")
        if done >= len(files) and time.time() - max(touched) > SETTLE:
            return True
    print(f"warning: Mixed In Key finished {done}/{len(files)} before the timeout; importing anyway.")
    return False


def rbxport_import(folder: Path) -> None:
    path = str(folder).replace("\\", "\\\\").replace('"', '\\"')
    osa(f'tell {RBX} to import POSIX file "{path}"')
    print(f"rbxport: importing '{folder.name}' as a playlist (watch the status bar).")
