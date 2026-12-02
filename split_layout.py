from pathlib import Path

import numpy as np
import soundfile as sf

from separation import RATE, SILENT_STEM_DBFS

MAIN = "01 Main - House LEFT - Click RIGHT.wav"

def level_dbfs(audio):
    return 20 * np.log10(max(float(np.sqrt(np.mean(audio ** 2))), 1e-12))

def render_tracks(draft, mix, click, lead, source_frames, stems, stop_frames=None):
    from rendering import stop_audio

    frames = len(mix)
    cut = frames if stop_frames is None else stop_frames
    house = np.pad(np.mean(mix, axis=1), (lead, 0))
    right, rate = sf.read(click, dtype="float32")
    if rate != RATE or right.ndim != 1 or len(right) != len(house):
        raise ValueError("The split channels have different timelines.")
    sf.write(draft / MAIN, np.column_stack([house, right]), RATE, subtype="PCM_24")
    with sf.SoundFile(draft / MAIN) as main:
        start = 0
        for block in main.blocks(blocksize=65536, dtype="float32", always_2d=True):
            end = start + len(block)
            if (not np.array_equal(block[:, 1], right[start:end])
                    or np.max(np.abs(block[:, 0] - house[start:end])) > 2e-7):
                raise ValueError("The rendered Main file does not match its house and click channels.")
            start = end
    warnings = []
    stereo_power = float(np.mean(mix**2))
    if stereo_power > 1e-10 and float(np.mean(house[lead:]**2)) < stereo_power * .25:
        warnings.append("Summing the backing to the left house channel reduced its level by more than 6 dB. Check stereo phase and mixer settings.")
    names = [
        ("drums", "02 Drums.wav"),
        ("bass", "03 Bass.wav"),
        ("second_guitar", "04 Second Guitar.wav"),
        ("harmonies", "05 Background Vocals - Review.wav"),
    ]
    for stem, name in names:
        path = stems.get(stem)
        if not path and stem == "second_guitar":
            path = stems.get("guitar")
            name = "04 Guitar Group - Second Guitar Review.wav"
            warnings.append("Guitar file contains the separated guitar group. Supply a dedicated second-guitar stem for independent control.")
        elif not path and stem == "harmonies":
            warnings.append("Background vocals are unavailable. Add a time-aligned harmony stem or run the optional vocal split.")
        if not path:
            continue
        audio, rate = sf.read(path, dtype="float32", always_2d=True)
        if rate != RATE or len(audio) != source_frames or not np.isfinite(audio).all():
            raise ValueError(f"{stem} is incompatible with the main track.")
        if stem == "harmonies":
            if level_dbfs(audio) < SILENT_STEM_DBFS:
                print("Background-vocal stem is effectively silent; not exported.", flush=True)
                continue
            warnings.append("Check the background-vocal stem for lead-vocal bleed before enabling it.")
        peak = float(np.abs(audio).max())
        if peak > .95:
            audio *= .95 / peak
        sf.write(draft / name, np.pad(stop_audio(audio, cut, frames - cut), ((lead, 0), (0, 0))), RATE, subtype="PCM_24")
    return warnings

def split_import():
    return [
        "1. On Windows, use Export to Stage Traxx. Open the transfer folder from Files on the iPad.",
        "2. Create the song in Stage Traxx. Import the numbered WAVs in Song Details > Audio.",
        "3. Route the Main track to a stereo output pair with centered pan and no stereo-to-mono processing.",
        "   Send the LEFT hardware channel to front of house and the RIGHT channel only to the drummer.",
        "4. Keep Drums, Bass and Guitar muted until needed. Review and route Background Vocals to house if wanted.",
        "   Route extra stems to a house-only bus or mixer input. Keep them out of the Main track's right channel.",
        "   Route 06 Ending Cue only to the drummer. Leave Original with Count-in out of the live tracks.",
        "5. Turn off the Stage Traxx metronome. Import Lyrics and Chords.txt from the song's Lyrics editor.",
        "6. Confirm key, tempo, meter and scroll. Verify that Main left has music and Main right has click only.",
        "   Confirm at the start, middle and end that the click stays in time and never reaches the PA.",
        "7. Add the reviewed song to the New Year's Eve playlist. Verify routing on the performance iPad before rehearsing.",
        "8. Host a Network Session and join from the other iPads on the same Wi-Fi.",
        "Documentation: https://stagetraxx.com/docs/v4/",
    ]
