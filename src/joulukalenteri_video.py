"""io-tech's Christmas calendar videos on YouTube: each door gets a video titled "io-tech joulukalenteri - LUUKKU N",
found in the channel's public RSS feed (no API key; the feed holds the channel's latest 15 videos). LUUKKU 1 went up
at 10:00 Finnish time, with its door, but the time is not announced anywhere."""
import datetime
import re
import xml.etree.ElementTree as ET

CHANNEL_ID = "UCWVmpLlFWYD-ZMNdbw2hJzw"  # youtube.com/@iotech
FEED_URL = "https://www.youtube.com/feeds/videos.xml"
FEED_PARAMS = {"channel_id": CHANNEL_ID}

_NS = {"atom": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
TITLE_RE = re.compile(r"joulukalenteri\b.*?\bluukku\s+(\d+)\b", re.I | re.S)
VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")


def feed_params(now):
    """The feed's query for a read at `now`: the channel, and a parameter that changes from read to read. The plain
    URL is answered from caches up to 15 min old (`max-age=900`): door 2's video showed 15 min after publishing.
    Measured on door 3, a fresh read would have posted it 2.7-4.0 min after publishing, against 4.7-6.0 (#103)."""
    return dict(FEED_PARAMS, _=str(int(now.timestamp())))


def video_link(video_id):
    return f"https://youtu.be/{video_id}"


def parse_videos(xml_text, year, tz):
    """{door number: video link} for every calendar video in the feed published in December of `year` (in `tz`),
    so last year's LUUKKU 1 is not taken for this year's. The newest wins if a door has two. An entry missing a
    field, or a feed that is not one, is skipped, never an error."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return {}
    videos = {}
    published_at = {}
    for entry in root.findall("atom:entry", _NS):
        title = entry.findtext("atom:title", default="", namespaces=_NS)
        video_id = (entry.findtext("yt:videoId", default="", namespaces=_NS) or "").strip()
        published = entry.findtext("atom:published", default="", namespaces=_NS)
        match = TITLE_RE.search(title or "")
        if not match or not VIDEO_ID_RE.fullmatch(video_id):
            continue
        try:
            when = datetime.datetime.fromisoformat(published.strip()).astimezone(tz)
        except (AttributeError, ValueError):
            continue
        if (when.year, when.month) != (year, 12):
            continue
        number = int(match.group(1))
        if number not in published_at or when > published_at[number]:
            videos[number] = video_link(video_id)
            published_at[number] = when
    return videos
