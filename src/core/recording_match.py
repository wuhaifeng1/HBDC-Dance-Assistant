"""Compare the local recording with a small, read-only fingerprint library.

This describes the relation to the reference audio. It supplies neither
lyrics nor a clock for online lyrics belonging to a different release.
"""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
from statistics import median
import unicodedata

import numpy as np

from library_match import _decode, _locate, _FRAMES, _POPCOUNT


_PATH = Path(__file__).with_name('library.json')
_STEP = .032


def _titles(value):
    if not isinstance(value, str):
        return set()
    value = unicodedata.normalize('NFKC', value).casefold()
    # Keep both the full name and the spelling without parenthesized aliases.
    plain = re.sub(r'\([^()]*\)', '', value)
    return {''.join(c for c in s if c.isalnum()) for s in (value, plain)} - {''}


def _track(record):
    duration = record.get('duration')
    if not isinstance(duration, (float, int)) or not 0 < duration < 3600:
        return
    x = _decode(record.get('fp'))
    # The spectrum discards the final partial 128 ms analysis window.
    if x is not None and abs(len(x)*_STEP - duration) < .16:
        return x


@lru_cache(maxsize=1)
def _library():
    try:
        if _PATH.stat().st_size > 8_000_000:
            return ()
        items = json.loads(_PATH.read_text('utf8'))
    except (OSError, ValueError, RecursionError):
        return ()
    if not isinstance(items, list):
        return ()
    out = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get('singer'), str):
            continue
        titles = _titles(item.get('title'))
        reference = _track(item)
        if titles and reference is not None:
            out.append((titles, item, reference))
    return tuple(out)


def _unique(reference, probe):
    """A repeated chorus with two similarly good offsets cannot cast a vote."""
    if (len(np.unique(probe.view('<u4'))) < min(56, len(probe)*.8) or
            _POPCOUNT[probe[1:] ^ probe[:-1]].mean() < 1.25):
        return
    best = _locate(reference, probe)
    if not best or best[0] > .23:
        return
    error, pos = best
    for other in (reference[:pos+len(probe)-5], reference[pos+5:]):
        runner_up = _locate(other, probe)
        if runner_up and runner_up[0] <= error + .04:
            return
    return pos


def _splice(x, reference, left, right, lo, hi):
    """Fit one forward jump to the frames between consecutive anchor centres."""
    if hi <= lo or hi-lo > 4*_FRAMES or lo+left < 0 or hi+right > len(reference):
        return
    def error(delta):
        return _POPCOUNT[x[lo:hi] ^ reference[lo+delta:hi+delta]].sum(axis=1, dtype=int)
    before, after = error(left), error(right)
    split = int(np.argmin(np.cumsum(before-after))) + 1
    # Neither the leading nor trailing match may rest on the transition alone.
    if (min(split, hi-lo-split) < 24 or
            (after-before)[:split].mean() < 32*.06 or
            (before-after)[split:].mean() < 32*.06):
        return
    return lo+split


def _short_edge(x, reference, start, last, delta):
    # A four-second anchor can straddle the splice. Independently require
    # two non-overlapping, unambiguous 1.664 s observations INSIDE the edge.
    width = 52
    if last-start < 2*width:
        return False
    for at in (start, last-width):
        pos = _unique(reference, x[at:at+width])
        if pos is None or abs(pos-at-delta) > 1:
            return False
    return True


def _segments(x, duration, reference, length):
    # Non-overlapping observations, including the first and last 4.096 s.
    count = min(64, len(x)//_FRAMES)
    if count < 3 or duration > length + .3:
        return
    runs = []
    total = 0
    for start in np.linspace(0, len(x)-_FRAMES, count, dtype=int):
        start = int(start)
        match = _unique(reference, x[start:start+_FRAMES])
        if match is None:
            continue
        delta = match - start
        if not runs or abs(delta-runs[-1][0][1]) > 2:
            # Only a forward jump of at least one second is a credible cut.
            # Reordering, loops and a gradual speed change need other evidence.
            if runs and (delta-runs[-1][-1][1])*_STEP < 1:
                return
            runs.append([])
        runs[-1].append((start, delta))
        total += 1
    if (total < .80*count or any(len(run) < 3 for run in runs[1:-1])
            or runs[0][0][0] != 0 or runs[-1][-1][0]+_FRAMES != len(x)):
        return
    if any(len(run) < 3 for run in runs):
        if total < 12 or max(map(len,runs)) < 6:
            return
    deltas = [round(median(offset for _, offset in run)) for run in runs]
    bounds = [0]
    for j in range(1, len(runs)):
        edge = _splice(x, reference, deltas[j-1], deltas[j],
                       runs[j-1][-1][0]+_FRAMES//2, runs[j][0][0]+_FRAMES//2)
        if edge is None:
            return
        bounds.append(edge)
    bounds.append(len(x))
    segments = []
    for group, delta, begin, last in zip(runs, deltas, bounds, bounds[1:]):
        # Check the intervening audio as well, including regions with repeated
        # lyrics. Never extrapolate a match across an uncertain edit boundary.
        if begin+delta < 0 or last+delta > len(reference):
            return
        if len(group) < 3 and not _short_edge(x, reference, begin, last, delta):
            return
        errors = _POPCOUNT[x[begin:last] ^ reference[begin+delta:last+delta]]
        # Include the last partial block. Reject an unrecognised insert
        # rather than stretching the neighbouring matches across it.
        width = 32 if len(runs)>1 else _FRAMES
        cost = np.r_[0, errors.sum(axis=1, dtype=int).cumsum()]
        if (cost[width:]-cost[:-width]).max() > width*32*.26:
            return
        shift = delta*_STEP
        # Frames cover 128 ms. A switch lies halfway between frame centres.
        dst = (begin+1.5)*_STEP if begin else 0.
        stop = min(duration if last == len(x) else (last+1.5)*_STEP, length-shift)
        segments.append(dict(src=round(dst+shift, 3), end=round(stop+shift, 3),
                             dst=round(dst, 3), stop=round(stop, 3), anchors=len(group),
                             beat=False, scale=1., offset=round(-shift, 3) or 0.))
    return segments


def identify(info, a):
    """Return a conservative local recording comparison or None."""
    if not isinstance(info, dict) or not isinstance(a, dict):
        return
    titles = _titles(info.get('title'))
    for alt in info.get('alternates') or ():
        titles.update(_titles(alt))
    if not titles:
        return
    x = _track(a)
    if x is None:
        return
    answer = None
    for names, item, reference in _library():
        if not titles.intersection(names):
            continue
        length = item['duration']
        segments = _segments(x, a['duration'], reference, length)
        if not segments:
            continue
        if answer is not None:
            return  # Multiple matching references make the original uncertain.
        if len(segments) > 1 or length-a['duration'] >= 1:
            mode = 'cut'
            note = '与本地参考录音的部分片段对应，可能有截短或删段。'
        elif abs(length-a['duration']) <= .3 and segments[0]['src'] <= .3:
            mode = 'direct'
            note = '与本地参考录音的首尾和中段按同一时间轴对应。'
        else:
            return
        n = sum(s['anchors'] for s in segments)
        reason = f'本地录音指纹有 {n} 处约 4 秒的片段吻合。'+note
        answer = dict(mode=mode, segments=segments, reason=reason, restored=0,
                      title=item['title'], singer=item['singer'])
        if mode == 'cut':
            answer['referenceKey'] = hashlib.sha256(reference.tobytes()).hexdigest()
    return answer
