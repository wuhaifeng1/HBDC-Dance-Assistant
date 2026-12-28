"""Project an edition to the recording for *search* only, never for playback.

Use unprompted words for independent support. A previous automatic match
can refine the timing estimate, but cannot validate the edition by itself.
Only the caller's separate, local audio checks can accept any new words.
"""
from collections import defaultdict
from math import isfinite
from statistics import median

from ctc_clock import cues
from full_gaps import _key
from online import _han


def _clock(rows):
    words = [(w['start'], _han(_key(w['text'])).replace('妳', '你'))
             for row in rows for w in row['words']]
    if not 9 <= len(words) <= 5500 or any(not isfinite(t) for t, _ in words):
        return {}
    index = defaultdict(list)
    for i in range(len(words)-2):
        a, b, c = words[i:i+3]
        if (not 0 < b[0]-a[0] <= 3.3 or not 0 < c[0]-b[0] <= 3.3
                or not a[1] or not b[1] or not c[1] or a[1] == b[1] == c[1]):
            continue
        index[a[1], b[1], c[1]].append(a[0])
    return index


def _pairs(source, target, repeats=False):
    # A repeated hook can corroborate the clock at an expected location.
    # A hook on its own cannot vote on the initial offset or the rate.
    available = []
    for phrase, times in source.items():
        found = target.get(phrase)
        if not found or len(found) > 16:
            continue
        unique = len(times) == len(found) == 1
        if unique or repeats:
            available.extend((x, found, unique) for x in times)
    keep = []
    for x, found, unique in sorted(available):
        if not keep or x-keep[-1][0] >= .8:
            keep.append((x, found, unique))
    return keep


def _fit_rate(points):
    if len(points) < 3:
        return None
    # Bound pair count even for unusually dense rap.
    points = points[::max(1, len(points)//90)]
    slopes = [(v-y)/(u-x) for i, (x, y) in enumerate(points)
              for u, v in points[i+1:] if u-x >= 12 and .78 <= (v-y)/(u-x) <= 1.26]
    if len(slopes) < 3:
        return None
    rate = median(slopes)
    return 1. if abs(rate-1) <= .006 else rate


def _candidates(train, recovery):
    rates = {1.}
    previous = recovery.get('timeline') or {}
    prior = previous.get('scale') if isinstance(previous, dict) else None
    if isinstance(prior, (int, float)) and .78 <= prior <= 1.26:
        rates.add(prior)
    for group in train:
        rate = _fit_rate(group)
        if rate:
            rates.add(rate)
    clocks = {(1., 0.)}
    shift = recovery.get('partialOffset')
    if isinstance(shift, (int, float)) and isfinite(shift):
        clocks.add((1., shift))
    for group in train:
        if len(group) < 3:
            continue
        for rate in rates:
            shift = median(y-rate*x for x, y in group)
            if abs(shift) < .18 and rate == 1.:
                continue
            clocks.add((rate, shift))
    return sorted(clocks)


def _aligned(probes, rate, shift, limit):
    # Repeated phrases must still have one local occurrence, in order, and
    # the same occurrence of a chorus cannot explain two reference phrases.
    last = -1.
    result = []
    for x, ys, _ in probes:
        at = rate*x + shift
        hits = [y for y in ys if abs(y-at) <= limit]
        if len(hits) == 1 and hits[0] > last:
            last = hits[0]
            result.append((x, last))
    return result


def _estimate(voice, guide, checks, recovery):
    if len(voice) < 5 or len(checks) < 6:
        return None
    # Hold every third observation out of both fits and model selection.
    # Guard its neighbourhood in the automatic word guide as well.
    reserved = {x for x, _, _ in voice[1::3]}
    def training(data):
        return [(x, ys, flag) for x, ys, flag in data if all(abs(x-u) > .75 for u in reserved)]
    speech, display, sequence = map(training, (voice, guide, checks))
    train = [[(x, ys[0]) for x, ys, _ in data] for data in (speech, display)]
    best = None
    for rate, shift in _candidates(train, recovery):
        heard = _aligned(speech, rate, shift, .73)
        if len(heard) < max(3, .60*len(speech)):
            continue
        ordered = _aligned(sequence, rate, shift, .85)
        if len(ordered) < max(3, .50*len(sequence)):
            continue
        error = median(abs(y-x*rate-shift) for x,y in ordered)
        score = (len(ordered)+len(heard), -error, (rate, shift) == (1., 0.))
        if best is None or score > best[0]:
            best = score, rate, shift
    if not best:
        return None
    _, rate, shift = best
    heard = _aligned(voice, rate, shift, .73)
    held = sum(x in reserved for x, _ in heard)
    ordered = _aligned(checks, rate, shift, .85)
    unique = _aligned(guide, rate, shift, .85)
    if (len(heard) < max(4, .64*len(voice)) or held < max(2, .55*len(reserved))
            or heard[-1][0]-heard[0][0] < 13
            or len(ordered) < max(6, .55*len(checks)) or len(unique) < .55*len(guide)
            or ordered[-1][0]-ordered[0][0] < 16):
        return None
    original = _aligned(checks, 1., 0., .85)
    initial = _aligned(voice, 1., 0., .73)
    changed = rate != 1. or shift != 0.
    # Reject weaker fits. Do not lose previously stable parts of the recording.
    if changed:
        old = {x for x,_ in original}
        now = {x for x,_ in ordered}
        if (len(now) < len(old)+max(3, .08*len(checks))
                or len(old-now) > max(2, .12*len(old))
                or len(heard) < len(initial)):
            if len(initial) >= .72*len(voice) and len(original) >= .75*len(checks):
                return 1., 0., initial, original
            return None
    return rate, shift, heard, ordered


def _seams(voice):
    """Find persistent jumps, not an isolated mistranscribed word."""
    if len(voice) < 10:
        return []
    points = [(x, ys[0]) for x, ys, _ in voice]
    # Estimate drift from short, within-section baselines only.
    slopes = [(v-y)/(u-x) for j,(x,y) in enumerate(points)
              for u,v in points[j+1:j+15] if 6 <= u-x <= 32 and .78 <= (v-y)/(u-x) <= 1.26]
    rate = median(slopes) if slopes else 1.
    delta = [y-rate*x for x,y in points]
    candidates = []
    for i in range(5,len(points)-4):
        left, right = delta[i-4:i], delta[i:i+4]
        a,b = median(left), median(right)
        if (abs(a-b) < 1.65 or abs(left[-1]-a) > .75 or abs(right[0]-b) > .75
                or sum(abs(d-a) < .75 for d in left) < 3
                or sum(abs(d-b) < .75 for d in right) < 3):
            continue
        candidates.append((abs(a-b), i))
    breaks = []
    for _, i in sorted(candidates, reverse=True):
        if all(abs(k-i) >= 5 for k in breaks):
            breaks.append(i)
            if len(breaks) == 4:
                break
    return [(points[i-1][0]+points[i][0])/2 for i in sorted(breaks)]


def _recurrences(source, target, rate):
    """Votes from intervals between two occurrences of the same phrase.

    Test *all* sufficiently separated pairs. Neither the first occurrence
    nor its ordinal number can decide which part of a recording was cut.
    """
    votes = []
    for phrase, xs in source.items():
        ys = target.get(phrase)
        if not ys or not 2 <= len(xs) <= 6 or not 2 <= len(ys) <= 6:
            continue
        for i, x in enumerate(xs):
            for u in xs[i+1:]:
                if u-x < 12:
                    continue
                for k, y in enumerate(ys):
                    for v in ys[k+1:]:
                        if abs(v-y-rate*(u-x)) <= 1.05:
                            votes.append(((v+y-rate*(u+x))/2, phrase, x, u))
    return votes


def _repeat_fit(source, raw, rendered, checks, recovery):
    """Fallback for songs made almost entirely of repeated sections.

    Keep the previously measured tempo ratio fixed. Estimate only a shift
    from the initial automatic guide. The raw transcript is held back in
    full and must independently confirm the same ordered occurrences.
    """
    timeline = recovery.get('timeline') or {}
    if not isinstance(timeline, dict):
        return None
    rate = timeline.get('scale')
    if (not isinstance(rate, (int, float)) or not .78 <= rate <= 1.26
            or timeline.get('anchors', 8) < 8):
        return None
    votes = _recurrences(source, rendered, rate)
    if not votes:
        return None
    # Count distinct phrases in overlapping bands. One repeated title,
    # however often sung, cannot outweigh several independent phrases.
    bands = defaultdict(set)
    for offset, phrase, _, _ in votes:
        k = round(offset*2)
        for j in (k-1,k,k+1):
            bands[j].add(phrase)
    peak = max(bands, key=lambda k:len(bands[k]))
    n = len(bands[peak])
    if n < 5 or any(abs(k-peak) > 4 and len(v) >= .75*n for k,v in bands.items()):
        return None
    shift = median(x for x,_,_,_ in votes if abs(x-peak/2) <= .75)
    held = _recurrences(source, raw, rate)
    probes = _pairs(source, raw, True)
    heard = _aligned(probes, rate, shift, .75)
    ordered = _aligned(checks, rate, shift, .85)
    if (len(heard) < max(8, .56*len(probes)) or len(ordered) < max(10, .68*len(checks))
            or heard[-1][0]-heard[0][0] < 24 or ordered[-1][0]-ordered[0][0] < 24):
        return None
    # Require multiple non-overlapping phrase pairs in the ordered paths.
    # The neighbours of both occurrences must advance together.
    def supported(pairs, path):
        positions = {x for x,_ in path}
        aligned = [(x,u,key) for off,key,x,u in pairs if abs(off-shift) < .65
                   and x in positions and u in positions]
        accepted = set()
        last = -3.
        for x,u,key in sorted(aligned):
            if x-last < 1.5 or key in accepted:
                continue
            last = x
            accepted.add(key)
        return len(accepted)
    if supported(votes, ordered) < 5 or supported(held, heard) < 3:
        return None
    before = {x for x,_ in _aligned(checks, 1., 0., .85)}
    after = {x for x,_ in ordered}
    if (len(after)-len(before) < max(4,.15*len(checks)) or len(before-after) > 1
            or len(heard) < len(_aligned(probes, 1., 0., .75))):
        return None
    return rate, shift, heard, ordered


def _transform(r, rate, shift):
    def when(x):
        return round(x*rate+shift, 3)
    words = [dict(w, start=when(w['start'])) for w in r['words']]
    for w in words:
        if 'end' in w:
            w['end'] = when(w['end'])
    return dict(r, start=when(r['start']), end=when(r['end']), words=words)


def map_edition(src, rows, a, p, duration):
    """Return an order-preserving proposal. Ignore rows marked _unmapped."""
    rejected = dict(accepted=False, mode='保留原时刻', anchors=0, segments=0)
    if (not 8 <= len(src) <= 320 or not rows or not 20 <= duration <= 900
            or a.get('source') != 'asr' or not a.get('lrc')
            or p.get('mode') == 'beats' or (p.get('fullLyrics') or {}).get('locked')):
        return src, rejected
    source = _clock(src)
    raw = _clock(cues(a['lrc']))
    voice = _pairs(source, raw)
    rendered = _clock(rows)
    guide = _pairs(source, rendered)
    checks = _pairs(source, rendered, True)
    limits = [-1.] + _seams(voice) + [float('inf')]
    repeated = len(voice) < 5
    recovery = p.get('recovery') or {}
    plans = []
    for low, high in zip(limits, limits[1:]):
        def within(seq):
            return [z for z in seq if low <= z[0] < high]
        if repeated:
            fit = _repeat_fit(source, raw, rendered, checks, recovery)
        else:
            fit = _estimate(within(voice), within(guide), within(checks), recovery)
        if fit:
            rate, shift, heard, ordered = fit
            first, last = heard[0][0], heard[-1][0]
            # A short intro with strong ASR cannot move a long, unrelated
            # tail, even if a time-stretched web guide happens to agree.
            reach = min(90., (last-first)*1.25)
            if low < 0:
                first = max(0., ordered[0][0]-12, first-reach)
            if not isfinite(high):
                last = min(ordered[-1][0]+12, last+reach)
            plans.append((rate, shift, first, last, heard, ordered))
    if not plans or all(rate == 1 and shift == 0 for rate, shift, *_ in plans):
        return src, rejected
    out = []
    count = 0
    moved = 0
    previous = -1.
    for r in src:
        x = r['start']
        chosen = None
        for rate, shift, begin, end, heard, ordered in plans:
            if not begin <= x <= end or min(abs(x-u) for u,_ in ordered) > 24:
                continue
            trial = _transform(r, rate, shift)
            times = [w['start'] for w in trial['words']] + [trial['end']]
            if (trial['start'] >= 0 and trial['end'] <= duration and trial['start'] > previous
                    and all(y > z for z,y in zip(times, times[1:]))):
                chosen = trial
            break
        if chosen:
            previous = chosen['start']
            count += 1
            moved += abs(previous-x) > .35
            out.append(chosen)
        else:
            out.append(dict(r, _unmapped=True))
    if count < 6 or moved < 3:
        return src, rejected
    mode = '分段剪辑' if len(limits) > 2 else ('变速与偏移' if plans[0][0] != 1 else '录音偏移')
    if repeated:
        mode = '复唱顺序与间距'
    return out, dict(accepted=True, mode=mode, anchors=sum(len(z[4]) for z in plans),
                     segments=len(plans), mapped=count,
                     clocks=[dict(scale=round(s,6), offset=round(b,3)) for s,b,*_ in plans])

