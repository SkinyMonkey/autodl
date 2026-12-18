from autodl.match import accept, near, parse_title, rank

REMIX = (["A"], "Song (X Remix)", None)
PLAIN = (["A"], "Song", None)


def ok(src, path, length=None):
    return accept(*src, path, length) is not None


def test_remix_accepts_same_version():
    for path in [
        "A - Song (X Remix).mp3",
        r"@@u\Music\A\01. A - Song (X Extended Remix).mp3",
        "A - Song (X Remix) (Extended Mix).mp3",
        "A - Song [X Remix].mp3",
        "A - Song - X Remix.mp3",
        "A_-_Song_(X_Remix).mp3",
        "A - Song (X RMX).mp3",
        "A - Song (X Remix) (Radio Edit).mp3",
    ]:
        assert ok(REMIX, path), path


def test_remix_rejects_other_versions():
    for path in [
        "A - Song (Original Mix).mp3",
        "A - Song.mp3",
        "A - Song (Y Remix).mp3",
        "A - Song (X Flip).mp3",
        "A - Song (X Remix VIP).mp3",
        "A - Song (X Remix) (VIP).mp3",
        "A - Song (X Bootleg).mp3",
    ]:
        assert not ok(REMIX, path), path


def test_plain_accepts_original_and_extended():
    for path in [
        "A - Song.mp3",
        "A - Song (Original Mix).mp3",
        "A - Song (Extended Mix).mp3",
        "A - Song (Radio Edit).mp3",
        "A\\Album\\03 Song.mp3",
        "A - Song (Remastered 2011).mp3",
        "A - Album - 03 - Song.mp3",  # exact title after the album part
    ]:
        assert ok(PLAIN, path), path


def test_plain_rejects_versions_and_lookalikes():
    for path in [
        "A - Song (X Remix).mp3",
        "A - Song (VIP).mp3",
        "A - Song (Live).mp3",
        "A - Songbird.mp3",
        "A - Song 2.mp3",
        "B - Song.mp3",
        "A - Album - Song 2.mp3",
    ]:
        assert not ok(PLAIN, path), path


def test_accents_case_and_feat():
    assert ok((["Beyoncé"], "Halo", None), "beyonce - HALO.mp3")
    feat = (["A", "B"], "Song (feat. B)", None)
    assert ok(feat, "A feat. B - Song.mp3")
    assert ok(feat, "A - Song (feat. B) (Extended Mix).mp3")
    assert ok((["A & B"], "Song", None), "A and B - Song.mp3")


def test_filename_junk_and_numeric_titles():
    assert ok(REMIX, "A - Song (X Remix) [TRPLM011].mp3")
    assert ok(PLAIN, "A - Song (2024).mp3")
    assert ok(PLAIN, "A - Song [www.djsoundtop.com].mp3")
    assert ok(PLAIN, "A - Song [320 kbps].mp3")
    assert ok((["Prince"], "1999", None), "Prince - 1999.mp3")
    assert not ok((["A"], "Song (Part 2)", None), "A - Song (Part 1).mp3")


def test_real_world_artist_formats():
    src = (["Mixed Methods & Roland Clark"], "It Started In Chicago (DONT BLINK Remix)", None)
    assert ok(src, "Mixed Methods, Roland Clark - It Started In Chicago (DONT BLINK Remix).mp3")
    assert ok((["Chase"], "Chase the Sun", None), "Chase - Chase the Sun.mp3")
    assert ok((["A"], "Song", None), "A feat. B - Song.mp3")
    assert not ok((["A"], "Song", None), "A feat. B - Song (B Remix).mp3")


def test_remixer_listed_as_artist_keeps_dash_version():
    # YouTube Music often lists the remixer among the artists.
    assert ok((["A", "X"], "Song (X Remix)", None), "A - Song - X Remix.mp3")


def test_duration():
    src = (["A"], "Song", 200)
    assert not ok(src, "A - Song.mp3", 30)  # snippet
    assert not ok(src, "A - Song.mp3", 150)  # shorter unlabeled file
    assert ok(src, "A - Song.mp3", 203)
    assert ok(src, "A - Song (Original Mix).mp3", 360)  # Beatport original = long
    assert ok(src, "A - Song (Extended Mix).mp3", 360)
    tagged = (["A"], "Song (Extended Mix)", 360)
    assert not ok(tagged, "A - Song (Extended Mix).mp3", 300)


def test_noise_dropped_from_source_titles():
    assert parse_title("Song (Official Video)") == parse_title("Song")
    assert parse_title("Song [FREE DL]") == parse_title("Song")
    assert parse_title("Song (X Extended Remix)").core == {"x remix"}
    assert parse_title("Song (X Extended Remix)").length == "extended"


def test_rank_order():
    def c(name, length="", free=True, speed=0, failed=False, bitrate=320, secs=300, queue=0):
        return {"name": name, "length": length, "free": free, "speed": speed, "failed": failed,
                "bitrate": bitrate, "secs": secs, "queue": queue}

    kb = 1024
    ranked = rank([
        c("radio", length="radio", speed=2000 * kb),
        c("failed-ext", length="extended", failed=True, speed=2000 * kb),
        c("busy", free=False, speed=5000 * kb),
        c("slow", speed=100 * kb),
        c("fast", speed=900 * kb),
        c("fast-nobitrate", speed=900 * kb, bitrate=None),
        c("fast-nolength", speed=900 * kb, secs=None),
        c("ext", length="extended", speed=10 * kb),
        {**c("ext-flac", length="extended", speed=5000 * kb), "lossless": True},
        {**c("flac", speed=5000 * kb), "lossless": True},
    ])
    assert [x["name"] for x in ranked] == [
        "ext", "ext-flac", "fast", "fast-nolength", "fast-nobitrate", "slow", "busy", "flac", "radio", "failed-ext"]


def test_rank_prefers_lossless_when_asked():
    def c(name, lossless, length=""):
        return {"name": name, "length": length, "free": True, "speed": 0, "failed": False,
                "bitrate": 320, "secs": 300, "queue": 0, "lossless": lossless}

    pool = [c("mp3", False), c("flac", True), c("ext-mp3", False, "extended")]
    assert [x["name"] for x in rank(pool)] == ["ext-mp3", "mp3", "flac"]
    assert [x["name"] for x in rank(pool, prefer_lossless=True)] == ["ext-mp3", "flac", "mp3"]  # same version first


def test_real_soulseek_filenames():
    # From live search results (experiment 2): BPM/key/site junk, "(Extended)", title-first order.
    assert ok((["AYYBO"], "I Like Dancing (N.O.Y Remix)", 333),
              "Meryll, AYYBO - I Like Dancing (N.O.Y Remix) 128 - 2A [www.dj-promo.org].mp3", 332)
    assert ok((["Dean Turnley"], "Actin' Tough (Olly Watt Edit)", 237),
              "Dean Turnley - Actin' Tough (Olly Watt Edit) Dirty 134.mp3", 236)
    assert ok((["Locky", "Luke Dean", "Max Dean"], "Can't Decide", 281),
              "Max Dean, Luke Dean, Locky - Can't Decide (Extended) 130.mp3", 326)
    assert ok((["James Hype"], "Wild (Matt Sassari Remix)", 296),
              "James Hype - Wild (Matt Sassari Extended Remix) - www.electronicfresh.com.mp3")
    assert ok((["Lil Wayne"], "A Milli (SIDEPIECE VIP)", 201), "A Milli (SIDEPIECE VIP) - Lil Wayne .mp3", 200)
    # still strict
    assert not ok((["Lil Wayne"], "A Milli (SIDEPIECE VIP)", 201), "A Milli (SIDEPIECE Trap VIP Remix) - Lil Wayne .mp3", 200)
    assert not ok((["Dom Dolla"], "Girl$ (Legacy Edit)", 193), "Dom Dolla - Girl$ (Extended).mp3")
    assert not ok((["Dean Turnley"], "Actin' Tough (Olly Watt Edit)", 237), "Dean Turnley - Actin Tough (Radio Edit).mp3", 159)
    assert not ok(PLAIN, "A - Song 128.mp3")  # a number in the title is not junk
    assert not ok(PLAIN, "A - Song - Y Remix.mp3")  # a trailing dash version can't be skipped
    assert not ok(PLAIN, "Song - Y Remix - A.mp3")


def test_near_misses_for_the_report():
    src = (["Lil Wayne"], "A Milli (SIDEPIECE VIP)", 201)
    assert near(*src, "A Milli (SIDEPIECE Trap VIP Remix) - Lil Wayne .mp3", 200)
    assert not near(*src, "03 - Lil Wayne - A Milli.mp3", 221)  # other version, other length
    assert not near(*src, "Lil Wayne - Lollipop.mp3", 200)
    other = (["John Summit"], "Lights Go Out (Guzzk Remix)", 292)
    assert not near(*other, "John Summit - Lights Go Out (Rops & Charles Remix) Dirty 132.mp3", 291)  # other remix


def test_dirty_clean_are_not_versions():
    src = (["Lil Wayne"], "A Milli (SIDEPIECE VIP)", 201)
    assert ok(src, "Lil Wayne & SIDEPIECE - A Milli (SIDEPIECE VIP Dirty).mp3", 200)
    assert ok(src, "Lil Wayne - A Milli (SIDEPIECE VIP) (Clean).mp3", 200)


def test_search_query():
    from autodl.providers import search_query

    assert search_query(["Mixed Methods & Roland Clark"], "It Started In Chicago (DONT BLINK Remix)") == "mixed methods it started in chicago"
    assert search_query(["Locky", "Luke Dean"], "Can't Decide") == "locky can decide"
    assert search_query(["AYYBO"], "I Like Dancing (N.O.Y Remix)") == "ayybo like dancing"
    assert search_query(["Dom Dolla"], "Girl$ (Legacy Edit)") == "dom dolla girl"
    assert search_query(["Lil Wayne"], "A Milli (SIDEPIECE VIP)") == "lil *ayne milli"
    assert search_query(["A$AP Ferg"], "Shabba (Legacy Remix) (feat. A$AP Rocky)") == "ap ferg shabba"
    assert search_query(["Asher Postman"], "Walk Away (Nüwa Remix)") == "asher postman walk away"
    assert search_query(["Nüwa"], "Song") == "nuwa song"
    assert search_query(["Nüwa"], "Song", accents=True) == "nüwa song"


def test_timeless_playlist_cases():
    from autodl.providers import search_query

    # whole title in brackets: keep it, drop only noise
    assert search_query(["S.Murk"], "( Go Get A DayJob ) [official music audio]") == "murk go get dayjob"
    assert ok((["S.Murk"], "( Go Get A DayJob ) [official music audio]", 198), "S.Murk - Go Get A DayJob.mp3", 198)
    # letters NFKD can't split
    assert ok((["HØST"], "Baghdad Bop", 165), "HOST - Baghdad Bop.mp3", 165)
    assert ok((["HØST"], "Baghdad Bop", 165), "HØST - Baghdad Bop.mp3", 165)
    assert search_query(["HØST"], "Baghdad Bop") == "host baghdad bop"
    assert search_query(["HØST"], "Baghdad Bop", accents=True) == "høst baghdad bop"
    assert search_query(["Oppidan"], "Nasty VIP 2 (Free Download)") == "oppidan nasty vip"
    assert search_query([""], "Easy For Them (Adame Twins Remix)") == "easy for them"  # title-only fallback


def test_xtnd_and_mixed_labels():
    src = (["Al'Tarba", "Senbeï"], "More Pressure (XTND)", 230)
    assert ok(src, "Al'Tarba & Senbei - More Pressure (Extended Mix).mp3", 230)
    assert not ok(src, "Al'Tarba - More Pressure (Radio Edit).mp3", 150)
    mixed = (["DJ Hybrid"], "Soundboy Surrender (Crossy Remix) [Mixed]", 200)
    assert parse_title("Soundboy Surrender (Crossy Remix - Mixed)").core == {"crossy remix"}
    assert ok(mixed, "DJ Hybrid - Soundboy Surrender (Crossy Remix).mp3", 260)


def test_version_with_or_without_brackets():
    src = (["Oppidan"], "Nasty VIP 2 (Free Download)", 289)
    assert ok(src, "Oppidan - Nasty (VIP 2).wav", 289)
    assert ok((["Oppidan"], "Nasty (VIP 2)", 289), "Oppidan - Nasty VIP 2.mp3", 289)
    assert ok(REMIX, "A - Song X Remix.mp3")
    # still strict
    assert not ok(src, "Oppidan - Nasty.wav", 289)
    assert not ok(src, "Oppidan - Nasty (VIP).wav", 289)
    assert not ok(PLAIN, "A - Song (VIP 2).mp3")


def test_more_filename_layouts():
    rohaan = (["Rohaan"], "Easy For Them (Adame Twins Remix)", 138)
    assert ok(rohaan, "Easy for them - Rohaan (Adame twins remix).wav", 137)  # Title - Artist (Version)
    assert ok(rohaan, "01-rohaan-easy_for_them_(adame_twins_remix)-wax.mp3", 137)  # scene style
    assert not ok(rohaan, "01-rohaan-easy_for_them.mp3", 137)
    assert not ok(rohaan, "Easy for them - Rohaan.wav", 137)
    altarba = (["Al'Tarba", "Senbeï"], "More Pressure (XTND)", 230)
    assert ok(altarba, r"@@u\Al'Tarba & Senbei - More Pressure\01 - MORE PRESSURE XTND.mp3", 226)  # unbracketed
    assert ok((["A"], "Song", 300), "A - Song Extended Mix.mp3", 360)
    assert not ok(altarba, "Al'Tarba - More Pressure.mp3", 135)
    assert not ok(PLAIN, "A - Song Remix.mp3")  # an unbracketed version still counts as a version


def test_spotify_title_styles():
    assert parse_title("Song - X Remix") == parse_title("Song (X Remix)")
    assert parse_title("Song - Extended Mix").length == "extended"
    assert parse_title("Song - Remastered 2011") == parse_title("Song")
    assert parse_title("Song - 2011 Remaster") == parse_title("Song")
    assert parse_title("Flower In A Hurricane (feat. SZA) [From GTAVI: Original Score]") == parse_title("Flower In A Hurricane")


def test_same_song_listed_twice_is_fetched_once(monkeypatch):
    from autodl import sources
    from autodl.sources import Track

    listed = [Track("single", ["Klinical", "Killa P"], "Bury Them", 185, "", "spotify"),
              Track("album", ["Klinical", "Killa P"], "Bury Them", 185, "", "spotify"),
              Track("remix", ["Klinical"], "Bury Them (X Remix)", 200, "", "spotify"),
              Track("single", ["Klinical", "Killa P"], "Bury Them", 185, "", "spotify")]
    monkeypatch.setitem(sources.SOURCES, "example.com", lambda url: ("P", listed))
    _, tracks = sources.tracks_for("https://example.com/p")
    assert [t.id for t in tracks] == ["single", "remix"]


def test_report_misses_2026_12():
    # Short track that really is short (55 s a capella); short junk is still refused.
    gainsbourg = (["Serge Gainsbourg"], "Ecce homo et cætera a capella", 55)
    assert ok(gainsbourg, "x/53. Serge Gainsbourg - Ecce Homo Et Cætera a Capella.mp3", 55)
    assert not ok((["A"], "Song", 200), "x/A - Song.mp3", 30)
    # Non-Latin titles.
    assert ok((["Fuxing Tapes"], "鬼压床", 200), "x/Fuxing Tapes - 鬼压床.mp3", 200)
    assert not ok((["Fuxing Tapes"], "鬼压床", 200), "x/Fuxing Tapes - 其他.mp3", 200)
    # "(year, label)" is noise.
    assert ok((["Thick Pigeon"], "Dog (1982, Les Disques Du Crépuscule)", 200), "x/Thick Pigeon - Dog.mp3", 200)
    assert parse_title("Song (Part 2)").base == "song part 2"
    # En/em dashes split artist and title.
    from autodl.sources import split_artist
    assert split_artist("Can — Uphill (1968)", ["Chief Warhead"]) == (["Can"], "Uphill (1968)")
    assert split_artist('Jonathan Kusuma – "Mordor Disko"', ["x"]) == (["Jonathan Kusuma"], '"Mordor Disko"')
    assert ok((["Can"], "Uphill (1968)", None), "x/Can — Uphill.mp3")
    # "Track - Album LP - [cat] - year" (YouTube uploads).
    wanzer = (["Beau Wanzer"], "Shitty Cough 14 - Untitled LP - [BW04] - 2017", 240)
    assert ok(wanzer, r"x\Beau Wanzer - 2017 - untitled LP (BW-04)\07 Shitty Cough 14.mp3", 240)
    assert parse_title("Help - EP").base == "help"
