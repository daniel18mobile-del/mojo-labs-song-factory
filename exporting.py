import os
from pathlib import Path
import shutil
import uuid
from datetime import datetime

import numpy as np
import soundfile as sf

from ending_cue import TAIL, render as render_ending_cue
from export_integrity import ORIGINAL_NAME, verify_export
from ipad_transfer import encode_mp3
from library import directory, write_json
from lyric_timing import sections
from rendering import click_checks, click_plan, click_samples, count_in_end, metrics, mix_audio, original_with_count_in, chart_seconds, shift_chart, stage_lyrics, stop_audio, tag, write_click
from separation import RATE, SILENT_STEM_DBFS
from split_layout import render_tracks, split_import
from tuning import apply_tuning

def export_package(song, working, stems, grid, lyrics, chords):
    source_frames = sf.info(working).frames
    ending = song.get("ending_at")
    keep_full = bool(song.get("ending_keep_full")) and ending is not None
    stop_frames = source_frames if ending is None else round(ending * RATE)
    if not 0 < stop_frames <= source_frames:
        raise ValueError("The selected ending is outside the source recording.")
    audio_frames = source_frames if (ending is None or keep_full) else stop_frames
    tail = 0 if (ending is None or keep_full) else TAIL
    duration = stop_frames / RATE
    if ending is not None:
        lyric_lines = [[{**word, "end": min(word["end"], duration)} for word in line if word["start"] < duration]
                       for line in lyrics["lines"] if line and line[0]["start"] < duration]
        lyrics = {**lyrics, "lines": lyric_lines}
        chords = {**chords, "changes": [chord for chord in chords["changes"] if chord["time"] < duration]}
    stems = {**stems, **song.get("extra_stems", {})}
    count = song["count"]
    split = song.get("layout", "split") == "split"
    use_click = split or ending is not None or not (song.get("metronome") and grid["steady"] and grid["meter"])
    lead, events = click_plan(grid, count, stop_frames) if use_click else (0, [])
    shift = lead / RATE
    output_frames = audio_frames + lead + tail
    tuning = song.get("steps", {}).get("tuning", {}).get("value", {})
    manual_tuning = song.get("tune_cents")
    cents = float(manual_tuning if manual_tuning is not None else (tuning.get("cents") or 0))
    parent = directory("StageTraxxExports", song)
    version = f'{datetime.now():%Y-%m-%d_%H-%M-%S}_{uuid.uuid4().hex[:8]}'
    draft = parent / (".building_" + version)
    draft.mkdir()
    tuning_dir = None
    try:
        if abs(cents) >= .5:
            tuning_dir = draft / ".tuning"
            tuning_dir.mkdir()
            stems = {name: str(apply_tuning(path, tuning_dir / f"{name}.wav", cents))
                     for name, path in stems.items()}
            tuned_working = apply_tuning(working, tuning_dir / "working.wav", cents)
        else:
            tuned_working = working
        mix, levels = mix_audio(stems, song["mix"], source_frames)
        mix = stop_audio(mix, audio_frames, tail)
        backing = draft / "01 Backing Stereo.wav"
        sf.write(backing, np.pad(mix, ((lead, 0), (0, 0))), RATE, subtype="PCM_24")
        checks = []
        if use_click:
            click = draft / "02 Drummer Click MONO.wav"
            write_click(click, events, output_frames, song["click_db"], song.get("click_style"))
            checks = click_checks(click, events)
            if sf.info(click).frames != output_frames:
                raise ValueError("Exported click differs from the backing duration.")
        if split:
            routing_warnings = render_tracks(draft, mix, click, lead, source_frames, stems,
                                            None if keep_full else stop_frames)
            review = draft / "Review Audio"
            review.mkdir()
            backing = backing.rename(review / backing.name)
            click.rename(review / click.name)
        else:
            routing_warnings = []
        if ending is not None:
            render_ending_cue(draft / "06 Ending Cue.wav", grid["beats"], stop_frames, lead, output_frames)
        section_map = sections(lyrics["lines"], duration)
        text = song.get("stage_text")
        if text is not None:
            text = shift_chart(text, song.get("stage_text_offset", shift), shift)
        chart_grid = grid
        if ending is not None:
            beats = [beat for beat in grid["beats"] if beat < duration]
            cue_at = beats[max(0, len(beats) - (grid.get("meter") or 4))] if beats else 0
            section_map = [(t, label) for t, label in section_map if label != "End"]
            section_map.extend([(cue_at, "Last bar"), (duration, "Stop")])
            section_map.sort()
            chart_grid = {**grid, "beats": beats, "downbeats": [t for t in grid["downbeats"] if t < duration],
                          "duration": duration}
        if text is None:
            text = stage_lyrics(lyrics["lines"], chords["changes"], chart_grid, section_map, shift,
                                repeat_chords=not chords["method"].endswith("(basic chart)"))
        elif ending is not None:
            cue_rows = []
            cue_added = False
            for row in text.splitlines():
                position = chart_seconds(row)
                if position is None:
                    cue_rows.append(row)
                    continue
                if not cue_added and position >= cue_at + shift:
                    cue_rows.append(tag(cue_at + shift) + "# Last bar")
                    cue_added = True
                if position < duration + shift:
                    cue_rows.append(row)
            if not cue_added:
                cue_rows.append(tag(cue_at + shift) + "# Last bar")
            cue_rows.append(tag(duration + shift) + "# Stop")
            text = "\n".join(cue_rows) + "\n"
        (draft / "Lyrics and Chords.txt").write_text(text, encoding="utf-8")
        if song.get("include_stems"):
            output = draft / "Optional Stems"
            output.mkdir()
            for name, path in stems.items():
                if song["mix"].get(name, {}).get("mute", name not in ("piano", "other")):
                    continue
                audio, _ = sf.read(path, dtype="float32", always_2d=True)
                if name == "harmonies" and 20 * np.log10(
                        max(float(np.sqrt(np.mean(audio ** 2))), 1e-12)) < SILENT_STEM_DBFS:
                    print("Background-vocal stem is effectively silent; skipped in Optional Stems.", flush=True)
                    continue
                sf.write(output / f"{name}.wav", np.pad(stop_audio(audio, frames, tail), ((lead, 0), (0, 0))), RATE, subtype="FLOAT")
        report = metrics(working, backing, stems, grid, lyrics, chords, output_frames, shift, checks)
        report["warnings"].extend(routing_warnings)
        if abs(cents) >= .5:
            report["warnings"].append(f"Tuning correction applied: {cents:+.1f} cents.")
        if ending is not None:
            report["warnings"].append(f"Definite stop at {tag(duration + shift)[1:-1]}. Audition the last bar.")
        if keep_full:
            report["warnings"].append(
                "Full performance track kept after the ending stop; the click and chart stop at the marked beat.")
        intro_events = [event for event in events if event[2] == "count-in"]
        cue_end = count_in_end(events)
        intro = click_samples(intro_events, cue_end, song["click_db"], song.get("click_style"))
        original_wav = (draft / ORIGINAL_NAME).with_suffix(".wav")
        original_with_count_in(tuned_working, original_wav, lead, intro, cue_end=cue_end)
        encode_mp3(original_wav, draft / ORIGINAL_NAME)
        original_wav.unlink()
        separation = song.get("steps", {}).get("separation", {}).get("value", {})
        if separation.get("fallback"):
            fallback = separation["fallback"]
            report["warnings"].append(
                f"Separation fell back from {fallback['from']} because of {fallback['reason']}.")
        if separation.get("silent_stems"):
            report["warnings"].append(
                "Separated stems are still silent: " + ", ".join(separation["silent_stems"]) + ".")
        for name, level in levels["stem_rms_dbfs"].items():
            if level < -65:
                report["warnings"].append(f"{name} is very quiet ({level} dBFS RMS).")
        if levels["peak_dbfs"] <= -65:
            report["errors"].append("Backing mix is effectively silent. Check mixer settings.")
        if not text.strip():
            report["errors"].append("Lyrics and chords export is empty.")
        meta = dict(title=song["title"], artist=song["artist"], version=song["version"],
                    source_url=song["url"], source_note=song.get("source_note"), input_file=song.get("input_name"),
                    original_audio=song["input_metadata"], key=chords["key"], bpm=grid["bpm"],
                    key_source=chords.get("key_source"), key_strength=chords.get("key_strength"),
                    key_override=song.get("key_override"),
                    time_signature=grid["signature"], duration_seconds=output_frames / RATE,
                    music_offset_seconds=shift, source_entrance_seconds=grid["entrance"],
                    metronome_beat_anchor_seconds=grid["beats"][0], count_in_beats=count, click_exported=use_click,
                    click_style=song.get("click_style") or "standard",
                    sections=[dict(seconds=round(t + shift, 3), label=label) for t, label in section_map],
                    separation_model=separation.get("model") or song["model"], separation_device=separation.get("device"),
                    layout="House LEFT / Click RIGHT" if split else "Stereo house + separate click",
                    mix=levels, review="Needs review", ending_at=ending, original_file=ORIGINAL_NAME,
                    original_offset_seconds=lead / RATE,
                    ending_keep_full=keep_full,
                    tuning_cents=round(cents, 1), tuning_detected=tuning.get("detected"),
                    tuning_source="manual" if manual_tuning is not None else "auto")
        write_json(draft / "Song Metadata.json", meta)
        write_json(draft / "Quality Control.json", report)
        write_json(draft / "Beat Map.json", {**chart_grid, "backing_offset_seconds": shift, "click_events": events})
        write_json(draft / "Chord Timeline.json", chords)
        write_json(draft / "Word Timing.json", lyrics)
        lines = [
            f'{song["artist"]} – {song["title"]}',
            "1. On Windows, use Export to Stage Traxx to copy the import files to the iPad transfer share.",
            "2. Create a song in Stage Traxx and enter the title and artist from Song Metadata.json.",
            "3. In Song Details > Audio, import 01 Backing Stereo.wav.",
            "4. In Lyrics > More Options > Import Lyrics, select Lyrics and Chords.txt. Enable time-coded scrolling.",
            "5. Confirm the suggested key, tempo and time signature by ear and enter them in Details.",
        ]
        if use_click:
            lines += [
                "6. Import 02 Drummer Click MONO.wav as a second track. Route its mono bus only to hardware output 3.",
                "Route Backing Stereo to a stereo bus on outputs 1 and 2. Keep the Stage Traxx metronome off.",
            ]
        else:
            lines += [
                f'6. Set the Stage Traxx metronome to {grid["bpm"]} BPM and use its click bus on output 3.',
                f'On supported versions set the beat anchor near {grid["beats"][0]:.3f}s and a {count}-beat count-in.',
                "Route Backing Stereo to outputs 1 and 2. Confirm the fixed click remains aligned to the ending.",
            ]
        lines += [
            "7. Check start, middle and end with the drummer. Solo click with the PA on and verify silence in the PA.",
            "8. Review the mix, lyrics and chords. Add the reviewed song to the New Year's Eve playlist.",
            "9. On the iPad, open the transfer share from Files and import into Stage Traxx.",
            "10. Recheck output assignments on the iPad. Host a Network Session and join from the other iPads on the same Wi-Fi.",
            "Documentation: https://stagetraxx.com/docs/v4/",
        ]
        if split:
            lines = [lines[0], *split_import()]
        else:
            lines[-1:-1] = ["Route 06 Ending Cue only to the drummer when present.",
                            "Leave Original with Count-in out of the live tracks."]
        (draft / "Import in Stage Traxx.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        if tuning_dir is not None:
            shutil.rmtree(tuning_dir, ignore_errors=True)
        verify_export(draft, create=True)
        final = parent / version
        os.rename(draft, final)
    except BaseException:
        shutil.rmtree(draft, ignore_errors=True)
        raise
    return dict(path=str(final), errors=report["errors"])
