import html
import json
import re
from urllib.error import HTTPError
from urllib.parse import urlencode, urlparse, parse_qs
from urllib.request import urlopen

def words(value):
    return set(re.findall(r"\w+", value.casefold()))

def watch_url(value):
    parsed = urlparse(value)
    ident = ""
    if parsed.scheme == "https":
        if parsed.hostname in ("youtube.com", "www.youtube.com", "m.youtube.com") and parsed.path == "/watch":
            ident = parse_qs(parsed.query).get("v", [""])[0]
        if parsed.hostname == "youtu.be":
            ident = parsed.path.strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", ident):
        raise ValueError("Enter a YouTube video URL such as https://www.youtube.com/watch?v=…")
    return f"https://www.youtube.com/watch?v={ident}"

def query_for(song):
    return " ".join(x for x in (song["artist"], song["title"], song["version"], "official audio") if x)

def request(endpoint, **params):
    try:
        with urlopen(f"https://www.googleapis.com/youtube/v3/{endpoint}?{urlencode(params)}", timeout=14) as response:
            return json.load(response).get("items", [])
    except HTTPError as exc:
        raise ValueError(f"YouTube rejected the search ({exc.code}). Check that YouTube Data API v3 is enabled and the key has quota.") from None

def score(song, title, channel, seconds):
    title_words, artist_words, version = words(song["title"]), words(song["artist"]), words(song["version"])
    actual = words(title)
    channel_words = words(channel)
    match = len(actual & title_words) / max(1, len(title_words))
    artist_match = bool(artist_words) and artist_words <= (actual | channel_words)
    by_artist = bool(artist_words) and artist_words <= channel_words
    terms = {"live", "remix", "karaoke", "cover", "sped", "slowed", "nightcore", "instrumental",
             "reaction", "tutorial", "edit", "concert", "tribute", "acoustic", "clean"}
    unwanted = (actual & terms) - (version | title_words | artist_words)
    explicitly_requested = version & terms
    if unwanted or match < .65 or (explicitly_requested and not explicitly_requested <= actual):
        return None
    official = by_artist and (channel_words <= artist_words | {"topic", "vevo", "official"} or "official" in actual)
    vevo = re.sub(r"\W+", "", channel.casefold()) == re.sub(r"\W+", "", song["artist"].casefold()) + "vevo"
    points = 43 * match + 20 * artist_match + 24 * (official or vevo) + 6 * bool(95 <= seconds <= 600)
    reasons = [f"{match:.0%} title overlap", "artist listed" if artist_match else "artist unclear"]
    if official or vevo:
        reasons.append("channel name matches artist or distributor pattern")
    reasons.append("duration plausible" if 95 <= seconds <= 600 else "check duration")
    return round(points), ", ".join(reasons)

def search(song, key):
    results = request("search", part="snippet", maxResults=18, type="video", q=query_for(song), key=key)
    ids = [x["id"]["videoId"] for x in results if x["id"].get("videoId")]
    if not ids:
        return []
    results = request("videos", part="snippet,contentDetails", id=",".join(ids), key=key)
    ranked = []
    for item in results:
        snippet = item["snippet"]
        if snippet.get("liveBroadcastContent", "none") != "none":
            continue
        title, channel = html.unescape(snippet["title"]), html.unescape(snippet["channelTitle"])
        duration = item["contentDetails"]["duration"]
        seconds = sum(int(n) * {"H": 3600, "M": 60, "S": 1}[unit] for n, unit in re.findall(r"(\d+)([HMS])", duration))
        result = score(song, title, channel, seconds)
        if result is not None:
            points, reasons = result
            ranked.append(dict(url=f'https://www.youtube.com/watch?v={item["id"]}', title=title,
                               channel=channel, seconds=seconds, score=points, reason=reasons,
                               published=snippet.get("publishedAt")))
    ranked.sort(key=lambda item: item["score"], reverse=True)
    if len(ranked) > 1 and ranked[0]["score"] - ranked[1]["score"] < 8:
        ranked[0]["reason"] += ", close alternative"
    return ranked[:6]
