"""_download_first against a fake slskd and a fake clock: a peer that keeps us queued
must not block a peer that delivers."""

from autodl import providers as p


def fake_slskd(monkeypatch, tmp_path, ready_at):
    """ready_at: {user: seconds until that peer's transfer completes, or None = queued forever}."""
    clock, dests, cancelled = [0.0], {}, []
    monkeypatch.setattr(p.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(p.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(p, "_failed_users", set())
    monkeypatch.setattr(p, "_strikes", {})
    monkeypatch.setattr(p, "_full_users", set())

    def api(method, path, body=None):
        if method == "POST":
            dests[body["username"]] = (body["options"]["destination"], clock[0], body["files"][0]["filename"])
            return {}
        if method == "DELETE":
            cancelled.append(path.split("/")[-2])
            return None
        files = []
        for user, (dest, since, name) in dests.items():
            done = ready_at[user] is not None and clock[0] - since >= ready_at[user]
            if done:
                (tmp_path / dest).mkdir(exist_ok=True)
                (tmp_path / dest / name).write_text("x")
            files.append({"username": user, "directories": [{"files": [{
                "id": user, "filename": name, "requestedAt": "1",
                "state": "Completed, Succeeded" if done else "Queued, Remotely",
                "bytesTransferred": 10 if done else 0}]}]})
        return files

    monkeypatch.setattr(p, "_api", api)
    return clock, cancelled


def cand(user):
    return {"user": user, "file": {"filename": f"{user}.mp3", "size": 1}}


def test_parallel_peer_wins_and_queued_one_is_cancelled(monkeypatch, tmp_path):
    clock, cancelled = fake_slskd(monkeypatch, tmp_path, {"queued": None, "good": 10})
    got = p._download_first([cand("queued"), cand("good")], tmp_path, lambda path, c: path)
    assert got.name == "good.mp3"
    assert cancelled == ["queued"] and clock[0] < 30


def test_queued_peer_is_dropped_after_queue_wait(monkeypatch, tmp_path):
    monkeypatch.setattr(p, "PARALLEL", 1)
    clock, cancelled = fake_slskd(monkeypatch, tmp_path, {"queued": None, "good": 10})
    got = p._download_first([cand("queued"), cand("good")], tmp_path, lambda path, c: path)
    assert got.name == "good.mp3"
    assert cancelled == ["queued"] and "queued" in p._failed_users
    assert p.QUEUE_WAIT <= clock[0] < p.QUEUE_WAIT + 30


def test_rejected_file_tries_the_next_peer(monkeypatch, tmp_path):
    monkeypatch.setattr(p, "PARALLEL", 1)
    fake_slskd(monkeypatch, tmp_path, {"fake320": 5, "good": 5})
    got = p._download_first([cand("fake320"), cand("good")], tmp_path,
                            lambda path, c: None if c["user"] == "fake320" else path)
    assert got.name == "good.mp3" and "fake320" in p._failed_users


def test_peer_that_refused_goes_behind_other_peers(monkeypatch, tmp_path):
    monkeypatch.setattr(p, "PARALLEL", 1)
    fake_slskd(monkeypatch, tmp_path, {"pool": 5, "other": 5})
    tried = []

    def finish(path, c):
        tried.append(c["file"]["filename"])
        return None if c["user"] == "pool" else path

    pool2 = {"user": "pool", "file": {"filename": "pool.mp3", "size": 2}}
    got = p._download_first([cand("pool"), pool2, cand("other")], tmp_path, finish)
    assert got.name == "other.mp3" and tried == ["pool.mp3", "other.mp3"]  # pool's 2nd copy skipped


def test_pick_skips_huge_queues_and_keeps_one_copy_per_peer():
    def c(user, queue, n=0):
        return {"user": user, "queue": queue, "file": {"filename": f"{user}{n}.mp3"}}

    picked, huge = p.pick([c("pool", 5523, 1), c("pool", 5523, 2), c("big", 69871), c("small", 39), c("small", 39, 2)])
    assert [x["file"]["filename"] for x in picked] == ["small0.mp3"]
    assert [x["file"]["filename"] for x in huge] == ["pool1.mp3", "big0.mp3"]


def test_peer_is_dropped_after_failing_two_different_files(monkeypatch, tmp_path):
    monkeypatch.setattr(p, "PARALLEL", 1)
    fake_slskd(monkeypatch, tmp_path, {"bad": 5, "good": 5})
    reject_bad = lambda path, c: None if c["user"] == "bad" else path
    assert p._download_first([cand("bad"), cand("good")], tmp_path, reject_bad).name == "good.mp3"
    assert not p.dropped("bad")  # one bad file can be a stale share
    bad2 = {"user": "bad", "file": {"filename": "bad2.mp3", "size": 1}}
    assert p._download_first([bad2], tmp_path, reject_bad) is None
    assert p.dropped("bad") and p.pick([{**cand("bad"), "queue": 0}]) == ([], [])


def test_queued_peer_is_parked_when_nothing_else_delivers(monkeypatch, tmp_path):
    monkeypatch.setattr(p, "PARALLEL", 1)
    clock, cancelled = fake_slskd(monkeypatch, tmp_path, {"slow": None, "bad": 5})
    parked = []
    got = p._download_first([cand("slow"), cand("bad")], tmp_path, lambda path, c: None, parked)
    assert got is None and [a["user"] for a in parked] == ["slow"] and "slow" not in cancelled


def test_flac_is_kept_and_wav_becomes_flac(tmp_path):
    flac = tmp_path / "a.flac"
    flac.write_text("x")
    assert p.to_flac(flac) == flac
    wav = tmp_path / "b.wav"
    import subprocess, imageio_ffmpeg
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "sine=d=1", str(wav)], check=True)
    assert p.to_flac(wav) == tmp_path / "b.flac" and not wav.exists()


def test_old_slskd_download_request_and_where_the_file_lands(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(p, "OLD_MAC", True)
    monkeypatch.setattr(p, "_api", lambda method, path, body=None: calls.append((method, path, body)))
    c = {"user": "dj x", "file": {"filename": "@@abc\\Music\\Some Album\\01 - Track.mp3", "size": 9}}
    a = p._start(c, tmp_path)
    assert calls == [("POST", "/transfers/downloads/dj%20x", [{"filename": c["file"]["filename"], "size": 9}])]
    assert a["dest"] == tmp_path / "Some Album" / "01 - Track.mp3"
