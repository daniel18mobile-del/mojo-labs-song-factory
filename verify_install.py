import soundfile as sf
from pathlib import Path
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication

from gui import Factory
from library import ROOT, read_json, songs

def processed_song():
    for song in songs():
        folder = song.get("export")
        if folder and Path(folder).is_dir() and (Path(folder) / "Song Metadata.json").is_file():
            return song
    return None

song = processed_song()
if song:
    folder = Path(song["export"])
    meta = read_json(folder / "Song Metadata.json")
    report = read_json(folder / "Quality Control.json")
    assert not report["errors"], report["errors"]
    separation = song.get("steps", {}).get("separation", {}).get("value", {})
    stems = separation.get("files", {})
    assert len(stems) >= 4, stems
    waves = sorted(folder.glob("*.wav"))
    assert waves, "The export has no WAV files."
    rate = frame_count = None
    for path in waves:
        info = sf.info(path)
        if rate is None:
            rate, frame_count = info.samplerate, info.frames
        assert info.samplerate == rate and info.frames == frame_count, path.name
    assert all(x["rendered_click_found"] for x in report["click_sample_checks"])
    print(f"Verified {len(waves)} WAVs; {frame_count / rate:.3f}s; "
          f"{meta.get('bpm')} BPM; {len(stems)} stems; device {separation.get('device')}")
    print("Folder", folder)
else:
    print("No processed song found; export/audio checks skipped.")

app = QApplication([])
app.setStyleSheet((ROOT / "theme.qss").read_text(encoding="utf-8"))
window = Factory()
window.show()
if song:
    row = next((i for i in range(window.table.rowCount())
                if window.table.item(i, 0).data(Qt.UserRole) == song["id"]), None)
    if row is not None:
        window.table.selectRow(row)
        assert window.selected() == [song["id"]]
QTimer.singleShot(100, app.quit)
app.exec()
print("GUI launched and rendered the song table.")
