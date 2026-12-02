import copy
import uuid
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from gui import Factory
from library import ROOT, connect, get, save, songs
from pipeline import process

song = next((s for s in songs() if s.get("export") and Path(s["export"]).is_dir()
             and s.get("steps", {}).get("separation")), None)
if song is None:
    print("No processed song found; queue checks skipped.")
    raise SystemExit(0)

stop = ROOT / "Projects" / "smoke_test_stop"
stop.touch()
try:
    assert process(song["id"], stop)
    assert get(song["id"])["status"] == "Paused"
finally:
    stop.unlink(missing_ok=True)
assert process(song["id"])
current = get(song["id"])
assert current["status"] in ("Needs review", "Ready")
path = current["export"]
print("Verified cooperative pause, resume and export reuse/rebuild.")

app = QApplication([])
window = Factory()
original_queue = list(window.queue)
window.queue = []
bad = copy.deepcopy(song)
bad["id"] = uuid.uuid4().hex
bad["title"] = "Transient missing-audio check"
bad["audio"] = str(ROOT / "Projects" / "nonexistent_audio.wav")
bad["status"] = "Audio ready"
save(bad)
cancelled = copy.deepcopy(song)
cancelled["id"] = uuid.uuid4().hex
cancelled["title"] = "Transient cancellation check"
cancelled["status"] = "Audio ready"
save(cancelled)
errors = []

def watch_cancel():
    if window.job:
        QTimer.singleShot(40, watch_cancel)
        return
    try:
        assert window.queue == [cancelled["id"]]
        assert get(cancelled["id"])["status"] == "Interrupted"
        print("Verified the GUI hard-cancel and persisted queue.")
        window.queue = [bad["id"], song["id"]]
        window.persist()
        window.resume()
        QTimer.singleShot(50, watch_failure)
    except AssertionError as exc:
        errors.append(str(exc) or "Cancel state assertion failed")
        app.quit()

def watch_failure():
    if window.job or window.queue:
        QTimer.singleShot(50, watch_failure)
        return
    try:
        assert get(bad["id"])["status"] == "Failed"
        assert get(song["id"])["status"] in ("Needs review", "Ready")
        assert get(song["id"])["export"] == path
        print("Verified missing audio fails one job and the next song continues using cached steps.")
    except AssertionError as exc:
        errors.append(str(exc) or "Failure-recovery assertion failed")
    app.quit()

def run():
    window.enqueue([cancelled["id"]])
    window.cancel()
    QTimer.singleShot(50, watch_cancel)

QTimer.singleShot(0, run)
QTimer.singleShot(25000, lambda: (errors.append("Queue test timed out"), app.quit()))
try:
    app.exec()
    assert not errors, errors
finally:
    with connect() as db:
        db.execute("DELETE FROM songs WHERE id IN (?,?)", (bad["id"], cancelled["id"]))
    window.queue = original_queue
    window.persist()
