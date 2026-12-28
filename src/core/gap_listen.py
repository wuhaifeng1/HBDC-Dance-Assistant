"""Recheck holes inside the local vocal guide. Return evidence, never display text."""
import math
import os
import re


_STAMP = re.compile(r'[<\[](\d+):([0-5]?\d(?:\.\d+)?)[>\]]')


def _times(line):
    return [int(m) * 6000 + round(float(s) * 100) for m, s in _STAMP.findall(line)]


def _holes(guide, seconds):
    # Integer centiseconds match transcribe.lyrics, including minute boundaries.
    end = 0
    for line in guide.splitlines():
        tags = _times(line)
        if (len(tags) < 2 or tags[-1] <= tags[0] or tags[-1] > seconds * 100 + 1
                or any(a > b for a, b in zip(tags, tags[1:]))):
            continue
        if end and tags[0] - end >= 340:
            yield end, tags[0]
        end = max(end, tags[-1])


def _windows(left, right):
    # Anchor at the next known phrase. Keep every clip below the ASR's own
    # 15-second split, with a second of overlap for words on a boundary.
    a, b = left // 100, (right + 99) // 100
    spans = []
    while b - a > 13:
        spans.append((b - 10, b))
        b -= 9
    return [(a, b), *reversed(spans)]


def _merge_touching(lines):
    # combine_vocals would drop the second half of a continuous phrase split
    # by the ASR's word count limit. Join it without moving any word starts.
    out = []
    last = -100
    for line in lines:
        tags = _times(line)
        if not tags:
            continue
        if out and tags[0] - last < 10:
            out[-1] = out[-1][:out[-1].rfind('<')] + line.split(']', 1)[1]
        else:
            out.append(line)
        last = tags[-1]
    return out


def listen_gaps(path, language, guide, seconds):
    """Return only extra timed ASR lines to combine with the unchanged guide.

    Leave intros and outros alone. A caller must still check the combined
    transcript against the candidate lyrics before accepting any correction.
    """
    if not guide or language not in ('zh', 'en', 'ja', 'ko', 'auto'):
        return ''
    if not seconds or not math.isfinite(seconds) or seconds <= 0:
        return ''
    gaps = list(_holes(guide, seconds))
    if not gaps:
        return ''

    from pathlib import Path
    import audio_engine
    import transcribe as speech

    audio = speech.read_audio(Path(path))
    rate = speech.RATE
    threads = max(1, min(6, int(os.getenv('DANCE_ASR_THREADS', '2'))))
    result = []
    with audio_engine._MODEL_LOCK:
        rec = speech.recognizer(language, threads)

        def decode(a, b):
            # Extra context helps recognition but must not replace existing cues.
            offset = max(0, a * 100 - 75)
            clip = audio[offset * rate // 100:(b * 100 + 68) * rate // 100]
            return [(t + offset, word) for t, word in speech.transcribe(rec, clip)]

        for left, right in gaps:
            spans = _windows(left, right)
            words = []
            for a, b in spans:
                low = max(left + 11, words[-1][0] + 8 if words else 0)
                found = [(t, w) for t, w in decode(a, b) if low <= t < right - 13]
                words.extend(found)
            lines = speech.lyrics(words, (right - 12) / 100)
            if not lines and len(spans) == 1:
                # Empty or filtered-out tokens can mean a failed decode. Shift
                # context once, retaining the same valid output interval.
                a, b = spans[0]
                words = [(t, w) for t, w in decode(a + 1, b + 1)
                         if left + 11 <= t < right - 13]
                lines = speech.lyrics(words, (right - 12) / 100)
            result.extend(_merge_touching(lines))
    return '\n'.join(result)
