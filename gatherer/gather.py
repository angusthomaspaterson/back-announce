#!/usr/bin/env python3
"""Back Announce gatherer.

Reads data/sources.json, fetches the newest items from every source and writes
one file per source to data/feed/<id>.json plus data/status.json.

Usage:  python3 gatherer/gather.py [--data data] [--only id,id,...] [--workers 6]

SOURCE KINDS
  rss       {"id","name","kind":"rss","url","home"}         any RSS/Atom feed (SoundCloud, podcasts, Substack)
  nts       {"id","name","kind":"nts","slug","home"}        an NTS show, read from the public NTS API
  bbc       {"id","name","kind":"bbc","pid","home"}         a BBC radio programme (brand pid), read from the
                                                             BBC Sounds listing; opens in the BBC Sounds app
  abc       {"id","name","kind":"abc","home"}               a triple j or Double J program page; its latest
                                                             episodes' own pages give the audio and tracklist
  rinse     {"id","name","kind":"rinse","slug","home"}      a Rinse FM show, read from its show page
  ra        {"id","name","kind":"ra","home"}                RA's features, read from ra.co/features (RA has no feed for them)
  mixcloud  {"id","name","kind":"mixcloud","user","home"}   a Mixcloud account, read from api.mixcloud.com/<user>/cloudcasts/
  manual    {"id","name","kind":"manual","home"}            Bandcamp Daily and Bandcamp Radio, read from their home pages.
                                                             If Bandcamp refuses the request the source is marked link-only.
Optional on any source:
  "rollup": {"match": "<regex on title>", "title": "Recommendations"}
            items whose title matches are folded into one item per day
            (First Floor posts each track recommendation as its own post).
  "match":  a regex on the title; only items that match are kept.
  "matchUrl": a regex on the item's address; only items that match are kept (Mixmag's features).
  "artistFromUrl": true to put the artist, read from the address, in front of the title (Pitchfork).
  "image":  a fallback image URL for items that carry none (a show's artwork).
  "inbox":  true for a source fed by hand: Angus saves its page from his browser into the inbox
            folder and --inbox reads the file. It is never fetched (Bandcamp Daily and Radio).
  "keep":   how many items to keep instead of the usual 25.
  "drip":   for an inbox source, stagger newly read items over this many days, the first now.

A source that fails keeps its previous feed file and the error is written to
status.json. Only the standard library is used. Each source keeps its newest 25.
"""
import argparse
import datetime
import email
import hashlib
import html
import http.client
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36"
KEEP = 25
TIMEOUT = 25
WORKERS = 6
UTC = datetime.timezone.utc

NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd",
    "media": "http://search.yahoo.com/mrss/",
    "content": "http://purl.org/rss/1.0/modules/content/",
}


# ---------- helpers ----------

def fetch(url, timeout=TIMEOUT):
    """GET a URL as bytes, presenting as desktop Chrome."""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def iso(dt):
    """Format a datetime as an ISO 8601 UTC string with a Z."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_date(s):
    """Turn an ISO 8601 or RFC 2822 date string into ISO UTC, or None."""
    if not s:
        return None
    s = s.strip()
    try:
        return iso(datetime.datetime.fromisoformat(s.replace("Z", "+00:00")))
    except ValueError:
        pass
    try:
        return iso(parsedate_to_datetime(s))
    except (TypeError, ValueError):
        return None


def strip(s, n=600):
    """Remove tags, collapse whitespace, unescape entities and cap the length."""
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html.unescape(re.sub(r"\s+", " ", s)).strip()
    return s[: n - 1] + "…" if len(s) > n else s


def clean_id(s):
    return re.sub(r"[^A-Za-z0-9_.~:@+-]", "-", s or "")[-120:]


def item(id_, title, url, date, desc="", extra=None):
    d = {"id": clean_id(id_), "title": (title or "").strip(), "url": url, "date": date, "desc": strip(desc)}
    if extra:
        d.update(extra)
    return d


def day_month(d):
    """'4 Oct' without the platform-specific %-d."""
    return f"{d.day} {d.strftime('%b')}"


def _last_sunday(year, month):
    d = datetime.date(year, month, 31 if month in (3, 10) else 28)
    while d.weekday() != 6:
        d -= datetime.timedelta(days=1)
    return d


def uk_to_utc(naive):
    """Convert a naive UK wall-clock time to an aware UTC datetime.

    British Summer Time runs from 01:00 UTC on the last Sunday of March to
    01:00 UTC on the last Sunday of October.
    """
    start = datetime.datetime.combine(_last_sunday(naive.year, 3), datetime.time(1), tzinfo=UTC)
    end = datetime.datetime.combine(_last_sunday(naive.year, 10), datetime.time(1), tzinfo=UTC)
    as_utc = naive.replace(tzinfo=UTC)
    if start <= as_utc - datetime.timedelta(hours=1) < end:
        return as_utc - datetime.timedelta(hours=1)
    return as_utc


def _text(el, path):
    return (el.findtext(path, default="", namespaces=NS) or "").strip()


# ---------- parsers (no network; each takes the fetched body) ----------

def parse_rss(data, src):
    """RSS 2.0 or Atom. Returns a list of items."""
    if isinstance(data, bytes):
        data = data.lstrip()
    root = ET.fromstring(data)
    out = []
    channel = root.find("channel")
    channel_img = None
    if channel is not None:
        ci = channel.find("itunes:image", NS)
        if ci is not None:
            channel_img = ci.get("href")
        if not channel_img:
            channel_img = _text(channel, "image/url") or None
    for e in root.iter("item"):  # RSS 2.0
        title = _text(e, "title")
        link = _text(e, "link")
        enc = e.find("enclosure")
        audio = enc.get("url") if enc is not None else None
        if audio and not (enc.get("type") or "audio").startswith("audio"):
            audio = None
        guid = _text(e, "guid") or link or title
        date = parse_date(_text(e, "pubDate"))
        desc = _text(e, "description") or _text(e, "itunes:summary")
        dur = _text(e, "itunes:duration") or None
        img = None
        ii = e.find("itunes:image", NS)
        if ii is not None:
            img = ii.get("href")
        if not img and enc is not None and (enc.get("type") or "").startswith("image/"):
            img = enc.get("url")
        if not img:
            # The first with an address: Pitchfork puts an empty <media:content/> before its thumbnail.
            img = next((m.get("url") for tag in ("media:content", "media:thumbnail")
                        for m in e.findall(tag, NS) if m.get("url")), None)
        if not img:
            body = _text(e, "content:encoded") or desc
            m = re.search(r'<img[^>]+src="([^"]+)"', body)
            if m:
                img = html.unescape(m.group(1))
        out.append(item(guid, title, link or audio or "", date, desc,
                        {"audio": audio, "duration": dur, "image": img or channel_img}))
    if not out:  # Atom
        for e in root.findall("atom:entry", NS):
            title = _text(e, "atom:title")
            link = ""
            for le in e.findall("atom:link", NS):
                if le.get("rel") in (None, "alternate"):
                    link = le.get("href") or ""
                    break
            date = parse_date(_text(e, "atom:published") or _text(e, "atom:updated"))
            # YouTube channel feeds keep the description and thumbnail in a media:group.
            desc = _text(e, "atom:summary") or _text(e, "atom:content") or _text(e, "media:group/media:description")
            thumb = e.find("media:group/media:thumbnail", NS)
            out.append(item(_text(e, "atom:id") or link, title, link, date, desc,
                            {"image": thumb.get("url")} if thumb is not None and thumb.get("url") else None))
    return out


def parse_nts(data, src):
    data = json.loads(data)
    out = []
    for ep in data.get("results", []):
        alias = ep.get("episode_alias") or ""
        url = f"https://www.nts.live/shows/{src['slug']}/episodes/{alias}"
        genres = ", ".join(g.get("value", "") for g in (ep.get("genres") or [])[:4])
        media = ep.get("media") or {}
        out.append(item(alias or url, ep.get("name") or src["name"], url, parse_date(ep.get("broadcast")),
                        ep.get("description") or "",
                        {"tags": genres, "location": ep.get("location_long") or "",
                         "image": media.get("picture_medium") or media.get("picture_small")}))
    return out


def parse_bbc(data, src):
    """BBC Sounds: the episodes of one programme that are available to play now.

    The listing is open worldwide. Playback on the BBC Sounds website is UK only, but
    the BBC Sounds app plays these episodes outside the UK (Angus confirmed, 7 Nov 2026).
    Episodes leave the list when their BBC Sounds window closes, so each card
    says how long it stays up. Dated by when the episode became available,
    which is just after it went to air.
    """
    data = json.loads(data)
    out = []
    for p in data.get("data", []):
        pid = (p.get("urn") or "").rsplit(":", 1)[-1] or p.get("id")
        titles = p.get("titles") or {}
        syn = p.get("synopses") or {}
        avail = p.get("availability") or {}
        until = parse_date(avail.get("to"))
        desc = syn.get("long") or syn.get("medium") or syn.get("short") or ""
        if until:
            perth = datetime.datetime.fromisoformat(until.replace("Z", "+00:00")) + datetime.timedelta(hours=8)
            desc = f"On BBC Sounds until {day_month(perth)}. {desc}"
        secs = (p.get("duration") or {}).get("value")
        img = p.get("image_url")
        out.append(item(pid, titles.get("secondary") or titles.get("entity_title") or titles.get("primary") or src["name"],
                        f"https://www.bbc.co.uk/sounds/play/{pid}",
                        parse_date(avail.get("from")) or parse_date((p.get("release") or {}).get("date")), desc,
                        {"image": img.replace("{recipe}", "640x360") if img else None,
                         "duration": str(secs) if secs else None, "until": until}))
    return out


ABC_EPISODES = 10


def parse_abc_program(page, src):
    """An ABC program page (triple j, Double J): the addresses of its latest episodes."""
    if isinstance(page, bytes):
        page = page.decode("utf-8", "ignore")
    path = urllib.parse.urlsplit(src["home"]).path.rstrip("/")
    links = re.findall(rf'href="({re.escape(path)}/[a-z0-9-]+/\d+)"', page)
    return ["https://www.abc.net.au" + p for p in list(dict.fromkeys(links))[:ABC_EPISODES]]


def abc_image(page):
    """A page's own picture, or None when it only has the station's logo (core-assets)."""
    og = re.search(r'property="og:image" content="([^"]+)"', page)
    url = html.unescape(og.group(1)) if og else None
    return None if not url or "/core-assets/" in url else url


def parse_abc_episode(page, src):
    """One ABC episode page: its audio file, dates, synopsis and tracklist.

    The audio is a plain MP3 or AAC file, so the apps can play it. Episodes stay up
    for about four weeks; each card says until when.
    """
    if isinstance(page, bytes):
        page = page.decode("utf-8", "ignore")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    dp = json.loads(m.group(1))["props"]["pageProps"]["data"]["documentProps"]
    date = parse_date(dp.get("availableFrom"))
    title = (dp.get("title") or src["name"]).strip()
    same = lambda s: s.lower().replace("&", "and")  # noqa: E731  ("Home and Hosed" vs "Home & Hosed")
    if date and same(title) in same(src["name"]):
        # Doof's episodes are all called "Doof"; give each its broadcast date (Perth).
        perth = datetime.datetime.fromisoformat(date.replace("Z", "+00:00")) + datetime.timedelta(hours=8)
        title = f"{title}, {day_month(perth)}"
    desc = (dp.get("synopsis") or "").strip()
    if desc and desc[-1] not in ".!?…":
        desc += "."
    until = parse_date(dp.get("availableTo"))
    if until:
        perth = datetime.datetime.fromisoformat(until.replace("Z", "+00:00")) + datetime.timedelta(hours=8)
        desc = f"{desc} Available until {day_month(perth)}.".strip()
    tracks = ((dp.get("tracklistPrepared") or {}).get("items")) or []
    if tracks:
        desc += " Tracklist: " + "; ".join(f"{t.get('artist', '')} – {t.get('title', '')}".strip(" –") for t in tracks)
    audio = [r for r in dp.get("renditions") or [] if (r.get("MIMEType") or "").startswith("audio/")]
    audio.sort(key=lambda r: r.get("MIMEType") != "audio/mpeg")
    secs = dp.get("duration")
    return item(dp.get("id") or dp.get("canonicalURL"), title, dp.get("canonicalURL"), date, desc,
                {"audio": audio[0]["url"] if audio else None, "image": abc_image(page),
                 "duration": str(secs) if secs else None, "until": until})


def parse_rinse(page, src):
    if isinstance(page, bytes):
        page = page.decode("utf-8", "ignore")
    og = re.search(r'property="og:image" content="([^"]+)"', page)
    show_img = html.unescape(og.group(1)) if og else None
    files = rinse_files(page)
    seen, out = set(), []
    for m in re.finditer(r"/episodes/([a-z0-9-]+)", page):
        slug = m.group(1)
        if slug in seen or not slug.startswith(src["slug"]):
            continue
        seen.add(slug)
        dm = re.search(r"(\d{2})-(\d{2})-(\d{4})-(\d{2})(\d{2})$", slug)
        date = None
        if dm:
            d, mo, y, hh, mm = map(int, dm.groups())
            date = iso(uk_to_utc(datetime.datetime(y, mo, d, hh, mm)))
            title = f"{src['name']}, {day_month(datetime.date(y, mo, d))} {y}"
        else:
            title = src["name"]
        extra = {"image": show_img}
        if slug in files:
            # The replay Rinse publishes for each episode: a plain MP3, so it plays in the app.
            extra["audio"], mins = files[slug]
            extra["duration"] = str(mins * 60) if mins else None
        out.append(item(slug, title, f"https://www.rinse.fm/episodes/{slug}", date, "", extra))
        if len(out) >= KEEP:
            break
    return out


def rinse_files(page):
    """slug -> (replay MP3 address, length in minutes) from the episode records in a Rinse page.

    The page embeds each episode as escaped JSON: "slug", then "episodeLength" and "fileUrl"
    (https://replay.rinse.fm/....mp3). An episode not yet uploaded has no fileUrl and is left out.
    """
    text = page.replace('\\"', '"').replace("\\u002F", "/")
    out = {}
    # From one episode's slug up to its fileUrl, never running into the next episode's slug.
    for m in re.finditer(r'"slug":"([a-z0-9-]+)"((?:(?!"slug":").){0,3000}?)"fileUrl":"(https://[^"]+?\.mp3)"', text, re.S):
        slug, between, url = m.groups()
        if slug in out:
            continue
        mins = re.search(r'"episodeLength":(\d+)', between)
        try:
            url = json.loads(f'"{url}"')   # undo JSON escapes such as & for "&"
        except ValueError:
            pass
        out[slug] = (url, int(mins.group(1)) if mins else None)
    return out


def parse_mixcloud(data, src):
    data = json.loads(data)
    out = []
    for c in data.get("data", []):
        pics = c.get("pictures") or {}
        secs = c.get("audio_length")
        tags = ", ".join(t.get("name", "") for t in (c.get("tags") or [])[:4])
        out.append(item(c.get("key") or c.get("url"), c.get("name") or src["name"], c.get("url"),
                        parse_date(c.get("created_time")), "",
                        {"image": pics.get("large") or pics.get("medium"),
                         "duration": str(secs) if secs else None, "tags": tags}))
    return out


def parse_bandcamp_daily(page, src):
    """daily.bandcamp.com: every 'list-article' block on the home page."""
    if isinstance(page, bytes):
        page = page.decode("utf-8", "ignore")
    out, seen = [], set()
    for chunk in page.split('class="list-article')[1:]:
        # A page saved from a browser as "Webpage, Complete" has its links made absolute.
        m = re.search(r'<a class="title" href="(?:https://daily\.bandcamp\.com)?(/[a-z0-9-]+/[a-z0-9-]+)/?">(.*?)</a>', chunk, re.S)
        if not m:
            continue
        path, title = m.group(1), html.unescape(m.group(2))
        if path in seen:
            continue
        seen.add(path)
        fr = re.search(r'<a class="franchise" href="[^"]*">(.*?)</a>', chunk, re.S)
        franchise = html.unescape(fr.group(1)).strip().title() if fr else ""
        dm = re.search(r"([A-Z][a-z]+ \d{1,2}, \d{4})", chunk)
        date = None
        if dm:
            try:
                date = iso(datetime.datetime.strptime(dm.group(1), "%B %d, %Y"))
            except ValueError:
                pass
        im = re.search(r'<img[^>]*? src="([^"]+)"', chunk)
        bl = re.search(r'<p class="blurb">(.*?)</p>', chunk, re.S)
        out.append(item(path.strip("/").replace("/", "-"), title, "https://daily.bandcamp.com" + path, date,
                        bl.group(1) if bl else "", {"tags": franchise, "image": _bcbits(im.group(1)) if im else None}))
    return out


def _bcbits(src):
    """A Bandcamp picture's address. A "Webpage, Complete" save points pictures at its own
    folder ("./Bandcamp Daily_files/0047655551_150.jpg"); the file name is Bandcamp's own, so
    the address it came from can be put back. Anything else that isn't a web address is dropped."""
    src = html.unescape(src or "")
    if src.startswith("https://"):
        return src
    m = re.search(r"(?:^|[/\\])(\d{10}_\d+(?:\.jpg)?)$", src)
    return f"https://f4.bcbits.com/img/{m.group(1)}" if m else None


def parse_bandcamp_radio(page, src):
    """bandcamp.com/radio: the shows list in the page's data-blob JSON."""
    if isinstance(page, bytes):
        page = page.decode("utf-8", "ignore")
    m = re.search(r'data-blob="([^"]+)"', page)
    if not m:
        raise ValueError("no data-blob on the Bandcamp Radio page")
    blob = json.loads(html.unescape(m.group(1)))
    out = []
    for s in (blob.get("appData") or {}).get("shows") or []:
        if s.get("isDraft"):
            continue
        path = s.get("itemUrl") or ""
        if not path:
            continue
        franchise = s.get("franchiseName") or ""
        title = s.get("title") or franchise
        if franchise and franchise.lower() not in title.lower():
            title = f"{franchise}: {title}"
        desc = " ".join(x for x in (s.get("description") or "", strip(s.get("attribution") or "")) if x)
        img = s.get("imageId")
        out.append(item(path.strip("/").replace("/", "-"), title, "https://bandcamp.com" + path,
                        parse_date(s.get("date")), desc,
                        {"tags": franchise, "image": f"https://f4.bcbits.com/img/{int(img):010d}_170.jpg" if img else None}))
    return out


def parse_anjunadeep(page, src):
    """anjunadeep.com/music: the label's releases, including upcoming ones.

    The page embeds its data as Next.js JSON (Apollo cache): product_groups with title, type,
    release_date, slug and artwork, pointing at artists and labels by reference.
    """
    if isinstance(page, bytes):
        page = page.decode("utf-8", "ignore")
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', page, re.S)
    if not m:
        raise ValueError("no release data on the Anjunadeep music page")
    cache = json.loads(m.group(1))["props"]["pageProps"]["__APOLLO_STATE__"]
    ref = lambda r: cache.get((r or {}).get("__ref", ""), {})  # noqa: E731
    out = []
    for key, g in cache.items():
        if not key.startswith("product_groups:") or g.get("reference_type") != "release" or not g.get("slug"):
            continue
        artist = (ref(g.get("artist")).get("name") or "").strip()
        label = (ref(g.get("label")).get("name") or "Anjunadeep").strip()
        kind = (g.get("type") or "release").replace("_", " ")
        kind = kind.upper() if kind in ("ep", "lp") else kind.capitalize()
        title = g.get("title") or ""
        if artist and artist.lower() != "various artists":
            title = f"{artist} – {title}"
        out_date = parse_date((g.get("release_date") or "")[:10] + "T00:00:00Z") if g.get("release_date") else None
        when = datetime.datetime.fromisoformat(out_date.replace("Z", "+00:00")) if out_date else None
        images = {i.get("size"): i.get("url") for i in (g.get("images") or [])}
        out.append(item(g["slug"], title, f"https://anjunadeep.com/products/{g['slug']}", out_date,
                        f"{kind} on {label}" + (f", out {day_month(when)} {when.year}." if when else "."),
                        {"tags": f"{kind} · {label}", "out": out_date, "image": images.get("m") or g.get("image_url")}))
    return out


def settle_upcoming(items, prev_items, now_iso):
    """For a release schedule: date a not-yet-released item by when it was first seen.

    It enters the feed on the day it is announced (its release date is in the description),
    and comes back to the top on release day, when its date becomes the release date.
    """
    first_seen = {i["id"]: i.get("date") for i in (prev_items or []) if i.get("date") and i["date"] <= now_iso}
    for i in items:
        out = i.get("out") or i.get("date")
        i["date"] = first_seen.get(i["id"], now_iso) if out and out > now_iso else out
    return items


# ---------- kinds (fetch + parse) ----------

def do_rss(src, fetcher):
    return parse_rss(fetcher(src["url"]), src)


def do_nts(src, fetcher):
    return parse_nts(fetcher(f"https://www.nts.live/api/v2/shows/{src['slug']}/episodes?limit={KEEP}&offset=0"), src)


def do_bbc(src, fetcher):
    return parse_bbc(fetcher("https://rms.api.bbc.co.uk/v2/programmes/playable?container="
                             f"{src['pid']}&sort=sequential&type=episode&limit={KEEP}"), src)


def _retrying(fetcher, tries=3, pause=2):
    """The ABC's pages are large (about half a megabyte each) and sometimes stall part-way."""
    def get(url):
        for n in range(tries):
            try:
                return fetcher(url)
            except (OSError, http.client.HTTPException) as e:
                if n == tries - 1 or (isinstance(e, urllib.error.HTTPError) and e.code < 500):
                    raise
                time.sleep(pause * (n + 1))
    return get


def do_abc(src, fetcher):
    fetcher = _retrying(fetcher)
    """Read each listed episode; skip pages that won't parse or carry no audio (a collection,
    an interview clip or an old article in the list)."""
    program = fetcher(src["home"])
    urls = parse_abc_program(program, src)
    # Episodes without a picture of their own get the show's artwork instead of the logo.
    show_img = abc_image(program.decode("utf-8", "ignore") if isinstance(program, bytes) else program)
    out, err = [], None
    for u in urls:
        try:
            it = parse_abc_episode(fetcher(u), src)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            err = e
            continue
        if it.get("audio"):
            it["image"] = it.get("image") or show_img
            out.append(it)
        else:
            err = ValueError(f"no audio on {u}")
    if urls and not out:
        raise err
    return out


def do_rinse(src, fetcher):
    return parse_rinse(fetcher(f"https://www.rinse.fm/shows/{src['slug']}"), src)


def parse_ra(page, src):
    """RA's features page (ra.co/features). RA publishes no feed for its writing, but the page
    carries its latest 25 features as data: title, blurb, date, picture and address."""
    if isinstance(page, bytes):
        page = page.decode("utf-8", "ignore")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    state = json.loads(m.group(1))["props"]["apolloState"]
    out = []
    for f in state.values():
        if not isinstance(f, dict) or f.get("__typename") != "Feature" or not f.get("contentUrl"):
            continue
        img = f.get("imageListingUrl") or next((i.get("imageUrl") for i in f.get("images") or [] if i.get("imageUrl")), None)
        out.append(item(f"ra-feature-{f.get('id')}", f.get("title"), urllib.parse.urljoin("https://ra.co", f["contentUrl"]),
                        parse_date(f.get("date")), f.get("blurb") or "", {"image": img}))
    return out


def do_ra(src, fetcher):
    return parse_ra(fetcher(src["home"]), src)


def do_mixcloud(src, fetcher):
    return parse_mixcloud(fetcher(f"https://api.mixcloud.com/{src['user']}/cloudcasts/?limit={KEEP}"), src)


# ---------- what each show is: one or two sentences in its own words ----------
# Fetched once and kept in the feed file, then refreshed monthly. A source in sources.json
# can carry its own "about" instead, which the web app prefers.

ABOUT_MAX = 280
ABOUT_DAYS = 30


def tidy_about(text, n=ABOUT_MAX):
    """Plain text, cut at a sentence end before n characters where there is one."""
    t = strip(text, 4000)
    t = re.sub(r"https?://\S+", "", t).strip(" -|")
    if len(t) <= n:
        return t
    cut = t[:n]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[:end + 1] if end > n // 3 else cut[:n - 1].rstrip() + "…"


def _meta(page, name):
    if isinstance(page, bytes):
        page = page.decode("utf-8", "ignore")
    m = re.search(rf'<meta[^>]+(?:name|property)="{re.escape(name)}"[^>]+content="([^"]*)"', page) or \
        re.search(rf'<meta[^>]+content="([^"]*)"[^>]+(?:name|property)="{re.escape(name)}"', page)
    return html.unescape(m.group(1)) if m else ""


def parse_about(kind, data):
    """The show's own description from the page or API answer fetched for it, or ''."""
    if kind == "rss":
        root = ET.fromstring(data.lstrip() if isinstance(data, bytes) else data)
        ch = root.find("channel")
        if ch is not None:
            return tidy_about(_text(ch, "itunes:summary") or _text(ch, "description"))
        return tidy_about(_text(root, "atom:subtitle"))
    if kind == "nts":
        return tidy_about(json.loads(data).get("description") or "")
    if kind == "bbc":
        p = json.loads(data).get("programme") or {}
        return tidy_about(p.get("short_synopsis") or p.get("medium_synopsis") or "")
    if kind == "mixcloud":
        return tidy_about(json.loads(data).get("biog") or "")
    if kind in ("abc", "rinse", "ra"):
        return tidy_about(_meta(data, "og:description") or _meta(data, "description"))
    return ""


def about_url(src):
    k = src["kind"]
    if k == "rss":
        return src.get("url")
    if k == "nts":
        return f"https://www.nts.live/api/v2/shows/{src['slug']}"
    if k == "bbc":
        return f"https://www.bbc.co.uk/programmes/{src['pid']}.json"
    if k == "mixcloud":
        return f"https://api.mixcloud.com/{src['user']}/"
    if k in ("abc", "ra"):
        return src.get("home")
    if k == "rinse":
        return f"https://www.rinse.fm/shows/{src['slug']}"
    return None


def fetch_about(src, fetcher, prev, now):
    """Keep the stored description for a month; fetch it when missing or older. Never fails the source."""
    prev = prev or {}
    have, at = prev.get("about"), prev.get("aboutAt") or ""
    if have and at and at > iso(datetime.datetime.fromisoformat(now.replace("Z", "+00:00")) - datetime.timedelta(days=ABOUT_DAYS)):
        return have, at
    url = about_url(src)
    if not url:
        return have, at
    try:
        text = parse_about(src["kind"], fetcher(url))
    except Exception:  # noqa: BLE001 - a show without a description is still a show
        return have, at
    return (text or have or ""), now


def _bandcamp_page(home, fetcher):
    page = fetcher(home)
    if isinstance(page, bytes):
        page = page.decode("utf-8", "ignore")
    if "<title>Client Challenge</title>" in page:
        raise RuntimeError("Bandcamp's bot check blocked the request (link-only until it lets us through)")
    return page


def do_manual(src, fetcher):
    home = src.get("home", "")
    if "daily.bandcamp.com" in home:
        return parse_bandcamp_daily(_bandcamp_page(home, fetcher), src)
    if "bandcamp.com/radio" in home:
        return parse_bandcamp_radio(_bandcamp_page(home, fetcher), src)
    if "anjunadeep.com/music" in home:
        return parse_anjunadeep(fetcher(home), src)
    raise ValueError(f"no parser for manual source {home}")


KINDS = {"rss": do_rss, "nts": do_nts, "bbc": do_bbc, "abc": do_abc, "rinse": do_rinse, "ra": do_ra, "mixcloud": do_mixcloud, "manual": do_manual}


# ---------- post-processing ----------

def rollup(items, src):
    """Fold items whose title matches the rollup regex into one item per day."""
    rx = re.compile(src["rollup"]["match"])
    label = src["rollup"].get("title", "Recommendations")
    keep, groups = [], {}
    for i in items:
        if rx.search(i["title"] or "") and i.get("date"):
            groups.setdefault(i["date"][:10], []).append(i)
        else:
            keep.append(i)
    for day, grp in groups.items():
        grp.sort(key=lambda i: i.get("date") or "")
        lines = [i["title"] + (f" ({i['desc']})" if i.get("desc") and len(i["desc"]) < 60 else "") for i in grp]
        newest = grp[-1]
        n = len(grp)
        keep.append(item(f"rollup-{day}",
                         f"{src['name']} {label.lower()}, {day_month(datetime.date.fromisoformat(day))}: {n} record{'s' if n != 1 else ''}",
                         newest["url"], newest["date"], "\n".join(lines),
                         {"image": next((i.get("image") for i in grp if i.get("image")), None),
                          "links": [{"t": i["title"], "u": i["url"]} for i in grp]}))
    return keep


def _slug(text):
    """A title as Pitchfork writes it in an address: "Who’s That" -> "whos-that"."""
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    t = re.sub(r"['\"]", "", t).replace("&", " and ").replace("@", " at ")
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")


SMALL_WORDS = {"a", "an", "and", "at", "for", "in", "of", "on", "or", "the", "to"}


def artist_from_url(it):
    """Pitchfork's reviews give only the record's title ("Thanatos"); the artist is in the
    address before it (/reviews/albums/atlas-sound-thanatos/). Returns "Atlas Sound: Thanatos",
    or the title unchanged when the address doesn't end with it. Capitals are a best guess."""
    title = it.get("title") or ""
    last = urllib.parse.urlsplit(it.get("url") or "").path.rstrip("/").rsplit("/", 1)[-1]
    tail = _slug(title)
    if not tail or not last.endswith("-" + tail):
        return title
    words = last[: -len(tail) - 1].split("-")
    artist = " ".join(w if i and w in SMALL_WORDS else w[:1].upper() + w[1:] for i, w in enumerate(words) if w)
    return f"{artist}: {title}" if artist else title


def finish(items, src, now=None):
    """Apply the fallback image and rollup, drop duplicates, sort newest first, keep 25.

    Items dated more than a day ahead are dropped: Rinse lists upcoming episodes
    on its show pages, and they cannot be played yet.
    """
    now_iso = iso(now or datetime.datetime.now(UTC))
    horizon = iso((now or datetime.datetime.now(UTC)) + datetime.timedelta(days=1))
    # (Items held back on purpose, with a release time ahead, carry "published": see drip.)
    items = [i for i in items if i.get("url") and not (i.get("date") and i["date"] > horizon and "published" not in i)]
    # BBC and ABC episodes come down after a few weeks; drop any whose window has closed.
    items = [i for i in items if not (i.get("until") and i["until"] < now_iso)]
    if src.get("match"):
        # Keep only the titles this regex matches, e.g. the full episodes in a channel that
        # also posts single tracks and teasers.
        keep = re.compile(src["match"], re.I)
        items = [i for i in items if keep.search(i.get("title") or "")]
    if src.get("matchUrl"):
        # The same on each item's address, e.g. only the features in a magazine feed that is
        # half news (Mixmag's features live under /feature/, its news under /read/).
        keep = re.compile(src["matchUrl"], re.I)
        items = [i for i in items if keep.search(i.get("url") or "")]
    if src.get("artistFromUrl"):
        for i in items:
            i["title"] = artist_from_url(i)
    if src.get("image"):
        for i in items:
            if not i.get("image"):
                i["image"] = src["image"]
    if src.get("rollup"):
        items = rollup(items, src)
    seen, unique = set(), []
    for i in items:
        if i["id"] in seen:
            continue
        seen.add(i["id"])
        unique.append(i)
    unique.sort(key=lambda i: i.get("date") or "", reverse=True)
    # A source can keep more than the usual 25 ("keep"): Bandcamp Daily posts several a day.
    return drop_repeats(unique)[:int(src.get("keep") or KEEP)]


def _title_key(title):
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"[‘’'\"“”]", "", (title or "").lower())).strip()


def drop_repeats(items, hours=6):
    """Drop a repeat upload: the same title again within a few hours (Anjunadeep once put one
    episode on Mixcloud three times). Items are newest first and the newest copy is kept.
    The window is short so a daily show with the same title every day is never touched."""
    kept, last = [], {}
    for i in items:
        k, d = _title_key(i.get("title")), i.get("date")
        if k and d and k in last:
            gap = abs((datetime.datetime.fromisoformat(last[k].replace("Z", "+00:00"))
                       - datetime.datetime.fromisoformat(d.replace("Z", "+00:00"))).total_seconds())
            if gap <= hours * 3600:
                continue
        kept.append(i)
        if k and d:
            last[k] = d
    return kept


def gather_one(src, fetcher=fetch, prev_items=None, now=None):
    items = KINDS[src["kind"]](src, fetcher)
    if src.get("accumulate") and prev_items:
        # The source's feed only shows its latest few (a YouTube channel shows 15 uploads),
        # so keep earlier items too; finish() still keeps the newest 25.
        ids = {i["id"] for i in items}
        items = items + [dict(i) for i in prev_items if i.get("id") not in ids]
    if src.get("upcoming"):
        items = settle_upcoming(items, prev_items, now or iso(datetime.datetime.now(UTC)))
    # Pass the run's time on, so the tests' fixed date decides which episodes have expired.
    return finish(items, src, now=datetime.datetime.fromisoformat(now.replace("Z", "+00:00")) if now else None)


# ---------- the run ----------

def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def dump_json(path, body):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(body, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def run(sources, feed_dir, status_path, fetcher=fetch, workers=WORKERS, now=None, log=print):
    """Gather every source. Returns the status document.

    A feed file is rewritten only when its items changed, so a quiet run leaves
    the feed untouched and only status.json moves.
    """
    os.makedirs(feed_dir, exist_ok=True)
    now = now or iso(datetime.datetime.now(UTC))
    # Start from the previous status so a partial run (--only) keeps the other entries.
    status = load_json(status_path, {}) or {}
    status = {"lastRun": now, "sources": dict(status.get("sources") or {})}

    def work(src):
        prev = load_json(os.path.join(feed_dir, f"{src['id']}.json"), None)
        about = fetch_about(src, fetcher, prev, now)
        try:
            return src, gather_one(src, fetcher, (prev or {}).get("items"), now), None, about
        except Exception as e:  # noqa: BLE001 - any failure keeps the old file
            return src, None, f"{type(e).__name__}: {e}"[:200], about

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(work, sources))

    for src, items, error, (about, about_at) in results:
        path = os.path.join(feed_dir, f"{src['id']}.json")
        prev = load_json(path, None)
        if error:
            entry = {"ok": False, "error": error, "at": now,
                     "count": len(prev["items"]) if prev else 0,
                     "newest": prev["items"][0].get("date") if prev and prev.get("items") else None}
            if src["kind"] == "manual":
                entry["linkOnly"] = True
                body = prev or {"id": src["id"], "name": src["name"], "kind": src["kind"],
                                "home": src.get("home", ""), "updatedAt": now, "items": []}
                if not body.get("linkOnly"):
                    body["linkOnly"] = True
                    dump_json(path, body)
            status["sources"][src["id"]] = entry
            log(f"FAIL {src['id']}: {error}")
            continue
        body = {"id": src["id"], "name": src["name"], "kind": src["kind"], "home": src.get("home", ""),
                "updatedAt": prev.get("updatedAt", now) if prev else now, "items": items}
        if about:
            body["about"], body["aboutAt"] = about, about_at
        if not prev or prev.get("items") != items or prev.get("linkOnly") or prev.get("name") != src["name"]:
            body["updatedAt"] = now
            dump_json(path, body)
        elif (prev.get("about"), prev.get("aboutAt")) != (body.get("about"), body.get("aboutAt")):
            dump_json(path, body)
        status["sources"][src["id"]] = {"ok": True, "count": len(items), "at": now,
                                        "newest": items[0]["date"] if items else None}
        log(f"OK   {src['id']}: {len(items)} items, newest {items[0]['date'] if items else '-'}")

    dump_json(status_path, status)
    return status


def select_sources(sources, only="", match="", skip=""):
    """Narrow the source list: by id (--only), or by a substring of the url/home (--match, --skip).

    Sources fed by hand from the inbox ("inbox": true) are never fetched unless named with --only.
    """
    def where(s):
        return f"{s.get('url', '')} {s.get('home', '')}".lower()
    if only:
        wanted = set(x.strip() for x in only.split(",") if x.strip())
        sources = [s for s in sources if s["id"] in wanted]
    else:
        sources = [s for s in sources if not s.get("inbox")]
    # --match and --skip take one or more comma-separated pieces of address.
    pieces = lambda text: [p.strip().lower() for p in text.split(",") if p.strip()]  # noqa: E731
    if match:
        sources = [s for s in sources if any(p in where(s) for p in pieces(match))]
    if skip:
        sources = [s for s in sources if not any(p in where(s) for p in pieces(skip))]
    return sources


# ---------- the inbox: pages Angus saves by hand ----------
# Bandcamp turns automated readers away (its "Client Challenge", since Nov 2026), feed readers
# included. So Angus opens Bandcamp Daily and Bandcamp Radio in his own browser, saves each page
# into an inbox folder, and this reads the saved files. Nothing here touches the network.

INBOX_SKIP = (".url", ".cmd", ".lnk", ".txt", ".ini", ".tmp", ".crdownload")


def saved_html(data):
    """The HTML of a saved page: the file itself, or the page unpacked from a browser's
    "Webpage, Single File" (.mhtml), which wraps it like an email with attachments."""
    if not isinstance(data, bytes):
        return data
    head = data[:3000].lower()
    if b"mime-version" in head and b"multipart/related" in head:
        for part in email.message_from_bytes(data).walk():
            if part.get_content_type() == "text/html":      # the first one is the page itself
                return (part.get_payload(decode=True) or b"").decode(part.get_content_charset() or "utf-8", "ignore")
        raise ValueError("no page inside this saved file")
    return data.decode("utf-8", "ignore")


def read_saved_page(data):
    """Work out what a saved page is. Returns (source id, items), or raises ValueError saying why not."""
    text = saved_html(data)
    if "<title>Client Challenge</title>" in text:
        raise ValueError("this is Bandcamp's challenge page, not the real one: reload the page, then save it again")
    # Bandcamp Daily's home page, not its RSS feed: the feed stopped carrying Daily stories in 2026.
    if 'class="list-article' in text:
        return "bandcamp-daily", parse_bandcamp_daily(text, {})
    if 'data-blob="' in text:
        try:
            items = parse_bandcamp_radio(text, {})
        except ValueError:
            items = []
        if items:
            return "bandcamp-radio", items
    raise ValueError("not a Bandcamp Daily or Bandcamp Radio page")


def scatter(i):
    """Place a held item among the feed rather than on top of it.

    It appears at "releaseAt", but its "date" (what the feed sorts by) is set 2 to 20 hours
    earlier, a fixed amount per item, so it lands among the day's other new episodes instead of
    above them all. Top now and then; not every time one is released.
    """
    i = dict(i)
    rel = i.get("releaseAt") or i["date"]
    i["releaseAt"] = rel
    hours = 2 + int(hashlib.md5(i["id"].encode("utf-8")).hexdigest(), 16) % 1081 / 60   # 2:00 to 20:00
    i["date"] = iso(datetime.datetime.fromisoformat(rel.replace("Z", "+00:00")) - datetime.timedelta(hours=hours))
    return i


def drip(fresh, now, days):
    """Stagger newly read items so a week's worth doesn't land in the feed at once.

    They are released oldest first, evenly spaced over the next `days` from now, however long
    it has been since the last save (Angus, 14 Dec 2026). The first is published at once and
    dated now, so it heads today's feed. An item's "releaseAt" is its release time, and the front
    ends hide it until then; the later ones get a "date" a little earlier (see scatter). Its real
    date is kept as "published" and, when the day differs, shown in its tags ("Features ·
    published 25 Nov").
    """
    start = datetime.datetime.fromisoformat(now.replace("Z", "+00:00"))
    span = datetime.timedelta(days=days)
    # A page lists newest first: reversed, then by day, gives oldest first.
    order = sorted(reversed(fresh), key=lambda i: i.get("date") or "")
    out = []
    for k, i in enumerate(order):
        i, when = dict(i), iso(start + span * k / len(order))
        i["published"] = i.get("date") or ""
        if i["published"] and i["published"][:10] != when[:10]:
            d = datetime.datetime.fromisoformat(i["published"].replace("Z", "+00:00"))
            i["tags"] = " · ".join(x for x in (i.get("tags"), f"published {d.day} {d:%b}") if x)
        i["date"] = when
        out.append(dict(i, releaseAt=when) if k == 0 else scatter(i))
    return out


def is_out(i, now):
    """Released: not held back for a staggered release, and not dated ahead."""
    return (i.get("releaseAt") or i.get("date") or "") <= now


def ingest_inbox(inbox, data_dir, now=None, log=print):
    """Store the items from every saved page in the inbox folder.

    Items the source doesn't hold yet (matched by id or address) are added to what it has, so a
    page saved every few days keeps the run complete; what is already stored is left as it is.
    A source with "drip": N staggers its new items over up to N days (see drip). Files are left
    where they are: the caller moves them once the result is safely pushed. Returns
    {"read": {file name: source id}, "skipped": {file name: reason}}.
    """
    now = now or iso(datetime.datetime.now(UTC))
    cfg = {s["id"]: s for s in load_json(os.path.join(data_dir, "sources.json"), {"items": []}).get("items", [])}
    feed_dir, status_path = os.path.join(data_dir, "feed"), os.path.join(data_dir, "status.json")
    out, found = {"read": {}, "skipped": {}}, {}
    names = [n for n in os.listdir(inbox) if os.path.isfile(os.path.join(inbox, n)) and not n.lower().endswith(INBOX_SKIP)]
    for name in sorted(names, key=lambda n: os.path.getmtime(os.path.join(inbox, n))):
        try:
            with open(os.path.join(inbox, name), "rb") as f:
                sid, items = read_saved_page(f.read())
            if sid not in cfg:
                raise ValueError(f"{sid} is no longer in the source list")
            if not items:
                raise ValueError("no stories or shows found on the page")
        except (OSError, ValueError) as e:
            out["skipped"][name] = str(e)
            log(f"SKIP {name}: {e}")
            continue
        # A later save of the same page wins over an earlier one.
        merged = {i["id"]: i for i in found.get(sid, [])}
        merged.update({i["id"]: i for i in items})
        found[sid] = list(merged.values())
        out["read"][name] = sid
        log(f"READ {name}: {sid}, {len(items)} items")
    if not found:
        return out
    status = load_json(status_path, {}) or {}
    status.setdefault("sources", {})
    for sid, items in found.items():
        src, path = cfg[sid], os.path.join(feed_dir, f"{sid}.json")
        prev = load_json(path, None) or {}
        have = prev.get("items") or []
        ids, urls = {i.get("id") for i in have}, {i.get("url") for i in have}
        fresh = [i for i in items if i["id"] not in ids and i.get("url") not in urls]
        if fresh and src.get("drip"):
            fresh = drip(fresh, now, float(src["drip"]))
        items = finish(fresh + [dict(i) for i in have], src,
                       now=datetime.datetime.fromisoformat(now.replace("Z", "+00:00")))
        body = {"id": sid, "name": src["name"], "kind": src["kind"], "home": src.get("home", ""),
                "updatedAt": now, "inboxAt": now, "items": items}
        for k in ("about", "aboutAt"):
            if prev.get(k):
                body[k] = prev[k]
        if prev.get("items") != items or prev.get("linkOnly"):
            dump_json(path, body)
        out_now = [i for i in items if is_out(i, now)]
        status["sources"][sid] = {"ok": True, "count": len(items), "at": now, "inbox": True,
                                  "newest": out_now[0]["date"] if out_now else None}
        log(f"OK   {sid}: {len(fresh)} new of {len(items)} items" + (f", released up to {max(i['date'] for i in fresh)}" if fresh else ""))
    dump_json(status_path, status)
    return out


BUNDLE_DAYS = 45      # the timeline's reach; a show's page loads its full file when asked
BUNDLE_MIN = 3        # but every show keeps at least its newest few


# The "Best of" feature page (Angus, 22 Dec 2026): year-end lists, shows and mixes from across
# the catalogue. This is the only place that decides what belongs; the app shows what the
# bundle lists. Next year: change the three dates here and BEST in web/js/bestof.js.
BEST_YEAR = 2026
BEST_FROM = "2026-11-01T00:00:00Z"    # nothing dated earlier counts
BEST_UNTIL = "2027-02-01T00:00:00Z"   # nor anything from here on; the page itself stays
_Y = str(BEST_YEAR)
BEST_RX = re.compile("|".join([
    rf"\b(best|top|favou?rites?|essential|greatest)\b.{{0,40}}\b(of|in)\s+(the\s+year|{_Y})\b",
    rf"\b{_Y}\b.{{0,30}}\b(review|wrap(-?up)?|rewind|round-?up|best|favou?rites)\b",
    rf"\b(albums?|tracks?|songs?|mixes|records|releases|reissues|eps|compilations)\s+of\s+(the\s+year|{_Y})\b",
    r"\bsong of the year\b",
    r"\bend[- ]of[- ]year\b|\byear[- ]end\b|\byear in (music|review|mixes)\b",
]), re.I)
BEST_SKIP = re.compile(r"\b(gifts?|merch)\b", re.I)   # year-end in name only


def is_best_of(it):
    """A year-end piece for BEST_YEAR, going by its title and date."""
    title = it.get("title") or ""
    return BEST_FROM <= (it.get("date") or "") < BEST_UNTIL and bool(BEST_RX.search(title)) and not BEST_SKIP.search(title)


def write_best(data_dir):
    """Keep data/best-<year>.json: every year-end piece seen so far, newest first.

    A show's own file holds only its newest 25, so a busy show would lose its year-end
    pieces within weeks; this list keeps them. A piece still in its show's file is refreshed
    from there, and one whose show has been removed goes too. "leaveOut" is a list of item
    ids to keep off the page, edited by hand.
    """
    path = os.path.join(data_dir, f"best-{BEST_YEAR}.json")
    old = load_json(path, None) or {}
    leave_out = old.get("leaveOut") or []
    kept = {(i["sid"], i["id"]): i for i in old.get("items") or []}
    ids = [s["id"] for s in load_json(os.path.join(data_dir, "sources.json"), {"items": []}).get("items", [])]
    for sid in ids:
        for it in (load_json(os.path.join(data_dir, "feed", f"{sid}.json"), None) or {}).get("items") or []:
            if is_best_of(it):
                kept[(sid, it["id"])] = {"sid": sid, **it}
    items = [i for i in kept.values() if i["sid"] in set(ids) and i["id"] not in leave_out]
    items.sort(key=lambda i: (i.get("date") or "", i["sid"], i["id"]), reverse=True)
    if items or old:
        dump_json(path, {"year": BEST_YEAR, "leaveOut": leave_out, "items": items})
    return items


def write_bundle(data_dir, now=None):
    """Write data/bundle.json: the source list, status and every feed file in one document.

    The web app loads this instead of 200 separate files. To keep the first load light,
    each show carries only its last BUNDLE_DAYS of items (at least BUNDLE_MIN), and says
    how many it left out ("more"). Rebuilt from whatever is on disk, so a partial run
    still produces a complete bundle.

    "best" lists the Best of page's pieces: just {sid, id} for one the bundle already
    carries under its show, the whole item for one it doesn't.
    """
    feed_dir = os.path.join(data_dir, "feed")
    cutoff = iso((now or datetime.datetime.now(UTC)) - datetime.timedelta(days=BUNDLE_DAYS))
    feed = {}
    for name in sorted(os.listdir(feed_dir)) if os.path.isdir(feed_dir) else []:
        if name.endswith(".json"):
            body = load_json(os.path.join(feed_dir, name), None)
            if body:
                items = body.get("items") or []
                keep = [i for n, i in enumerate(items) if n < BUNDLE_MIN or (i.get("date") or "") >= cutoff]
                body = {k: v for k, v in body.items() if k != "aboutAt"}
                body["items"] = keep
                if len(keep) < len(items):
                    body["more"] = len(items) - len(keep)
                feed[name[:-5]] = body
    cfg = load_json(os.path.join(data_dir, "sources.json"), {"items": []})
    carried = {(sid, i.get("id")) for sid, body in feed.items() for i in body["items"]}
    best = [{"sid": i["sid"], "id": i["id"]} if (i["sid"], i["id"]) in carried else i for i in write_best(data_dir)]
    bundle = {"sources": cfg.get("items", []),
              "status": load_json(os.path.join(data_dir, "status.json"), {}),
              "best": best,
              "feed": feed}
    dump_json(os.path.join(data_dir, "bundle.json"), bundle)
    return bundle


def spotify_template(template, title):
    """Fill a source's Spotify search template: {title}, and {num} for the episode number."""
    m = re.search(r"(\d{2,4})", title or "")
    if "{num}" in template and not m:
        return None
    return template.replace("{title}", title or "").replace("{num}", m.group(1) if m else "").strip()


def spotify_query(src, it):
    """What to search Spotify for, matching the web app: podcast episodes and release schedules."""
    if src.get("spotify"):
        return spotify_template(src["spotify"], it.get("title"))
    if src.get("upcoming"):
        return it.get("title") or None
    feed = src.get("url") or ""
    if it.get("audio") and src.get("kind") == "rss" and "soundcloud.com" not in (feed + " " + it["audio"]).lower():
        return f"{src.get('name', '')} {it.get('title', '')}".strip()
    return None


def write_glance(data_dir, now=None, limit=20):
    """Write data/glance.json, a small summary for the Back Announce page in Claude.

    The newest items from sources that aren't paused, how many are new since Mark all seen,
    the upcoming releases, and the Saved list. A Claude routine copies it into that page
    once a day, because Claude pages can't read other websites themselves.
    """
    now = now or iso(datetime.datetime.now(UTC))
    sources = load_json(os.path.join(data_dir, "sources.json"), {"items": []}).get("items", [])
    state = load_json(os.path.join(data_dir, "state.json"), {}) or {}
    status = load_json(os.path.join(data_dir, "status.json"), {}) or {}
    paused, last_seen = set(state.get("paused") or []), state.get("lastSeen") or ""
    items, releases, new = [], [], 0
    yesterday = iso(datetime.datetime.fromisoformat(now.replace("Z", "+00:00")) - datetime.timedelta(days=1))
    for src in sources:
        doc = load_json(os.path.join(data_dir, "feed", f"{src['id']}.json"), None) or {}
        for it in doc.get("items") or []:
            if src.get("upcoming") and (it.get("out") or "") >= yesterday:
                releases.append({"t": it["title"], "u": it["url"], "out": it["out"], "k": it.get("tags", "")})
            if src["id"] in paused or not it.get("date") or not is_out(it, now):
                continue
            if it["date"] > last_seen:
                new += 1
            row = {"t": it.get("title", ""), "u": it.get("url", ""), "d": it["date"], "s": src.get("name", src["id"]),
                   "g": src.get("group", "Other"), "sid": src["id"]}
            q = spotify_query(src, it)
            if q:
                row["sp"] = q
            items.append(row)
    items.sort(key=lambda r: r["d"], reverse=True)
    releases.sort(key=lambda r: r["out"])
    saved = sorted(({"t": v.get("title", ""), "u": v.get("url", ""), "s": v.get("sname", ""), "at": v.get("savedAt", "")}
                    for v in (state.get("saved") or {}).values()), key=lambda r: r["at"], reverse=True)
    glance = {"updated": status.get("lastRun") or now, "lastSeen": last_seen or None, "newCount": new,
              "sources": len(sources), "paused": len(paused),
              "items": items[:limit], "releases": releases[:8], "saved": saved[:10]}
    dump_json(os.path.join(data_dir, "glance.json"), glance)
    return glance


def main(argv=None):
    ap = argparse.ArgumentParser(description="Gather the Back Announce feed.")
    ap.add_argument("--data", default="data", help="the data folder (default: data)")
    ap.add_argument("--only", default="", help="comma-separated source ids to gather (for testing)")
    ap.add_argument("--match", default="", help="only sources whose url or home contains this, e.g. substack.com")
    ap.add_argument("--skip", default="", help="leave out sources whose url or home contains this")
    ap.add_argument("--workers", type=int, default=WORKERS)
    ap.add_argument("--inbox", default="", help="read the pages saved in this folder instead of fetching anything")
    args = ap.parse_args(argv)
    if args.inbox:
        got = ingest_inbox(args.inbox, args.data)
        write_bundle(args.data)
        write_glance(args.data)
        print(f"done: {len(got['read'])} read, {len(got['skipped'])} skipped", file=sys.stderr)
        return 0
    cfg = load_json(os.path.join(args.data, "sources.json"), {"items": []})
    sources = select_sources(cfg["items"], args.only, args.match, args.skip)
    status = run(sources, os.path.join(args.data, "feed"), os.path.join(args.data, "status.json"), workers=args.workers)
    write_bundle(args.data)
    write_glance(args.data)
    ran = {s["id"] for s in sources}
    failed = [k for k, v in status["sources"].items() if k in ran and not v.get("ok")]
    print(f"done: {len(ran) - len(failed)} ok, {len(failed)} failed", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
