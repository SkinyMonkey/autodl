"""Playlist URL -> (playlist name, [Track]). Add a source: one function + one SOURCES entry."""

import json
import subprocess
import sys
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

from .match import PREFIX_NOISE


@dataclass
class Track:
    id: str
    artists: list[str]
    title: str
    duration: float | None
    url: str
    source: str

    @property
    def label(self) -> str:
        return f"{', '.join(self.artists)} - {self.title}"


def split_artist(title: str, fallback: list[str]) -> tuple[list[str], str]:
    """'Artist - Title (X Remix)' -> (['Artist'], 'Title (X Remix)'); else (fallback, title)."""
    title = PREFIX_NOISE.sub("", title).strip()
    if " - " in title:
        artist, rest = title.split(" - ", 1)
        return [artist.strip()], rest.strip()
    return fallback, title


def ytmusic(url: str) -> tuple[str, list[Track]]:
    from ytmusicapi import YTMusic

    playlist_id = parse_qs(urlparse(url).query)["list"][0]
    try:
        pl = YTMusic().get_playlist(playlist_id, limit=None)
    except KeyError:  # an empty page: private (YTM's default) or deleted; we read logged out
        raise SystemExit(f"YouTube Music can't see playlist {playlist_id}: it's private or deleted. "
                         "Set it to Unlisted or Public (playlist › Edit › Privacy) and run again.") from None
    tracks = []
    for t in pl["tracks"]:
        if not t.get("videoId") or t.get("isAvailable") is False:
            continue
        artists, title = [a["name"] for a in t.get("artists") or []], t["title"]
        if t.get("videoType") != "MUSIC_VIDEO_TYPE_ATV":  # uploads/videos often say "Artist - Title"
            artists, title = split_artist(title, artists)
        tracks.append(Track(t["videoId"], artists, title, t.get("duration_seconds"),
                            f"https://music.youtube.com/watch?v={t['videoId']}", "youtube"))
    return pl["title"], tracks


def soundcloud(url: str) -> tuple[str, list[Track]]:
    out = subprocess.run([sys.executable, "-m", "yt_dlp", "-J", "--skip-download", "--no-warnings", url],
                         capture_output=True, text=True, check=True).stdout
    info = json.loads(out)
    tracks = []
    for e in info.get("entries") or [info]:
        if not e:
            continue  # private/removed
        fallback = e.get("artists") or [e.get("uploader") or ""]
        artists, title = (fallback, e["title"]) if e.get("artists") else split_artist(e["title"], fallback)
        tracks.append(Track(str(e["id"]), artists, title, e.get("duration"), e["webpage_url"], "soundcloud"))
    return info.get("title") or "SoundCloud", tracks


SOURCES = {
    "music.youtube.com": ytmusic,
    "www.youtube.com": ytmusic,
    "youtube.com": ytmusic,
    "soundcloud.com": soundcloud,
    "m.soundcloud.com": soundcloud,
}


def tracks_for(url: str) -> tuple[str, list[Track]]:
    host = urlparse(url).netloc.lower()
    if host not in SOURCES:
        raise SystemExit(f"No source for {host}. Known: {', '.join(SOURCES)}")
    name, tracks = SOURCES[host](url)
    return name, list({t.id: t for t in tracks}.values())  # a track listed twice is fetched once


if __name__ == "__main__":
    import sys

    name, tracks = tracks_for(sys.argv[1])
    print(name)
    for t in tracks:
        print(f"  {t.label}  [{t.duration}s]")
