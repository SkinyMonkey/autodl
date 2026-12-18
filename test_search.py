"""soulseek() against a fake search, and the CLI's second pass over missing tracks."""

import sys
from pathlib import Path

import pytest

from autodl import cli, providers as p
from autodl.match import check
from autodl.sources import Track

TRACK = Track("id1", ["Marc Almond"], "Discipline", 440, "u", "youtube")


def resp(user, *files):
    return {"username": user, "files": [{"filename": n, "bitRate": br, "length": ln, "size": 1} for n, br, ln in files],
            "hasFreeUploadSlot": True, "uploadSpeed": 1, "queueLength": 0}


def test_check_says_why_and_artist_apostrophes():
    assert check(["A"], "Song", 200, "x/B - Song.mp3", 200) == (None, "artist not in path")
    assert check(["A"], "Song", 200, "x/A - Other.mp3", 200) == (None, "other title or version")
    assert check(["A"], "Song", 200, "x/A - Song.mp3", 120) == (None, "wrong length")
    assert check(["Geins't Naït"], "Slow", None, r"x\geinst_nait-slow.mp3", None)[0]
    assert check(["Geins't Naït"], "Slow", None, r"x\Geins´t Nait - Slow.mp3", None)[0]
    assert not check(["Can"], "Uphill", None, r"x\Cant - Uphill.mp3", None)[0]


def fake_search(monkeypatch, responses):
    monkeypatch.setattr(p, "_search", lambda q: responses)
    monkeypatch.setattr(p, "_failed_users", set())


ALMOND = [resp("u1", (r"x\Marc Almond - Discipline.mp3", 192, 440), (r"x\cover.jpg", None, None)),
          resp("u2", (r"x\Marc Almond - Discipline.mp3", 128, 440), (r"x\Soft Cell - Discipline.mp3", 320, 440))]


def test_miss_lists_reject_reasons(monkeypatch):
    fake_search(monkeypatch, ALMOND)
    monkeypatch.setattr(p, "LOWER_QUALITY", False)
    with pytest.raises(p.Miss) as e:
        p.soulseek(TRACK, Path("."))
    msg = str(e.value)
    assert "1× right track at 192 kbps" in msg and "1× right track at 128 kbps" in msg
    assert "1× artist not in path" in msg and "cover" not in msg


def test_lower_quality_takes_best_bitrate(monkeypatch):
    fake_search(monkeypatch, ALMOND)
    monkeypatch.setattr(p, "LOWER_QUALITY", True)
    tried = []
    monkeypatch.setattr(p, "_download_first", lambda cands, *a: tried.extend(cands) or None)
    with pytest.raises(p.Miss):
        p.soulseek(TRACK, Path("."))
    assert [c["bitrate"] for c in tried] == [192, 128]


def test_second_pass_retries_only_missing(monkeypatch, tmp_path):
    tracks = [Track("a", ["A"], "One", None, "u", "youtube"), Track("b", ["B"], "Two", None, "u", "youtube")]
    calls = []

    def fetch(track, staging, folder):
        calls.append(track.id)
        if track.id == "b" and calls.count("b") == 1:
            return cli.Result(track, "missing", reason="Soulseek: nothing")
        (folder / f"{track.id}.mp3").write_text("x")
        return cli.Result(track, "downloaded", "soulseek", folder / f"{track.id}.mp3")

    monkeypatch.setattr(cli, "tracks_for", lambda url: ("pl", tracks))
    monkeypatch.setattr(cli, "fetch", fetch)
    monkeypatch.setattr(p, "start_slskd", lambda staging: object())
    monkeypatch.setattr(p, "stop_slskd", lambda proc: None)
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["autodl", "url", "--download-only", "--out", str(tmp_path)])
    cli.main()
    assert sorted(calls) == ["a", "b", "b"]
    report = (tmp_path / "pl" / "autodl-report.csv").read_text()
    assert report.count("downloaded") == 2 and "missing" not in report
