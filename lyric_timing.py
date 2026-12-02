import re
from collections import Counter
from difflib import SequenceMatcher

from library import ROOT
from separation import torch_device

def transcript_quality(result):
    words = [word for segment in result["segments"] for word in segment.get("words", [])
             if word["word"].strip()]
    if not words:
        return 0.0, True
    repeats = run = 0
    previous = None
    for word in words:
        token = normal(word["word"])
        run = run + 1 if token and token == previous else 1
        if run > 8:
            repeats += 1
        previous = token
    instant = sum(1 for word in words if word["end"] - word["start"] < .045)
    mean = sum(float(word["probability"]) for word in words) / len(words)
    penalty = (instant + 2 * repeats) / len(words)
    return mean - penalty, mean < .50 or penalty > .12

def transcribe(path, song, original=None):
    import torch
    import whisper

    torch.set_num_threads(min(8, torch.get_num_threads()))
    device = torch_device(song.get("device"), 3)
    options = dict(word_timestamps=True, condition_on_previous_text=False,
                   language=song.get("language") or None, verbose=None, temperature=0.0, beam_size=5)
    model_name = song.get("whisper_model") or ("turbo" if device == "cuda" and torch_device("auto", 7) == "cuda" else "small")
    print(f"Whisper {model_name} on {device}", flush=True)
    try:
        model = whisper.load_model(model_name, device=device, download_root=str(ROOT / "Models" / "whisper"))
        result = model.transcribe(str(path), fp16=device == "cuda", **options)
    except RuntimeError:
        if device != "cuda":
            raise
        if "model" in locals():
            del model
        torch.cuda.empty_cache()
        model = whisper.load_model("small", device="cpu", download_root=str(ROOT / "Models" / "whisper"))
        result = model.transcribe(str(path), fp16=False, **options)
        device, model_name = "cpu", "small"
    label = "isolated vocals"
    score, suspect = transcript_quality(result)
    if suspect and original:
        print("Draft has low confidence or repeated text; comparing the original mix.", flush=True)
        try:
            alternate = model.transcribe(str(original), fp16=device == "cuda", **options)
            other_score, _ = transcript_quality(alternate)
            if other_score > score + .04 and any(s.get("words") for s in alternate["segments"]):
                result, label = alternate, "original mix"
        except (RuntimeError, OSError) as exc:
            print(f"Could not compare the original mix: {exc}", flush=True)
    _, suspect = transcript_quality(result)
    recovered = recover_gaps(model, whisper, path, original, result, device, prompt=None)
    lines = []
    for segment in result["segments"]:
        group = []
        for word in segment.get("words", []):
            if word["word"].strip() and word["end"] > word["start"]:
                group.append(dict(text=word["word"].strip(), start=round(word["start"], 3),
                                  end=round(word["end"], 3), confidence=round(word["probability"], 2)))
            if len(group) >= 9 or (len(group) >= 4 and group[-1]["text"].endswith((".", "?", "!"))):
                lines.append(group)
                group = []
        if group:
            lines.append(group)
    lines.extend(recovered)
    lines.sort(key=lambda line: line[0]["start"])
    lines, retried = retry_low_confidence(model, whisper, path, original, lines,
                                          None, device, result["language"])
    return dict(lines=lines, language=result["language"], method=f"Whisper {model_name} word alignment ({label})",
                recovered_passages=len(recovered), low_confidence_retries=retried,
                warning="The lyric draft has low confidence or repeated text. Check it against the recording." if suspect else None)

def recover_gaps(model, whisper, vocals, original, result, device, prompt=None):
    from review_flags import vocal_gaps

    words = [word for segment in result["segments"] for word in segment.get("words", [])]
    gaps = vocal_gaps(words, vocals)
    if not gaps:
        return []
    recovered = []
    reference = []
    for segment in result["segments"]:
        group = [word for word in segment.get("words", []) if word["word"].strip()]
        if len(group) >= 4 and sum(word["probability"] for word in group) / len(group) >= .72:
            reference.append(group)
    try:
        sources = [whisper.load_audio(str(vocals))]
        if original:
            sources.append(whisper.load_audio(str(original)))
        sample_rate = whisper.audio.SAMPLE_RATE
        for start, end in sorted(gaps, key=lambda pair: pair[1] - pair[0], reverse=True)[:6]:
            stop = min(end, start + 15)
            drafts = []
            for source in sources:
                clip = source[round(start * sample_rate):round(stop * sample_rate)]
                if not clip.size:
                    continue
                retry = model.transcribe(clip, language=result.get("language"), temperature=0.0,
                                         word_timestamps=True, condition_on_previous_text=False,
                                         fp16=device == "cuda", verbose=None, beam_size=5,
                                         **({"initial_prompt": prompt} if prompt else {}))
                score, suspect = transcript_quality(retry)
                if not suspect and score >= .60:
                    drafts.append((score, retry))
            if not drafts:
                continue
            _, best = max(drafts, key=lambda item: item[0])
            for segment in best["segments"]:
                group = [word for word in segment.get("words", []) if word["word"].strip()
                         and 0 <= word["start"] < word["end"] <= stop - start]
                if len(group) < 3:
                    continue
                tokens = [normal(word["word"]) for word in group]
                # Reuse wording only when the timed retry closely matches a confident phrase.
                for phrase in reference:
                    known = [normal(word["word"]) for word in phrase]
                    if len(tokens) == len(known) and SequenceMatcher(None, tokens, known).ratio() >= .8:
                        group = [{**word, "word": match["word"]} for word, match in zip(group, phrase)]
                        break
                recovered.append([dict(text=word["word"].strip(), start=round(start + word["start"], 3),
                                       end=round(start + word["end"], 3), confidence=min(.49, word["probability"]))
                                  for word in group])
    except (RuntimeError, OSError, ValueError) as exc:
        print(f"Could not retry lyric gaps: {exc}", flush=True)
    return recovered


def retry_low_confidence(model, whisper, vocals, original, lines, prompt, device, language=None, limit=4):
    def mean_confidence(line):
        return sum(word["confidence"] for word in line) / len(line)

    candidates = sorted(
        (index for index, line in enumerate(lines) if len(line) >= 2 and mean_confidence(line) < .55),
        key=lambda index: mean_confidence(lines[index]))[:limit]
    if not candidates:
        return lines, 0
    try:
        sources = [whisper.load_audio(str(vocals))]
        if original:
            sources.append(whisper.load_audio(str(original)))
    except (RuntimeError, OSError, ValueError) as exc:
        print(f"Could not retry low-confidence lyrics: {exc}", flush=True)
        return lines, 0

    sample_rate = whisper.audio.SAMPLE_RATE
    improved = 0
    for index in candidates:
        line = lines[index]
        if not line:
            continue
        old = mean_confidence(line)
        if old >= .55:
            continue
        start = max(0.0, line[0]["start"] - .25)
        stop = line[-1]["end"] + .25
        drafts = []
        for source in sources:
            clip = source[round(start * sample_rate):round(stop * sample_rate)]
            if not clip.size:
                continue
            try:
                retry = model.transcribe(
                    clip, language=language, temperature=0.0, word_timestamps=True,
                    condition_on_previous_text=False, fp16=device == "cuda",
                    verbose=None, beam_size=5,
                    **({"initial_prompt": prompt} if prompt else {}))
            except (RuntimeError, OSError, ValueError):
                continue
            score, suspect = transcript_quality(retry)
            if suspect or score < .55:
                continue
            words = []
            for segment in retry["segments"]:
                for word in segment.get("words", []):
                    if not word["word"].strip() or word["end"] <= word["start"]:
                        continue
                    word_start = min(stop, max(start, start + word["start"]))
                    word_end = min(stop, max(word_start, start + word["end"]))
                    if word_end > word_start:
                        words.append(dict(text=word["word"].strip(), start=round(word_start, 3),
                                          end=round(word_end, 3), confidence=round(word["probability"], 2)))
            if words:
                drafts.append((sum(word["confidence"] for word in words) / len(words), words))
        if drafts:
            best_score, best_words = max(drafts, key=lambda item: item[0])
            if best_score > old + .05:
                lines[index] = best_words
                improved += 1
    return lines, improved


def mark_backing_responses(lyrics, lead_path, backing_path):
    """Mark short repeated responses when the separated vocals support the label."""
    import numpy as np
    import soundfile as sf

    lines = lyrics["lines"]
    phrases = [tuple(normal(word["text"]) for word in line) for line in lines]
    repeated = Counter(phrases)
    marked = []
    with sf.SoundFile(lead_path) as lead, sf.SoundFile(backing_path) as backing:
        if lead.samplerate != backing.samplerate or lead.frames != backing.frames:
            return lyrics
        rate = lead.samplerate
        for line, phrase in zip(lines, phrases):
            if not 2 <= len(phrase) <= 6 or repeated[phrase] < 2:
                marked.append(line)
                continue
            text_start, text_end = line[0]["text"], line[-1]["text"]
            if text_start.startswith("(") or text_end.endswith(")"):
                marked.append(line)
                continue
            start = min(lead.frames, max(0, round(line[0]["start"] * rate)))
            end = min(lead.frames, round(line[-1]["end"] * rate))
            if end - start < rate * .3:
                marked.append(line)
                continue
            blocksize = rate // 10
            powers = []
            for track in (lead, backing):
                track.seek(start)
                audio = track.read(end - start, dtype="float32", always_2d=True)
                blocks = len(audio) // blocksize
                audio = audio[:blocks * blocksize].reshape(blocks, blocksize, track.channels)
                powers.append(np.mean(audio ** 2, axis=(1, 2)))
            lead_power, backing_power = powers
            audible = np.maximum(lead_power, backing_power) >= .003 ** 2
            dominant = (backing_power >= .003 ** 2) & (backing_power >= 4 * lead_power)
            if np.count_nonzero(dominant) >= max(3, .8 * np.count_nonzero(audible)):
                line = [dict(word) for word in line]
                line[0]["text"] = "(" + line[0]["text"]
                line[-1]["text"] += ")"
            marked.append(line)
    return {**lyrics, "lines": marked}


def normal(text):
    return re.sub(r"[^\w]", "", text.casefold())

def align(text, source, duration):
    expected = [line.split() for line in text.splitlines() if line.strip() and not line.lstrip().startswith(("#", "{", "["))]
    known = [word for line in source["lines"] for word in line]
    tokens = [word for line in expected for word in line]
    if not tokens or not known:
        raise ValueError("Alignment requires a plain text transcript and audible transcribed words.")
    seq = SequenceMatcher(None, [normal(w) for w in tokens], [normal(w["text"]) for w in known], autojunk=False)
    match = {i + k: known[j + k] for i, j, n in seq.get_matching_blocks() for k in range(n)}
    if len(match) / len(tokens) < .20:
        raise ValueError("The supplied transcript does not match enough sung words to align reliably.")
    import numpy as np
    anchors = sorted(match)
    starts = [match[i]["start"] for i in anchors]
    boundaries = np.interp(range(len(tokens)), [-1] + anchors + [len(tokens)],
                           [max(0, starts[0] - .25 * (anchors[0] + 1))] + starts +
                           [min(duration, known[-1]["end"] + .25 * (len(tokens) - anchors[-1]))])
    index, aligned = 0, []
    for line in expected:
        group = []
        for word in line:
            start = round(float(boundaries[index]), 3)
            end = round(float(boundaries[index + 1]), 3) if index + 1 < len(tokens) else min(duration, start + .4)
            group.append(dict(text=word, start=start, end=match.get(index, {}).get("end", end),
                              confidence=match.get(index, {}).get("confidence", 0)))
            index += 1
        aligned.append(group)
    return dict(lines=aligned, language=source["language"], method="Transcript matched to Whisper word anchors",
                match_fraction=round(len(match) / len(tokens), 3))

def sections(lines, duration):
    if not lines:
        return [[0, "Instrumental"], [duration, "End"]]
    texts = [" ".join(normal(word["text"]) for word in line) for line in lines]
    counts = Counter(text for text in texts if len(text.split()) >= 5)
    result = [[0, "Intro"]] if lines[0][0]["start"] > .7 else []
    last_end, previous = 0, None
    for i, line in enumerate(lines):
        start = line[0]["start"]
        if i and start - last_end > 4:
            result.append([last_end + .25, "Instrumental"])
            previous = None
        label = "Repeated refrain (candidate)" if counts[texts[i]] >= 2 else "Vocal"
        if previous != label and (previous is None or label.startswith("Repeated")):
            result.append([start, label])
        previous, last_end = label, line[-1]["end"]
    if duration - last_end > 2:
        result.append([last_end + .25, "Outro"])
    return result + [[duration, "End"]]
