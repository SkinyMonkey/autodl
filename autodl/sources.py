"""Playlist URL -> (playlist name, [Track]). Add a source: one function + one SOURCES entry."""

import json
import re
import urllib.request
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

from .match import DASH, PREFIX_NOISE, parse_title, primary_artist


@dataclass
class Track:
    id: str
    artists: list[str]
    title: str
    duration: float | None
    url: str
    source: str
    released: str | None = None  # YYYY-MM-DD when the source gives it with the playlist

    @property
    def label(self) -> str:
        return f"{', '.join(self.artists)} - {self.title}"


def split_artist(title: str, fallback: list[str]) -> tuple[list[str], str]:
    """'Artist - Title (X Remix)' -> (['Artist'], 'Title (X Remix)'); else (fallback, title)."""
    title = PREFIX_NOISE.sub("", title).strip()
    if DASH.search(title):
        artist, rest = DASH.split(title, 1)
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
    import yt_dlp

    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:  # in-process: works inside the app
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError:
        raise SystemExit(f"SoundCloud can't show {url}: check the link, and that the set is public.") from None
    tracks = []
    for e in info.get("entries") or [info]:
        if not e:
            continue  # private/removed
        fallback = e.get("artists") or [e.get("uploader") or ""]
        artists, title = (fallback, e["title"]) if e.get("artists") else split_artist(e["title"], fallback)
        date = e.get("release_date") or e.get("upload_date")  # YYYYMMDD
        tracks.append(Track(str(e["id"]), artists, title, e.get("duration"), e["webpage_url"], "soundcloud",
                            f"{date[:4]}-{date[4:6]}-{date[6:]}" if date else None))
    return info.get("title") or "SoundCloud", tracks


def _spotify_embed(kind: str, id: str) -> dict:
    """The entity JSON of open.spotify.com/embed/<kind>/<id>, as a logged-out browser sees it."""
    req = urllib.request.Request(f"https://open.spotify.com/embed/{kind}/{id}", headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        html = r.read().decode()
    data = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(data.group(1))["props"]["pageProps"]["state"]["data"]["entity"]


def spotify(url: str) -> tuple[str, list[Track]]:
    """Public playlists only, read logged out from the embed page (no API app needed).
    ponytail: the embed lists at most 100 tracks; past that use the Web API with a login."""
    playlist_id = urlparse(url).path.rstrip("/").split("/")[-1]
    try:
        entity = _spotify_embed("playlist", playlist_id)
    except (OSError, AttributeError, KeyError, TypeError, json.JSONDecodeError):
        raise SystemExit(f"Spotify can't show playlist {playlist_id} logged out: it's private or deleted. "
                         "Make it public (playlist › ⋯ › Make public) and run again.") from None
    tracks = [Track(t["uri"].split(":")[-1], [a.strip() for a in t["subtitle"].replace("\xa0", " ").split(",")],
                    t["title"], t["duration"] / 1000 if t.get("duration") else None,
                    f"https://open.spotify.com/track/{t['uri'].split(':')[-1]}", "spotify")
              for t in entity["trackList"] if t.get("isPlayable", True)]
    if len(entity["trackList"]) >= 100:
        print("note: Spotify's public page lists only the first 100 tracks of this playlist.")
    return entity["name"], tracks


def release_date(track: Track) -> str | None:
    """YYYY-MM-DD the track came out, fetched per track for sources whose playlists lack it.
    YouTube gives the upload date: the release for new tracks, later for re-uploads of old ones."""
    if track.released:
        return track.released
    try:
        if track.source == "spotify":
            return _spotify_embed("track", track.id)["releaseDate"]["isoString"][:10]
        if track.source == "youtube":
            from ytmusicapi import YTMusic
            return YTMusic().get_song(track.id)["microformat"]["microformatDataRenderer"]["uploadDate"][:10]
    except Exception:  # a date is a nice-to-have; never fail the run over it
        return None
    return None


SOURCES = {
    "open.spotify.com": spotify,
    "music.youtube.com": ytmusic,
    "www.youtube.com": ytmusic,
    "youtube.com": ytmusic,
    "m.youtube.com": ytmusic,
    "soundcloud.com": soundcloud,
    "m.soundcloud.com": soundcloud,
}


def tracks_for(url: str) -> tuple[str, list[Track]]:
    host = urlparse(url).netloc.lower()
    if host not in SOURCES:
        raise SystemExit(f"No source for {host}. Known: {', '.join(SOURCES)}")
    name, tracks = SOURCES[host](url)
    # A song listed twice is fetched once, even under two ids (Spotify: single + album release).
    unique = {}
    for t in tracks:
        p = parse_title(t.title)
        unique.setdefault((primary_artist(t.artists) if t.artists else "", p.base, p.core, p.length), t)
    return name, list(unique.values())


if __name__ == "__main__":
    import sys

    name, tracks = tracks_for(sys.argv[1])
    print(name)
    for t in tracks:
        print(f"  {t.label}  [{t.duration}s]")
