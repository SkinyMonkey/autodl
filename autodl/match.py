"""Strict "is this file the exact version the playlist names?" check.

A title is split into its base ("Song"), its core versions ({"x remix"}) and a
length tag ("extended" / "radio" / ""). A candidate matches when base and core
versions are equal, so "Song" never matches "Song (X Remix)" and "X Remix"
never matches "X Flip" or "X Remix VIP"; only the length tag may differ.
"""

import re
import unicodedata
from dataclasses import dataclass

VERSION = re.compile(
    r"\b(remix|rmx|mix|edit|flip|vip|bootleg|rework|refix|dub|version|mashup|live|acoustic|instrumental|remake|cover|"
    r"extended|xtnd|original|mixed)\b"
)
NOISE = re.compile(
    r"^(official (music )?(video|audio)|(official )?lyrics?( video)?|visuali[sz]er|hd|hq|4k|"
    r"free (dl|download)|out now|premiere|from .+|explicit|clean|remaster(ed)?( \d{4})?|\d{4} remaster(ed)?|"
    r"\d{4}|[a-z]+ ?\d{2,}|.*\b(lp|ep)|.*\b(www|com|net|org|kbps|320)\b.*)$"  # year, catalog no., site/bitrate junk
)
YEAR_LABEL = re.compile(r"^\s*(19|20)\d\d\s*,")  # "(1982, Les Disques Du Crépuscule)"
PREFIX_NOISE = re.compile(r"^\s*(premiere|free dl|free download|out now)\s*[:|\-]\s*", re.I)
FEAT = re.compile(r"\s(feat|ft|featuring)\.?\s.*$", re.I)
BRACKETS = re.compile(r"[(\[]([^()\[\]]*)[)\]]")
DASH = re.compile(r"\s+[-\u2013\u2014]\s+")  # "-", en dash, em dash
SCENE_DASH = re.compile(r"-(?![^()\[\]]*[)\]])")  # "artist-title_(version)-group", never inside brackets
TRAILING_LENGTH = re.compile(r"\s(extended(?: mix| version| edit)?|original(?: mix| version)?|radio (?:edit|mix|version))$")
JOINERS = {"and", "feat", "ft", "featuring", "x", "vs", "with"}
TRACKNUM = re.compile(r"^\s*(?:[A-Da-d]?\d{1,3})\s*(?:[.)_-]\s*|\s+)")
# Filename junk seen on Soulseek: "(X Remix) 128", "(Edit) Dirty 134", "- 2A", "- www.site.com".
TRAILING_JUNK = re.compile(r"([)\]])(?:\s+(?:\d{2,3}|\d{1,2}[ab]|dirty|clean|explicit))+\s*$", re.I)
JUNK_SEGMENT = re.compile(r"^(\d{1,3}|\d{1,2}[ab]|.*\b(www|com|net|org)\b.*)$")
LENGTH_WORDS = {"extended", "radio", "original", "dirty", "clean", "explicit", "mixed"}  # not part of a version's identity
LENGTH_ONLY = {"", "mix", "edit", "version"}
GENERIC = VERSION.pattern  # words that say "a version" without saying whose
MIN_SECONDS = 60
TOLERANCE = 5


# Letters NFKD can't split into base + accent: "HØST" must also find "HOST".
TRANSLIT = str.maketrans({"ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ß": "ss",
                          "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "ð": "d", "þ": "th", "Þ": "TH"})


def plain(s: str) -> str:
    """Accents and special letters spelled out: "HØST Beyoncé" -> "HOST Beyonce"."""
    s = unicodedata.normalize("NFKD", s.translate(TRANSLIT))
    return "".join(c for c in s if not unicodedata.combining(c))


def normalize(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.translate(TRANSLIT))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower().replace("&", " and ")
    s = re.sub(r"\brmx\b", "remix", s)
    s = re.sub(r"\bxtnd\b", "extended", s)
    return " ".join(re.sub(r"[\W_]+", " ", s).split())  # keeps non-Latin scripts: "鬼压床"


@dataclass(frozen=True)
class Parsed:
    base: str
    core: frozenset
    length: str  # "extended" | "radio" | ""


def is_tag(inner: str) -> bool:
    """A bracket that labels the track (version, feat, noise) rather than naming it."""
    if YEAR_LABEL.match(inner):
        return True
    inner = normalize(inner)
    return inner.split()[:1] in (["feat"], ["ft"], ["featuring"]) or bool(NOISE.match(inner) or VERSION.search(inner))


def base_text(title: str) -> str:
    """The title as written, minus version/feat/noise labels: "( Go Get A DayJob ) [official audio]"
    -> "Go Get A DayJob"; "Song (X Remix) (feat. B)" -> "Song"; "Song - X Remix" -> "Song"."""
    s = BRACKETS.sub(lambda m: " " if is_tag(m.group(1)) else f" {m.group(1)} ", PREFIX_NOISE.sub("", title))
    parts = DASH.split(s.strip())
    return FEAT.sub("", " ".join([parts[0], *(p for p in parts[1:] if not (VERSION.search(normalize(p)) or NOISE.match(normalize(p))))])).strip()


def parse_title(title: str) -> Parsed:
    s = PREFIX_NOISE.sub("", title.replace("_", " "))
    versions, kept = [], []

    def bracket(m):
        inner = normalize(m.group(1))
        if inner.split()[:1] in (["feat"], ["ft"], ["featuring"]) or NOISE.match(inner) or YEAR_LABEL.match(m.group(1)):
            return " "
        if VERSION.search(inner):
            versions.append(inner)
            return " "
        return m.group(0)  # "(Part 2)" is part of the name

    s = BRACKETS.sub(bracket, s)
    parts = DASH.split(s.strip())
    for p in parts[1:]:
        if NOISE.match(normalize(p)):
            continue  # Spotify: "Song - Remastered 2011"
        if VERSION.search(normalize(p)):
            versions.append(normalize(p))
        else:
            kept.append(p)
    base = normalize(FEAT.sub("", " ".join([parts[0], *kept])))
    if (m := TRAILING_LENGTH.search(base)) and m.start() > 0:  # "More Pressure XTND", "Song Extended Mix"
        versions.append(m.group(1))
        base = base[:m.start()]

    core, length = set(), ""
    for v in versions:
        words = v.split()
        if "extended" in words:
            length = "extended"
        elif "radio" in words and length != "extended":
            length = "radio"
        rest = " ".join(w for w in words if w not in LENGTH_WORDS)
        if rest not in LENGTH_ONLY:
            core.add(rest)
    return Parsed(base, frozenset(core), length)


def _has(haystack: str, needle: str) -> bool:
    return bool(needle) and f" {needle} " in f" {haystack} "


def _artist_names(artists) -> list[str]:
    names = {normalize(a) for a in artists}
    names |= {normalize(part) for a in artists for part in re.split(r"\s*(?:,|&|\bx\b|\bfeat\.?|\bft\.?)\s*", a, flags=re.I)}
    return sorted((n for n in names if n), key=len, reverse=True)


def _without_artist(seg: str, names: list[str]) -> str:
    """"Rohaan (Adame twins remix)" -> "(Adame twins remix)" when the text outside the
    brackets is only artist names; any other segment comes back unchanged."""
    outside = normalize(BRACKETS.sub(" ", seg))
    rest = outside
    for n in names:
        rest = re.sub(rf"\b{re.escape(n)}\b", " ", rest)
    if outside and rest != outside and not set(rest.split()) - JOINERS:
        return " ".join(f"({g})" for g in BRACKETS.findall(seg))
    return seg


def candidate_titles(path: str, artists=()) -> list[Parsed]:
    """Every way to read a Soulseek filename's " - " parts as the title.

    "@@u\\Music\\01. A, B - Song - X Remix 128 - 2A.mp3" -> parses of "A, B - Song - X Remix",
    "Song - X Remix", ... Trying each run of parts avoids guessing which part is the
    artist ("Title - Artist" order works too), but a run never ends before the last
    version-like part, so "A - Song - X Remix" can't be read as plain "Song". Also tried:
    artist-only parts reduced to their brackets ("Title - Artist (Version)") and, for
    names without " - ", scene-style hyphens ("artist-title_(version)-group").
    """
    name = re.split(r"[\\/]", path)[-1].rsplit(".", 1)[0].replace("_", " ")
    name = TRACKNUM.sub("", name, count=1).strip()
    layouts = [DASH.split(name)]
    if not DASH.search(name) and "-" in name:
        layouts.append(SCENE_DASH.split(name))
    names = _artist_names(artists)
    out = []
    for raw in layouts:
        segs = []
        for seg in raw:
            seg = TRAILING_JUNK.sub(r"\1", seg.strip())
            bare = normalize(BRACKETS.sub(" ", seg))
            if bare and JUNK_SEGMENT.match(bare):
                continue  # "128", "2A", "www.site.com"
            segs.append(seg)
        variants = [segs]
        reduced = [r for r in (_without_artist(seg, names) for seg in segs) if r.strip()]
        if names and reduced != segs:
            variants.append(reduced)
        for v in variants:
            last_version = max((i for i, seg in enumerate(v) if VERSION.search(normalize(seg))), default=-1)
            out += [parse_title(" - ".join(v[i:j]))
                    for i in range(len(v)) for j in range(max(i, last_version) + 1, len(v) + 1)]
    return out


def first_artist(artists: list[str]) -> str:
    """First name of the first artist, as written: "Mixed Methods & Roland Clark" -> "Mixed Methods"."""
    return re.split(r"\s*(?:,|&|\bx\b|\band\b|\bvs\.?|\bfeat\.?|\bft\.?|\bwith\b)\s*", artists[0], flags=re.I)[0]


def primary_artist(artists: list[str]) -> str:
    return normalize(first_artist(artists))


def same_version(a: Parsed, b: Parsed) -> bool:
    """Same title and version, bracketed or not: "Nasty VIP 2" == "Nasty (VIP 2)",
    but "Song" != "Song (VIP 2)" and "X Remix" != "X Flip"."""
    def flat(p: Parsed) -> str:
        return " ".join([p.base, *sorted(p.core)])
    return (a.base == b.base and a.core == b.core) or flat(a) == flat(b)


APOSTROPHES = re.compile(r"['\u2019\u00b4`\u02bc]")


def _artist_in_path(artists: list[str], path: str) -> bool:
    """Also with apostrophes dropped rather than spaced: "Geins't Naït" finds "geinst_nait"."""
    if not artists:
        return False
    path, artist = path.replace("_", " "), first_artist(artists)
    return any(_has(normalize(f(path)), normalize(f(artist))) for f in (str, lambda x: APOSTROPHES.sub("", x)))


def check(artists: list[str], title: str, duration: float | None, path: str, length: float | None) -> tuple[Parsed | None, str]:
    """(the parsed candidate, "") when `path` is exactly the track, else (None, why not)."""
    if length is not None and length < MIN_SECONDS and not (duration and duration < MIN_SECONDS):
        return None, "under 60 s"  # a short file is junk, unless the track itself is short
    if not _artist_in_path(artists, path):
        return None, "artist not in path"
    src = parse_title(title)
    if not src.base:
        return None, "no title to match"
    cand = next((c for c in candidate_titles(path, artists) if same_version(c, src)), None)
    if cand is None:
        return None, "other title or version"
    if src.length == "extended" and cand.length == "radio":
        return None, "radio edit"  # Extended may stand in for a radio edit, never the reverse
    if duration and length:
        too_short = length < duration - TOLERANCE
        if cand.length == src.length:
            # ponytail: unlabeled/"Original Mix" files are often the long version, so only
            # a shorter one is suspicious; tagged ones (extended/radio) must be the same length.
            if too_short or (src.length and length > duration + TOLERANCE):
                return None, "wrong length"
        elif src.length == "extended" and too_short:
            return None, "wrong length"  # an unlabeled file shorter than the named Extended is another cut
    return cand, ""


def accept(artists: list[str], title: str, duration: float | None, path: str, length: float | None) -> Parsed | None:
    """The parsed candidate when `path` is exactly the track, else None."""
    return check(artists, title, duration, path, length)[0]


def near(artists: list[str], title: str, duration: float | None, path: str, length: float | None) -> bool:
    """Same artist and title at the same length but labelled differently, e.g.
    "(SIDEPIECE Trap VIP Remix)" for "(SIDEPIECE VIP)": worth listing in the report
    for a manual check, never downloaded automatically."""
    if not (duration and length and abs(length - duration) <= TOLERANCE and _artist_in_path(artists, path)):
        return False
    src = parse_title(title)
    names = {w for v in src.core for w in v.split() if not re.fullmatch(GENERIC, w)}  # "sidepiece", "guzzk"
    for c in candidate_titles(path, artists):
        if c.base == src.base and (not names or names & {w for v in c.core for w in v.split()}):
            return True
    return False


LENGTH_RANK = {"extended": 0, "": 1, "radio": 2}
FAST = 650 * 1024  # bytes/s per speed bucket, as Sockseek buckets upload speed


def rank(candidates: list[dict], prefer_lossless: bool = False) -> list[dict]:
    """Order exact matches, best first (adapted from Sockseek's ResultSorter):
    peers that failed earlier this run go last, then Extended (user preference),
    format (native MP3 320 first, or lossless first when `prefer_lossless`), free upload
    slot, speed bucket, reported 320 over unknown bitrate, reported length, shorter queue, raw speed."""
    return sorted(candidates, key=lambda c: (
        c["failed"],
        LENGTH_RANK[c["length"]],
        c.get("lossless", False) != prefer_lossless,
        not c["free"],
        -(c["speed"] // FAST),
        c["bitrate"] is None,
        c["secs"] is None,
        c["queue"],
        -c["speed"],
    ))
