"""Recover a missing *insertion* only, never substitute text or extrapolate a clock.

full_gaps projects complete reference lines. phrase_check tests inter-line holes
of at least two words. Here the search is local in *word order*: it includes
fast in-line cuts, one-word tails, short repeats and the physical first/last cue.
A reference supplies spelling only. The unprompted transcript must first locate
the missing speech in this occurrence, then two local views must agree.
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from copy import deepcopy
from difflib import SequenceMatcher
from math import ceil, isfinite
from statistics import median
import re

from full_gaps import _key, _valid, auto_embedded
from phrase_check import _source
from online import _han


def _token(text):
    return _han(_key(text))


def _holes(src, live):
    """Require a unique reading of both flanks, independent of the line breaks."""
    idx = defaultdict(list)
    for j in range(3, len(src)+1):
        idx[tuple(src[j-3:j])].append(j)
    for i in range(3, len(live)-2):
        left, right = tuple(live[i-3:i]), live[i:i+3]
        if len(idx.get(left, ())) > 20:
            continue
        options = {}
        for a in idx.get(left, ()):
            for b in range(a, min(len(src)-2, a+25)):
                if src[b:b+3] == right:
                    options[tuple(src[a:b])] = a
                    break
        # Even a single intact copy makes blindly importing a differing refrain unsafe.
        if len(options) == 1:
            words, a = next(iter(options.items()))
            if words:
                yield i, a, a+len(words)
    # At the physical endpoints there is only one flank. Use a longer anchor,
    # and never continue an edition past an unverified local edit.
    n = min(5, len(live))
    if n < 4:
        return
    for reverse in (False, True):
        a, b = (src[::-1], live[::-1]) if reverse else (src, live)
        matches = [j for j in range(min(15, len(a)-n+1)) if a[j:j+n] == b[:n]]
        if len(matches) == 1 and matches[0] and len(set(b[:n])) >= 3:
            j = matches[0]
            yield (len(live), len(src)-j, len(src)) if reverse else (0, 0, j)


def _target_language(src, lo, hi):
    """A Latin script is not evidence of English; mixed/unknown groups can stay blank."""
    text = ''.join(src[lo:hi])
    context = src[max(0,lo-10):hi+10]
    joined = ''.join(context)
    if re.fullmatch('[一-龥]+',text):
        return len(re.findall('[的了我你们这他她里不是有就要着把让在个么还吧看会]',joined)) >= 2
    if re.fullmatch('[가-힣]+',text):
        return len(re.findall('[가-힣]',joined)) >= 7
    common = set('my me your he she his her we us this that they them with and the for on in you is are have from what when were was to do go will i it want all can out of away so how if who but there not down no'.split())
    indicators = set('your she his her we this that they them with and the for you are have from what when were was will want away how who there not'.split())
    near = src[max(0,lo-3):hi+3]
    return (bool(re.fullmatch('[a-z]+',text)) and len(common.intersection(context))>=3
            and len(indicators.intersection(near))>=2
            and sum(bool(re.fullmatch('[a-z]+',s)) for s in context)>=6)


def _regional(local, low, high, words):
    """No forced text or vocabulary. A short unprompted pass can separate rap
    from an adjacent sung verse that dominated the whole-song decoder."""
    import numpy as np
    from full_evidence import infer, language
    local.cancel()
    lo=max(0,round((low-2.52)*16000))
    end=round((high+2.30)*16000)
    raw=infer(local.clock,local.x[lo:end],language([dict(words=words)]))
    ids=raw.argmax(1)
    out=[]
    for j in np.flatnonzero(ids):
        code=int(ids[j])
        word=local.clock.vocab.get(code,'')
        if word.startswith('<') or not _key(word):continue
        score=float(1./np.exp(raw[j]-raw[j,code]).sum())
        if score>=.30:
            out.append((round(lo/16000+j*local.clock.stride*.01,3),_token(word),score))
    return out


def _views(local, words, direct, before, after, duration):
    # Include the surviving neighbouring syllables to prevent forced alignment
    # borrowing a repeated syllable or a clipped word from a different voice.
    first = min(x[0] for x in direct.values())
    last = max(x[0] for x in direct.values())
    left = before if before and first-before['start'] < 1.45 else None
    right = after if after and after['start']-last < 1.45 else None
    ctx = ([left] if left else []) + words + ([right] if right else [])
    sample = dict(start=round(max(0., (left['start'] if left else first)-.03), 3),
                  end=round(min(duration, (right['start'] if right else last)+.46), 3),
                  words=ctx)
    offset = int(bool(left))
    results = []
    for speed, lead in ((1., 1.23), (.953, 1.57)):
        measured = local(sample, speed, lead)
        if not _valid(measured, len(ctx)):
            return
        if left and abs(measured[0][0]-left['start']) > .20:
            return
        if right and abs(measured[-1][0]-right['start']) > .20:
            return
        results.append(measured[offset:offset+len(words)])
    stamps = []
    for j, pair in enumerate(zip(*results)):
        if abs(pair[0][0]-pair[1][0]) > .15:
            return
        votes = [x[0] for x in pair]
        strong = sum(x[1] >= -5.5 and x[2] <= 2 for x in pair)
        if j in direct:
            t, probability = direct[j]
            if max(abs(t-u) for u in votes) > .155 or not strong:
                return
            if len(words) == 1 and (probability < .68 or strong < 2):
                return
            votes.append(t)
        elif strong < 2 or not 0 < j < len(words)-1:
            return
        stamps.append(round(median(votes), 3))
    if any(not .0599 <= b-a <= 2.2 for a,b in zip(stamps, stamps[1:])):
        return
    return stamps


def _join(left, right):
    if left and right and re.search(r'[a-zA-Z]$', left[-1]['text']) and re.match(r'[a-zA-Z]', right[0]['text']):
        left[-1]['text'] += ' '
    return left+right


def _splice(out, locations, slot, extra, duration, side):
    """Modify only the open interval, including a prematurely closed last word."""
    j, k = locations[slot] if slot < len(locations) else (len(out), 0)
    start, last = extra[0]['start'], extra[-1]['start']
    if k:
        row = out[j]
        if len(row['words']) + len(extra) > 24 or last > row['end']-.06:
            return
        row['words'] = _join(_join(row['words'][:k], extra), row['words'][k:])
        return 0
    prev = out[j-1] if j else None
    nxt = out[j] if j < len(out) else None
    limit = nxt['start'] if nxt else duration
    if prev and prev['end'] > start+.18:
        return
    if side not in ('right','line') and prev and len(extra) <= 4 and start-prev['words'][-1]['start'] <= .88 and len(prev['words'])+len(extra) <= 22:
        prev['words'] = _join(prev['words'], extra)
        prev['end'] = round(min(limit, max(prev['end'], last+.49)), 3)
        return 0
    if side not in ('left','line') and nxt and len(extra) <= 4 and limit-last <= .72 and len(nxt['words'])+len(extra) <= 22:
        if prev:
            prev['end'] = min(prev['end'], start)
        nxt['words'] = _join(extra, nxt['words'])
        nxt['start'] = start
        return 0
    if len(extra) < 2 or len(extra) > 16 or last-start > 10:
        return
    if prev:
        prev['end'] = min(prev['end'], start)
    out.insert(j, dict(start=start, end=round(min(limit,last+.56),3), words=extra))
    return 1


def recover(pick, a, t, rows, local, transcript):
    """Return (rows, changes, issues), preserving hand edits and parallel voices."""
    rec = pick.get('record') or {}
    stats = pick.get('stats') or {}
    embedded = auto_embedded(pick,a,t)
    if (not rows or t.get('sidecar') or pick.get('noteOverlap')
            or any(r.get('echo') for r in rows) or rec.get('artistConflict')
            or rec.get('titleMatch') is False or stats.get('partial')
            or stats.get('coverage',1) < .55 or stats.get('score',1) < .60
            or (not embedded and (pick.get('mode') != 'online' or a.get('embedded')))):
        return rows, [], []
    ref = _source(a.get('embedded') if embedded else pick.get('fullReference'),
                  None if embedded else pick.get('plainReference'), t.get('title','')+t.get('singer',''))
    source = [w for row in ref for w in row['words']]
    # Short gaps sometimes fit either line. A recovered pickup belongs to
    # its own phrase, even when it starts at the end of the previous note.
    edges = {0}
    cursor = 0
    for row in ref:
        cursor += len(row['words'])
        edges.add(cursor)
    loc = [(j,k) for j,r in enumerate(rows) for k in range(len(r['words']))]
    if not source or max(len(source),len(loc)) > 4000:
        return rows, [], []
    current = [rows[j]['words'][k] for j,k in loc]
    src = [_token(w['text']) for w in source]
    live = [_token(w['text']) for w in current]
    if src == live:
        return rows, [], []
    duration = a['duration']
    events = sorted((u,_token(z),p) for u,z,p in transcript
                    if .30 <= p <= 1 and isfinite(u) and 0 <= u < duration
                    and not z.startswith('<') and _key(z))
    clock = [v[0] for v in events]
    changes, issues, proposals = [], [], []
    tested = regional = 0
    for slot, lo, hi in _holes(src, live):
        if tested >= 12:
            break
        left = current[slot-1] if slot else None
        right = current[slot] if slot < len(current) else None
        low = left['start'] if left else max(-.1,right['start']-10)
        high = right['start'] if right else min(duration+.01,low+10)
        if hasattr(local,'includes') and not local.includes(low,high):continue
        n = hi-lo
        if not max(.16,.073*(n+1)) <= high-low <= 15:
            continue
        missing = src[lo:hi]
        if not all(missing) or (n>1 and len(set(missing))<2):
            continue
        if any(re.search(r'[<>{}（）()\r\n]',w['text']) for w in source[lo:hi]):
            continue
        if (left and missing[0]==live[slot-1]) or (right and missing[-1]==live[slot]):
            continue
        if t.get('groupDance') and not _target_language(src,lo,hi):
            continue
        window = events[bisect_left(clock,low+.047):bisect_right(clock,high-.047)]
        context = events[bisect_left(clock,low-.2):bisect_right(clock,high+.2)]
        if any(sum(w==word and p>=.58 for _,w,p in window)>missing.count(word) for word in set(missing)):
            if len(issues)<12:
                issues.append(dict(kind='原词缺口待听辨',start=max(0,low),end=min(high,duration),
                                   detail='多次同词发声，无法确认归属'))
            continue
        if (regional < 4 and hasattr(local,'clock') and hasattr(local,'x')
                and sum(s in missing and p >= .6 for u,s,p in window) < n
                and (high-low<=4.5 or (not right or not left) or n>=4)):
            regional+=1
            nearby=_regional(local,low,high,source[lo:hi])
            short=[v for v in nearby if low+.047<=v[0]<=high-.047]
            strong=lambda seq:sum(s in missing and p>=.60 for u,s,p in seq)
            if strong(short)>strong(window) and not any(
                    p>=.82 and s not in missing and s not in live[max(0,slot-1):slot+1]
                    for u,s,p in window):
                window=short
                context=nearby
        if not window:
            continue
        observed = [v[1] for v in window]
        blocks = SequenceMatcher(None,missing,observed,autojunk=False).get_matching_blocks()
        direct = {i+k:(window[j+k][0],window[j+k][2]) for i,j,size in blocks for k in range(size)}
        if not direct:
            continue
        first = min(v[0] for v in direct.values())
        last = max(v[0] for v in direct.values())
        def issue(reason):
            if len(issues)<12:
                issues.append(dict(kind='原词缺口待听辨',start=first,end=round(min(high,last+.45,duration),3),
                                   _expected=[w['text'] for w in source[lo:hi]],
                                   _bounds=(max(0,low),min(high,duration)),detail=reason))
        strong = sum(p>=.58 for u,p in direct.values())
        if not strong:
            continue
        if (len(direct)<(n if n<=4 else ceil(.70*n)) or strong<ceil(.5*n) or 0 not in direct or n-1 not in direct):
            if strong>=2 or n==2:issue('局部发声与原词只部分吻合，未补入')
            continue
        if any(observed.count(word)>missing.count(word) for word in set(missing)):
            issue('重复发声无法区分，保留原词')
            continue
        if any(first < u < last and p>=.65 and u not in {q[0] for q in direct.values()} for u,s,p in window):
            issue('存在不同的强发声，可能有叠唱或剪接')
            continue
        # A lone inserted syllable or a cut at either end must be anchored
        # to an independently recognised, surviving neighbouring word.
        anchored = any(abs(u-w['start']) <= .15 and s==_token(w['text']) and p>=.48
                       for w in [left,right] if w for u,s,p in context)
        if not anchored and (n<3 or not left or not right):
            issue('缺少附近原有字词的发声锚点')
            continue
        tested+=1
        text=[dict(text=w['text']) for w in source[lo:hi]]
        stamps=_views(local,text,direct,left,right,duration)
        if (not stamps or stamps[0]<0 or stamps[-1]>duration-.08
                or stamps[0]<low+.0599 or stamps[-1]>high-.0599):
            issue('复听时刻分歧或字间距不足')
            continue
        extra=[dict(w,start=v) for w,v in zip(text,stamps)]
        side = ('line' if lo in edges and hi in edges else 'right' if lo in edges
                else 'left' if hi in edges else None)
        proposals.append((slot,extra,side))
    out=deepcopy(rows) if proposals else rows
    for slot,extra,side in sorted(proposals,key=lambda q:q[0],reverse=True):
        added=_splice(out,loc,slot,extra,duration,side)
        if added is None:
            issues.append(dict(kind='原词缺口待听辨',start=extra[0]['start'],end=extra[-1]['start'],
                               detail='补入后与原句过密或重叠'))
            continue
        row=next(r for r in out if any(w is extra[-1] for w in r['words']))
        end=next((w['start'] for w in row['words'] if w['start']>extra[-1]['start']),row['end'])
        changes.append(dict(kind='原词补行' if added else '原词补字',start=extra[0]['start'],
                            end=round(end,3),words=len(extra),addedRows=added,
                            detail='所选原词、独立听写及两次局部时序一致，请回听'))
    return out, changes[::-1], issues
