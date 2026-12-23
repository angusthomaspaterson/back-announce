"""Unit tests for the gatherer. Every parser runs on a real feed saved under fixtures/.

Nothing here touches the network: fetch() is replaced by a reader of fixture files.
Run with:  python -m unittest discover -s gatherer/tests -v
"""
import datetime
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import gather  # noqa: E402

FIX = os.path.join(HERE, "fixtures")


def fixture(name):
    with open(os.path.join(FIX, name), "rb") as f:
        return f.read()


class ParseRss(unittest.TestCase):
    def test_soundcloud_rss(self):
        src = {"id": "time-to-track", "name": "Time To Track", "kind": "rss", "url": "x"}
        items = gather.parse_rss(fixture("soundcloud-time-to-track.rss"), src)
        self.assertGreater(len(items), 5)
        first = items[0]
        self.assertTrue(first["title"])
        self.assertTrue(first["url"].startswith("https://soundcloud.com/"))
        self.assertTrue(first["audio"].startswith("http"))
        self.assertRegex(first["date"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertTrue(first["image"].startswith("http"))
        self.assertTrue(first["duration"])
        self.assertRegex(first["id"], r"^[A-Za-z0-9_.~:@+-]+$")

    def test_substack_rss_picks_image_from_body(self):
        src = {"id": "first-floor", "name": "First Floor", "kind": "rss", "url": "x"}
        items = gather.parse_rss(fixture("substack-first-floor.rss"), src)
        self.assertGreater(len(items), 10)
        self.assertTrue(any(i.get("image") for i in items), "no image found in any item")
        self.assertTrue(all(i["url"].startswith("https://firstfloor.substack.com/p/") for i in items))
        self.assertTrue(all(i["date"] for i in items))

    def test_atom(self):
        src = {"id": "cpython", "name": "CPython releases", "kind": "rss", "url": "x"}
        items = gather.parse_rss(fixture("atom-cpython-releases.atom"), src)
        self.assertGreater(len(items), 3)
        self.assertTrue(items[0]["title"])
        self.assertTrue(items[0]["url"].startswith("https://github.com/python/cpython/releases/tag/"))
        self.assertRegex(items[0]["date"], r"^\d{4}-\d{2}-\d{2}T")

    def test_youtube_channel_feed(self):
        src = {"id": "ulf", "name": "Underground Live Forever", "kind": "rss", "url": "x",
               "match": r"^Underground Live Forever - ULF\d", "spotify": "Underground Live Forever Episode {num}"}
        items = gather.parse_rss(fixture("youtube-uv.atom"), src)
        self.assertEqual(len(items), 15)
        self.assertTrue(all(i["url"].startswith(("https://www.youtube.com/watch?v=", "https://www.youtube.com/shorts/")) for i in items))
        self.assertTrue(all(i["image"].startswith("https://i") for i in items), "thumbnails come through")
        self.assertTrue(any(i["desc"] for i in items), "descriptions come through")
        kept = gather.finish(items, src, now=datetime.datetime(2026, 10, 20, tzinfo=datetime.timezone.utc))
        titles = [i["title"] for i in kept]
        self.assertTrue(titles and all(t.startswith("Underground Live Forever - ULF") for t in titles), titles)
        self.assertNotIn("Underground Live Forever teaser - Luke Brancaccio", titles)
        self.assertEqual(titles[0], "Underground Live Forever - ULF045: UV's 350th release celebratory mix by Paul Thomas")
        self.assertEqual(gather.spotify_query(src, kept[0]), "Underground Live Forever Episode 045")

    def test_match_can_leave_out_release_previews(self):
        # Balance Music's SoundCloud mixes its shows with "[PREVIEW]" clips of each release.
        src = {"id": "balance-music", "name": "Balance", "kind": "rss", "url": "x", "match": r"^(?!\s*\[preview\])"}
        items = [gather.item("a", "[PREVIEW] Kevin Di Serna - Ailoviu (Original Mix)", "https://soundcloud.com/a", "2026-11-20T00:04:01Z"),
                 gather.item("b", "[Preview] Nick Warren - Stupa", "https://soundcloud.com/b", "2026-10-22T00:03:59Z"),
                 gather.item("c", "Pole Folder: Live from Balance Croatia 2026", "https://soundcloud.com/c", "2026-11-17T01:59:10Z"),
                 gather.item("d", "Balance Selections 392: Christian Voldstad", "https://soundcloud.com/d", "2026-11-13T00:59:25Z")]
        kept = gather.finish(items, src, now=datetime.datetime(2026, 11, 20, tzinfo=datetime.timezone.utc))
        self.assertEqual([i["id"] for i in kept], ["c", "d"])

    def test_match_url_keeps_only_mixmag_features(self):
        # Mixmag's feed is half news (/read/...-news) and half features (/feature/...).
        src = {"id": "mixmag-anz", "name": "Mixmag", "kind": "rss", "url": "x", "matchUrl": r"^https://mixmag\.net\.au/feature/"}
        items = gather.parse_rss(fixture("mixmag-au.xml"), src)
        self.assertTrue(any("/read/" in i["url"] for i in items))
        kept = gather.finish(items, src, now=datetime.datetime(2026, 12, 2, 12, tzinfo=datetime.timezone.utc))
        self.assertEqual(len(kept), 25)
        self.assertTrue(all(i["url"].startswith("https://mixmag.net.au/feature/") for i in kept))
        self.assertEqual(kept[0]["title"], "The swamp remembers: BRACT & BAYANG (tha Bushranger)'s 'Mangrove City Blues'")

    def test_artist_from_url_on_pitchfork_reviews(self):
        # Pitchfork's titles carry only the record; the artist is at the front of the address.
        src = {"id": "pitchfork-bna", "name": "Pitchfork", "kind": "rss", "url": "x", "artistFromUrl": True}
        now = datetime.datetime(2026, 12, 2, 12, tzinfo=datetime.timezone.utc)
        albums = [i["title"] for i in gather.finish(gather.parse_rss(fixture("pitchfork-best-albums.rss"), src), src, now=now)]
        self.assertEqual(albums[:3], ["Atlas Sound: Thanatos", "Armand Hammer: Snakes & Ladders", "Baby Osamaa: On Tha Run"])
        self.assertIn("Alchemical Sisters: Alchemical Sisters", albums)   # an album named after the band
        self.assertIn("At Sign: Autosmile", albums)                       # "@" is "at" in the address
        tracks = [i["title"] for i in gather.finish(gather.parse_rss(fixture("pitchfork-best-tracks.rss"), src), src, now=now)]
        self.assertIn("The War on Drugs: “Who’s That”", tracks)
        self.assertIn("“R.I.P Peace”", tracks)   # an address that doesn't end with the title is left alone

    def test_rss_image_skips_an_empty_media_content(self):
        # Pitchfork's items carry an empty <media:content/> and then the real <media:thumbnail>.
        items = gather.parse_rss(fixture("pitchfork-best-albums.rss"), {"id": "p", "name": "P"})
        self.assertTrue(items[0]["image"].startswith("https://media.pitchfork.com/photos/6aff1bf1a9a6e7302a17fdd2/"))
        self.assertTrue(all(i.get("image") for i in items))

    def test_accumulate_keeps_earlier_items(self):
        src = {"id": "ulf", "name": "ULF", "kind": "rss", "url": "x", "match": r"^Underground Live Forever - ULF\d", "accumulate": True}
        old = [gather.item("yt:video:old1", "Underground Live Forever - ULF030", "https://www.youtube.com/watch?v=old1", "2026-07-07T18:00:00Z"),
               gather.item("yt:video:old2", "Underground Live Forever teaser - someone", "https://www.youtube.com/watch?v=old2", "2026-07-06T18:00:00Z")]
        out = gather.gather_one(src, lambda u, timeout=25: fixture("youtube-uv.atom"), old, "2026-10-20T00:00:00Z")
        titles = [i["title"] for i in out]
        self.assertIn("Underground Live Forever - ULF030", titles, "earlier episodes stay")
        self.assertNotIn("Underground Live Forever teaser - someone", titles, "the filter still applies")
        self.assertEqual(len(titles), len(set(i["id"] for i in out)))
        self.assertEqual(titles[0], "Underground Live Forever - ULF045: UV's 350th release celebratory mix by Paul Thomas")

    def test_spotify_template_needs_a_number_when_it_asks_for_one(self):
        self.assertEqual(gather.spotify_template("SkyTop Residency {num}", "Alexey Sonar - SkyTop Residency 448 #448"), "SkyTop Residency 448")
        self.assertIsNone(gather.spotify_template("SkyTop Residency {num}", "SkyFall Autumn (DJ Mix)"))
        self.assertEqual(gather.spotify_template("{title}", "A mix"), "A mix")

    def test_description_is_stripped_and_capped(self):
        self.assertEqual(gather.strip("<p>Hello &amp;   world</p>"), "Hello & world")
        self.assertEqual(len(gather.strip("x" * 1000)), 600)


class ParseNts(unittest.TestCase):
    def test_show_episodes(self):
        src = {"id": "nts-gigi-fm", "name": "GiGi FM", "kind": "nts", "slug": "gigi-fm"}
        items = gather.parse_nts(fixture("nts-gigi-fm.json"), src)
        self.assertGreater(len(items), 5)
        first = items[0]
        self.assertTrue(first["url"].startswith("https://www.nts.live/shows/gigi-fm/episodes/"))
        self.assertRegex(first["date"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertTrue(first["image"].startswith("http"))
        self.assertIn("tags", first)
        self.assertIn("location", first)


class ParseBbc(unittest.TestCase):
    def test_sounds_listing(self):
        src = {"id": "bbc-essential-mix", "name": "Radio 1's Essential Mix", "kind": "bbc", "pid": "b006wkfp"}
        items = gather.finish(gather.parse_bbc(fixture("bbc-rms-b006wkfp.json"), src), src,
                              now=datetime.datetime(2026, 11, 5, tzinfo=gather.UTC))
        self.assertEqual(len(items), 12)
        first = items[0]
        # The episode pid comes from the urn; the item's own id is the version pid.
        self.assertEqual(first["id"], "m00332wf")
        self.assertEqual(first["url"], "https://www.bbc.co.uk/sounds/play/m00332wf")
        self.assertEqual(first["title"], "Yung Singh")
        self.assertEqual(first["date"], "2026-10-31T02:00:00Z")
        self.assertEqual(first["until"], "2026-12-26T02:00:00Z")
        self.assertTrue(first["desc"].startswith("On BBC Sounds until 26 Dec. Yung Singh mixes"))
        self.assertEqual(first["image"], "https://ichef.bbci.co.uk/images/ic/640x360/p0m0slhx.jpg")
        self.assertEqual(first["duration"], "7200")
        self.assertNotIn("audio", first)


class ParseAbc(unittest.TestCase):
    MIXUP = {"id": "triplej-mix-up", "name": "Mix Up (triple j)", "kind": "abc", "home": "https://www.abc.net.au/triplej/programs/mix-up"}
    DOOF = {"id": "triplej-doof", "name": "Doof (triple j)", "kind": "abc", "home": "https://www.abc.net.au/triplej/programs/doof"}

    def test_program_page_lists_episodes(self):
        urls = gather.parse_abc_program(fixture("abc-program-mix-up.html"), self.MIXUP)
        self.assertEqual(len(urls), 10)
        self.assertEqual(urls[0], "https://www.abc.net.au/triplej/programs/mix-up/piezo-djset-2026/107313774")

    def test_mix_episode(self):
        it = gather.parse_abc_episode(fixture("abc-episode-mix-up-piezo.html"), self.MIXUP)
        self.assertEqual(it["id"], "107313774")
        self.assertEqual(it["title"], "Mix Up: Piezo")
        self.assertEqual(it["date"], "2026-10-31T14:00:00Z")
        self.assertEqual(it["until"], "2026-11-30T14:00:00Z")
        self.assertEqual(it["audio"], "https://mediacore-live-production.akamaized.net/audio/02/pu/Z/s7.mp3")
        self.assertTrue(it["desc"].startswith("Milan’s Piezo serves up"))
        self.assertIn("Available until 30 Nov.", it["desc"])
        self.assertEqual(it["duration"], "3599")
        self.assertTrue(it["image"].startswith("https://"))

    def test_episode_with_tracklist_and_generic_title(self):
        it = gather.parse_abc_episode(fixture("abc-episode-doof.html"), self.DOOF)
        self.assertEqual(it["title"], "Doof, 30 Oct")   # every episode is called "Doof"
        self.assertEqual(it["audio"], "https://mediacore-live-production.akamaized.net/audio/02/pv/Z/9v.aac")
        self.assertTrue(it["desc"].startswith("Doof is the home of Australian electronic music on triple j. Available until 29 Nov. "))
        self.assertIn("Tracklist: Logic1000 feat. KUČKA – All In For You;", it["desc"])
        self.assertIsNone(it["image"])   # only the triple j logo on this page

    def test_a_stalled_page_is_tried_again(self):
        calls = []
        def flaky(url):
            calls.append(url)
            if len(calls) == 1:
                raise TimeoutError("The read operation timed out")
            return fixture("abc-program-mix-up.html") if url == self.MIXUP["home"] else fixture("abc-episode-mix-up-piezo.html")
        get = gather._retrying(flaky, pause=0)
        self.assertTrue(get(self.MIXUP["home"]))
        self.assertEqual(len(calls), 2)

    def test_logo_only_episode_gets_the_show_artwork(self):
        pages = {self.DOOF["home"]: fixture("abc-program-mix-up.html").replace(b"/triplej/programs/mix-up/", b"/triplej/programs/doof/")}
        items = gather.do_abc(self.DOOF, lambda url: pages.get(url) or fixture("abc-episode-doof.html"))
        self.assertTrue(items[0]["image"].startswith("https://live-production.wcms.abc-cdn.net.au/"))

    def test_do_abc_fetches_program_then_episodes(self):
        pages = {self.MIXUP["home"]: fixture("abc-program-mix-up.html")}
        def fetcher(url):
            return pages.get(url) or fixture("abc-episode-mix-up-piezo.html")
        items = gather.do_abc(self.MIXUP, fetcher)
        self.assertEqual(len(items), 10)
        # Once its listening window has closed, an episode is dropped.
        self.assertEqual(gather.finish(items, self.MIXUP, now=datetime.datetime(2026, 11, 6, tzinfo=gather.UTC))[0]["id"], "107313774")
        self.assertEqual(gather.finish(items, self.MIXUP, now=datetime.datetime(2026, 12, 1, tzinfo=gather.UTC)), [])


class ParseRinse(unittest.TestCase):
    def test_show_page(self):
        src = {"id": "rinse-papaoul", "name": "Papaoul", "kind": "rinse", "slug": "papaoul"}
        items = gather.parse_rinse(fixture("rinse-papaoul.html"), src)
        self.assertGreater(len(items), 5)
        self.assertLessEqual(len(items), gather.KEEP)
        ids = [i["id"] for i in items]
        self.assertEqual(len(ids), len(set(ids)), "duplicate episodes")
        self.assertTrue(all(i["id"].startswith("papaoul") for i in items))
        ep = next(i for i in items if i["id"] == "papaoul-06-10-2026-1000")
        self.assertEqual(ep["title"], "Papaoul, 6 Oct 2026")
        self.assertEqual(ep["date"], "2026-10-06T09:00:00Z")  # 10:00 BST
        self.assertEqual(ep["url"], "https://www.rinse.fm/episodes/papaoul-06-10-2026-1000")
        self.assertTrue(ep["image"].startswith("https://image.rinse.fm/"))
        # Each episode carries Rinse's replay MP3, so it plays in the app.
        self.assertEqual(ep["audio"], "https://replay.rinse.fm/uk/Papaoul061026_.mp3")
        self.assertEqual(ep["duration"], "7200")
        older = next(i for i in items if i["id"].startswith("papaoul-29-09-2026"))
        self.assertEqual(older["audio"], "https://replay.rinse.fm/uk/Papaoul290926.mp3")
        self.assertTrue(all(i["audio"].startswith("https://replay.rinse.fm/") for i in items if i.get("audio")))

    def test_rinse_replay_addresses_are_unescaped(self):
        # As Fabio & Grooverider's page has it: the & arrives as & inside escaped JSON.
        page = r'{\"slug\":\"fabio-grooverider-23-04-2023-1900\",\"episodeLength\":120,\"fileUrl\":\"https://replay.rinse.fm/kool/Fabio&Grooverider230423.mp3\"}'
        self.assertEqual(gather.rinse_files(page), {"fabio-grooverider-23-04-2023-1900": ("https://replay.rinse.fm/kool/Fabio&Grooverider230423.mp3", 120)})

    def test_uk_clock(self):
        dt = datetime.datetime
        self.assertEqual(gather.iso(gather.uk_to_utc(dt(2026, 1, 15, 10, 0))), "2026-01-15T10:00:00Z")
        self.assertEqual(gather.iso(gather.uk_to_utc(dt(2026, 7, 1, 10, 0))), "2026-07-01T09:00:00Z")
        # BST starts 29 Mar 2026 at 01:00 UTC and ends 25 Oct 2026 at 01:00 UTC
        self.assertEqual(gather.iso(gather.uk_to_utc(dt(2026, 3, 29, 0, 30))), "2026-03-29T00:30:00Z")
        self.assertEqual(gather.iso(gather.uk_to_utc(dt(2026, 3, 29, 3, 0))), "2026-03-29T02:00:00Z")
        self.assertEqual(gather.iso(gather.uk_to_utc(dt(2026, 10, 25, 0, 30))), "2026-10-24T23:30:00Z")
        self.assertEqual(gather.iso(gather.uk_to_utc(dt(2026, 10, 25, 3, 0))), "2026-10-25T03:00:00Z")


class ParseRa(unittest.TestCase):
    def test_features_page(self):
        src = {"id": "ra-features", "name": "RA Features", "kind": "ra", "home": "https://ra.co/features"}
        items = gather.parse_ra(fixture("ra-features.html"), src)
        self.assertEqual(len(items), 25)
        kept = gather.finish(items, src, now=datetime.datetime(2026, 12, 2, 12, tzinfo=datetime.timezone.utc))
        top = kept[0]
        self.assertEqual(top["title"], "The Best Records of 2026")
        self.assertEqual(top["url"], "https://ra.co/features/4535")
        self.assertEqual(top["date"], "2026-12-01T11:00:29Z")
        self.assertTrue(top["image"].startswith("https://static.ra.co/images/features/"))
        self.assertTrue(top["desc"])
        self.assertEqual(kept[1]["title"], "Top Ten Festivals 2026: December")
        self.assertIs(gather.KINDS["ra"], gather.do_ra)


class ParseMixcloud(unittest.TestCase):
    def test_cloudcasts(self):
        src = {"id": "transitions", "name": "Transitions", "kind": "mixcloud", "user": "JohnDigweed"}
        items = gather.parse_mixcloud(fixture("mixcloud-johndigweed.json"), src)
        self.assertGreater(len(items), 5)
        first = items[0]
        self.assertTrue(first["url"].lower().startswith("https://www.mixcloud.com/johndigweed/"))
        self.assertRegex(first["date"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertTrue(first["image"].startswith("http"))
        self.assertTrue(first["duration"].isdigit())


class ParseBandcamp(unittest.TestCase):
    def test_daily(self):
        src = {"id": "bandcamp-daily", "name": "Bandcamp Daily", "kind": "manual", "home": "https://daily.bandcamp.com/"}
        items = gather.parse_bandcamp_daily(fixture("bandcamp-daily.html"), src)
        self.assertGreater(len(items), 5)
        a = next(i for i in items if i["id"] == "features-instant-self-titled-feature")
        self.assertEqual(a["title"], "The French Prog Classic That Barely Escaped Oblivion")
        self.assertEqual(a["url"], "https://daily.bandcamp.com/features/instant-self-titled-feature")
        self.assertEqual(a["date"], "2026-10-12T00:00:00Z")
        self.assertEqual(a["tags"], "Features")
        self.assertTrue(a["image"].startswith("https://f4.bcbits.com/img/"))
        ids = [i["id"] for i in items]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(any(i["desc"] for i in items), "featured article should carry its blurb")

    def test_radio(self):
        src = {"id": "bandcamp-radio", "name": "Bandcamp Radio", "kind": "manual", "home": "https://bandcamp.com/radio"}
        items = gather.parse_bandcamp_radio(fixture("bandcamp-radio.html"), src)
        self.assertGreater(len(items), 3)
        a = next(i for i in items if i["id"] == "radio-bandcamp-selects-1009")
        self.assertEqual(a["url"], "https://bandcamp.com/radio/bandcamp-selects/1009")
        self.assertEqual(a["title"], "Bandcamp Selects: Hermanos Gutiérrez")
        self.assertEqual(a["date"], "2026-10-12T00:00:00Z")
        self.assertEqual(a["tags"], "Bandcamp Selects")
        self.assertEqual(a["image"], "https://f4.bcbits.com/img/0047838244_170.jpg")
        self.assertIn("Hosted by Tina Edwards", a["desc"])

    def test_radio_without_blob_fails_loudly(self):
        with self.assertRaises(ValueError):
            gather.parse_bandcamp_radio("<html></html>", {})

    def test_daily_saved_as_webpage_complete(self):
        # A browser's "Webpage, Complete" save makes links absolute and points pictures at its own folder.
        page = fixture("bandcamp-daily.html").decode("utf-8")
        saved = page.replace('href="/', 'href="https://daily.bandcamp.com/').replace(
            'src="https://f4.bcbits.com/img/', 'src="./Bandcamp Daily_files/')
        self.assertNotEqual(saved, page)
        self.assertEqual(gather.parse_bandcamp_daily(saved, {}), gather.parse_bandcamp_daily(page, {}))

    def test_picture_addresses(self):
        self.assertEqual(gather._bcbits("https://f4.bcbits.com/img/0047655551_150.jpg"), "https://f4.bcbits.com/img/0047655551_150.jpg")
        self.assertEqual(gather._bcbits("./Bandcamp Daily_files/0047655551_150.jpg"), "https://f4.bcbits.com/img/0047655551_150.jpg")
        self.assertEqual(gather._bcbits("Bandcamp%20Daily_files/0047928486_180"), "https://f4.bcbits.com/img/0047928486_180")
        self.assertIsNone(gather._bcbits("./Bandcamp Daily_files/logo.png"))


class Inbox(unittest.TestCase):
    """Pages Angus saves by hand, because Bandcamp turns automated readers away."""

    SOURCES = [{"id": "bandcamp-daily", "name": "Bandcamp Daily", "kind": "manual", "home": "https://daily.bandcamp.com/", "inbox": True, "keep": 60},
               {"id": "bandcamp-radio", "name": "Bandcamp Radio", "kind": "manual", "home": "https://bandcamp.com/radio", "inbox": True}]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data, self.inbox = os.path.join(self.tmp.name, "data"), os.path.join(self.tmp.name, "inbox")
        os.makedirs(os.path.join(self.data, "feed")); os.makedirs(self.inbox)
        gather.dump_json(os.path.join(self.data, "sources.json"), {"items": self.SOURCES})
        # What the blocked gatherer left behind: an old item and the link-only mark.
        old = gather.item("features-an-older-story", "An older story", "https://daily.bandcamp.com/features/an-older-story", "2026-09-30T00:00:00Z")
        gather.dump_json(os.path.join(self.data, "feed", "bandcamp-daily.json"),
                         {"id": "bandcamp-daily", "name": "Bandcamp Daily", "kind": "manual", "home": "https://daily.bandcamp.com/",
                          "updatedAt": "2026-11-06T00:00:00Z", "linkOnly": True, "about": "Bandcamp's music magazine.", "items": [old]})
        gather.dump_json(os.path.join(self.data, "status.json"), {"lastRun": "2026-11-28T00:00:00Z", "sources": {
            "bandcamp-daily": {"ok": False, "linkOnly": True, "error": "blocked"}, "moxie": {"ok": True, "count": 3}}})

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, name, data):
        with open(os.path.join(self.inbox, name), "wb") as f:
            f.write(data)

    def test_saved_pages_become_the_feed(self):
        self.put("Bandcamp Daily.html", fixture("bandcamp-daily.html"))
        self.put("Bandcamp Radio.htm", fixture("bandcamp-radio.html"))
        self.put("1. Open Bandcamp Daily.url", b"[InternetShortcut]\nURL=https://daily.bandcamp.com/\n")
        self.put("holiday.html", b"<html><body>Not Bandcamp</body></html>")
        self.put("blocked.html", b"<html><head><title>Client Challenge</title></head></html>")
        os.makedirs(os.path.join(self.inbox, "Bandcamp Daily_files"))
        got = gather.ingest_inbox(self.inbox, self.data, now="2026-11-29T02:00:00Z", log=lambda *_: None)
        self.assertEqual(got["read"], {"Bandcamp Daily.html": "bandcamp-daily", "Bandcamp Radio.htm": "bandcamp-radio"})
        self.assertEqual(sorted(got["skipped"]), ["blocked.html", "holiday.html"])
        self.assertIn("challenge", got["skipped"]["blocked.html"])
        daily = gather.load_json(os.path.join(self.data, "feed", "bandcamp-daily.json"), None)
        self.assertNotIn("linkOnly", daily)
        self.assertEqual(daily["about"], "Bandcamp's music magazine.")
        ids = [i["id"] for i in daily["items"]]
        self.assertIn("features-instant-self-titled-feature", ids)
        self.assertIn("features-an-older-story", ids, "what was already stored is kept")
        dates = [i["date"] or "" for i in daily["items"]]
        self.assertEqual(dates, sorted(dates, reverse=True), "newest first")
        self.assertGreater(len(ids), 25, "Bandcamp Daily keeps more than the usual 25")
        radio = gather.load_json(os.path.join(self.data, "feed", "bandcamp-radio.json"), None)
        self.assertTrue(any(i["id"] == "radio-bandcamp-selects-1009" for i in radio["items"]))
        st = gather.load_json(os.path.join(self.data, "status.json"), None)["sources"]
        self.assertEqual((st["bandcamp-daily"]["ok"], st["bandcamp-daily"]["inbox"], st["bandcamp-daily"]["count"]), (True, True, len(ids)))
        self.assertNotIn("linkOnly", st["bandcamp-daily"])
        self.assertEqual(st["moxie"], {"ok": True, "count": 3}, "other sources' status is untouched")
        # Files stay put: the laptop job moves them once the result is pushed.
        self.assertTrue(os.path.exists(os.path.join(self.inbox, "Bandcamp Daily.html")))

    def test_saving_the_same_page_again_adds_nothing(self):
        self.put("Bandcamp Daily.html", fixture("bandcamp-daily.html"))
        gather.ingest_inbox(self.inbox, self.data, now="2026-11-29T02:00:00Z", log=lambda *_: None)
        path = os.path.join(self.data, "feed", "bandcamp-daily.json")
        first = gather.load_json(path, None)
        self.put("Bandcamp Daily (1).html", fixture("bandcamp-daily.html"))
        gather.ingest_inbox(self.inbox, self.data, now="2026-11-30T02:00:00Z", log=lambda *_: None)
        self.assertEqual(gather.load_json(path, None), first, "same items, so the file is not rewritten")

    def test_single_file_saves_are_unpacked(self):
        # Chrome's "Webpage, Single File": the page inside an email-style wrapper, as Angus first saved it.
        import email.mime.multipart
        import email.mime.text
        msg = email.mime.multipart.MIMEMultipart("related", type="text/html")
        msg["From"], msg["Subject"], msg["Snapshot-Content-Location"] = "<Saved by Blink>", "Bandcamp Daily", "https://daily.bandcamp.com/"
        page = email.mime.text.MIMEText(fixture("bandcamp-daily.html").decode("utf-8"), "html", "utf-8")
        msg.attach(page)
        msg.attach(email.mime.text.MIMEText("body{}", "css", "utf-8"))
        sid, items = gather.read_saved_page(msg.as_bytes())
        self.assertEqual(sid, "bandcamp-daily")
        self.assertEqual(items, gather.parse_bandcamp_daily(fixture("bandcamp-daily.html"), {}))

    def test_new_items_are_staggered(self):
        src = [dict(s, drip=7) for s in self.SOURCES]
        gather.dump_json(os.path.join(self.data, "sources.json"), {"items": src})
        self.put("Bandcamp Daily.html", fixture("bandcamp-daily.html"))
        gather.ingest_inbox(self.inbox, self.data, now="2026-11-29T02:00:00Z", log=lambda *_: None)
        path = os.path.join(self.data, "feed", "bandcamp-daily.json")
        doc = gather.load_json(path, None)
        held = [i for i in doc["items"] if "published" in i]
        self.assertEqual(len(held), len(doc["items"]) - 1, "everything new is staggered; the stored story is left alone")
        rel = sorted(i["releaseAt"] for i in held)
        self.assertEqual(rel[0], "2026-11-29T02:00:00Z", "the first is out at once")
        self.assertLess(rel[-1], "2026-12-06T02:00:00Z", "the last within the week")
        self.assertGreater(rel[-1], "2026-12-05T02:00:00Z", "spread over the whole week")
        self.assertEqual(len(set(rel)), len(rel))
        by_release = sorted(held, key=lambda i: i["releaseAt"])
        self.assertEqual([i["published"] for i in by_release], sorted(i["published"] for i in held), "oldest first")
        self.assertIn("published ", by_release[-1]["tags"])
        self.assertEqual(by_release[0]["date"], "2026-11-29T02:00:00Z", "the first is dated now, at the top of today")
        for i in by_release[1:]:
            gap = (datetime.datetime.fromisoformat(i["releaseAt"].replace("Z", "+00:00"))
                   - datetime.datetime.fromisoformat(i["date"].replace("Z", "+00:00"))).total_seconds() / 3600
            self.assertTrue(2 <= gap <= 20, f"placed 2 to 20 hours before it appears, not {gap}")
        st = gather.load_json(os.path.join(self.data, "status.json"), None)["sources"]["bandcamp-daily"]
        self.assertEqual(st["newest"], "2026-11-29T02:00:00Z", "the one published now")
        # The same page saved again two days later reschedules nothing.
        self.put("Bandcamp Daily (1).html", fixture("bandcamp-daily.html"))
        gather.ingest_inbox(self.inbox, self.data, now="2026-12-01T02:00:00Z", log=lambda *_: None)
        self.assertEqual(gather.load_json(path, None), doc)

    def test_stagger_spans_the_next_week(self):
        items = [gather.item(f"a-{n}", f"Story {n}", f"https://daily.bandcamp.com/features/a-{n}", f"2026-12-0{n}T00:00:00Z") for n in (3, 2, 1)]
        out = gather.drip(items, "2026-12-04T00:00:00Z", 7)
        self.assertEqual([(i["id"], i["releaseAt"]) for i in out],
                         [("a-1", "2026-12-04T00:00:00Z"), ("a-2", "2026-12-06T08:00:00Z"), ("a-3", "2026-12-08T16:00:00Z")],
                         "evenly over the next 7 days, whenever the last save was")
        self.assertEqual(out[0]["tags"], "published 1 Dec")
        self.assertEqual(out[0]["date"], "2026-12-04T00:00:00Z", "the first is published now, dated now")
        self.assertTrue(all(i["date"] < i["releaseAt"] for i in out[1:]))
        self.assertEqual(gather.drip(items, "2026-12-04T00:00:00Z", 7), out, "the same every time")
        one = gather.drip(items[:1], "2026-12-04T00:00:00Z", 7)
        self.assertEqual(one[0]["releaseAt"], "2026-12-04T00:00:00Z", "a single new item is out at once")
        self.assertTrue(gather.is_out(one[0], "2026-12-04T00:00:00Z"))
        self.assertFalse(gather.is_out(one[0], "2026-12-03T23:59:59Z"), "hidden until its release, though its date is earlier")

    def test_an_empty_inbox_changes_nothing(self):
        before = gather.load_json(os.path.join(self.data, "status.json"), None)
        self.assertEqual(gather.ingest_inbox(self.inbox, self.data, log=lambda *_: None), {"read": {}, "skipped": {}})
        self.assertEqual(gather.load_json(os.path.join(self.data, "status.json"), None), before)

    def test_hand_fed_sources_are_never_fetched(self):
        ids = lambda xs: [s["id"] for s in xs]  # noqa: E731
        both = self.SOURCES + [{"id": "moxie", "kind": "nts", "slug": "moxie", "home": "https://www.nts.live/shows/moxie"}]
        self.assertEqual(ids(gather.select_sources(both)), ["moxie"])
        self.assertEqual(ids(gather.select_sources(both, match="bandcamp.com")), [])
        self.assertEqual(ids(gather.select_sources(both, only="bandcamp-radio")), ["bandcamp-radio"])


class ParseAnjunadeep(unittest.TestCase):
    SRC = {"id": "anjunadeep-releases", "name": "Anjunadeep releases", "kind": "manual", "home": "https://anjunadeep.com/music", "upcoming": True}

    def test_releases(self):
        items = gather.parse_anjunadeep(fixture("anjunadeep-music.html"), self.SRC)
        self.assertGreater(len(items), 20)
        a = next(i for i in items if i["id"] == "630928-anjunadeep-essentials-04")
        self.assertEqual(a["title"], "Anjunadeep Essentials 04")          # Various Artists left off
        self.assertEqual(a["url"], "https://anjunadeep.com/products/630928-anjunadeep-essentials-04")
        self.assertEqual(a["out"], "2026-12-10T00:00:00Z")
        self.assertEqual(a["desc"], "EP on Anjunadeep, out 10 Dec 2026.")
        self.assertEqual(a["tags"], "EP · Anjunadeep")
        self.assertTrue(a["image"].startswith("https://d1rgjmn2wmqeif.cloudfront.net/"))
        self.assertTrue(any(" – " in i["title"] for i in items), "artist names are included")
        labels = {i["tags"].split(" · ")[1] for i in items}
        self.assertTrue(labels <= {"Anjunadeep", "Anjunadeep Explorations", "Anjunachill"}, labels)

    def test_upcoming_enters_when_announced_and_returns_on_release_day(self):
        items = gather.parse_anjunadeep(fixture("anjunadeep-music.html"), self.SRC)
        day1 = "2026-10-14T03:00:00Z"
        first = {i["id"]: i for i in gather.gather_one(self.SRC, lambda u, timeout=25: fixture("anjunadeep-music.html"), None, day1)}
        ess = first["630928-anjunadeep-essentials-04"]
        self.assertEqual(ess["date"], day1, "upcoming release dated when first seen")
        past = next(i for i in first.values() if i["out"] < day1)
        self.assertEqual(past["date"], past["out"], "released items keep their release date")
        # a week later it is still dated by when it was announced
        later = gather.settle_upcoming([dict(i) for i in items], list(first.values()), "2026-10-21T03:00:00Z")
        self.assertEqual(next(i for i in later if i["id"] == ess["id"])["date"], day1)
        # on release day it takes its release date and comes back to the top
        out = gather.settle_upcoming([dict(i) for i in items], list(first.values()), "2026-12-10T01:00:00Z")
        self.assertEqual(next(i for i in out if i["id"] == ess["id"])["date"], "2026-12-10T00:00:00Z")


class Rollup(unittest.TestCase):
    SRC = {"id": "first-floor", "name": "First Floor", "kind": "rss", "url": "x",
           "rollup": {"match": "^[^–]+ – [^–]+$", "title": "Recommendations"}}

    def test_folds_recommendations_by_day(self):
        items = gather.parse_rss(fixture("substack-first-floor.rss"), self.SRC)
        out = gather.finish(items, self.SRC)
        rolls = [i for i in out if i["id"].startswith("rollup-")]
        self.assertTrue(rolls)
        r = rolls[0]
        self.assertRegex(r["title"], r"^First Floor recommendations, \d{1,2} [A-Z][a-z]{2}: \d+ records?$")
        self.assertTrue(r["links"])
        self.assertTrue(all(set(l) == {"t", "u"} for l in r["links"]))
        self.assertTrue(all(l["t"] in r["desc"] for l in r["links"]), "every record is named in the description")
        # the newsletter itself is not rolled away when its title has no dash
        self.assertTrue(any(i["title"] == "Underground Acquiescence" for i in out))
        self.assertLessEqual(len(out), gather.KEEP)
        dates = [i["date"] for i in out]
        self.assertEqual(dates, sorted(dates, reverse=True))


class About(unittest.TestCase):
    def test_each_kind_gives_the_show_in_its_own_words(self):
        cases = [("rss", "soundcloud-time-to-track.rss", "Andrew Wowk is a DJ, producer, radio host"),
                 ("rss", "substack-first-floor.rss", "A newsletter about electronic music"),
                 ("nts", "nts-show-gigi-fm.json", "Monthly inter-dimensional techno"),
                 ("bbc", "bbc-programme-b006wkfp.json", "The world's biggest DJs on the world's biggest decks."),
                 ("mixcloud", "mixcloud-user-johndigweed.json", "Some DJ careers are built on hype."),
                 ("abc", "abc-program-mix-up.html", "Huge local and international DJ sets"),
                 ("rinse", "rinse-papaoul.html", "New music from the international underground.")]
        for kind, name, start in cases:
            text = gather.parse_about(kind, fixture(name))
            self.assertTrue(text.startswith(start), (kind, text))
            self.assertLessEqual(len(text), gather.ABOUT_MAX)

    def test_long_text_is_cut_at_a_sentence(self):
        first = "A first sentence long enough to stand on its own as a description of the show, which it does well."
        t = gather.tidy_about(f"<p>{first} " + "Second one runs on and on " * 20 + "</p> https://x.y/z")
        self.assertEqual(t, first)
        self.assertEqual(gather.tidy_about("x" * 400)[-1], "…")

    def test_kept_for_a_month_then_fetched_again(self):
        src = {"id": "s", "kind": "rss", "url": "https://feed"}
        calls = []
        def fetcher(url):
            calls.append(url)
            return fixture("soundcloud-time-to-track.rss")
        prev = {"about": "Old words.", "aboutAt": "2026-10-20T00:00:00Z"}
        self.assertEqual(gather.fetch_about(src, fetcher, prev, "2026-11-01T00:00:00Z"), ("Old words.", "2026-10-20T00:00:00Z"))
        self.assertEqual(calls, [])
        text, at = gather.fetch_about(src, fetcher, prev, "2026-11-25T00:00:00Z")
        self.assertTrue(text.startswith("Andrew Wowk") and at == "2026-11-25T00:00:00Z")
        def dead(url):
            raise OSError("timed out")
        self.assertEqual(gather.fetch_about(src, dead, prev, "2026-11-25T00:00:00Z"), ("Old words.", "2026-10-20T00:00:00Z"))
        self.assertEqual(gather.fetch_about({"id": "m", "kind": "manual", "home": "x"}, dead, None, "2026-11-25T00:00:00Z"), (None, ""))


class Repeats(unittest.TestCase):
    def test_repeat_uploads_within_hours_are_dropped(self):
        items = [gather.item("c", "The Anjunadeep Edition 619 with Tim Green", "https://u/c", "2026-11-12T16:06:06Z"),
                 gather.item("b", "The Anjunadeep Edition 619 with Tim Green", "https://u/b", "2026-11-12T16:05:31Z"),
                 gather.item("a", "The Anjunadeep Edition 619 with Tim Green", "https://u/a", "2026-11-12T16:05:16Z"),
                 gather.item("d", "Lauren Laverne", "https://u/d", "2026-11-12T03:00:00Z"),
                 gather.item("e", "Lauren Laverne", "https://u/e", "2026-11-11T03:00:00Z")]
        out = gather.finish(items, {"id": "s", "name": "S", "kind": "rss", "url": "x"}, now=datetime.datetime(2026, 11, 13, tzinfo=gather.UTC))
        self.assertEqual([i["id"] for i in out], ["c", "d", "e"])   # a daily show a day apart stays


class Finish(unittest.TestCase):
    def test_fallback_image_dedupe_and_sort(self):
        src = {"id": "s", "name": "S", "kind": "rss", "url": "x", "image": "https://img/fallback.jpg"}
        items = [gather.item("a", "A", "https://u/a", "2026-01-01T00:00:00Z"),
                 gather.item("b", "B", "https://u/b", "2026-02-01T00:00:00Z", "", {"image": "https://img/b.jpg"}),
                 gather.item("a", "A again", "https://u/a2", "2026-03-01T00:00:00Z"),
                 gather.item("c", "no url", "", "2026-04-01T00:00:00Z")]
        out = gather.finish(items, src)
        self.assertEqual([i["id"] for i in out], ["b", "a"])
        self.assertEqual(out[1]["image"], "https://img/fallback.jpg")
        self.assertEqual(out[0]["image"], "https://img/b.jpg")

    def test_drops_items_more_than_a_day_ahead(self):
        src = {"id": "s", "name": "S", "kind": "rss", "url": "x"}
        now = datetime.datetime(2026, 10, 13, 12, 0, tzinfo=datetime.timezone.utc)
        items = [gather.item("past", "P", "https://u/p", "2026-10-12T00:00:00Z"),
                 gather.item("soon", "S", "https://u/s", "2026-10-14T06:00:00Z"),
                 gather.item("far", "F", "https://u/f", "2026-11-06T05:00:00Z"),
                 gather.item("undated", "U", "https://u/u", None)]
        self.assertEqual([i["id"] for i in gather.finish(items, src, now=now)], ["soon", "past", "undated"])

    def test_keeps_25(self):
        src = {"id": "s", "name": "S", "kind": "rss", "url": "x"}
        items = [gather.item(str(n), str(n), f"https://u/{n}", f"2026-01-{n % 28 + 1:02d}T00:00:00Z") for n in range(40)]
        self.assertEqual(len(gather.finish(items, src)), 25)


class SelectSources(unittest.TestCase):
    SRC = [{"id": "a", "url": "https://x.substack.com/feed", "home": "https://x.substack.com/"},
           {"id": "b", "url": "https://api.substack.com/feed/podcast/1.rss", "home": "https://notags.substack.com/"},
           {"id": "c", "slug": "moxie", "home": "https://www.nts.live/shows/moxie"}]

    def test_match_skip_only(self):
        ids = lambda xs: [s["id"] for s in xs]  # noqa: E731
        self.assertEqual(ids(gather.select_sources(self.SRC, match="substack.com")), ["a", "b"])
        self.assertEqual(ids(gather.select_sources(self.SRC, skip="Substack.com")), ["c"])
        self.assertEqual(ids(gather.select_sources(self.SRC, only="c, a")), ["a", "c"])
        self.assertEqual(ids(gather.select_sources(self.SRC)), ["a", "b", "c"])
        self.assertEqual(ids(gather.select_sources(self.SRC, match="substack.com, nts.live")), ["a", "b", "c"])
        self.assertEqual(ids(gather.select_sources(self.SRC, skip="substack.com,nts.live")), [])


class Run(unittest.TestCase):
    """The whole run against fixture files, with a fake fetch."""

    SOURCES = [
        {"id": "time-to-track", "name": "Time To Track", "kind": "rss",
         "url": "https://feeds.soundcloud.com/users/soundcloud:users:1908954/sounds.rss", "home": "https://soundcloud.com/andrew-wowk"},
        {"id": "nts-gigi-fm", "name": "GiGi FM", "kind": "nts", "slug": "gigi-fm", "home": "https://www.nts.live/shows/gigi-fm"},
        {"id": "rinse-papaoul", "name": "Papaoul", "kind": "rinse", "slug": "papaoul", "home": "https://www.rinse.fm/shows/papaoul"},
        {"id": "transitions", "name": "Transitions", "kind": "mixcloud", "user": "JohnDigweed", "home": "https://www.mixcloud.com/JohnDigweed/"},
        {"id": "bandcamp-daily", "name": "Bandcamp Daily", "kind": "manual", "home": "https://daily.bandcamp.com/"},
        {"id": "bandcamp-radio", "name": "Bandcamp Radio", "kind": "manual", "home": "https://bandcamp.com/radio"},
        {"id": "broken", "name": "Broken feed", "kind": "rss", "url": "https://example.invalid/feed", "home": "https://example.invalid/"},
    ]
    FILES = {
        "feeds.soundcloud.com/users/soundcloud:users:1908954": "soundcloud-time-to-track.rss",
        "nts.live/api/v2/shows/gigi-fm/episodes": "nts-gigi-fm.json",
        "rinse.fm/shows/papaoul": "rinse-papaoul.html",
        "api.mixcloud.com/JohnDigweed/cloudcasts": "mixcloud-johndigweed.json",
        "daily.bandcamp.com/": "bandcamp-daily.html",
        "bandcamp.com/radio": "bandcamp-radio.html",
    }

    def fake_fetch(self, url, timeout=25):
        for key, name in self.FILES.items():
            if key in url:
                return fixture(name)
        raise OSError(f"refused: {url}")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.feed = os.path.join(self.tmp.name, "feed")
        self.status = os.path.join(self.tmp.name, "status.json")

    def tearDown(self):
        self.tmp.cleanup()

    def read(self, name):
        with open(os.path.join(self.feed, name + ".json"), encoding="utf-8") as f:
            return json.load(f)

    def test_run_writes_feed_and_status(self):
        status = gather.run(self.SOURCES, self.feed, self.status, fetcher=self.fake_fetch, now="2026-10-13T00:00:00Z", log=lambda *a: None)
        self.assertEqual(status["lastRun"], "2026-10-13T00:00:00Z")
        for sid in ("time-to-track", "nts-gigi-fm", "rinse-papaoul", "transitions", "bandcamp-daily", "bandcamp-radio"):
            self.assertTrue(status["sources"][sid]["ok"], sid)
            body = self.read(sid)
            self.assertEqual(body["id"], sid)
            self.assertEqual(body["updatedAt"], "2026-10-13T00:00:00Z")
            self.assertEqual(len(body["items"]), status["sources"][sid]["count"])
            self.assertLessEqual(len(body["items"]), gather.KEEP)
            self.assertEqual(body["items"][0]["date"], status["sources"][sid]["newest"])
        broken = status["sources"]["broken"]
        self.assertFalse(broken["ok"])
        self.assertIn("refused", broken["error"])
        self.assertFalse(os.path.exists(os.path.join(self.feed, "broken.json")))
        with open(self.status, encoding="utf-8") as f:
            self.assertEqual(json.load(f), status)

    def test_failure_keeps_previous_file(self):
        gather.run(self.SOURCES[:1], self.feed, self.status, fetcher=self.fake_fetch, now="2026-10-13T00:00:00Z", log=lambda *a: None)
        before = self.read("time-to-track")

        def dead(url, timeout=25):
            raise OSError("timed out")
        status = gather.run(self.SOURCES[:1], self.feed, self.status, fetcher=dead, now="2026-10-14T00:00:00Z", log=lambda *a: None)
        self.assertEqual(self.read("time-to-track"), before)
        s = status["sources"]["time-to-track"]
        self.assertFalse(s["ok"])
        self.assertEqual(s["count"], len(before["items"]))
        self.assertEqual(s["newest"], before["items"][0]["date"])

    def test_unchanged_items_do_not_rewrite(self):
        gather.run(self.SOURCES[:1], self.feed, self.status, fetcher=self.fake_fetch, now="2026-10-13T00:00:00Z", log=lambda *a: None)
        gather.run(self.SOURCES[:1], self.feed, self.status, fetcher=self.fake_fetch, now="2026-10-14T00:00:00Z", log=lambda *a: None)
        self.assertEqual(self.read("time-to-track")["updatedAt"], "2026-10-13T00:00:00Z")

    def test_partial_run_keeps_other_status_entries(self):
        gather.run(self.SOURCES[:2], self.feed, self.status, fetcher=self.fake_fetch, now="2026-10-13T00:00:00Z", log=lambda *a: None)
        status = gather.run(self.SOURCES[1:2], self.feed, self.status, fetcher=self.fake_fetch, now="2026-10-14T00:00:00Z", log=lambda *a: None)
        self.assertEqual(set(status["sources"]), {"time-to-track", "nts-gigi-fm"})
        self.assertEqual(status["sources"]["time-to-track"]["at"], "2026-10-13T00:00:00Z")
        self.assertEqual(status["sources"]["nts-gigi-fm"]["at"], "2026-10-14T00:00:00Z")

    def test_bundle_collects_everything(self):
        data = self.tmp.name
        with open(os.path.join(data, "sources.json"), "w", encoding="utf-8") as f:
            json.dump({"items": self.SOURCES[:2]}, f)
        gather.run(self.SOURCES[:2], self.feed, self.status, fetcher=self.fake_fetch, now="2026-10-13T00:00:00Z", log=lambda *a: None)
        bundle = gather.write_bundle(data)
        self.assertEqual([s["id"] for s in bundle["sources"]], ["time-to-track", "nts-gigi-fm"])
        self.assertEqual(set(bundle["feed"]), {"time-to-track", "nts-gigi-fm"})
        self.assertEqual(bundle["status"]["lastRun"], "2026-10-13T00:00:00Z")
        with open(os.path.join(data, "bundle.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), bundle)
        self.assertTrue(self.read("time-to-track")["about"].startswith("Andrew Wowk"), "the description is kept in the feed file")
        self.assertNotIn("aboutAt", bundle["feed"]["time-to-track"], "but its date stays out of the bundle")

    def test_best_of_goes_by_title_and_date(self):
        def best(title, date="2026-12-10T00:00:00Z"):
            return gather.is_best_of({"title": title, "date": date})
        for t in ["The 50 Best Albums of 2026", "DEEP MEDi - 2026 Wrap", "Bandcamp Electronic: Best of the year",
                  "gorilla vs. bear\u2019s songs of 2026", "Our Song of the Year", "What All The Year End Lists This Year Are Missing"]:
            self.assertTrue(best(t), t)
        for t in ["The Best Music Merch Gifts of 2026", "The Best Albums of 2025", "RA.1072 bambinodj", "Best New Music", ""]:
            self.assertFalse(best(t), t)
        self.assertFalse(best("The Best Albums of 2026", "2026-10-31T00:00:00Z"), "too early")
        self.assertFalse(best("Song of the Year", "2027-11-20T00:00:00Z"), "next year's")

    def test_best_of_outlives_the_shows_own_list(self):
        data = self.tmp.name
        path = os.path.join(data, f"best-{gather.BEST_YEAR}.json")

        def save(items, ids=("a", "b")):
            os.makedirs(self.feed, exist_ok=True)
            gather.dump_json(os.path.join(data, "sources.json"), {"items": [{"id": i} for i in ids]})
            gather.dump_json(os.path.join(self.feed, "a.json"), {"items": items})
            return gather.write_bundle(data, now=datetime.datetime(2026, 12, 20, tzinfo=gather.UTC))
        old = gather.item("old", "Best of 2026", "https://x/old", "2026-12-05T00:00:00Z")
        new = gather.item("new", "Best tracks of 2026", "https://x/new", "2026-12-12T00:00:00Z")
        plain = gather.item("plain", "Episode 9", "https://x/9", "2026-12-13T00:00:00Z")
        self.assertEqual(save([old])["best"], [{"sid": "a", "id": "old"}], "carried under its show, so only pointed at")
        self.assertEqual(save([plain, new])["best"], [{"sid": "a", "id": "new"}, {"sid": "a", **old}], "gone from its show, so kept whole")
        self.assertEqual(save([plain, {**new, "title": "Best songs of 2026"}])["best"][0], {"sid": "a", "id": "new"})
        self.assertEqual(gather.load_json(path, {})["items"][0]["title"], "Best songs of 2026", "refreshed from the show")
        doc = gather.load_json(path, {})
        gather.dump_json(path, {**doc, "leaveOut": ["new"]})
        self.assertEqual([i["id"] for i in save([plain, new])["best"]], ["old"], "left out by hand, and stays out")
        self.assertEqual([i["id"] for i in save([plain, new])["best"]], ["old"])
        self.assertEqual(save([plain], ids=("b",))["best"], [], "a removed show's pieces go with it")

    def test_bundle_carries_recent_items_and_counts_the_rest(self):
        data = self.tmp.name
        with open(os.path.join(data, "sources.json"), "w", encoding="utf-8") as f:
            json.dump({"items": []}, f)
        os.makedirs(self.feed, exist_ok=True)
        dates = ["2026-11-10", "2026-11-01", "2026-10-20", "2026-09-01", "2026-08-01", "2026-07-01"]
        gather.dump_json(os.path.join(self.feed, "busy.json"), {"items": [gather.item(d, d, "https://x/" + d, d + "T00:00:00Z") for d in dates]})
        gather.dump_json(os.path.join(self.feed, "quiet.json"), {"items": [gather.item(d, d, "https://x/" + d, d + "T00:00:00Z") for d in dates[3:]]})
        b = gather.write_bundle(data, now=datetime.datetime(2026, 11, 16, tzinfo=gather.UTC))
        self.assertEqual([i["id"] for i in b["feed"]["busy"]["items"]], dates[:3])
        self.assertEqual(b["feed"]["busy"]["more"], 3)
        self.assertEqual(len(b["feed"]["quiet"]["items"]), 3, "a quiet show keeps its newest few")
        self.assertNotIn("more", b["feed"]["quiet"])

    def test_glance_summarises_for_the_claude_page(self):
        data = self.tmp.name
        srcs = [dict(self.SOURCES[0], group="Radio"), dict(self.SOURCES[1], group="NTS"),
                {"id": "pod", "name": "A Podcast (Network)", "kind": "rss", "url": "https://feeds.example.com/pod.rss", "group": "Podcasts"},
                {"id": "label", "name": "Label releases", "kind": "manual", "home": "https://x", "group": "Progressive", "upcoming": True}]
        with open(os.path.join(data, "sources.json"), "w", encoding="utf-8") as f:
            json.dump({"items": srcs}, f)
        gather.run(srcs[:2], self.feed, self.status, fetcher=self.fake_fetch, now="2026-10-13T00:00:00Z", log=lambda *a: None)
        gather.dump_json(os.path.join(self.feed, "pod.json"), {"items": [gather.item("e1", "Episode one", "https://p/e1", "2026-10-12T23:00:00Z", "", {"audio": "https://cdn.example.com/e1.mp3"})]})
        gather.dump_json(os.path.join(self.feed, "label.json"), {"items": [
            gather.item("r1", "Artist – Soon", "https://l/r1", "2026-10-12T05:00:00Z", "", {"out": "2026-11-20T00:00:00Z"}),
            gather.item("r0", "Artist – Old", "https://l/r0", "2026-09-01T00:00:00Z", "", {"out": "2026-09-01T00:00:00Z"})]})
        with open(os.path.join(data, "state.json"), "w", encoding="utf-8") as f:
            json.dump({"paused": ["nts-gigi-fm"], "lastSeen": "2026-10-12T22:00:00Z",
                       "saved": {"k": {"title": "Kept", "url": "https://k", "sname": "Somewhere", "savedAt": "2026-10-07T01:00:00Z"}}}, f)
        g = gather.write_glance(data, now="2026-10-13T00:00:00Z")
        self.assertEqual(len(g["items"]), 20)
        self.assertFalse(any(i["sid"] == "nts-gigi-fm" for i in g["items"]), "paused sources are left out")
        dates = [i["d"] for i in g["items"]]
        self.assertEqual(dates, sorted(dates, reverse=True))
        ep = next(i for i in g["items"] if i["sid"] == "pod")
        self.assertEqual(ep["sp"], "A Podcast (Network) Episode one", "podcast episodes get a Spotify search")
        self.assertFalse(any("sp" in i for i in g["items"] if i["sid"] == "time-to-track"), "SoundCloud doesn't")
        self.assertEqual([r["t"] for r in g["releases"]], ["Artist – Soon"], "only releases not yet out")
        self.assertEqual(g["saved"], [{"t": "Kept", "u": "https://k", "s": "Somewhere", "at": "2026-10-07T01:00:00Z"}])
        self.assertGreaterEqual(g["newCount"], 1)
        self.assertEqual((g["sources"], g["paused"]), (4, 1))
        self.assertLess(len(json.dumps(g)), 20000, "small enough to copy in one go")

    def test_blocked_bandcamp_becomes_link_only(self):
        def blocked(url, timeout=25):
            raise OSError("HTTP Error 403: Forbidden")
        status = gather.run(self.SOURCES[4:6], self.feed, self.status, fetcher=blocked, now="2026-10-13T00:00:00Z", log=lambda *a: None)
        s = status["sources"]["bandcamp-daily"]
        self.assertFalse(s["ok"])
        self.assertTrue(s["linkOnly"])
        body = self.read("bandcamp-daily")
        self.assertTrue(body["linkOnly"])
        self.assertEqual(body["items"], [])
        self.assertEqual(body["home"], "https://daily.bandcamp.com/")
        # and it recovers once Bandcamp answers again
        gather.run(self.SOURCES[4:6], self.feed, self.status, fetcher=self.fake_fetch, now="2026-10-14T00:00:00Z", log=lambda *a: None)
        body = self.read("bandcamp-daily")
        self.assertNotIn("linkOnly", body)
        self.assertTrue(body["items"])


if __name__ == "__main__":
    unittest.main()
