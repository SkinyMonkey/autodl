"""After download: Mixed In Key, then rbxport. Reads the user's settings, never changes them."""

import subprocess
import time
from pathlib import Path

MIK_APP = "Mixed In Key 10"
AUDIO = {".mp3", ".wav", ".aif", ".aiff", ".flac", ".m4a"}
SETTLE = 10  # seconds with no further writes before the batch counts as done
RBX = 'application id "com.rbxport.app"'


def osa(script: str) -> str:
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"rbxport: {r.stderr.strip()}")
    return r.stdout.strip()


def setting(name: str) -> str:
    return osa(f'tell {RBX} to get value of setting "{name}"')


def has_mik() -> bool:
    return subprocess.run(["open", "-Ra", MIK_APP], capture_output=True).returncode == 0


def preflight(use_mik: bool) -> None:
    """Stop before downloading anything if rbxport can't take the import afterwards."""
    app = Path(osa(f"POSIX path of (path to {RBX})"))
    if 'code="RbxpImpt"' not in (app / "Contents/Resources/rbxport.sdef").read_text():
        raise SystemExit(f"{app} has no `import` AppleScript command: install the patched rbxport build.")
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
