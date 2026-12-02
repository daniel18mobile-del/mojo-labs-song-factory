import html
import json
import re
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0 Safari/537.36")
CHORD_RE = re.compile(r"\[ch\](.*?)\[/ch\]", re.I)
TAB_TAG_RE = re.compile(r"\[/?tab\]", re.I)
SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
CAPO_LINE_RE = re.compile(r"^\s*capo\b", re.I)
HEADER_LINE_RE = re.compile(r"^\s*(album|artist|title|by|from|tuning|key(?:\s+of)?)\s*[:\-]?", re.I)
PLAIN_SECTION_RE = re.compile(
    r"^\s*(intro|verse|chorus|bridge|outro|solo|instrumental|pre[- ]?chorus|tag)\s*\d*\s*$", re.I)
SEARCH_URL = "https://www.ultimate-guitar.com/search.php"
NOTE_NAMES = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")
NOTE_INDEX = {name: index for index, name in enumerate(NOTE_NAMES)}
NOTE_INDEX.update({"Db": 1, "D#": 3, "Gb": 6, "G#": 8, "A#": 10})
CHORD_ROOT_RE = re.compile(r"^([A-G][#b]?)(.*)$")
CAPO_WORDS = {
    "first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3,
    "fourth": 4, "4th": 4, "fifth": 5, "5th": 5, "sixth": 6, "6th": 6,
    "seventh": 7, "7th": 7,
}


class StoreParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.content = None

    def handle_starttag(self, tag, attrs):
        if tag != "div" or self.content is not None:
            return
        values = dict(attrs)
        classes = (values.get("class") or "").split()
        if "js-store" in classes and values.get("data-content"):
            self.content = values["data-content"]


def fetch(url, timeout=20):
    host = (urlparse(url).hostname or "").lower()
    if host not in ("tabs.ultimate-guitar.com", "www.ultimate-guitar.com", "ultimate-guitar.com"):
        raise ValueError("Use a tabs.ultimate-guitar.com chart URL.")
    request = Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "en-US,en;q=0.8",
    })
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.read().decode("utf-8", "replace")
    except HTTPError as exc:
        raise ValueError(f"Ultimate Guitar returned HTTP {exc.code}.") from None
    except URLError as exc:
        raise ValueError(f"Could not reach Ultimate Guitar: {exc.reason}") from None


def extract_store(page):
    parser = StoreParser()
    parser.feed(page)
    if not parser.content:
        raise ValueError("Ultimate Guitar did not expose its tab data. Paste the tab text instead.")
    try:
        return json.loads(html.unescape(parser.content))
    except json.JSONDecodeError as exc:
        raise ValueError("Ultimate Guitar returned an unreadable page. Paste the tab text instead.") from exc


def find_content(value):
    if isinstance(value, dict):
        wiki = value.get("wiki_tab")
        if isinstance(wiki, dict) and wiki.get("content"):
            return wiki["content"], value.get("meta") or {}
        for child in value.values():
            found = find_content(child)
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = find_content(child)
            if found:
                return found
    return None


def parse_page(page):
    found = find_content(extract_store(page))
    if not found:
        raise ValueError("Ultimate Guitar did not expose a tab in that page. Paste the tab text instead.")
    content, meta = found
    tab = parse_tab(content)
    tab.update(title=meta.get("title"), artist=meta.get("artist"), key=meta.get("tonality_name"), raw=content)
    return tab


def fetch_tab(url):
    tab = parse_page(fetch(url))
    tab["url"] = url
    return tab


def search_song(song, limit=15):
    from urllib.parse import urlencode

    query = " ".join(value for value in (song.get("artist"), song.get("title")) if value)
    if not query:
        raise ValueError("Add an artist or title before searching Ultimate Guitar.")
    page = fetch(SEARCH_URL + "?" + urlencode({"search_type": "title", "value": query}))
    data = extract_store(page).get("store", {}).get("page", {}).get("data", {})
    wanted_artist = re.sub(r"\W+", "", (song.get("artist") or "").casefold())
    candidates = []
    for item in data.get("results") or []:
        url = item.get("tab_url") or ""
        if not url.startswith("https://tabs.ultimate-guitar.com/tab/"):
            continue
        if item.get("tab_access_type") not in ("public", None):
            continue
        artist = item.get("localized_artist_name") or item.get("artist_name") or ""
        artist_match = bool(wanted_artist) and re.sub(r"\W+", "", artist.casefold()) == wanted_artist
        candidates.append({
            "url": url,
            "artist": artist,
            "song": item.get("localized_song_name") or item.get("song_name") or "",
            "type": item.get("type") or item.get("typeLabel") or "Tab",
            "version": item.get("version") or 0,
            "rating": float(item.get("rating") or 0),
            "votes": int(item.get("votes") or 0),
            "key": item.get("tonality_name") or "",
            "acoustic": bool((item.get("recording") or {}).get("is_acoustic")),
            "tab_id": item.get("tab_id") or item.get("id"),
            "artist_match": artist_match,
        })
    priority = {"Chords": 0, "Tabs": 1, "Bass": 2, "Ukulele": 3}
    if wanted_artist:
        candidates.sort(key=lambda item: (-int(item["artist_match"]), priority.get(item["type"], 4),
                                          -item["votes"], -item["rating"]))
    else:
        candidates.sort(key=lambda item: (priority.get(item["type"], 4), -item["votes"], -item["rating"]))
    return candidates[:limit]


def is_tablature(line):
    if "---" in line or "|--" in line or "--|" in line:
        return True
    return bool(re.match(r"^\s*[eBGDAE]\|", line))


def normalize_chord(name):
    name = name.replace("♯", "#").replace("♭", "b").strip().strip("|").strip()
    name = re.sub(r"\s*\([xX]\d+\)\s*$", "", name)
    if name.upper() in ("N.C.", "NC", "N/C"):
        return "N"
    return name


def detect_capo(text):
    for line in text.splitlines()[:25]:
        if not CAPO_LINE_RE.match(line):
            continue
        match = re.search(r"capo[^\d]*(\d+)", line, re.I)
        if match:
            return int(match.group(1))
        lower = line.casefold()
        for word, number in CAPO_WORDS.items():
            if re.search(r"\b" + word + r"\b", lower):
                return number
    return 0


def transpose_note(note, steps):
    if note not in NOTE_INDEX:
        return note
    return NOTE_NAMES[(NOTE_INDEX[note] + steps) % 12]


def transpose_chord(name, steps):
    if not name or name == "N" or not steps:
        return name
    def move(part):
        match = CHORD_ROOT_RE.match(part)
        return transpose_note(match.group(1), steps) + match.group(2) if match else part
    return "/".join(move(part) for part in name.split("/"))


def split_chords(line):
    plain, chords, position, last = [], [], 0, 0
    for match in CHORD_RE.finditer(line):
        segment = line[last:match.start()]
        plain.append(segment)
        position += len(segment)
        name = normalize_chord(match.group(1))
        if name:
            chords.append((position, name))
        last = match.end()
    plain.append(line[last:])
    return "".join(plain), chords


def scale_chords(chords, source_length, target_length):
    if target_length <= 0:
        return []
    scale = target_length / max(source_length, 1)
    return [(min(target_length - 1, round(position * scale)), name) for position, name in chords]


def parse_tab(text):
    raw = text
    capo = detect_capo(text)
    text = TAB_TAG_RE.sub("", text)
    lines, pending = [], None
    seen_section = False
    skip_legend = False
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            lines.append({"text": "", "chords": []})
            continue
        if CAPO_LINE_RE.match(line) or HEADER_LINE_RE.match(line) \
                or line.startswith("...") or line.casefold().startswith("*from"):
            continue
        if line.casefold().startswith(("chord shapes", "chords used")):
            continue
        if " = " in line and not CHORD_RE.search(line):
            continue
        plain_section = PLAIN_SECTION_RE.fullmatch(line)
        if plain_section:
            seen_section = True
            lines.append({"text": "# " + plain_section.group(1).strip().title(), "chords": []})
            pending = None
            continue
        section = SECTION_RE.fullmatch(line)
        if section and section.group(1).strip().lower() not in ("ch", "tab"):
            title = section.group(1).strip()
            if title.casefold() in ("chords", "chord shapes", "chords used", "chord diagrams"):
                skip_legend = True
                pending = None
                continue
            skip_legend = False
            seen_section = True
            lines.append({"text": "# " + title.title(), "chords": []})
            pending = None
            continue
        if skip_legend:
            continue
        if not seen_section and " - " in line and not CHORD_RE.search(line):
            continue
        if is_tablature(line):
            continue
        plain, chords = split_chords(line)
        if not plain.strip():
            if chords and len(chords) <= 6:
                pending = (plain, chords)
            continue
        if pending:
            chords = sorted(scale_chords(pending[1], len(pending[0]), len(plain)) + chords,
                            key=lambda item: item[0])
            pending = None
        lines.append({"text": plain.rstrip(), "chords": chords})
    transcript = "\n".join(line["text"] for line in lines if line["text"].strip())
    return {"lines": lines, "transcript": transcript, "raw": raw, "capo": capo}


def apply_to_song(song, tab, transpose_capo=False):
    from lyric_timing import align

    capo = int(tab.get("capo") or 0)
    steps = song.get("steps", {})
    source_stage = steps.get("lyrics") or steps.get("alignment")
    if not source_stage or not source_stage.get("value", {}).get("lines"):
        raise ValueError("Process the song first so the Ultimate Guitar lyrics can be aligned.")
    grid = steps.get("beats", {}).get("value", {})
    duration = grid.get("duration")
    if not duration:
        raise ValueError("The beat grid is missing. Process the song first.")

    timed = align(tab["transcript"], source_stage["value"], duration)
    ug_lines = [line for line in tab["lines"]
                if line["text"].strip() and not line["text"].lstrip().startswith(("#", "{", "["))]
    aligned = timed["lines"]
    updates = {
        "transcript": tab["transcript"],
        "ultimate_guitar_url": tab.get("url") or song.get("ultimate_guitar_url"),
        "ultimate_guitar_text": tab.get("raw"),
        "ultimate_guitar_title": tab.get("title"),
        "ultimate_guitar_artist": tab.get("artist"),
        "status": "Needs export",
        "stage_text": None,
    }
    if len(ug_lines) != len(aligned):
        updates["lyric_edits"] = None
        updates["ultimate_guitar_warning"] = (
            "Ultimate Guitar line count differs from the audio transcript; "
            "lyrics were saved as a guide. Reopen after processing to review.")
        return updates

    changes = []
    for ug_line, words in zip(ug_lines, aligned):
        line_chords = ([ (position, transpose_chord(name, capo)) for position, name in ug_line["chords"] ]
                       if capo and transpose_capo else ug_line["chords"])
        if not line_chords or not words:
            continue
        spans, position = [], 0
        for word in words:
            if position:
                position += 1
            spans.append((position, position + len(word["text"]), word))
            position += len(word["text"])
        for char_index, name in line_chords:
            word = next((word for start, end, word in spans if start <= char_index < end), None)
            if word is None and spans:
                word = min(spans, key=lambda span: abs(span[0] - char_index))[2]
            if word is None:
                continue
            changes.append({"time": round(word["start"], 3), "name": name, "confidence": 1.0})

    unique, seen = [], set()
    for change in sorted(changes, key=lambda item: (item["time"], item["name"])):
        key = (change["time"], change["name"])
        if key not in seen:
            seen.add(key)
            unique.append(change)

    updates["lyric_edits"] = {
        **timed,
        "method": "Ultimate Guitar lyrics aligned to Whisper word anchors",
    }
    if unique:
        current = song.get("chord_edits") or steps.get("chords", {}).get("value", {})
        updates["chord_edits"] = {
            **current,
            "changes": unique,
            "method": "Ultimate Guitar import",
        }
        if capo:
            updates["chord_edits"]["capo"] = capo
            if transpose_capo:
                updates["ultimate_guitar_warning"] = (
                    f"Capo {capo} tab transposed +{capo} semitones to concert pitch.")
            else:
                updates["ultimate_guitar_warning"] = (
                    f"Capo {capo} tab: chords kept as written. Use a capo or transpose +{capo} if needed.")
    return updates
