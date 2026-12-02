import argparse
import msvcrt
import traceback
from pathlib import Path

from library import ROOT, command, directory, file_hash, get, patch
from export_integrity import verify_export
from separation import (RATE, SEPARATOR_PYTHON, STANDARD, resolve_model, separate,
                        separation_cache_key, working_audio)
from tuning import detect_tuning

class Cancelled(Exception):
    pass

def valid_wav(path, frames=None):
    import soundfile as sf
    try:
        info = sf.info(path)
        bytes_per_sample = {"PCM_16": 2, "PCM_24": 3, "PCM_32": 4, "FLOAT": 4}.get(info.subtype)
        return (info.frames > 0 and info.samplerate == RATE and info.channels in (1, 2)
                and (frames is None or info.frames == frames) and bytes_per_sample is not None
                and Path(path).stat().st_size >= info.frames * info.channels * bytes_per_sample)
    except (OSError, ValueError, RuntimeError, TypeError):
        return False

def process(song_id, stop=None, prepare_only=False, refresh_text=False):
    lock = ROOT / "Projects" / "processing.lock"
    with lock.open("a+b") as handle:
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            patch(song_id, status="Interrupted", error="Another Song Factory job is running. Retry when it finishes.")
            return False
        try:
            return process_locked(song_id, stop, prepare_only, refresh_text)
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

def process_locked(song_id, stop=None, prepare_only=False, refresh_text=False):
    song = get(song_id)
    if not song or not song.get("audio") or not song.get("approved"):
        raise ValueError("Attach an authorized audio file first.")
    steps = song["steps"]
    if refresh_text:
        steps.pop("export", None)
        if not song.get("chord_edits"):
            steps.pop("chords", None)
        if not song.get("lyric_edits"):
            for name in ("lyrics", "alignment", "backing_lyric_labels"):
                steps.pop(name, None)
        song["steps"] = steps
        patch(song_id, steps=steps, refresh_text=False)
    def checkpoint():
        if stop and Path(stop).is_file():
            raise Cancelled()

    def stage(name, key, action, valid=lambda x: True, legacy_keys=()):
        checkpoint()
        cached = steps.get(name, {})
        if (cached.get("key") == key or cached.get("key") in legacy_keys) and valid(cached["value"]):
            if cached.get("key") != key:
                cached["key"] = key
                steps[name] = cached
                song.update(patch(song_id, steps=steps))
            print(f"Reused {name}", flush=True)
            return cached["value"]
        patch(song_id, current=name)
        print(f"Processing {name}", flush=True)
        value = action()
        steps[name] = dict(key=key, value=value)
        song.update(patch(song_id, steps=steps))
        return value

    patch(song_id, status="Running", current="preparing", error=None)
    try:
        digest = song["audio_hash"]
        if file_hash(song["audio"]) != digest:
            raise ValueError("The preserved source differs from the imported file.")
        working = stage("decode", digest, lambda: str(working_audio(song)), valid_wav)
        import soundfile as sf
        frames = sf.info(working).frames
        tuning = stage("tuning", ["tuning-v1", digest], lambda: detect_tuning(working))

        def stems_valid(result):
            model = result.get("model") or resolve_model(song.get("model", "auto"))
            expected = {"vocals", "bass", "drums", "other"} if model == "htdemucs_ft" else set(STANDARD)
            return set(result["files"]) == expected and all(valid_wav(p, frames=frames) for p in result["files"].values())

        resolved = resolve_model(song.get("model", "auto"))
        legacy_keys = () if resolved == "bs_roformer_sw" else ([digest, resolved],)
        sep = stage("separation", separation_cache_key(song, digest), lambda: separate(song, working),
                    stems_valid, legacy_keys=legacy_keys)
        if prepare_only:
            patch(song_id, status="Audio ready", current=None)
            return True
        from exporting import export_package
        from harmony import basic_chords, beat_analysis, chord_analysis, tempo
        from lyric_timing import align, mark_backing_responses, transcribe
        grid = stage("beats", digest, lambda: beat_analysis(working, song))
        if song.get("beat_edits"):
            edited = song["beat_edits"]
            grid = tempo(edited["beats"], edited["downbeats"], grid["duration"], edited["entrance"], "Reviewed grid")
        files = sep["files"]
        harmony_path = song.get("extra_stems", {}).get("harmonies")
        lead_path = None
        if harmony_path and not valid_wav(harmony_path, frames):
            raise ValueError("The supplied background-vocal stem does not match the song timeline.")
        if song.get("auto_harmonies", True):
            def harmonies():
                import uuid
                target = directory("Stems", song) / ("Harmony_" + uuid.uuid4().hex[:8])
                target.mkdir()
                command(SEPARATOR_PYTHON, "-I", ROOT / "vocal_split.py", files["vocals"], target, ROOT / "Models" / "UVR")
                pair = {role: str(next(target.glob(f"*_({label})_*.wav"), ""))
                        for role, label in (("backing", "Instrumental"), ("lead", "Vocals"))}
                if not harmony_valid(pair):
                    raise ValueError("Audio Separator did not create time-aligned vocal stems.")
                return pair

            def harmony_valid(pair):
                return all(valid_wav(path, frames) for path in pair.values())

            try:
                pair = stage("vocal_roles", files["vocals"], harmonies, harmony_valid)
                harmony_path = harmony_path or pair["backing"]
                lead_path = pair["lead"]
            except (OSError, RuntimeError, ValueError) as exc:
                print(f"Backing-vocal analysis unavailable: {exc}", flush=True)
                cached = steps.get("harmonies", {})
                if (not harmony_path and cached.get("key") == files["vocals"]
                        and valid_wav(cached["value"], frames)):
                    harmony_path = cached["value"]
        chords = stage("chords", ["cqt-v5", str(working), files, grid["beats"], song.get("key_override")],
                       lambda: chord_analysis(working, files, grid, key_override=song.get("key_override")))
        lyrics = stage("lyrics", ["whisper-v4", files["vocals"], song.get("language"), song.get("transcript")],
                       lambda: transcribe(files["vocals"], song, original=working))
        if song.get("transcript"):
            try:
                lyrics = stage("alignment", [steps["lyrics"]["key"], song["transcript"]],
                               lambda: align(song["transcript"], lyrics, grid["duration"]))
            except ValueError as exc:
                print(f"Lyric guide needs review: {exc}", flush=True)
                lyrics = {**lyrics, "warning": f"Lyric guide could not be aligned. Draft uses audio transcription. {exc}"}
        if song.get("lyric_edits"):
            lyrics = song["lyric_edits"]
        elif lead_path and harmony_path:
            try:
                lyrics = stage("backing_lyric_labels", [lyrics, lead_path, harmony_path],
                               lambda: mark_backing_responses(lyrics, lead_path, harmony_path))
            except (OSError, RuntimeError, ValueError) as exc:
                print(f"Backing-vocal labels unavailable: {exc}", flush=True)
        if song.get("chord_edits"):
            chords = song["chord_edits"]
        elif song.get("basic_chords", True):
            chords = basic_chords(chords, grid)
        if harmony_path:
            song["extra_stems"] = {**song.get("extra_stems", {}), "harmonies": harmony_path}
        config = {k: song.get(k) for k in ("mix", "count", "click_db", "extra_stems", "include_stems",
                                            "metronome", "layout", "stage_text", "stage_text_offset", "tune_cents",
                                            "ending_keep_full", "title", "artist", "version", "url")}
        config["tuning"] = tuning

        if song.get("ending_at") is not None:
            config["ending_at"] = song["ending_at"]
            config["ending_cue_version"] = 3
        if song.get("click_style"):
            config["click_style"] = song["click_style"]

        def package_valid(result):
            folder = Path(result["path"])
            try:
                verify_export(folder)
                return all((folder / name).is_file() for name in ("Quality Control.json", "Import in Stage Traxx.txt"))
            except (OSError, RuntimeError, ValueError, KeyError) as exc:
                print(f"Cached export needs rebuilding: {exc}", flush=True)
                return False

        export = stage("export", ["split-v5", files, grid, lyrics, chords, config],
                       lambda: export_package(song, working, files, grid, lyrics, chords), package_valid)
        checkpoint()
        ready = song.get("approved_export") == export["path"]
        patch(song_id, status="Failed" if export["errors"] else "Ready" if ready else "Needs review",
              current=None, error="; ".join(export["errors"]) or None, export=export["path"])
        return not export["errors"]
    except Cancelled:
        patch(song_id, status="Paused", current=None)
        return True
    except Exception as exc:
        patch(song_id, status="Failed", error=str(exc), current=None)
        traceback.print_exc()
        return False

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("song_id")
    parser.add_argument("--stop")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--refresh-text", action="store_true")
    args = parser.parse_args()
    raise SystemExit(0 if process(args.song_id, args.stop, args.prepare_only, args.refresh_text) else 1)
