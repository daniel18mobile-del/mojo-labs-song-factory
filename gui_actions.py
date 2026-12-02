import csv
import os
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlencode

from PySide6.QtCore import QProcess, QThread, QUrl, Signal, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
    QProgressDialog, QPushButton, QSpinBox, QVBoxLayout)

from download_audio import DOWNLOADER, completed_audio, download_job
from export_integrity import ORIGINAL_NAME
from ipad_transfer import stage_for_ipad
from library import (AUDIO, DOWNLOAD_EXE, ROOT, add_rows, attach, delete_song as delete_song_record,
                     directory, get, import_rows, patch, probe, read_json, write_json)
from separation import MODELS, MODEL_LABELS
from sources import query_for, search, watch_url
from youtube_credentials import load_key, save_key
from library import save_transfer_destination, transfer_destination
import kokoro_tts
import ultimate_guitar


def choose_ug_candidate(parent, song, candidates, index, total):
    dialog = QDialog(parent)
    dialog.setWindowTitle(f"Ultimate Guitar — {song['title']} ({index}/{total})")
    dialog.resize(900, 430)
    layout = QVBoxLayout(dialog)
    artist = song.get("artist") or "artist unknown"
    header = QLabel(f"{song['title']} — {artist}\n"
                    "Choose the chart that matches this recording, or skip this song.")
    header.setWordWrap(True)
    layout.addWidget(header)
    listing = QListWidget()
    for candidate in candidates:
        version = f" v{candidate['version']}" if candidate["version"] and candidate["version"] > 1 else ""
        key = f" · {candidate['key']}" if candidate["key"] else ""
        acoustic = " · acoustic" if candidate["acoustic"] else ""
        listing.addItem(QListWidgetItem(
            f"{candidate['artist']} — {candidate['song']} — {candidate['type']}{version} — "
            f"{candidate['votes']} votes, {candidate['rating']:.2f}★{key}{acoustic}"))
        listing.item(listing.count() - 1).setData(Qt.UserRole, candidate)
    listing.setCurrentRow(0)
    layout.addWidget(listing)
    buttons = QDialogButtonBox()
    import_button = buttons.addButton("Import selected", QDialogButtonBox.AcceptRole)
    skip_button = buttons.addButton("Skip song", QDialogButtonBox.ActionRole)
    stop_button = buttons.addButton("Stop batch", QDialogButtonBox.RejectRole)
    layout.addWidget(buttons)
    choice = {"action": "stop"}
    def take_import():
        choice["action"] = "import"
        dialog.accept()
    def take_skip():
        choice["action"] = "skip"
        dialog.accept()
    import_button.clicked.connect(take_import)
    skip_button.clicked.connect(take_skip)
    stop_button.clicked.connect(dialog.reject)
    dialog.exec()
    if choice["action"] == "import" and listing.currentItem():
        return listing.currentItem().data(Qt.UserRole)
    return choice["action"]

class Discovery(QThread):
    result = Signal(str, object)
    def __init__(self, songs, key):
        super().__init__()
        self.songs, self.key = songs, key
    def run(self):
        for song in self.songs:
            if self.isInterruptionRequested():
                break
            try:
                result = search(song, self.key)
            except (ValueError, OSError) as exc:
                result = str(exc)
            self.result.emit(song["id"], result)

class IpadTransfer(QThread):
    result = Signal(object, str)
    def __init__(self, song, parent):
        super().__init__(parent)
        self.song = song

    def run(self):
        try:
            self.result.emit(stage_for_ipad(self.song), "")
        except (OSError, ValueError, RuntimeError, KeyError) as exc:
            self.result.emit(None, str(exc))

class BatchIpadTransfer(QThread):
    progress = Signal(int, int, str)
    result = Signal(int, int, list)

    def __init__(self, songs, parent=None):
        super().__init__(parent)
        self.songs = songs

    def run(self):
        errors = []
        for index, song in enumerate(self.songs, 1):
            self.progress.emit(index, len(self.songs), song["title"])
            try:
                current = get(song["id"])
                if not current:
                    raise ValueError("Song was removed.")
                stage_for_ipad(current)
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                errors.append(f"{song['title']}: {exc}")
        self.result.emit(len(self.songs), len(self.songs) - len(errors), errors)

class BatchUltimateGuitar(QThread):
    progress = Signal(int, int, str)
    result = Signal(list)

    def __init__(self, songs, parent=None):
        super().__init__(parent)
        self.songs = songs

    def run(self):
        entries = []
        for index, song in enumerate(self.songs, 1):
            if self.isInterruptionRequested():
                break
            self.progress.emit(index, len(self.songs), song["title"])
            entry = {"title": song["title"], "artist": song.get("artist"), "action": "failed"}
            try:
                current = get(song["id"])
                if not current:
                    entry.update(action="skipped", reason="Song was removed")
                elif current.get("stage_text") is not None:
                    entry.update(action="skipped", reason="Custom Stage Traxx chart text")
                elif current.get("chord_edits") and not str(
                        current["chord_edits"].get("method", "")).startswith("Ultimate Guitar"):
                    entry.update(action="skipped", reason="Manual chord edits")
                elif current.get("lyric_edits") and not str(
                        current["lyric_edits"].get("method", "")).startswith("Ultimate Guitar"):
                    entry.update(action="skipped", reason="Manual lyric edits")
                else:
                    steps = current.get("steps", {})
                    if not steps.get("beats") or not (steps.get("lyrics") or steps.get("alignment")):
                        entry.update(action="skipped", reason="Song has not been processed")
                    else:
                        candidates = ultimate_guitar.search_song(current)
                        if current.get("artist"):
                            candidates = [item for item in candidates if item.get("artist_match")]
                        if not candidates:
                            entry.update(action="skipped", reason="No matching chart found")
                        else:
                            candidate = candidates[0]
                            tab = ultimate_guitar.fetch_tab(candidate["url"])
                            updates = ultimate_guitar.apply_to_song(current, tab)
                            warning = updates.pop("ultimate_guitar_warning", None)
                            if not current.get("artist"):
                                warning = (warning + " " if warning else "") + \
                                    "No artist on the song; verify the selected tab artist."
                            updates["approved_export"] = None
                            patch(current["id"], **updates)
                            entry.update(
                                action="imported", url=candidate["url"], tab_artist=candidate["artist"],
                                tab_type=candidate["type"], rating=candidate["rating"],
                                version=candidate["version"], lyrics=len(updates.get("lyric_edits", {}).get("lines", [])),
                                chords=len(updates.get("chord_edits", {}).get("changes", [])),
                                warning=warning)
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                entry.update(action="failed", error=str(exc))
            entries.append(entry)
            if index < len(self.songs):
                time.sleep(1.5)
        self.result.emit(entries)

class Actions:
    def one(self, required=None):
        ids = self.selected()
        song = get(ids[0]) if len(ids) == 1 else None
        if not song or (required and not song.get(required)):
            QMessageBox.information(self, "Select a song", "Select one song with the required audio or export.")
            return None
        return song

    def problem(self, message):
        QMessageBox.warning(self, "Song Factory", str(message))

    def add_songs(self):
        text, ok = QInputDialog.getMultiLineText(self, "Add songs",
            "Enter one title per line, or paste tab-separated Title, Artist, Version and URL.")
        if ok and text.strip():
            rows = [line.split("\t") for line in text.splitlines() if line.strip()]
            add_rows(rows)
            self.refresh()

    def delete_song(self):
        song = self.one()
        if not song:
            return
        if self.job and self.job_id == song["id"]:
            self.problem("Wait for the current job to finish or cancel it before deleting this song.")
            return
        box = QMessageBox(self)
        box.setWindowTitle("Delete song")
        box.setText(f"Delete “{song['title']}”?")
        box.setInformativeText(
            "This removes the song from the library and queue. Local files are kept unless you check the box. "
            "The iPad transfer copy is left in place.")
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        cleanup = QCheckBox("Also delete local audio, stems, and exports")
        box.setCheckBox(cleanup)
        if box.exec() != QMessageBox.Yes:
            return
        self.queue = [song_id for song_id in self.queue if song_id != song["id"]]
        self.persist()
        delete_song_record(song["id"])
        if cleanup.isChecked():
            suffix = f"_{song['id'][:12]}"
            for category in ("OriginalAudio", "Stems", "StageTraxxExports", "Sources", "Downloads",
                             "Lyrics", "Chords", "ClickTracks", "BackingTracks"):
                folder = ROOT / category
                if not folder.is_dir():
                    continue
                for path in folder.iterdir():
                    if path.is_dir() and path.name.endswith(suffix):
                        shutil.rmtree(path, ignore_errors=True)
        if self.preview_after_processing == song["id"]:
            self.preview_after_processing = None
        if self.export_after_processing == song["id"]:
            self.export_after_processing = None
        self.note = f"Deleted {song['title']}."
        self.refresh()

    def import_songs(self):
        name, _ = QFileDialog.getOpenFileName(self, "Import song list", str(ROOT / "SongList"),
                                              "Song lists (*.csv *.tsv *.xlsx)")
        if name:
            try:
                count = add_rows(import_rows(name))
                self.note = f"Imported {count} songs."
                self.refresh()
            except Exception as exc:
                self.problem(exc)

    def configure_export_folder(self):
        try:
            current = transfer_destination()
            selected = QFileDialog.getExistingDirectory(
                self, "Choose Stage Traxx export folder", str(current))
            if selected:
                save_transfer_destination(selected)
                self.note = f"Stage Traxx exports will go to {selected}"
                self.refresh()
        except (OSError, ValueError) as exc:
            self.problem(exc)

    def configure_kokoro_voice(self):
        try:
            voices = kokoro_tts.list_voices()
        except (OSError, RuntimeError, ValueError) as exc:
            self.problem(f"Could not reach Kokoro: {exc}")
            return
        if not voices:
            self.problem("Kokoro returned no voices.")
            return
        current = kokoro_tts.config().get("voice")
        labels = [f'{voice["id"]} - {voice.get("description", "")}'.strip(" -") for voice in voices]
        index = next((i for i, voice in enumerate(voices) if voice["id"] == current), 0)
        choice, accepted = QInputDialog.getItem(
            self, "Kokoro voice", "Ending countdown voice:", labels, index, False)
        if not accepted:
            return
        voice = voices[labels.index(choice)]["id"]
        try:
            kokoro_tts.save_voice(voice)
        except OSError as exc:
            self.problem(exc)
            return
        self.note = f"Kokoro ending voice set to {voice}."
        self.details()

    def configure_youtube_key(self):
        key, ok = QInputDialog.getText(self, "YouTube API key",
            "Enter a key to save it in Windows Credential Manager. Save a blank field to forget the saved key.",
            QLineEdit.Password)
        if not ok:
            return None
        key = key.strip()
        try:
            save_key(key)
        except OSError:
            self.problem("Windows could not update the saved key. Any key you entered is available for this session.")
            if not key:
                return None
        self.youtube_key = key
        return key

    def find_sources(self):
        song = self.one()
        if not song:
            return
        query = " ".join(value for value in (song["title"], song.get("artist")) if value)
        url = QUrl("https://www.youtube.com/results?" + urlencode({"search_query": query}))
        if not QDesktopServices.openUrl(url):
            self.problem("Could not open YouTube in your browser.")
            return
        self.note = "Copy the video link into Review source matches."
        self.details()

    def find_ranked_sources(self):
        ids = self.selected()
        if not ids:
            self.problem("Select songs to search for.")
            return
        key = os.environ.get("YOUTUBE_API_KEY") or getattr(self, "youtube_key", "")
        if not key:
            try:
                key = load_key()
            except (OSError, UnicodeError):
                self.problem("Windows could not read the saved YouTube API key. You can enter it again.")
        if not key:
            key = self.configure_youtube_key()
            if key is None:
                return
            if not key:
                song = get(ids[0])
                QDesktopServices.openUrl(QUrl("https://www.youtube.com/results?" + urlencode({"search_query": query_for(song)})))
                self.note = "Copy the correct video URL into Review source matches."
                self.details()
                return
        if getattr(self, "discovery", None) and self.discovery.isRunning():
            return
        self.discovery = Discovery([get(i) for i in ids], key.strip())
        progress = QProgressDialog("Searching for candidate videos…", "Stop after current search", 0, len(ids), self)
        progress.setAutoClose(False)
        progress.canceled.connect(self.discovery.requestInterruption)
        progress.setWindowModality(Qt.WindowModal)
        found, empty, errors = [], [], []

        def receive(song_id, results):
            song = get(song_id)
            if isinstance(results, str):
                errors.append(f'{song["title"]} - {results}')
            else:
                patch(song_id, candidates=results)
                write_json(directory("Sources", song) / "YouTube Candidates.json", results)
                if results:
                    found.append((song["title"], len(results)))
                else:
                    empty.append(song["title"])
            progress.setValue(progress.value() + 1)

        def finish():
            progress.close()
            lines = [f"{title} - {count} suggested recordings" for title, count in found]
            lines.extend(f"{title} - No matching recordings" for title in empty)
            lines.extend(errors)
            if found:
                lines.append("Select a song and click Review source matches to see the results.")
            if len(found) + len(empty) + len(errors) < len(ids):
                lines.append("Search stopped before all songs were checked.")
            self.note = "\n".join(lines)
            self.refresh()
            if errors:
                QMessageBox.warning(self, "Source search", self.note)
            else:
                QMessageBox.information(self, "Source search", self.note)

        self.discovery.result.connect(receive)
        self.discovery.finished.connect(finish)
        progress.show()
        self.discovery.start()

    def review_sources(self):
        song = self.one()
        if not song:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Review source for " + song["title"])
        form = QFormLayout(dialog)
        options = QComboBox()
        options.addItem("Enter a URL or choose a result below")
        url = QLineEdit(song["url"])
        for item in song.get("candidates", []):
            options.addItem(f'{item["score"]}/100 · {item["title"]} · {item["channel"]} · {item["seconds"]}s', item)
        reason = QLabel("Compare the performance and audio language in your browser.")
        reason.setWordWrap(True)
        def candidate(index):
            item = options.itemData(index)
            if item:
                url.setText(item["url"])
                reason.setText(item["reason"])
        options.currentIndexChanged.connect(candidate)
        form.addRow("Candidates", options)
        form.addRow(reason)
        form.addRow("Video URL", url)
        open_btn = QPushButton("Open for listening")
        def view():
            try:
                QDesktopServices.openUrl(QUrl(watch_url(url.text().strip())))
            except ValueError as exc:
                self.problem(exc)
        open_btn.clicked.connect(view)
        form.addRow(open_btn)
        approved = QCheckBox("I verified the recording and have permission to obtain and use it.")
        approved.setChecked(True)
        form.addRow(approved)
        native = QCheckBox("This source permits automated downloading for this recording.")
        native.setChecked(True)
        native.setEnabled(approved.isChecked())
        approved.toggled.connect(native.setEnabled)
        approved.toggled.connect(lambda checked: native.setChecked(False) if not checked else None)
        form.addRow(native)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec():
            try:
                value = watch_url(url.text().strip()) if url.text().strip() else ""
                item = options.currentData()
                meta = item if item and item["url"] == value else None
                patch(song["id"], url=value, source_candidate=meta,
                      approved=bool(song.get("audio")) or (bool(value) and approved.isChecked()),
                      download_approved=bool(value) and approved.isChecked(),
                      native_download_url=value if approved.isChecked() and native.isChecked() else None)
                self.refresh()
            except ValueError as exc:
                self.problem(exc)

    def downloader(self):
        song = self.one()
        if not song:
            return
        if not song.get("download_approved") or not song["url"]:
            self.problem("Approve the source URL before handing it to 4K Video Downloader+.")
            return
        if song.get("audio"):
            self.problem("This song already has audio attached. Use Attach local audio if you need to replace it.")
            return
        if song.get("native_download_url") == song["url"]:
            self.download_in_app(song)
            return
        if not DOWNLOAD_EXE.exists():
            self.problem("4K Video Downloader+ is unavailable. Use Attach local audio.")
            return
        folder = directory("Downloads", song)
        existing = [p for p in folder.iterdir() if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg", ".opus", ".flac")]
        if len(existing) == 1:
            result = QMessageBox.question(self, "Attach downloaded audio?", existing[0].name,
                                          QMessageBox.Yes | QMessageBox.No)
            if result == QMessageBox.Yes:
                self.import_audio_file(song, existing[0], True)
                return
        QApplication.clipboard().setText(song["url"])
        subprocess.Popen([str(DOWNLOAD_EXE)])
        QMessageBox.information(self, "4K Video Downloader+",
            f"URL copied. Paste Link in 4K. Select Audio, best available original-language quality and M4A if available.\n\n"
            f"Save into:\n{folder}\n\nAfter it finishes, click Download approved audio again to attach the single result, "
            "or choose it through Attach local audio.")

    def download_in_app(self, song):
        if not DOWNLOADER.is_file():
            self.problem("Install yt-dlp on PATH or place yt-dlp.exe in the Tools folder. You can also use Attach local audio.")
            return
        try:
            folder, arguments = download_job(song)
        except (ValueError, OSError) as exc:
            self.problem(exc)
            return
        log = ROOT / "Logs" / f"{folder.name}.log"
        dialog = QProgressDialog(f'Downloading audio for {song["title"]}…', "Cancel", 0, 0, self)
        dialog.setWindowTitle("Song Factory download")
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        process = QProcess(dialog)
        process.setProgram(str(DOWNLOADER))
        process.setArguments(arguments)
        process.setProcessChannelMode(QProcess.MergedChannels)
        process.setStandardOutputFile(str(log))
        result = []
        def finish(code, status):
            result.append(code == 0 and status == QProcess.NormalExit)
            dialog.accept()
        process.finished.connect(finish)
        process.errorOccurred.connect(lambda error: dialog.accept() if error == QProcess.FailedToStart else None)
        process.start()
        dialog.exec()
        if process.state() != QProcess.NotRunning:
            process.kill()
            process.waitForFinished(3000)
        if dialog.wasCanceled():
            return
        if not result or not result[0]:
            self.problem(f"Audio could not be downloaded. You can attach a permitted local audio file.\n\nLog: {log}")
            return
        try:
            path = completed_audio(folder)
            current = get(song["id"])
            if not current or current["url"] != song["url"] or not current.get("download_approved"):
                raise ValueError("The approved source changed before the download completed.")
            self.import_audio_file(current, path, True)
        except (OSError, ValueError) as exc:
            self.problem(exc)

    def attach_audio(self):
        song = self.one()
        if song:
            name, _ = QFileDialog.getOpenFileName(self, "Attach authorized audio to " + song["title"],
                                                  str(directory("Downloads", song)), AUDIO)
            if name:
                if song.get("audio") and Path(name) != Path(song["audio"]):
                    confirm = QMessageBox.question(self, "Attach a different recording?",
                        "The current recording and exports are preserved. The new recording will require new timing and review.")
                    if confirm != QMessageBox.Yes:
                        return
                self.import_audio_file(song, name, False)

    def import_audio_file(self, song, name, online):
        try:
            expected = (song.get("source_candidate") or {}).get("seconds", 0)
            if online and expected and abs(probe(name)["duration"] - expected) > max(4, expected * .045):
                raise ValueError("Audio duration differs from the approved video. Verify the file before attaching it.")
            attach(song, name)
            patch(song["id"], source_note="Attached from the approved downloader folder." if online else "User-supplied audio.")
            self.refresh()
        except (OSError, ValueError) as exc:
            self.problem(exc)

    def stem_mixer(self):
        song = self.one("audio")
        if song and "separation" in song["steps"]:
            from review_ui import mixer
            self.timer.stop()
            try:
                mixer(self, song)
            finally:
                self.timer.start()
                self.refresh()
        elif song:
            self.problem("Run separation before opening the mixer.")

    def edit_timing(self):
        song = self.one("audio")
        if song and "beats" in song["steps"]:
            from timing_ui import timing
            timing(self, song)
            self.refresh()
        elif song:
            self.problem("Process the song first to generate an editable timeline.")

    def preview(self):
        song = self.one("audio")
        if not song:
            return
        if "separation" not in song["steps"]:
            self.problem("Process the song first to prepare Preview / QC.")
            return
        export = song["steps"].get("export")
        exported_mix = export["key"][-1].get("mix") if export else None
        if (song["status"] == "Needs export" or not song.get("export")
                or exported_mix != song.get("mix")):
            self.preview_after_processing = song["id"]
            self.enqueue([song["id"]])
            return
        self.open_preview(song)

    def open_preview(self, song):
        from review_ui import preview
        preview(self, song)

    def export(self):
        song = self.one("audio")
        if song:
            folder = song.get("export")
            if (folder and song["status"] in ("Ready", "Needs review")
                    and (Path(folder) / ORIGINAL_NAME).is_file()):
                self.copy_to_ipad(song, folder)
            else:
                self.export_after_processing = song["id"]
                self.enqueue([song["id"]])

    def copy_to_ipad(self, song, local_folder):
        if getattr(self, "ipad_transfer", None) and self.ipad_transfer.isRunning():
            return
        dialog = QProgressDialog("Copying the Stage Traxx files to the iPad transfer folder…", "", 0, 0, self)
        dialog.setCancelButton(None)
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setMinimumDuration(0)
        self.ipad_transfer = IpadTransfer(song, self)
        def copied(target, error):
            dialog.close()
            if error:
                self.problem(f"{error}\n\nOpening the local export instead.")
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target or local_folder)))
        self.ipad_transfer.result.connect(copied)
        self.ipad_transfer.start()
        dialog.show()

    def export_options(self):
        song = self.one()
        if not song:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Export settings — " + song["title"])
        form = QFormLayout(dialog)
        layout = QComboBox()
        layout.addItems(["House left / click right + stems", "Stereo house and separate click"])
        layout.setCurrentIndex(int(song.get("layout", "split") != "split"))
        model = QComboBox()
        for name in MODELS:
            model.addItem(MODEL_LABELS.get(name, name), name)
        current = model.findData(song["model"])
        if current >= 0:
            model.setCurrentIndex(current)
        count = QSpinBox()
        count.setRange(0, 32)
        count.setValue(song["count"])
        db = QSpinBox()
        db.setRange(-42, -3)
        db.setValue(song["click_db"])
        click_style = QComboBox()
        click_style.addItem("Standard", None)
        if all((ROOT / "Assets" / f"rio_click_{name}.wav").is_file() for name in ("beat", "accent")):
            click_style.addItem("Custom percussion", "rio")
        click_style.setCurrentIndex(max(0, click_style.findData(song.get("click_style"))))
        use_metronome = QCheckBox("Use built-in Stage Traxx metronome if steady (separate-click layout)")
        use_metronome.setChecked(bool(song.get("metronome")))
        include = QCheckBox("Include enabled backing stems in Optional Stems")
        include.setChecked(bool(song.get("include_stems")))
        keep_full = QCheckBox("Keep the full performance track after the ending stop (natural fade-out)")
        keep_full.setChecked(bool(song.get("ending_keep_full")))
        keep_full.setToolTip("The click and chart still stop at the marked ending; only the audio continues through the fade.")
        for label, widget in (("Layout", layout), ("Separation", model), ("Count-in beats", count), ("Click sound", click_style), ("Click dBFS", db)):
            form.addRow(label, widget)
        form.addRow(use_metronome)
        form.addRow(include)
        form.addRow(keep_full)
        harmony = QCheckBox("Separate backing vocals and identify lyric responses")
        harmony.setChecked(bool(song.get("auto_harmonies", True)))
        form.addRow(harmony)
        basic = QCheckBox("Use basic chords and skip weak passing changes")
        basic.setChecked(song.get("basic_chords", True))
        form.addRow(basic)
        key_override = QComboBox()
        key_override.addItem("Auto", None)
        for name in ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"):
            key_override.addItem(name, name)
            key_override.addItem(name + "m", name + "m")
        current_key = song.get("key_override")
        key_override.setCurrentIndex(max(0, key_override.findData(current_key)) if current_key else 0)
        form.addRow("Key override", key_override)
        tuning = QDoubleSpinBox()
        tuning.setRange(-50, 50)
        tuning.setDecimals(1)
        tuning.setSingleStep(0.5)
        tuning.setSuffix(" cents")
        auto_tune = QCheckBox("Auto-detect tuning correction")
        auto_tune.setChecked(song.get("tune_cents") is None)
        tuning_info = song.get("steps", {}).get("tuning", {}).get("value", {})
        detected = tuning_info.get("cents")
        detected_label = QLabel(
            f'{tuning_info["detected"]:+.1f} cents' if tuning_info.get("detected") is not None
            else "Not detected yet")
        detected_label.setToolTip("Positive means the recording is sharp; the correction shown below is the opposite sign.")
        initial = song.get("tune_cents")
        tuning.setValue(float(initial if initial is not None else (detected or 0)))
        tuning.setEnabled(not auto_tune.isChecked())
        auto_tune.toggled.connect(lambda checked: tuning.setEnabled(not checked))
        detect = QPushButton("Detect now")
        def detect_tuning():
            working = song.get("steps", {}).get("decode", {}).get("value")
            if not working or not Path(working).is_file():
                self.problem("Process the song first so tuning can be detected.")
                return
            try:
                from tuning import detect_tuning as detect
                value = detect(working)
                tuning.setValue(float(value["cents"]))
                detected_label.setText(f'{value["detected"]:+.1f} cents')
                auto_tune.setChecked(False)
            except (OSError, RuntimeError, ValueError) as exc:
                self.problem(exc)
        detect.clicked.connect(detect_tuning)
        form.addRow(auto_tune)
        form.addRow("Detected pitch offset", detected_label)
        form.addRow("Tuning correction", tuning)
        form.addRow(detect)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        form.addRow(buttons)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        if dialog.exec():
            patch(song["id"], layout=("split", "separate")[layout.currentIndex()], model=model.currentData(),
                  count=count.value(), click_db=db.value(), click_style=click_style.currentData(), metronome=use_metronome.isChecked(),
                  include_stems=include.isChecked(), auto_harmonies=harmony.isChecked(), basic_chords=basic.isChecked(),
                  ending_keep_full=keep_full.isChecked(),
                  key_override=key_override.currentData(),
                  tune_cents=None if auto_tune.isChecked() else round(tuning.value(), 1), status="Needs export")
            self.refresh()

    def approve(self):
        song = self.one("export")
        if not song or song["status"] != "Needs review":
            return
        folder = Path(song["export"])
        report = read_json(folder / "Quality Control.json")
        if report["errors"]:
            self.problem("Resolve the quality-control errors first.")
            return
        if QMessageBox.question(self, "Approve this version?",
            "Have you auditioned the backing, verified lyrics and chords, and checked that only the drummer hears the click?") == QMessageBox.Yes:
            write_json(folder / "Performance Approval.json", {"approved": True, "song_id": song["id"]})
            patch(song["id"], status="Ready", approved_export=str(folder))
            self.refresh()
