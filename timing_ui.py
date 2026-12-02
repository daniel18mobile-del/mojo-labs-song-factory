import math
import re
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QSyntaxHighlighter, QTextCharFormat, QTextCursor

from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QTabWidget, QVBoxLayout, QWidget)

from library import patch, read_json
from review_ui import Player, Waveform
from harmony import basic_chords
from lyric_timing import sections
from rendering import CHART_STAMP, chart_seconds, click_plan, shift_chart, stage_lyrics
from separation import RATE
import ultimate_guitar


class ChartHighlight(QSyntaxHighlighter):
    def highlightBlock(self, text):
        timestamp = CHART_STAMP.match(text)
        if timestamp:
            timing = QTextCharFormat()
            timing.setForeground(QColor("#9aacc1"))
            self.setFormat(0, timestamp.end(), timing)
        chord = QTextCharFormat()
        chord.setForeground(QColor("#ffd17a"))
        for match in re.finditer(r"\[[A-G][^\]\n]*\]", text):
            self.setFormat(match.start(), len(match[0]), chord)


def timing(parent, song):
    steps = song["steps"]
    grid = steps["beats"]["value"]
    edited = song.get("beat_edits") or grid
    lyric_default = steps.get("alignment", steps.get("lyrics", {})).get("value", {"lines": [], "language": "", "method": ""})
    if song.get("export") and not song.get("lyric_edits") and song["status"] in ("Needs review", "Ready"):
        exported_words = Path(song["export"]) / "Word Timing.json"
        if exported_words.is_file():
            lyric_default = read_json(exported_words)
    lyric_data = song.get("lyric_edits") or lyric_default
    harmony_default = steps.get("chords", {}).get("value", {"changes": [], "key": "", "method": ""})
    harmony = song.get("chord_edits") or harmony_default
    duration = grid["duration"]
    dialog = QDialog(parent)
    dialog.setWindowTitle("Timing and chart review — " + song["title"])
    dialog.resize(1060, 740)
    outer = QVBoxLayout(dialog)
    work = Path(steps["decode"]["value"])
    wave = Waveform(work, edited["beats"], edited["downbeats"], [c["time"] for c in harmony["changes"]])
    outer.addWidget(wave)
    player = Player(outer, dialog)
    player.open(work)
    player.player.positionChanged.connect(wave.move_playhead)
    wave.seek.connect(player.player.setPosition)
    tabs = QTabWidget()
    outer.addWidget(tabs)

    def tab(title, instructions, data):
        page = QWidget()
        body = QVBoxLayout(page)
        label = QLabel(instructions)
        label.setWordWrap(True)
        body.addWidget(label)
        editor = QPlainTextEdit(data)
        editor.setTabStopDistance(58)
        body.addWidget(editor)
        tabs.addTab(page, title)
        seek = QPushButton("Seek to selected row")
        def seek_here():
            line = editor.textCursor().block().text()
            try:
                if title == "Chart page":
                    timestamp = chart_seconds(line)
                    if timestamp is None:
                        return
                    pos = max(0, timestamp - chart_offset)
                else:
                    cols = line.split("\t")
                    pos = float(cols[1] if title == "Words" else cols[0])
                if 0 <= pos <= duration:
                    player.player.setPosition(round(pos * 1000))
            except (ValueError, IndexError):
                pass
        seek.clicked.connect(seek_here)
        body.addWidget(seek)
        if title == "Chords":
            audition = QPushButton("Audition selected chord")
            def audition_chord():
                line = editor.textCursor().block().text()
                try:
                    pos = float(line.split("\t")[0])
                except (ValueError, IndexError):
                    return
                player.player.setPosition(round(max(0.0, pos - .5) * 1000))
                player.player.play()
                QTimer.singleShot(3500, player.player.pause)
            audition.clicked.connect(audition_chord)
            body.addWidget(audition)
            snap = QPushButton("Snap selected chord to beat")
            def snap_chord():
                line = editor.textCursor().block().text()
                try:
                    pos = float(line.split("\t")[0])
                except (ValueError, IndexError):
                    return
                if not edited["beats"]:
                    return
                nearest = min(edited["beats"], key=lambda beat: abs(beat - pos))
                columns = line.split("\t")
                columns[0] = f"{nearest:.3f}"
                cursor = editor.textCursor()
                cursor.select(QTextCursor.BlockUnderCursor)
                cursor.insertText("\t".join(columns))
            snap.clicked.connect(snap_chord)
            body.addWidget(snap)
        return body, editor

    package = Path(song["export"]) if song.get("export") else None
    exported_chart = package / "Lyrics and Chords.txt" if package else None
    if package and (package / "Song Metadata.json").is_file():
        metadata = read_json(package / "Song Metadata.json")
        chart_offset = metadata["music_offset_seconds"]
    else:
        use_click = song.get("layout", "split") == "split" or not (
            song.get("metronome") and grid["steady"] and grid["meter"])
        chart_offset = click_plan(grid, song["count"], round(duration * RATE))[0] / RATE if use_click else 0

    chart_grid = {**grid, **edited}
    export_key = steps.get("export", {}).get("key")
    full_lyrics = song.get("lyric_edits") or (export_key[3] if export_key else lyric_data)
    full_chords = song.get("chord_edits") or (export_key[4] if export_key else harmony)
    if song.get("basic_chords", True) and not song.get("chord_edits") and not full_chords["method"].endswith("(basic chart)"):
        full_chords = basic_chords(full_chords, chart_grid)
    generated = stage_lyrics(full_lyrics["lines"], full_chords["changes"], chart_grid,
                             sections(full_lyrics["lines"], duration), chart_offset,
                             repeat_chords=not full_chords["method"].endswith("(basic chart)"))
    current_page = generated
    if song.get("stage_text") is not None:
        current_page = shift_chart(song["stage_text"], song.get("stage_text_offset", chart_offset), chart_offset)
    elif exported_chart and exported_chart.is_file() and song.get("ending_at") is None:
        current_page = exported_chart.read_text(encoding="utf-8-sig")
    page_layout, chart_editor = tab("Chart page",
        "Edit full lyric lines and chords together. Put chords in brackets like [Am]. "
        "Keep the timestamp at the start of a line to keep it in sync.", current_page)
    chart_editor.setObjectName("chartPage")
    highlighter = ChartHighlight(chart_editor.document())
    reset_page = False

    def regenerate_page():
        nonlocal reset_page
        if QMessageBox.question(dialog, "Use generated chart?",
            "Replace the page edits with a chart generated from the Words and Chords tabs?") == QMessageBox.Yes:
            reset_page = True
            chart_editor.setPlainText(generated)

    reset_button = QPushButton("Use generated chart")
    reset_button.clicked.connect(regenerate_page)
    page_layout.addWidget(reset_button)
    initial_page = chart_editor.toPlainText()

    lyric_rows = "\n".join(
        f'{i}\t{word["start"]:.3f}\t{word["end"]:.3f}\t{word["confidence"]:.2f}\t{word["text"]}'
        for i, line in enumerate(lyric_data["lines"], 1) for word in line)
    lyric_tab, lyric_text = tab("Words", "Tab-separated columns: line number, start, end, confidence, word. "
        "Edit a line number to split or merge lines. Click the waveform or seek to a row to audition.", lyric_rows)
    chord_rows = "\n".join(f'{x["time"]:.3f}\t{x["name"]}\t{x["confidence"]:.2f}' for x in harmony["changes"])
    chord_tab, chord_text = tab("Chords", "Tab-separated columns: time, chord, confidence. "
        "Edit, insert or delete rows. Use N for no chord. Confidence below 0.45 needs review.", chord_rows)
    url_label = QLabel()
    url_label.setWordWrap(True)
    def refresh_url_label():
        url_label.setText("Ultimate Guitar URL: " + (song.get("ultimate_guitar_url") or "not set"))
    refresh_url_label()
    chord_tab.insertWidget(0, url_label)
    beats = edited["beats"]
    downbeats = set(edited["downbeats"])
    beat_rows = "\n".join(f'{t:.4f}\t{"1" if t in downbeats else "0"}' for t in beats)
    beat_tab, beat_text = tab("Beats", f'Beat time and downbeat flag separated by a tab. '
        f'{grid["bpm"]} BPM and {grid["signature"]} from {grid["method"]}. '
        f'Estimated first audible entrance {edited["entrance"]:.3f}s.', beat_rows)
    raw = None
    if song.get("export"):
        raw_path = Path(song["export"]) / "Lyrics and Chords.txt"
        if raw_path.is_file():
            _, raw = tab("Stage Traxx preview", "Exported line timestamps include any count-in. "
                         "Use the Words and Chords tabs for corrections.", raw_path.read_text(encoding="utf-8"))
            raw.setReadOnly(True)

    def load_transcript():
        path, _ = QFileDialog.getOpenFileName(dialog, "Import an authorized plain-text transcript", "", "Text (*.txt)")
        if path:
            try:
                value = Path(path).read_text(encoding="utf-8-sig")
                if not value.strip():
                    raise ValueError("The transcript is empty.")
                patch(song["id"], transcript=value, lyric_edits=None, stage_text=None, status="Needs export")
                dialog.reject()
            except (OSError, ValueError) as exc:
                parent.problem(exc)

    def columns(text, count):
        for row, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            values = line.split("\t", count - 1)
            if len(values) != count:
                raise ValueError(f"Row {row} must have {count} tab-separated columns.")
            yield values

    names = "C C# D Eb E F F# G Ab A Bb B".split()
    note_numbers = {n: i for i, n in enumerate(names)}
    note_numbers.update({"Db": 1, "D#": 3, "Gb": 6, "G#": 8, "A#": 10})
    key = harmony["key"]
    def transpose():
        nonlocal key
        change, ok = QInputDialog.getInt(dialog, "Transpose chord chart", "Semitones", 0, -12, 12)
        if not ok or not change:
            return
        def note(match):
            n = match[0]
            return names[(note_numbers.get(n, 0) + change) % 12] if n in note_numbers else n
        try:
            rows = []
            for time, chord, confidence in columns(chord_text.toPlainText(), 3):
                new = re.sub(r"(?<=/)[A-G][#b]?|^[A-G][#b]?", note, chord)
                rows.append("\t".join((time, new, confidence)))
            chord_text.setPlainText("\n".join(rows))
            key = re.sub(r"^[A-G][#b]?", note, key)
            parent.note = "Chord chart transposed. Match playback pitch on the performance device if desired."
        except ValueError as exc:
            parent.problem(exc)
    def open_chart():
        url = song.get("ultimate_guitar_url")
        if url:
            QDesktopServices.openUrl(QUrl(url))
        else:
            set_chart()

    def set_chart():
        value, accepted = QInputDialog.getText(
            dialog, "Ultimate Guitar reference",
            "Paste the link to the specific chart for this song. Leave blank to clear the link.",
            text=song.get("ultimate_guitar_url", ""),
        )
        if not accepted:
            return
        value = value.strip()
        if value:
            try:
                parsed = urlparse(value)
                valid = (parsed.scheme in ("http", "https")
                         and parsed.hostname in ("tabs.ultimate-guitar.com", "www.ultimate-guitar.com", "ultimate-guitar.com")
                         and parsed.path.startswith("/tab/") and bool(parsed.path[5:].strip("/")))
            except ValueError:
                valid = False
            if not valid:
                parent.problem("Paste a complete https://tabs.ultimate-guitar.com/tab/… chart link.")
                return
            if parsed.scheme == "http":
                value = "https://" + value[len("http://"):]
        patch(song["id"], ultimate_guitar_url=value)
        song["ultimate_guitar_url"] = value
        url_edit.setText(value)
        refresh_url_label()
        if value:
            QDesktopServices.openUrl(QUrl(value))

    def paste_tab(error):
        paste = QDialog(dialog)
        paste.setWindowTitle("Paste Ultimate Guitar tab")
        paste.resize(760, 520)
        layout = QVBoxLayout(paste)
        label = QLabel(f"Automatic fetch failed: {error}\n\nPaste the tab text below.")
        label.setWordWrap(True)
        layout.addWidget(label)
        editor = QPlainTextEdit()
        layout.addWidget(editor)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        layout.addWidget(buttons)
        buttons.accepted.connect(paste.accept)
        buttons.rejected.connect(paste.reject)
        if paste.exec() and editor.toPlainText().strip():
            try:
                return ultimate_guitar.parse_tab(editor.toPlainText())
            except ValueError as exc:
                parent.problem(exc)
        return None

    def import_ug(url=None):
        url = url or song.get("ultimate_guitar_url")
        if not url:
            set_chart()
            url = song.get("ultimate_guitar_url")
            if not url:
                return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            tab = ultimate_guitar.fetch_tab(url)
        except (ValueError, OSError) as exc:
            tab, error = None, exc
        finally:
            QApplication.restoreOverrideCursor()
        if tab is None:
            tab = paste_tab(str(error))
            if tab is None:
                return
        transpose_capo = False
        capo = int(tab.get("capo") or 0)
        if capo:
            choice = QMessageBox.question(
                dialog, "Capo chart",
                f"This tab uses capo {capo}.\n\n"
                "Yes = transpose the chords to concert pitch.\n"
                "No = keep the written capo shapes.",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.No)
            if choice == QMessageBox.Cancel:
                return
            transpose_capo = choice == QMessageBox.Yes
        try:
            updates = ultimate_guitar.apply_to_song(song, tab, transpose_capo=transpose_capo)
            warning = updates.pop("ultimate_guitar_warning", None)
            patch(song["id"], **updates, approved_export=None)
            url_edit.setText(updates.get("ultimate_guitar_url") or url)
            refresh_url_label()
            parent.note = "Ultimate Guitar imported. Reopen the timing editor to review."
            if warning:
                QMessageBox.information(dialog, "Ultimate Guitar import", warning)
            dialog.reject()
        except (ValueError, OSError) as exc:
            parent.problem(f"{exc}\n\nURL: {url}")

    def find_ug():
        try:
            candidates = ultimate_guitar.search_song(song)
        except (ValueError, OSError) as exc:
            parent.problem(exc)
            return
        if not candidates:
            QMessageBox.information(dialog, "Ultimate Guitar",
                "No public charts were found. Set the URL manually or paste the tab.")
            return
        labels = []
        for candidate in candidates:
            version = f" v{candidate['version']}" if candidate["version"] and candidate["version"] > 1 else ""
            key = f" · {candidate['key']}" if candidate["key"] else ""
            acoustic = " · acoustic" if candidate["acoustic"] else ""
            labels.append(
                f"{candidate['artist']} — {candidate['song']} — {candidate['type']}{version} — "
                f"{candidate['rating']:.2f}★ ({candidate['votes']}){key}{acoustic}")
        choice, accepted = QInputDialog.getItem(
            dialog, "Ultimate Guitar", "Choose the chart to import:", labels, 0, False)
        if not accepted:
            return
        candidate = candidates[labels.index(choice)]
        patch(song["id"], ultimate_guitar_url=candidate["url"])
        song["ultimate_guitar_url"] = candidate["url"]
        url_edit.setText(candidate["url"])
        refresh_url_label()
        import_ug(candidate["url"])

    url_edit = QLineEdit(song.get("ultimate_guitar_url", ""))
    url_edit.setPlaceholderText("Paste an Ultimate Guitar tab URL, then import")
    url_row = QHBoxLayout()
    url_row.addWidget(QLabel("UG URL"))
    url_row.addWidget(url_edit)
    import_url_button = QPushButton("Import this URL")
    def import_url_field():
        value = url_edit.text().strip()
        if not value:
            parent.problem("Paste an Ultimate Guitar tab URL first.")
            return
        patch(song["id"], ultimate_guitar_url=value)
        song["ultimate_guitar_url"] = value
        refresh_url_label()
        import_ug(value)
    import_url_button.clicked.connect(import_url_field)
    url_row.addWidget(import_url_button)
    chord_tab.insertLayout(0, url_row)

    for layout, name, action in ((lyric_tab, "Import authorized transcript", load_transcript),
                                 (chord_tab, "Find on Ultimate Guitar", find_ug),
                                 (chord_tab, "Import Ultimate Guitar", import_ug),
                                 (chord_tab, "Open Ultimate Guitar reference", open_chart),
                                 (chord_tab, "Change Ultimate Guitar URL", set_chart),
                                 (chord_tab, "Transpose chart", transpose)):
        button = QPushButton(name)
        button.clicked.connect(action)
        layout.addWidget(button)

    def save():
        try:
            def number(value, limit):
                x = float(value)
                if not math.isfinite(x) or not 0 <= x <= limit:
                    raise ValueError(f"Value {value} is outside 0–{limit:.3f}.")
                return x
            updates = {}
            if lyric_text.toPlainText() != lyric_rows:
                grouped = defaultdict(list)
                for line, start, end, confidence, text in columns(lyric_text.toPlainText(), 5):
                    start, end = number(start, duration), number(end, duration)
                    if end < start or not text.strip() or int(line) < 1:
                        raise ValueError("Words require a line number, text and an end at or after their start.")
                    grouped[int(line)].append(dict(text=text.strip(), start=start, end=end, confidence=number(confidence, 1)))
                groups = [sorted(group, key=lambda x: x["start"]) for group in grouped.values()]
                groups.sort(key=lambda x: x[0]["start"])
                updates["lyric_edits"] = {**lyric_data, "lines": groups}
            if chord_text.toPlainText() != chord_rows:
                changes = []
                for time, chord, confidence in columns(chord_text.toPlainText(), 3):
                    if not re.fullmatch(r"N|[A-G][#b]?(?:[A-Za-z0-9#+()\-]*)(?:/[A-G][#b]?)?", chord):
                        raise ValueError(f"Check chord name {chord!r}.")
                    changes.append(dict(time=number(time, duration), name=chord, confidence=number(confidence, 1)))
                updates["chord_edits"] = {**harmony, "key": key, "changes": sorted(changes, key=lambda c: c["time"])}
            if beat_text.toPlainText() != beat_rows:
                times, downs = [], []
                for time, accent in columns(beat_text.toPlainText(), 2):
                    t = number(time, duration)
                    if (times and t <= times[-1]) or accent not in ("0", "1"):
                        raise ValueError("Beat times must increase and downbeat flags must be 0 or 1.")
                    times.append(t)
                    if accent == "1":
                        downs.append(t)
                if len(times) < 4:
                    raise ValueError("Enter at least four beats.")
                updates["beat_edits"] = dict(beats=times, downbeats=downs, entrance=edited["entrance"])
            page_text = chart_editor.toPlainText()
            if reset_page and page_text == generated:
                updates.update(stage_text=None, stage_text_offset=None)
            elif page_text != initial_page:
                last = -1.0
                for row, line in enumerate(page_text.splitlines(), 1):
                    if not line.strip():
                        continue
                    timestamp = chart_seconds(line)
                    if timestamp is None or timestamp < last or timestamp > duration + chart_offset + .02:
                        raise ValueError(f"Check the timestamp on chart line {row}. Use [mm:ss.xxx] in playback order.")
                    if not line[CHART_STAMP.match(line).end():].strip():
                        raise ValueError(f"Add lyrics, chords, or a section label on chart line {row}.")
                    last = timestamp
                if last < 0:
                    raise ValueError("The chart needs at least one timed line.")
                updates.update(stage_text=page_text.rstrip() + "\n", stage_text_offset=chart_offset)
            if updates:
                patch(song["id"], **updates, status="Needs export", approved_export=None)
            dialog.accept()
        except (ValueError, TypeError) as exc:
            parent.problem(exc)
    buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
    outer.addWidget(buttons)
    buttons.accepted.connect(save)
    buttons.rejected.connect(dialog.reject)
    dialog.exec()
    player.player.stop()
