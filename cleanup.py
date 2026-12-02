"""Safely clean old exports, unreferenced stems, logs, and downloads.

Dry-run by default. Pass --apply to delete.
"""
import argparse
import json
import re
import shutil
from datetime import datetime
from pathlib import Path

from library import ROOT, songs

REVISION = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_[0-9a-f]{8}$")
AUDIO = {".aac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav", ".webm"}


def size(path):
    if path.is_file():
        return path.stat().st_size
    return sum(file.stat().st_size for file in path.rglob("*") if file.is_file())


def referenced():
    exports, stems = set(), set()
    for song in songs():
        for key in ("export", "approved_export"):
            if song.get(key):
                exports.add(Path(song[key]).resolve())
        steps = song.get("steps", {})
        for path in steps.get("separation", {}).get("value", {}).get("files", {}).values():
            stems.add(Path(path).resolve())
        for key in ("vocal_roles", "harmonies"):
            value = steps.get(key, {}).get("value")
            if isinstance(value, dict):
                for path in value.values():
                    if path:
                        stems.add(Path(path).resolve())
            elif isinstance(value, str):
                stems.add(Path(value).resolve())
        for path in song.get("extra_stems", {}).values():
            stems.add(Path(path).resolve())
    return exports, stems


def old(path, days):
    return path.stat().st_mtime < datetime.now().timestamp() - days * 86400


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="Delete files instead of only reporting")
    parser.add_argument("--keep-revisions", type=int, default=2)
    parser.add_argument("--stem-age-days", type=float, default=30)
    parser.add_argument("--log-age-days", type=float, default=30)
    parser.add_argument("--download-age-days", type=float, default=7)
    parser.add_argument("--downloads", action="store_true", help="Also clean old download folders")
    parser.add_argument("--json", help="Optional JSON report path")
    args = parser.parse_args()
    exports, stems = referenced()
    actions = []

    def remove(path):
        actions.append({"path": str(path), "bytes": size(path), "type": "directory" if path.is_dir() else "file"})
        if args.apply:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)

    # Old export revisions.
    for song_folder in (ROOT / "StageTraxxExports").iterdir() if (ROOT / "StageTraxxExports").is_dir() else []:
        if not song_folder.is_dir():
            continue
        revisions = sorted((path for path in song_folder.iterdir()
                            if path.is_dir() and REVISION.match(path.name)), key=lambda path: path.name, reverse=True)
        keep = set(revisions[:args.keep_revisions])
        for revision in revisions:
            if revision.resolve() in exports or revision in keep:
                continue
            remove(revision)
        for building in song_folder.glob(".building_*"):
            if building.is_dir() and old(building, 1):
                remove(building)

    # Unreferenced stem folders, only after the safety age.
    for song_folder in (ROOT / "Stems").iterdir() if (ROOT / "Stems").is_dir() else []:
        if not song_folder.is_dir():
            continue
        for folder in song_folder.iterdir():
            if not folder.is_dir() or not old(folder, args.stem_age_days):
                continue
            if any(folder.resolve() in path.parents or folder.resolve() == path.parent
                   for path in stems):
                continue
            remove(folder)

    # Old logs.
    for log in (ROOT / "Logs").glob("*") if (ROOT / "Logs").is_dir() else []:
        if log.is_file() and old(log, args.log_age_days):
            remove(log)

    # Old empty/partial download folders.
    if args.downloads and (ROOT / "Downloads").is_dir():
        for folder in (ROOT / "Downloads").iterdir():
            if not folder.is_dir() or not old(folder, args.download_age_days):
                continue
            files = [path for path in folder.rglob("*") if path.is_file()]
            if not any(path.suffix.lower() in AUDIO for path in files):
                remove(folder)

    total = sum(action["bytes"] for action in actions)
    for action in actions:
        print(f"{action['bytes'] / 1e6:8.1f} MB  {action['path']}")
    print(f"\n{'Deleted' if args.apply else 'Would reclaim'}: {total / 1e9:.2f} GB "
          f"across {len(actions)} items")
    if args.json:
        Path(args.json).write_text(json.dumps({"apply": args.apply, "total_bytes": total, "actions": actions},
                                              indent=2), encoding="utf-8")
        print("Report:", args.json)


if __name__ == "__main__":
    main()
