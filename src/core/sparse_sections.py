"""Re-open gaps in partial releases without fitting a clock through a cut.

A candidate clock only chooses where to listen. New rows never act as anchors,
and no words from the catalogue or a previous refrain supply display times.
"""
from bisect import bisect_left
from statistics import median
import re

from full_gaps import _anchors, _parse, _supported, _valid, _words
from reprise import _audible


def _agreed(src, references, title):
    """Compare full tokens. The witness can split a line, or merge neighbours."""
    good = {}
    for raw in references[:2]:
        other = _parse(raw, title)
        hits, _ = _anchors(src, other)
        if len([i for i, x, y in hits if abs(x-y) <= 1.1]) < .65*len(src):
            continue
        for j, row in enumerate(src):
            tokens = _words(row)
            # Include the preceding lyric only if the witness carries the
            # current phrase on that line, e.g. a second half on one stamp.
            heard = [word for v in other if row['start']-10 <= v['start'] <= row['end']+.1
                     and v['end'] >= row['start']-.3 for word in _words(v)]
            def present(phrase):
                return any(heard[k:k+len(phrase)] == phrase for k in range(len(heard)-len(phrase)+1))
            if present(tokens):
                good[j] = 0
            elif j not in good:
                # Some editions only print a repeated ending once. Both
                # occurrences must later have independent local word peaks.
                for n in range(2, min(5,(len(tokens)-2)//2)+1):
                    if (tokens[-n:] == tokens[-2*n:-n] and len(set(tokens[-n:])) >= 2
                            and present(tokens[:-n])):
                        good[j] = n
                        break
    return good


def _plan(p, a, t, rows):
    st, rec = p.get('stats') or {}, p.get('record') or {}
    if (not st.get('partial') or not st.get('pass') or not rows or t.get('sidecar')
            or a.get('embedded') or a.get('source') != 'asr' or p.get('noteOverlap')
            or p.get('mode') != 'online' or not p.get('fullReference')
            or rec.get('artistConflict') or not rec.get('artistMatch') or not rec.get('titleMatch')
            or not 45 <= a['duration'] <= 600):
        return
    title = t.get('title', '')
    src = _parse(p['fullReference'], title)
    if not 10 <= len(src) <= 180:
        return
    hits, _ = _anchors(src, rows)
    delta = (p.get('recovery') or {}).get('partialOffset')
    latin = delta is not None
    if latin:
        refs = p.get('offsetReferences')
        if not refs or not -.35*a['duration'] <= delta <= -1:
            return
        agreed = _agreed(src, refs, title)
        if len(agreed) < .60*len(src):
            return
    else:
        if (st.get('parts') != 3 or st.get('score', 0) < .75 or st.get('coverage', 0) < .70
                or st.get('matched', 0) < 40 or (t.get('identity') or {}).get('edited')
                or abs((rec.get('duration') or 0)-a['duration']) > 2):
            return
        agreed, delta = dict.fromkeys(range(len(src)), 0), 0.
    good = {j for j,x,y in hits if abs(y-x-delta) <= .72}
    if (len(good) < max(5 if latin else 8, .85*len(hits))
            or len({tuple(_words(src[j])) for j in good}) < 5
            or src[max(good)]['start']-src[min(good)]['start'] < .28*a['duration']):
        return
    spans = []
    starts = [r['start'] for r in rows]
    for j, r in enumerate(src):
        x, y = round(r['start']+delta, 3), round(r['end']+delta, 3)
        tokens = _words(r)
        if (j in good or x < 0 or y > a['duration'] or not 1 <= y-x <= 12
                or not 3 <= len(tokens) <= 18 or not all(tokens)
                or not re.fullmatch('[a-z]+' if latin else '[一-龥]+', ''.join(tokens))):
            continue
        k = bisect_left(starts, x)
        left = rows[k-1]['end'] if k else 0.
        right = rows[k]['start'] if k < len(rows) else a['duration']
        if left > x+.02 or right < y-.62:
            continue
        if not latin:
            before = [i for i in good if i < j]
            after = [i for i in good if i > j]
            if (not before or not after or x-src[max(before)]['start'] > 25
                    or src[min(after)]['start']-x > 25 or len(tokens) < 5):
                continue
        spans.append((j, dict(r, start=x, end=y, repeat=agreed.get(j,0)), j in agreed))
    if 1 <= len(spans) <= 36:
        return latin, spans


def _measure(row, local, transcript, latin):
    n = len(row['words'])
    views = []
    for speed, pad in ((1., 1.3), (.944, 1.57)):
        view = local(row, speed, pad)
        if (not _valid(view, n) or abs(view[0][0]-row['start']) > .72
                or sum(q >= -8 and rank <= 12 for _,q,rank in view) < .45*n):
            return
        views.append(view)
    # A third, shorter window arbitrates outlying syllable onsets only.
    if any(abs(v[0]-w[0]) > .17 for v,w in zip(*views)):
        extra = local(row, 1.04, 1.07)
        if not _valid(extra, n):
            return
        views.append(extra)
    times = []
    strong = reliable = direct = 0
    peaks = []
    for obs in zip(*views):
        at = round(median(v[0] for v in obs), 3)
        same = [v for v in obs if abs(v[0]-at) <= .115]
        if len(same) < 2:
            return
        times.append(at)
        peaks.append(any(q >= -4 and rank <= 2 for _,q,rank in same))
        strong += any(q >= -5.5 and rank <= 4 for _,q,rank in same)
        reliable += any(q >= -8 and rank <= 12 for _,q,rank in same)
        direct += any(q >= -1.8 and rank == 0 for _,q,rank in same)
    if (times[-1] > row['end']+.15 or abs(times[0]-row['start']) > .65
            or any(not .085 <= b-a <= (2.1 if latin else 3.1) for a,b in zip(times, times[1:]))
            or not _supported(row, times, transcript)[0] or not _audible(local.x, times)):
        return
    # Sustained vocals can have widely spaced syllables. Require actual
    # unforced top-token peaks instead of the ordinary fast lyric spacing.
    if latin:
        k = row['repeat']
        if k and (not all(any(g) for g in (peaks[-2*k:-k], peaks[-k:]))
                  or times[-k]-times[-2*k] < .45):
            return
        if reliable < .65*n or not strong:
            return
        # A short pickup may only have one prominent word. Require another
        # directly measured occurrence of the same phrase before using it.
        if strong < .45*n or (n <= 4 and not direct):
            if n > 4 or not direct or reliable < n:
                return
            return times, direct, True
    elif reliable < .85*n or strong < .78*n or direct < .5*n:
        return
    return times, direct, False


def _same_phrasing(a, b):
    # Compare measured times only. No interpolation from a sibling chorus.
    return (abs(a[0]-b[0]) > 8 and len(a) == len(b) and
            max(abs((x-a[0])-(y-b[0])) for x,y in zip(a,b)) <= .18)


def restore(p, a, t, rows, local, transcript):
    plan = _plan(p, a, t, rows)
    if not plan:
        return rows, [], []
    from full_lyrics import _wrap
    latin, spans = plan
    found = {}
    for j,row,agreed in spans:
        if agreed:
            candidate = _measure(row, local, transcript, latin)
            if candidate:
                found[j] = candidate
    measured = {j: (tuple(_words(row)), found[j][0]) for j,row,_ in spans
                if j in found and not found[j][2] and found[j][1]}
    for j,row,_ in spans:
        if j in found and found[j][2] and not any(
                key == tuple(_words(row)) and _same_phrasing(found[j][0], other)
                for key,other in measured.values()):
            del found[j]
    out, changes, pending = list(rows), [], []
    starts = [r['start'] for r in rows]
    for j,row,agreed in spans:
        candidate = found.get(j)
        if candidate:
            times, direct, _ = candidate
            # Beyond the original clock's anchors a weak isolated phrase
            # could be an unrelated passage after a splice.
            if latin and direct < 2 and not any(
                    0 < abs(k-j) <= 2 and
                    abs(found[k][0][0]-times[0]) < 14 for k in found):
                candidate = None
        if not candidate:
            if latin:
                pending.append(dict(kind='疑似缺段', start=row['start'], end=row['end'],
                    _expected=[w['text'] for w in row['words']],
                    detail='剪辑版参考词在此处另有唱段，' +
                    ('本地人声未能独立核实，保留空白。' if agreed else '歌词来源用词不一致，保留空白。')))
            continue
        k = bisect_left(starts, times[0])
        right = starts[k] if k < len(out) else a['duration']
        if (k and out[k-1]['end'] > times[0]) or times[-1]+.16 > right:
            continue
        stop = round(min(right, row['end']+.18, times[-1]+(1.12 if not latin else .82)), 3)
        if stop-times[-1] < .16:
            continue
        words = [dict(start=at, text=w['text']) for w,at in zip(row['words'], times)]
        extra = _wrap([dict(start=times[0], end=stop, words=words)])
        out[k:k] = extra
        starts[k:k] = [v['start'] for v in extra]
        changes.append(dict(kind='原词补行', detail='双源剪辑片段复核' if latin else '慢唱空档分段复听',
                            start=times[0], end=stop, words=len(times), addedRows=len(extra)))
    return out, changes, pending
