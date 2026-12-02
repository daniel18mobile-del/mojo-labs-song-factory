import sys
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QItemSelectionModel, QLockFile, QProcess, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QGridLayout, QGroupBox, QHeaderView, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QProgressDialog, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget)

from gui_actions import Actions, BatchIpadTransfer, BatchUltimateGuitar, choose_ug_candidate
from library import ROOT, connect, get, patch, songs, read_json, write_json
import ultimate_guitar

APP_VERSION = "1.0.51"  # Bump this with each app update.
MOJO_LABS_URL = "https://mojolabsai.com/"
QUEUE = ROOT / "Projects" / "queue.json"
COLUMNS = ("Song title", "Artist", "Version", "Source", "Approval", "Audio", "Stems",
           "Lyrics", "Chords", "Click", "Export", "Quality control")

WORKFLOW_BUTTONS = {
    "Add / paste songs", "Search for sources", "Review source matches",
    "Download approved audio", "Process selected", "Stem mixer", "Preview / QC",
    "Export to Stage Traxx", "Approve for performance",
}

class Factory(QMainWindow, Actions):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"Mojo Labs Song Factory  v{APP_VERSION}")
        settings_menu = self.menuBar().addMenu("Settings")
        settings_menu.addAction("Stage Traxx export folder", self.configure_export_folder)
        settings_menu.addAction("YouTube API key", self.configure_youtube_key)
        settings_menu.addAction("Kokoro voice", self.configure_kokoro_voice)
        settings_menu.addAction("Search for ranked sources", self.find_ranked_sources)
        self.resize(1370, 780)
        self.job = None
        self.preview_after_processing = None
        self.export_after_processing = None
        self.pending_transfer_ids = None
        self.ug_batch = None
        self.queue = read_json(QUEUE) if QUEUE.exists() else []
        self.paused = True
        self.note = ""
        self.work_buttons = []
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(24, 18, 24, 18)
        title = QLabel("Mojo Labs Song Factory")
        title.setObjectName("title")
        heading = QHBoxLayout()
        heading.addWidget(title)
        version = QLabel(f"v{APP_VERSION}")
        version.setObjectName("appVersion")
        heading.addWidget(version, alignment=Qt.AlignVCenter)
        heading.addStretch()
        website = QPushButton("Mojo Labs website")
        website.setToolTip(MOJO_LABS_URL)
        website.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(MOJO_LABS_URL)))
        heading.addWidget(website, alignment=Qt.AlignVCenter)
        outer.addLayout(heading)
        subtitle = QLabel("Set preparation  /  Sources, stems, timing and Stage Traxx")
        subtitle.setObjectName("subtitle")
        outer.addWidget(subtitle)
        self.dashboard = QLabel()
        self.dashboard.setObjectName("dashboard")
        outer.addWidget(self.dashboard)
        search_row = QHBoxLayout()
        search_row.addWidget(QLabel("Search"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter by title, artist, version, status, or URL")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh)
        search_row.addWidget(self.search)
        outer.addLayout(search_row)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(11, QHeaderView.Stretch)
        outer.addWidget(self.table, 5)
        self.table.itemSelectionChanged.connect(self.details)
        for name, options in [
            ("Songs and sources", [("Add / paste songs", self.add_songs), ("Import CSV / Excel", self.import_songs),
                ("Search for sources", self.find_sources), ("Review source matches", self.review_sources),
                ("Download approved audio", self.downloader), ("Attach local audio", self.attach_audio),
                ("Find & import UG (all)", self.batch_ug), ("Delete song", self.delete_song)]),
            ("Processing queue", [("Process selected", lambda: self.enqueue(self.selected())),
                ("Process all ready", self.process_all), ("Reprocess all", self.reprocess_all),
                ("Update lyrics/chords (all)", self.refresh_text_all), ("Retry failed", self.retry),
                ("Pause", self.pause), ("Resume", self.resume), ("Cancel current", self.cancel)]),
            ("Review and export", [("Stem mixer", self.stem_mixer), ("Lyrics / chords / beats", self.edit_timing),
                ("Preview / QC", self.preview), ("Export settings", self.export_options),
                ("Export to Stage Traxx", self.export), ("Copy all to iPad", self.copy_all_to_ipad),
                ("Approve for performance", self.approve)]),
        ]:
            box = QGroupBox(name)
            layout = QGridLayout(box)
            for i, (label, action) in enumerate(options):
                button = QPushButton(label)
                if label in WORKFLOW_BUTTONS:
                    button.setProperty("workflow", True)
                button.clicked.connect(action)
                layout.addWidget(button, 0, i)
                if label not in ("Pause", "Resume", "Cancel current"):
                    self.work_buttons.append(button)
            outer.addWidget(box)
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setMaximumHeight(110)
        outer.addWidget(self.notes)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(850)
        for song in songs():
            if song["status"] == "Running":
                patch(song["id"], status="Interrupted", current=None)
                if song["id"] not in self.queue:
                    self.queue.insert(0, song["id"])
        self.persist()
        self.refresh()

    def selected(self):
        return [self.table.item(i.row(), 0).data(Qt.UserRole) for i in self.table.selectionModel().selectedRows()]

    def refresh(self):
        items = songs()
        query = self.search.text().strip().casefold() if getattr(self, "search", None) else ""
        if query:
            items = [song for song in items if query in " ".join(
                str(song.get(key, "")) for key in ("title", "artist", "version", "status", "url")).casefold()]
        selected = self.selected()
        self.table.blockSignals(True)
        self.table.setUpdatesEnabled(False)
        self.table.setRowCount(len(items))
        self.table.clearSelection()
        for row, song in enumerate(items):
            steps = song["steps"]
            cells = [song["title"], song["artist"], song["version"], "Linked" if song["url"] else "—",
                "Approved" if song["approved"] else "Review", "Attached" if song.get("audio") else "Awaiting audio",
                "Complete" if "separation" in steps else "—", "Draft" if "lyrics" in steps else "—",
                "Draft" if "chords" in steps else "—", "Complete" if song.get("export") else "—",
                "Packaged" if song.get("export") else "—", song["status"]]
            for i, value in enumerate(cells):
                item = QTableWidgetItem(value)
                if i == 0:
                    item.setData(Qt.UserRole, song["id"])
                if i == 3:
                    item.setToolTip(song["url"])
                if i == 11:
                    item.setToolTip(song.get("error") or song.get("current") or "")
                self.table.setItem(row, i, item)
            if song["id"] in selected:
                self.table.selectionModel().select(self.table.model().index(row, 0),
                    QItemSelectionModel.Select | QItemSelectionModel.Rows)
        self.table.setUpdatesEnabled(True)
        self.table.blockSignals(False)
        counts = Counter(x["status"] for x in items)
        queued = max(0, len(self.queue) - int(self.job is not None))
        self.dashboard.setText(f'{len(items)} songs    •    {counts["Ready"]} approved    •    '
            f'{counts["Needs review"]} to review    •    {counts["Running"]} running    •    '
            f'{counts["Failed"]} failed    •    {queued} queued')
        self.details()

    def details(self):
        if self.job is not None:
            current = get(self.job_id)
            message = f'{current["title"]} — {current.get("current") or current["status"]}\n{self.note}\n{self.job_log}'
        elif self.selected():
            song = get(self.selected()[0])
            message = "\n".join(str(x) for x in (song.get("error"), song.get("export"), self.note) if x)
        else:
            message = self.note or "Add a song or select a row to review its progress."
        self.notes.setPlainText(message)

    def persist(self):
        write_json(QUEUE, self.queue)

    def enqueue(self, ids):
        eligible = [i for i in ids if get(i).get("audio") and get(i)["approved"]]
        if not eligible:
            QMessageBox.information(self, "Audio needed", "Select songs with approved, attached audio.")
            return
        self.queue.extend(i for i in eligible if i not in self.queue)
        self.persist()
        self.resume()

    def process_all(self):
        self.enqueue([s["id"] for s in songs() if s.get("audio") and s["status"] != "Ready"])

    def reprocess_all(self):
        if self.job:
            QMessageBox.information(self, "Reprocess all", "Wait for the current job to finish first.")
            return
        ids = [s["id"] for s in songs() if s.get("audio") and s["approved"]]
        if not ids:
            QMessageBox.information(self, "Reprocess all", "No approved songs with audio were found.")
            return
        if QMessageBox.question(self, "Reprocess all",
            f"Rebuild all {len(ids)} approved songs with the current separation, tuning, chord and lyric engines?",
            QMessageBox.Yes | QMessageBox.No) == QMessageBox.Yes:
            self.pending_transfer_ids = None
            self.queue = ids
            self.persist()
            self.resume()

    def refresh_text_all(self):
        if self.job or self.queue:
            QMessageBox.information(self, "Update lyrics/chords", "Wait for the current queue to finish first.")
            return
        ids = [s["id"] for s in songs()
               if s.get("audio") and s.get("export") and Path(s["export"]).is_dir()]
        if not ids:
            QMessageBox.information(self, "Update lyrics/chords",
                "No songs with audio and an existing export were found.")
            return
        if QMessageBox.question(self, "Update lyrics/chords",
            f"Recompute lyrics/chords for {len(ids)} songs, re-export them, and copy the updated packages to the iPad transfer folder?",
            QMessageBox.Yes | QMessageBox.No) == QMessageBox.Yes:
            for song_id in ids:
                patch(song_id, refresh_text=True)
            self.pending_transfer_ids = ids
            self.queue = ids
            self.persist()
            self.resume()

    def batch_ug(self):
        if self.job or self.queue:
            QMessageBox.information(self, "Ultimate Guitar batch", "Wait for the current queue to finish first.")
            return
        if self.ug_batch and self.ug_batch.isRunning():
            return
        candidates = [s for s in songs() if s.get("audio")
                      and (s.get("steps", {}).get("lyrics") or s.get("steps", {}).get("alignment"))]
        if not candidates:
            QMessageBox.information(self, "Ultimate Guitar batch",
                "No processed songs with audio were found.")
            return
        mode, accepted = QInputDialog.getItem(
            self, "Ultimate Guitar batch", "Mode",
            ["Choose each song", "Auto-pick best match"], 0, False)
        if not accepted:
            return
        if mode == "Auto-pick best match":
            self.batch_ug_auto(candidates)
        else:
            self.batch_ug_choose(candidates)

    def show_ug_report(self, entries):
        imported = sum(1 for entry in entries if entry["action"] == "imported")
        skipped = sum(1 for entry in entries if entry["action"] == "skipped")
        failed = sum(1 for entry in entries if entry["action"] == "failed")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        report = ROOT / "Logs" / f"ug_batch_{stamp}.json"
        write_json(report, {"generated": stamp, "entries": entries})
        self.refresh()
        lines = [f"Imported {imported}, skipped {skipped}, failed {failed}.", f"Report: {report}"]
        details = [f'{entry["title"]}: {entry.get("reason") or entry.get("error")}' for entry in entries
                   if entry["action"] != "imported"][:10]
        if details:
            lines.append("\n".join(details))
        QMessageBox.information(self, "Ultimate Guitar batch", "\n".join(lines))

    def batch_ug_auto(self, candidates):
        if QMessageBox.question(self, "Ultimate Guitar batch",
            f"Search Ultimate Guitar for {len(candidates)} processed songs, auto-pick the best matching artist chart, and import lyrics/chords?\n\n"
            "Songs with manual edits or custom chart text are skipped. Existing lyric guides without manual edits will be replaced by UG lyrics.\n\n"
            "Run Update lyrics/chords (all) afterward to re-export and copy the packages.",
            QMessageBox.Yes | QMessageBox.No) != QMessageBox.Yes:
            return
        dialog = QProgressDialog("Searching Ultimate Guitar…", "Cancel", 0, len(candidates), self)
        dialog.setWindowTitle("Ultimate Guitar batch")
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setMinimumDuration(0)
        self.ug_batch = BatchUltimateGuitar(candidates, self)
        def progress(index, total, title):
            dialog.setValue(index - 1)
            dialog.setLabelText(f"Searching UG for {title}… ({index}/{total})")
        def done(entries):
            dialog.close()
            self.ug_batch = None
            self.show_ug_report(entries)
        self.ug_batch.progress.connect(progress)
        self.ug_batch.result.connect(done)
        dialog.canceled.connect(self.ug_batch.requestInterruption)
        self.ug_batch.start()
        dialog.show()

    def batch_ug_choose(self, candidates):
        eligible, entries = [], []
        for song in candidates:
            current = get(song["id"])
            if not current:
                entries.append({"title": song["title"], "artist": song.get("artist"),
                                "action": "skipped", "reason": "Song was removed"})
            elif current.get("stage_text") is not None:
                entries.append({"title": current["title"], "artist": current.get("artist"),
                                "action": "skipped", "reason": "Custom Stage Traxx chart text"})
            elif current.get("chord_edits") and not str(
                    current["chord_edits"].get("method", "")).startswith("Ultimate Guitar"):
                entries.append({"title": current["title"], "artist": current.get("artist"),
                                "action": "skipped", "reason": "Manual chord edits"})
            elif current.get("lyric_edits") and not str(
                    current["lyric_edits"].get("method", "")).startswith("Ultimate Guitar"):
                entries.append({"title": current["title"], "artist": current.get("artist"),
                                "action": "skipped", "reason": "Manual lyric edits"})
            else:
                eligible.append(current)
        if not eligible:
            self.show_ug_report(entries)
            return
        if QMessageBox.question(self, "Ultimate Guitar batch",
            f"Review Ultimate Guitar choices for {len(eligible)} songs one at a time?\n\n"
            "Songs with manual edits or custom chart text are skipped. Existing lyric guides without manual edits will be replaced by UG lyrics.\n\n"
            "Run Update lyrics/chords (all) afterward to re-export and copy the packages.",
            QMessageBox.Yes | QMessageBox.No) != QMessageBox.Yes:
            return
        for index, song in enumerate(eligible, 1):
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                found = ultimate_guitar.search_song(song)
                error = None
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                found, error = [], exc
            finally:
                QApplication.restoreOverrideCursor()
            if error:
                entries.append({"title": song["title"], "artist": song.get("artist"),
                                "action": "failed", "error": str(error)})
                QMessageBox.warning(self, "Ultimate Guitar", f"{song['title']}: {error}")
                continue
            if not found:
                entries.append({"title": song["title"], "artist": song.get("artist"),
                                "action": "skipped", "reason": "No charts found"})
                QMessageBox.information(self, "Ultimate Guitar", f"{song['title']}: no charts found.")
                continue
            choice = choose_ug_candidate(self, song, found, index, len(eligible))
            if choice == "stop":
                break
            if choice == "skip":
                entries.append({"title": song["title"], "artist": song.get("artist"),
                                "action": "skipped", "reason": "Skipped by user"})
                continue
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                tab = ultimate_guitar.fetch_tab(choice["url"])
                updates = ultimate_guitar.apply_to_song(song, tab)
                warning = updates.pop("ultimate_guitar_warning", None)
                if not song.get("artist"):
                    warning = (warning + " " if warning else "") + \
                        "No artist on the song; verify the selected tab artist."
                updates["approved_export"] = None
                patch(song["id"], **updates)
                entries.append({
                    "title": song["title"], "artist": song.get("artist"), "action": "imported",
                    "url": choice["url"], "tab_artist": choice["artist"],
                    "tab_type": choice["type"], "rating": choice["rating"],
                    "version": choice["version"],
                    "lyrics": len(updates.get("lyric_edits", {}).get("lines", [])),
                    "chords": len(updates.get("chord_edits", {}).get("changes", [])),
                    "warning": warning,
                })
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                entries.append({"title": song["title"], "artist": song.get("artist"),
                                "action": "failed", "error": str(exc)})
                QMessageBox.warning(self, "Ultimate Guitar", f"{song['title']}: {exc}")
            finally:
                QApplication.restoreOverrideCursor()
        self.show_ug_report(entries)

    def retry(self):
        self.enqueue([s["id"] for s in songs() if s["status"] in ("Failed", "Interrupted", "Paused")])

    def run_next(self):
        if self.paused or self.job or not self.queue:
            return
        self.job_id = self.queue[0]
        self.job = QProcess(self)
        self.job.setProgram(str(Path(sys.executable).with_name("python.exe")))
        self.stop_path = ROOT / "Projects" / f"stop_{uuid.uuid4().hex}"
        self.job_log = ROOT / "Logs" / f'{self.job_id[:12]}_{uuid.uuid4().hex[:8]}.log'
        arguments = ["-X", "utf8", "-u", str(ROOT / "pipeline.py"), self.job_id, "--stop", str(self.stop_path)]
        if get(self.job_id).get("refresh_text"):
            arguments.append("--refresh-text")
        self.job.setArguments(arguments)
        self.job.setWorkingDirectory(str(ROOT))
        self.job.setProcessChannelMode(QProcess.MergedChannels)
        self.job.setStandardOutputFile(str(self.job_log))
        self.job.finished.connect(self.finished)
        self.job.errorOccurred.connect(self.process_error)
        self.hard_stop = False
        self.note = ""
        for button in self.work_buttons:
            button.setEnabled(False)
        self.job.start()

    def process_error(self, error):
        if error == QProcess.FailedToStart and self.job:
            patch(self.job_id, status="Failed", current=None, error=self.job.errorString())
            self.finished(1, QProcess.NormalExit)

    def finished(self, code, exit_status):
        self.stop_path.unlink(missing_ok=True)
        song = get(self.job_id)
        if self.hard_stop or song["status"] == "Running":
            patch(self.job_id, status="Interrupted" if self.hard_stop else "Failed", current=None,
                  error=f"See {self.job_log}")
        if not self.hard_stop and song["status"] != "Paused":
            self.queue.pop(0)
        self.persist()
        self.job.deleteLater()
        self.job = None
        for button in self.work_buttons:
            button.setEnabled(True)
        self.refresh()
        if self.preview_after_processing == self.job_id:
            self.preview_after_processing = None
            if not self.hard_stop and code == 0 and song["status"] in ("Ready", "Needs review"):
                self.open_preview(song)
            elif not self.hard_stop and song["status"] != "Paused":
                self.problem(f"Preview could not rebuild the saved mix. See {self.job_log}")
        if self.export_after_processing == self.job_id:
            self.export_after_processing = None
            if not self.hard_stop and code == 0 and song["status"] in ("Ready", "Needs review"):
                self.copy_to_ipad(song, song["export"])
            elif not self.hard_stop and song["status"] != "Paused":
                self.problem(f"Could not prepare the Stage Traxx export. See {self.job_log}")
        if not self.hard_stop and not self.queue and self.pending_transfer_ids:
            ids = self.pending_transfer_ids
            self.pending_transfer_ids = None
            QTimer.singleShot(0, lambda: self.batch_copy_to_ipad(ids))
        QTimer.singleShot(0, self.run_next)

    def copy_all_to_ipad(self):
        if self.job or self.queue:
            QMessageBox.information(self, "Copy all to iPad", "Wait for the current queue to finish first.")
            return
        if getattr(self, "ipad_transfer", None) and self.ipad_transfer.isRunning():
            return
        ids = [s["id"] for s in songs() if s.get("export") and Path(s["export"]).is_dir()
               and s.get("status") in ("Needs review", "Ready")]
        if not ids:
            QMessageBox.information(self, "Copy all to iPad", "No exported songs were found.")
            return
        if QMessageBox.question(self, "Copy all to iPad",
            f"Copy the current export for all {len(ids)} songs to the iPad transfer folder?",
            QMessageBox.Yes | QMessageBox.No) == QMessageBox.Yes:
            self.batch_copy_to_ipad(ids)

    def batch_copy_to_ipad(self, ids):
        if getattr(self, "ipad_transfer", None) and self.ipad_transfer.isRunning():
            return
        updated = [get(song_id) for song_id in ids]
        updated = [song for song in updated if song and song.get("export")
                   and Path(song["export"]).is_dir() and song.get("status") in ("Needs review", "Ready")]
        if not updated:
            self.problem("No updated packages were available to copy.")
            return
        dialog = QProgressDialog(
            f"Copying {len(updated)} updated packages to the iPad transfer folder…",
            "", 0, len(updated), self)
        dialog.setWindowTitle("Copy updated packages")
        dialog.setCancelButton(None)
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setMinimumDuration(0)
        self.ipad_transfer = BatchIpadTransfer(updated, self)
        def progress(index, total, title):
            dialog.setValue(index)
            dialog.setLabelText(f"Copying {title}… ({index}/{total})")
        def done(total, copied, errors):
            dialog.close()
            self.ipad_transfer = None
            if errors:
                QMessageBox.warning(self, "Copy updated packages",
                    f"Copied {copied} of {total}.\n\n" + "\n".join(errors[:10]))
            else:
                QMessageBox.information(self, "Copy updated packages",
                    f"Copied {copied} updated packages to the iPad transfer folder.")
        self.ipad_transfer.progress.connect(progress)
        self.ipad_transfer.result.connect(done)
        self.ipad_transfer.finished.connect(dialog.close)
        self.ipad_transfer.start()
        dialog.show()

    def pause(self):
        self.paused = True
        self.note = "Queue paused. Active work stops at the next saved stage."
        if self.job:
            self.stop_path.touch()
        self.details()

    def resume(self):
        self.paused = False
        self.note = ""
        if self.job and not self.hard_stop:
            self.stop_path.unlink(missing_ok=True)
        self.run_next()

    def cancel(self):
        if self.job:
            self.paused = True
            self.hard_stop = True
            self.pending_transfer_ids = None
            self.note = "Current work cancelled. Completed stages can be reused on resume."
            self.job.kill()

    def closeEvent(self, event):
        if getattr(self, "ipad_transfer", None) and self.ipad_transfer.isRunning():
            event.ignore()
            return
        if getattr(self, "ug_batch", None) and self.ug_batch.isRunning():
            self.ug_batch.requestInterruption()
            event.ignore()
            return
        if getattr(self, "discovery", None) and self.discovery.isRunning():
            self.discovery.requestInterruption()
            event.ignore()
        elif self.job:
            self.pause()
            event.ignore()
        else:
            event.accept()

def main():
    app = QApplication(sys.argv)
    connect().close()
    lock = QLockFile(str(ROOT / "Projects" / "gui.lock"))
    if not lock.tryLock(100):
        QMessageBox.information(None, "Song Factory", "Song Factory is already open.")
        return 0
    app.setStyleSheet((ROOT / "theme.qss").read_text(encoding="utf-8"))
    window = Factory()
    window.show()
    return app.exec()

if __name__ == "__main__":
    raise SystemExit(main())
