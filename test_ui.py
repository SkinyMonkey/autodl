import json
import os

from autodl.ui import classify, playlists


def test_classify():
    assert classify("  ✓ A - B  [soulseek]") == "ok"
    assert classify("  … A - B: queued") == "wait"
    assert classify("  ✗ A - B: no match") == "miss"
    assert classify("note: x") == "note" and classify("Hello: 3 tracks") == ""


def test_playlists(tmp_path):
    old, new = tmp_path / "Old", tmp_path / "New"
    for folder, t in ((old, 1000), (new, 2000)):
        folder.mkdir()
        (folder / ".autodl.json").write_text(json.dumps({"a": {}, "b": {}}))
        (folder / "autodl-report.csv").write_text(
            "artist,title,status,provider,file,released,reason,url\nA,x,missing,,,,,u\nB,y,already,,,,,u\n")
        os.utime(folder / "autodl-report.csv", (t, t))
    (new / ".autodl-source").write_text("https://open.spotify.com/playlist/x\n")
    rows = playlists(tmp_path)
    assert [r["name"] for r in rows] == ["New", "Old"]
    assert rows[0]["done"] == 2 and rows[0]["missing"] == 1
    assert rows[0]["url"] == "https://open.spotify.com/playlist/x" and rows[1]["url"] == ""
