"""Check the last unprinted words of the selected recording.

Use only the frozen pre-repair edition and the original audio. A repeated
suffix may supply a clock for itself, never for the changed words before it.
"""
from statistics import median
import re

import numpy as np

from ctc_clock import cues
from edition_sections import _tokens
from full_evidence import RATE, infer, language
from full_gaps import _key, _supported, _valid
from repeat_clock import _align
from reprise import _audible
from timeline_repair import _CREDITS


def _plan(p, a, t, rows):
    """Locate the actual last line across display wraps and partial endings."""
    duration = a['duration']
    if (not rows or p.get('mode') != 'online' or a.get('source') != 'asr'
            or t.get('sidecar') or t.get('borrowed') or a.get('embedded')
            or p.get('noteOverlap') or p.get('backing')
            or (p.get('fullLyrics') or {}).get('locked')
            or (p.get('record') or {}).get('artistConflict')
            or (p.get('recovery') or {}).get('partialOffset') is not None
            or duration-rows[-1]['end'] < .65):
        return
    # Only the selected release can define an ending, not a parallel source.
    plan = next(((src, near, heard) for kind, src, near, heard in p.get('_layouts') or ()
                 if kind == 'selected'), None)
    if not plan:
        return
    src, near, heard = plan
    if len(near) < 5 or len(heard) < 3:
        return
    j, _, at = near[-1]
    if (not 0 <= j < len(src)-1 or len(src)-j > 6
            or near[-1][2]-near[-3][2] > 32
            or max(abs(y-x) for _, x, y in near[-3:]) > .68
            or not any(i in heard for i, _, _ in near[-8:])):
        return
    # A repair earlier in this pass must not become a new sound template.
    initial = cues(p.get('lrc') or '')
    if not initial:
        return
    def ending(lines):
        return [w for r in lines for w in r['words'] if w['start'] >= at-.16]
    old, live = ending(initial), ending(rows)
    keys = _tokens(src[j])
    if not keys or not old or len(old) != len(live):
        return
    # Uniformly subdivided draft words are estimates. When the exact same
    # phrase has been re-timed, keep its first/last anchors and re-prove
    # the intervening syllables on the recording in _repeat/_direct.
    steps=[b['start']-w['start'] for w,b in zip(old,old[1:])]
    estimated=(len(old)==len(keys) and len(steps)>=3 and max(steps)-min(steps)<.004
               and abs(old[-1]['start']-live[-1]['start'])<=.24
               and abs(old[0]['start']-live[0]['start'])<=.10)
    if (abs(old[0]['start']-at) > .12 or abs(live[0]['start']-at) > .15
            or any(abs(w['start']-v['start']) > (.60 if estimated else .28) for w,v in zip(old, live))
            or _tokens(dict(words=old)) != _tokens(dict(words=live))
            or _tokens(dict(words=old[:len(keys)])) != keys):
        return
    extra = _tokens(dict(words=live[len(keys):]))
    candidate = src[j+1:]
    # The first line may already be partially on screen. Confirm the whole
    # line, then return only its unprinted suffix. Never rewrite existing text.
    if (extra and (len(extra) >= len(candidate[0]['words'])
                   or _tokens(candidate[0])[:len(extra)] != extra)):
        return
    if (candidate[0]['start']-rows[-1]['end'] > 9
            or (candidate[0]['start'] < rows[-1]['end']-.45 and not extra)
            or duration-candidate[0]['start'] > 30 or duration-candidate[-1]['start'] < .3
            or sum(len(r['words']) for r in candidate) > 48):
        return
    for i, r in enumerate(candidate):
        text = ''.join(w['text'] for w in r['words'])
        if (r.get('background') or r.get('_unmapped') or not 1 <= len(r['words']) <= 20
                or not all(_tokens(r)) or _CREDITS.search(text)
                or re.search(r'[\[\]<>:：()（）{}]|https?://|www\.', text, re.I)
                or not .25 <= r['end']-r['start'] <= 13
                or (i and r['start'] < candidate[i-1]['end']-.03)):
            return
    return candidate, live[:len(keys)], live[len(keys):]


def _decode(local, lines, lead, speed):
    """Keep the unprompted frame scores, including sub-word labels."""
    local.cancel()
    lo = max(0, round((lines[0]['start']-lead)*RATE))
    y = local.x[lo:]
    if speed != 1.:
        y = np.interp(np.arange(0, len(y), speed), np.arange(len(y)), y).astype('f')
    clock = local.clock
    pred = infer(clock, y, language(lines))
    times = lo/RATE + np.arange(len(pred))*clock.stride*.01*speed
    hits = [clock.align(pred, lo/RATE, r, speed) for r in lines]
    # Keep a single score vector per distinct label, not a second model or
    # a copy of the whole frame-by-vocabulary matrix.
    labels = {code for r in lines for w in r['words'] for code in clock.split(w['text'])}
    best = pred.max(axis=1)
    scores = {code: pred[:,code]-best for code in labels}
    return hits, times, scores


def _peaks(view, codes, start, end):
    """Does the word stand out against the rest of this exact ending?"""
    _, times, scores = view
    return sum(start <= times[int(scores[c].argmax())] <= end for c in codes)


def _prefix(clock, w, pair, views, next_time, tx):
    # A changed pickup cannot be inherited from the echo. For a single
    # weak multi-piece word require both outside labels to peak here in
    # both independent readings in addition to a complete ordered match.
    first, second = pair
    if abs(first[0]-second[0]) > .13:
        return
    at = round((first[0]+second[0])/2, 3)
    if not .10 <= next_time-at <= 1.50:
        return
    if any(abs(u-at) < .18 and q >= .6 and not s.startswith('<')
           and _key(s) and _key(s) != _key(w['text']) for u,s,q in tx):
        return
    codes = clock.split(w['text'])
    if not codes:
        return
    if all(lp >= -6.4 and rank <= 6 for _,lp,rank in pair):
        if (any(rank <= 1 and lp >= -3. for _,lp,rank in pair)
                or all(_peaks(v, codes, at-.12, next_time-.04) == len(codes) for v in views)):
            return at
        return
    if (len(codes) < 3 or codes[0] == codes[-1] or next_time-at < .36
            or not all(lp >= -11 and rank <= 180 for _,lp,rank in pair)
            or not any(lp >= -10 and rank <= 100 for _,lp,rank in pair)):
        return
    if all(_peaks(v, (codes[0], codes[-1]), at-.12, next_time-.04) == 2 for v in views):
        return at


def _repeat(r, donor, pair, views, local, tx):
    """Three spectral sections and word scores must identify the same take."""
    keys = _tokens(r)
    base = _tokens(dict(words=donor))
    # Handle a shorter reprise too. Only take the part shared by both.
    count = 0
    for x, y in zip(reversed(base), reversed(keys)):
        if x != y:
            break
        count += 1
    missing = len(keys)-count
    if count < 3 or missing > 2 or len(set(keys[-count:])) < 2:
        return
    ref = np.array([w['start'] for w in donor[-count:]])
    if ref[-1]-ref[0] < 1. or ref[-1]-ref[0] > 9 or min(np.diff(ref)) < .08:
        return
    if any(abs(v[missing][0]-pair[0][missing][0]) > .20 for v in pair):
        return
    lag = median(v[missing][0] for v in pair)-ref[0]
    if not 3.5 <= lag <= 31:
        return
    mono = np.asarray(local.x)
    support = _align(np.broadcast_to(mono[:,None], (len(mono), 2)), ref, lag)
    if not support or support[1] < .55:
        return
    ts = [round(float(x+support[0]), 3) for x in ref]
    # Repeated identical vowels can collapse onto two adjacent CTC frames.
    # Demand label energy near each measured onset and multiple independently
    # aligned words, without letting one loud syllable stand for the rest.
    for v, (_, times, scores) in zip(pair, views):
        if (abs(v[missing][0]-ts[0]) > .20
                or sum(rank <= 15 and lp >= -9 for _,lp,rank in v[missing:]) < .7*count):
            return
        for u, w in zip(ts, r['words'][missing:]):
            codes = local.clock.split(w['text'])
            mask = (times >= u-.17) & (times <= u+.24)
            if not codes or not mask.any() or scores[codes[0]][mask].max() < -10.6:
                return
    for k in reversed(range(missing)):
        at = _prefix(local.clock, r['words'][k], [v[k] for v in pair], views, ts[0], tx)
        if at is None:
            return
        ts.insert(0, at)
    return ts


def _direct(r, pair, tx, skip=0):
    # One or two isolated words need an unprompted best label as well as
    # an independent high-ranked match. This also applies after a refrain.
    ts = []
    for i, (a, b) in enumerate(zip(*pair)):
        if abs(a[0]-b[0]) > .15:
            return
        u = round((a[0]+b[0])/2, 3)
        if not all(rank <= 8 and lp >= -7 for _,lp,rank in (a,b)):
            return
        if i >= skip and len(r['words'])-skip <= 2:
            if (not any(rank == 0 and lp >= -1.6 for _,lp,rank in (a,b))
                    or not all(rank <= 3 and lp >= -3 for _,lp,rank in (a,b))):
                return
            key = _key(r['words'][i]['text'])
            if any(abs(t-u) < .16 and q >= .65 and not x.startswith('<')
                   and _key(x) and _key(x) not in key for t,x,q in tx):
                return
        ts.append(u)
    if len(ts)-skip > 2:
        _, heard = _supported(dict(words=r['words'][skip:]), ts[skip:], tx)
        if not heard and any(sum(rank == 0 and lp >= -2 for _,lp,rank in v[skip:]) < .5*(len(ts)-skip)
                             for v in pair):
            return
    return ts


def restore(p, a, t, rows, local, transcript):
    """Return only a complete verified closing sequence. No new network calls."""
    plan = _plan(p, a, t, rows)
    if not plan or not local or not getattr(local, 'clock', None):
        return rows, [], []
    lines, donor, printed = plan
    duration = a['duration']
    if hasattr(local,'includes') and not local.includes(lines[0]['start'],duration):
        return rows, [], []
    if abs(len(local.x)/RATE-duration) > .075:
        return rows, [], []
    views = []
    for lead, speed in ((2.,1.), (2.4,.964)):
        view = _decode(local, lines, lead, speed)
        if not all(_valid(v, len(r['words'])) for v,r in zip(view[0],lines)):
            return rows, [], []
        views.append(view)
    additions = []
    low = rows[-1]['end']
    for i, r in enumerate(lines):
        pair = [v[0][i] for v in views]
        skip = len(printed) if not i else 0
        times = _direct(r, pair, transcript, skip) or _repeat(r, donor, pair, views, local, transcript)
        if (not times or abs(times[0]-r['start']) > .68 or times[-1] > r['end']+.23
                or not _audible(local.x, times) or not _supported(r, times, transcript)[0]
                or any(not .075 <= b-u <= 3.0 for u,b in zip(times, times[1:]))):
            return rows, [], []
        if not i and printed:
            if any(abs(w['start']-u) > .18 for u,w in zip(times, printed)):
                return rows, [], []
            times = times[len(printed):]
        if times[0] < low:
            return rows, [], []
        words = [dict(text=w['text'], start=u) for w, u in zip(r['words'][-len(times):], times)]
        hold = min(2.15, max(.5, r['end']-times[-1]))
        end = round(min(duration, times[-1]+hold), 3)
        if end-times[-1] < .18:
            return rows, [], []
        additions.append(dict(start=times[0], end=end, words=words))
        low = end
    from full_lyrics import _wrap
    extra = _wrap(additions)
    event = dict(kind='末段补词', start=extra[0]['start'], end=extra[-1]['end'],
                 words=sum(len(r['words']) for r in extra), addedRows=len(extra),
                 detail='选定版本的收尾句与两次本地听辨相符，复唱变词单独核对。')
    return rows+extra, [event], []
