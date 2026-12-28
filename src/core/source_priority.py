"""Locate retained windows first. Only the bound edition supplies their text."""
from copy import deepcopy
from statistics import median


def direct_clock(source, voice, duration):
    """Repeated trigrams can vote only at their own time, once, in order.
    Use observed time inside the edit, not the full release length.
    """
    from edition_map import _pairs, _aligned
    if not 35 <= duration <= 900:
        return
    pairs = [(x, ys, unique) for x, ys, unique in _pairs(source, voice, True)
             if 0 <= x < duration]
    hits = _aligned(pairs, 1., 0., .94)
    if len(hits) < max(8, .49 * len(pairs)):
        return
    at = {x for x, _ in hits}
    distinct = sum(any(t in at for t in times) for times in source.values())
    span = (hits[-1][1] - hits[0][1]) / duration
    error = median(abs(x-y) for x, y in hits)
    if (distinct < 6 or span < .45 or error > .52 or
            len({int(y*6/duration) for _, y in hits}) < 3):
        return
    return dict(hits=len(hits), share=round(len(hits)/len(pairs), 3),
                error=round(error, 3), span=round(span, 3))


def _windows(src, draft, guide):
    """Find complete boundary rows, never bridge a jump or an unsupported gap."""
    from edition_sections import _local_anchors, _tokens
    from edition_pass import _heard
    near = _local_anchors(src, draft)
    heard = _heard(src, near, guide)
    if len(near) < 6 or len(heard) < 4:
        return
    onset = {round(r['start'], 3): j for j, r in enumerate(draft)}
    points = []
    for i, x, y in near:
        j = onset.get(round(y, 3))
        if j is None or _tokens(src[i]) != _tokens(draft[j]):
            continue
        points.append((i, j, x, y))
    groups = []
    for point in points:
        i, j, x, y = point
        if groups:
            k, h, u, v = groups[-1][-1]
            # Source indices refer to the uncut edition. Two adjacent rows
            # in the destination can straddle an arbitrarily long deletion.
            if (src[i].get('_part') == src[k].get('_part') and
                    src[i].get('_sourceIndex', i)-src[k].get('_sourceIndex', k) == i-k
                    and 0 < i-k <= 6 and 0 < j-h <= 9 and x-u <= 16
                    and abs((y-x)-(v-u)) <= .82
                    and all(src[n+1]['start']-src[n]['end'] < 2.5 for n in range(k, i))):
                groups[-1].append(point)
                continue
        groups.append([point])
    for group in groups:
        if len(group) < 3 or sum(i in heard for i, *_ in group) < 2:
            continue
        if len({tuple(_tokens(src[i])) for i, *_ in group}) < 3:
            continue
        yield group


def _between(src, draft, left, right, guide):
    """Use reference rows between anchors. Keep measured timings where possible."""
    from edition_sections import _tokens
    from timeline_repair import _cue
    i, j, x, y = left
    k, h, u, v = right
    old = draft[j+1:h]
    new = src[i+1:k]
    if not new:
        return [] if not old else None
    if len(old) == len(new) and all(_tokens(r) == _tokens(q) and
                                    abs(r['start']-q['start']) < .85
                                    for r, q in zip(old, new)):
        return old
    # Missing recognizer tokens cannot veto a short interior phrase.
    # Longer gaps still require local timing evidence.
    expected = [w for r in new for w in _tokens(r)]
    observed = [w for r in old for w in _tokens(r)]
    if (not expected or len(observed) > len(expected)+3 or
            any(len(r['words']) > 30 for r in new)):
        return
    from difflib import SequenceMatcher
    if observed and len(observed) >= 5 and SequenceMatcher(
            None, expected, observed, autojunk=False).ratio() < .38:
        return
    def project(t):
        return t+(y-x)+(t-x)/(u-x)*((v-u)-(y-x))
    out = []
    prev = draft[j]['end']
    for r in new:
        lo = max(prev, project(r['start']))
        hi = min(v, project(r['end']))
        if (lo-project(r['start']) > .55 or hi-lo > 10 or
                (len(new) > 2 or hi-lo > 4.5) and
                not any(lo-.35 <= t < hi for t, key in guide if key)):
            return
        cue = _cue(r, lo, hi)
        if not cue:
            return
        out.append(cue)
        prev = hi
    return out


def inherit(t, a, pick):
    """Called on the first accepted alignment, before any guessed completions."""
    rec = pick.get('record') or {}
    st = pick.get('stats') or {}
    profile = t.get('editionProfile') or {}
    if (pick.get('mode') != 'online' or not st.get('pass') or st.get('partial')
            or rec.get('artistConflict') or not rec.get('titleMatch')
            or not (pick.get('fullReference') or pick.get('plainReference')) or a.get('source') != 'asr'
            or t.get('sidecar') or a.get('embedded') or pick.get('noteOverlap')
            or profile.get('mode') == 'variant'):
        return
    from ctc_clock import cues
    from edition_pass import prepare, _clean
    from full_lyrics import _encoded, _wrap
    draft = cues(pick['lrc'])
    guide = [(w['start'], _clean(w['text'])) for r in cues(a['lrc']) for w in r['words']]
    probe = deepcopy(pick)
    prepare(probe, a, t, draft)
    # From here on the draft is evidence of timing only for a known release.
    from reference_first import bind
    whole = bind(pick,a,t,probe)
    if whole:
        return whole
    if not rec.get('artistMatch') or not pick.get('fullReference'):
        return
    match = probe.get('_editionMatch') or {}
    src = probe.get('_mappedLines') or []
    if not src or not (match or pick.get('positionClock')):
        return
    if profile.get('mode') == 'cut' and match.get('mode') != 'cut':
        return
    if not match and (probe.get('_coverageStats') or {}).get('accepted'):
        return
    pieces, pending = [], []
    for group in _windows(src, draft, guide):
        # A mapped source index must advance inside this particular cut.
        # Record each correction at its own boundaries for the review page.
        for left, right in zip(group, group[1:]):
            middle = _between(src, draft, left, right, guide)
            if middle is None:
                pending.append(dict(kind='原曲位置待核', start=draft[left[1]]['end'],
                                    end=draft[right[1]]['start'],
                                    detail='相邻唱句已经定位，中间的唱段或剪接位置仍需确认。'))
                continue
            j, h = left[1], right[1]
            change = None
            if words(middle) != words(draft[j+1:h]):
                change = dict(kind='按原曲位置还原', start=middle[0]['start'], end=middle[-1]['end'],
                              words=sum(len(r['words']) for r in middle), retained=True,
                              addedRows=max(0, len(middle)-(h-j-1)),
                              detail='前后唱句定位连续，区间内沿用所选原版的顺序和用词。')
            if pieces and pieces[-1][1] == j:
                pieces[-1][1] = h
                pieces[-1][2].extend(middle+[draft[h]])
            else:
                pieces.append([j, h, [draft[j], *middle, draft[h]], []])
            if change:
                pieces[-1][3].append(change)
    out, protected, changes = [], [], []
    cursor = 0
    for j, h, rows, edits in pieces:
        if len(rows) < 3 or j < cursor:
            continue
        out.extend(draft[cursor:j])
        rows = _wrap(deepcopy(rows))
        lo, hi = rows[0]['start'], rows[-1]['end']
        protected.append((lo, hi))
        changes.extend(edits)
        out.extend(rows)
        cursor = h+1
    if not protected:
        return
    out.extend(draft[cursor:])
    text = _encoded(out, a['duration'])
    return dict(pick, lrc=text, lines=len(out), stats=dict(st, lines=len(out)),
                sourceWindows=protected, sourceChanges=changes, sourceDraft=pick['lrc'],
                sourcePending=pending,
                recovery=dict(pick.get('recovery') or {}, sourceWindows=len(protected)))


def outside(intervals, protected):
    """Keep local gap checks on the unresolved side of a boundary."""
    for lo, hi in protected:
        intervals = [(x, y) for a, b in intervals
                     for x, y in ((a, min(b, lo)), (max(a, hi), b)) if y > x]
    return intervals


def words(rows):
    return tuple(tuple(w['text'] for w in r['words']) for r in rows)


def preserves(pick, before, after):
    """Compare ordered rows at this occurrence, allowing local timing refinement."""
    for start, end in pick.get('sourceWindows') or ():
        original = [r for r in before if start <= r['start'] < end]
        if not original:
            return False
        first = min(range(len(after)), key=lambda j: abs(after[j]['start']-start), default=None)
        if first is None:
            return False
        block = after[first:first+len(original)]
        if (words(block) != words(original) or
                any(abs(u['start']-v['start']) > .9 for u, v in zip(original, block))):
            return False
    return True
