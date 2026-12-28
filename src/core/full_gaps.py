"""Audit omitted lines using the chosen synced edition and the actual audio.

Reference times narrow the search, never define the displayed words' times.
Only source text can be added. Newly inserted lines cannot vote for other
additions or improve the independent score used to identify this recording.
"""
from bisect import bisect_left
from difflib import SequenceMatcher
import json
import math
from pathlib import Path
import re
from statistics import median
from threading import local as thread_local
import unicodedata

from timeline_repair import _CREDITS

_state = thread_local()


_ATTRIBUTION = re.compile(
    r'^\s*(?:作[词曲]|编曲|词曲|演唱|歌词制作|音乐制作|制作人|出品人?|录音师?|混音师?|母带|版权|发行|'
    r'伴奏|监制|词|曲|歌手|专辑|翻译|字幕|原唱|和声|配唱|吉他|键盘|贝斯|'
    r'producer|produced by|written by|mixed by|mastered by|arranged by|copyright|composer|lyricist|credits)'
    r'\s*(?:[:：]|[-–—]|\s+)|^\s*(?:未经授权|请勿|禁止翻唱|本歌曲|本作品|℗|©)|'
    r'^\s*[（(【]?(?:伴奏|间奏|前奏|尾奏|instrumental|outro|intro)[】)）]?\s*$',re.I)


def _parse(raw, hint, *, complete=False):
    # Reuse the exact projection parser, including offsets, inline word tags,
    # multilingual token boundaries, and the bundled simplified Chinese rules.
    if not isinstance(raw, str) or not 0 < len(raw) <= 100000:
        return []
    import quickjs
    try:
        if not hasattr(_state, 'parse'):
            assets = Path(__file__).resolve().parent / '投屏'
            ctx = quickjs.Context()
            ctx.set_memory_limit(64 * 1024 * 1024)
            ctx.set_time_limit(2)
            ctx.eval('globalThis.window=globalThis;')
            for name in ('歌词.js', '中文.js'):
                ctx.eval((assets / name).read_text('utf-8-sig'))
            _state.parse = ctx.eval("""(raw,hint) => {
                const p=parseLyrics(yhCN.lrc(raw,hint),0,[]);
                return JSON.stringify(p.kind==='plain' ? [] : p.lines)
            }""")
        result = json.loads(_state.parse(raw, hint))
    except (OSError, ValueError, quickjs.JSException):
        return []
    if len(result) > 600:
        return []
    exclude=_ATTRIBUTION if complete else _CREDITS
    return [r for r in result if 0 < len(r['text']) <= 180
            and not exclude.search(r['text'])
            and not re.search(r'[\[\]{}<>]|(?:https?://|www\.)', r['text'], re.I)]


def _key(text):
    return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())


def _words(row):
    return [_key(w['text']) for w in row['words']]


def _anchors(src, rows):
    """Match words across alternate line breaks without pairing distant refrains."""
    desired, actual, indices = [], [], []
    for r in src:
        indices.append(len(desired))
        desired.extend(_words(r))
    for r in rows:
        actual.extend(zip(_words(r), (w['start'] for w in r['words'])))
    if not actual or not desired or max(len(desired), len(actual)) > 4000:
        return [], []
    pairs = {}
    matcher = SequenceMatcher(None, desired, [w for w, _ in actual], autojunk=False)
    for a, b, n in matcher.get_matching_blocks():
        if n >= 3:
            pairs.update((a+k, b+k) for k in range(n))
    hits, missing = [], []
    for i, (r, head) in enumerate(zip(src, indices)):
        n = len(r['words'])
        matched = sum(head+k in pairs for k in range(n))
        if head in pairs and matched >= .55*n:
            hits.append((i, r['start'], actual[pairs[head]][1]))
        elif 3 <= n <= 24 and matched < .4*n and all(_words(r)):
            missing.append(i)
    return hits, missing


def _project(hits, i, start):
    """Fit a local slope. Do not interpolate over a splice or an inserted verse."""
    at = bisect_left(hits, (i,))
    near = [z for z in hits[max(0, at-4):at+4] if abs(z[1]-start) <= 43]
    if len(near) < 2 or min(abs(z[1]-start) for z in near) > 25:
        return None
    slopes = [(v-y)/(u-x) for j, (_, x, y) in enumerate(near)
              for _, u, v in near[j+1:] if u-x >= 7 and .72 <= (v-y)/(u-x) <= 1.35]
    scale = median(slopes) if len(slopes) >= 3 else 1.
    if abs(scale-1) < .016:
        scale = 1.
    left = [y-scale*x for j, x, y in near if j < i]
    right = [y-scale*x for j, x, y in near if j > i]
    # A repeated phrase can sit on the wrong copy of a chorus. Remove a
    # single bad neighbour only if both flanks support the same local clock.
    if min(len(left), len(right)) >= 3:
        baseline = median(left + right)
        if all(sum(abs(d-baseline) < .45 for d in side) >= 2 for side in (left, right)):
            if abs(left[-1]-baseline) > 1.5 and abs(right[0]-baseline) < .75:
                left = left[:-1]
            elif abs(right[0]-baseline) > 1.5 and abs(left[-1]-baseline) < .75:
                right = right[1:]
    if left and right and abs(left[-1]-right[0]) > 1.1:
        return None
    nearby = left[-2:] + right[:2]
    offset = median(nearby)
    if sum(abs(z-offset) <= .55 for z in nearby) < 2:
        return None
    if left and right and max(abs(left[-1]-offset), abs(right[0]-offset)) > .95:
        return None
    return start*scale+offset, scale, bool(left and right)


def _supported(row, positions, transcript):
    """Reject incompatible, high-confidence independent words in the gap."""
    text = _words(row)
    start, end = positions[0], positions[-1]
    observed = [_key(s) for t, s, prob in transcript
                if start-.15 <= t <= end+.20 and prob >= .42 and _key(s)]
    # A code-switch can be misread entirely in the surrounding language.
    # A competing phrase in the same script deserves stricter treatment.
    letters = ''.join(text)
    actual = ''.join(observed)
    if len(observed) >= 3:
        for script in (r'[a-z]', r'[\u3400-\u9fff]', r'[가-힣]', r'[ぁ-ヺ]'):
            a, b = re.findall(script, letters), re.findall(script, actual)
            if min(len(a), len(b)) >= 3 and SequenceMatcher(None, a, b).ratio() < .28:
                return False, False
    common = sum(n for _, _, n in SequenceMatcher(None, text, observed, autojunk=False).get_matching_blocks())
    return True, common >= min(3, math.ceil(len(text)*.4))


def _valid(out, n):
    if not out or len(out) != n:
        return False
    return all(x and len(x) == 3 and all(math.isfinite(z) for z in x) and x[2] >= 0
               for x in out)


def _confirm(candidate, local, transcript, bracketed):
    n = len(candidate['words'])
    left = local(candidate, 1., 1.3)
    if not _valid(left, n):
        return None
    # Prune impossible candidates before the more expensive second inference.
    if abs(left[0][0]-candidate['start']) > .72 or sum(
            lp >= -8 and rank <= 8 for _, lp, rank in left) < .55*n:
        return None
    right = local(candidate, .942, 1.57)
    if not _valid(right, n):
        return None
    if any(abs(a[0]-b[0]) > .154 for a, b in zip(left, right)):
        return None
    times = [round((a[0]+b[0])/2, 3) for a, b in zip(left, right)]
    if (abs(times[0]-candidate['start']) > .55 or times[-1] > candidate['end']+.3 or
            any(not .055 <= v-u <= 1.55 for u, v in zip(times, times[1:]))):
        return None
    ok, heard = _supported(candidate, times, transcript)
    if not ok:
        return None
    strong, fair = [], []
    for a, b in zip(left, right):
        strong.append(all(x[1] >= -5.6 and x[2] <= 2 for x in (a,b)))
        fair.append(any(x[1] >= -8 and x[2] <= 8 for x in (a,b)))
    if not fair[0] or not fair[-1] or sum(fair) < .8*n or sum(strong) < .6*n:
        return None
    if not heard and (sum(strong) < .74*n or n < 4 or not bracketed and sum(strong) < .80*n):
        return None
    return times


def auto_embedded(pick, a, t):
    """Only timings generated by alignText. Explicit local clocks stay locked."""
    st = pick.get('stats') or {}
    return bool(pick.get('mode') == 'local' and not t.get('sidecar')
                and a.get('source') == 'asr' and a.get('embedded') and st.get('pass')
                and not pick.get('noteOverlap') and not st.get('partial'))


def _prefixes(src, rows, hits):
    """A provider may put two phrases on one timestamp. Recover just the
    absent prefix when the surviving suffix is an exact whole display line.
    No text or time is inferred from newly inserted lines."""
    starts = [r['start'] for r in rows]
    for i, r in enumerate(src):
        tokens = _words(r)
        if not 6 <= len(tokens) <= 32 or not all(tokens):
            continue
        fit = _project(hits, i, r['start'])
        if not fit or not fit[2]:
            continue
        at, scale, _ = fit
        j = bisect_left(starts, at)
        if j == len(rows) or starts[j]-at < .65 or starts[j]-at > 7:
            continue
        if j and rows[j-1]['end'] > at+.18:
            continue
        tail = _words(rows[j])
        cut = len(tokens)-len(tail)
        if not (3 <= cut <= 18 and len(tail) >= 3 and tokens[cut:] == tail):
            continue
        if starts[j] > at+scale*(r['end']-r['start'])-.2:
            continue
        head = r['words'][:cut]
        if j and _words(rows[j-1])[-cut:] == tokens[:cut]:
            continue
        yield i,dict(r,words=head,text=''.join(w['text'] for w in head))


def _edges(src, rows, hits, duration, local, changes):
    """Restore a single clipped word at either edge of a confirmed line.
    Re-align the whole phrase twice, requiring the surviving words to stay
    put and the extra word to have direct evidence in both views."""
    from online import _han
    def key(r):
        return [_han(s) for s in _words(r)]
    out=list(rows)
    starts=[r['start'] for r in rows]
    for i,r in enumerate(src):
        n=len(r['words'])
        if not 5<=n<=20:continue
        fit=_project(hits,i,r['start'])
        if not fit or not fit[2]:continue
        at,rate,_=fit
        j=bisect_left(starts,at-.48)
        if j==len(out) or starts[j]>at+1.25 or len(out[j]['words'])!=n-1:continue
        live=out[j]
        a,b=key(r),key(live)
        if b==a[1:]:front=True
        elif b==a[:-1]:front=False
        else:continue
        if (j and front and key(out[j-1])[-1]==a[0] or
                not front and j+1<len(out) and key(out[j+1])[0]==a[-1]):continue
        limit=out[j+1]['start'] if j+1<len(out) else duration
        left=out[j-1]['end'] if j else 0.
        test=dict(r,start=at,end=min(limit,at+rate*(r['end']-r['start']),at+10.))
        if at<0 or test['end']<at+.5:continue
        views=[local(test,s,k) for s,k in ((1.,1.30),(.942,1.57))]
        if not all(_valid(v,n) for v in views):continue
        edge=[v[0 if front else -1] for v in views]
        if abs(edge[0][0]-edge[1][0])>.12 or any(z[2]>2 or z[1]<-5.6 for z in edge):continue
        if any(sum(abs(z[0]-w['start'])<=.18 for z,w in zip(v[int(front):],live['words']))<.8*(n-1)
               for v in views):continue
        u=round(median(z[0] for z in edge),3)
        w=dict(start=u,text=r['words'][0 if front else -1]['text'])
        if front:
            if not left<=u<=live['start']-.075:continue
            out[j]=dict(live,start=u,words=[w]+live['words'])
        else:
            if not live['words'][-1]['start']+.075<=u<=limit-.18:continue
            words=[dict(z) for z in live['words']]
            words[-1]['text']=r['words'][-2]['text']
            out[j]=dict(live,end=max(live['end'],min(limit,u+.55)),words=words+[w])
        changes.append(dict(kind='补回句首' if front else '补回句尾',start=u,words=1))
    return out


def _collapse(src, rows, local, changes):
    """Two overlapping fragments of one verse can come from the extra
    listen. Never discard a real repeat that is present in either source."""
    result=list(rows)
    keys=[_words(r) for r in src]
    for j in range(len(result)-2,-1,-1):
        first,last=result[j:j+2]
        a,b=_words(first),_words(last)
        if (not 5<=min(len(a),len(b)) or max(len(a),len(b))>14
                or last['start']-first['end']>.4 or last['end']-first['start']>10
                or not all(re.fullmatch('[一-龥]',s) for s in a+b)):continue
        common=next((k for k in range(min(len(a),len(b)),3,-1) if a[-k:]==b[:k]),0)
        if not common or common==min(len(a),len(b))==max(len(a),len(b)):continue
        united=a+b[common:]
        ids=[k for k,seq in enumerate(keys) if seq==united and abs(src[k]['start']-first['start'])<=1.4]
        if len(ids)!=1:continue
        k=ids[0]
        if any(h!=k and abs(src[h]['start']-src[k]['start'])<12
               and (seq==a or seq==b or seq==united) for h,seq in enumerate(keys)):continue
        test=dict(src[k],start=first['start'],end=last['end'])
        views=[local(test,s,pad) for s,pad in ((1.,1.3),(.942,1.57))]
        n=len(united)
        if not all(_valid(v,n) for v in views):continue
        times=[round((x[0]+y[0])/2,3) for x,y in zip(*views)]
        if (any(abs(x[0]-y[0])>.16 for x,y in zip(*views))
                or any(sum(z[1]>=-8 and z[2]<=12 for z in v)<.82*n for v in views)
                or abs(times[0]-first['start'])>.16 or abs(times[-1]-last['words'][-1]['start'])>.18
                or times[-1]+.12>last['end'] or any(not .09<=y-x<=2.6 for x,y in zip(times,times[1:]))):continue
        # The hypothesized second onset must have no corroboration as a
        # repeated lyric in either alignment of the united phrase.
        if any(any(abs(z[0]-last['start'])<.24 and _key(w['text'])==b[0] for z,w in zip(v,test['words'])) for v in views):continue
        result[j:j+2]=[dict(start=first['start'],end=last['end'],
                words=[dict(text=w['text'],start=s if i else first['start']) for i,(w,s) in enumerate(zip(test['words'],times))])]
        changes.append(dict(kind='合并重叠片段',start=first['start'],end=last['end'],words=common))
    return result


def _short_phrase(candidate,local,transcript,repeated):
    """Slow three-word lines may span several seconds. Require local
    evidence at separate word positions, not just a plausible interval."""
    words=_words(candidate)
    if len(words)!=3 or not all(re.fullmatch('[a-z]+',w) for w in words):return
    start=candidate['start']
    if candidate['end']-start<3:return
    views=[local(candidate,s,k) for s,k in ((1.,1.30),(.942,1.57),(1.025,1.11))]
    if not all(_valid(v,3) for v in views):return
    times=[];heard=strong=0
    for word,group in zip(words,zip(*views)):
        u=round(median(z[0] for z in group),3)
        if repeated and not times:
            starts=[t for t,s,p in transcript if _key(s)==word and p>=.38 and abs(t-start)<=.26
                    and any(abs(z[0]-t)<=.12 for z in group)]
            if len(starts)==1 and max(z[0] for z in group)-min(z[0] for z in group)<.5:
                times.append(starts[0]);heard+=1
                continue
        if sum(abs(u-z[0])<=.155 for z in group)<2:return
        certain=sum(abs(u-z[0])<=.155 and z[2]<=6 and z[1]>=-6 for z in group)>=2
        direct=any(abs(u-t)<=.25 and _key(s)==word and prob>=.38 for t,s,prob in transcript)
        if direct:heard+=1
        if certain:strong+=1
        if not (certain or direct or any(z[2]<=24 and z[1]>=-10 for z in group)
                or repeated and all(abs(z[0]-u)<=.13 and z[1]>=-10 for z in group)):return
        times.append(u)
    if (abs(times[0]-start)>.48 or any(not .18<=b-a<=2.3 for a,b in zip(times,times[1:]))
            or not (strong>=2 and heard>=1 or repeated and heard>=2 and strong>=1)):return
    if _supported(candidate,times,transcript)[0]:return times


def fill(pick, a, t, rows, local, transcript):
    """Return (rows, additions, issues) without changing any input objects."""
    changes, issues = [], []
    record = pick.get('record') or {}
    stats = pick.get('stats') or {}
    embedded = auto_embedded(pick,a,t)
    if (not rows or not (pick.get('mode') == 'online' or embedded) or t.get('sidecar')
            or a.get('embedded') and not embedded
            or pick.get('noteOverlap') or any(r.get('echo') for r in rows)
            or record.get('titleMatch') is False
            or stats.get('partial') or stats.get('coverage', 1) < .56 or stats.get('score', 1) < .62):
        return rows, changes, issues
    raw = a['embedded'] if embedded else pick.get('fullReference')
    src = _parse(raw, (t.get('title') or '') + (t.get('singer') or ''))
    if not src:
        return rows, changes, issues
    hits, missing = _anchors(src, rows)
    if len(hits) < 2 or len({_key(src[j]['text']) for j, _, _ in hits}) < 2:
        return rows, changes, issues
    duration = a['duration']
    exact=(pick.get('mode')=='online' and stats.get('score',0)>=.8
           and stats.get('coverage',0)>=.78 and len(hits)>=6 and record.get('titleMatch'))
    # A file label like "film title + cut" can occupy the artist field.
    # A conflict never authorizes whole verses. Only check a clipped word
    # or a short cue in an otherwise near-identical, stable recorded prefix.
    conflict=record.get('artistConflict')
    if conflict and not (exact and (t.get('identity') or {}).get('edited')
            and re.search('剪|短版|分钟版',t.get('singer','')) and len(hits)>=16
            and len({int(v*3/duration) for _,u,v in hits})==3
            and max(abs(v-u) for _,u,v in hits)<.65
            and stats.get('matched',0)>=80 and stats.get('parts')==3):
        return rows,changes,issues
    result=_collapse(src,rows,local,changes) if exact and not conflict and (pick.get('recovery') or {}).get('reheard') else list(rows)
    if exact:result=_edges(src,result,hits,duration,local,changes)
    starts = [r['start'] for r in result]
    prefixes = dict(_prefixes(src,rows,hits))
    for i in sorted(set(missing) | set(prefixes)):
        ref = prefixes.get(i,src[i])
        if conflict and (i in prefixes or len(ref['words'])!=3):continue
        projected = _project(hits, i, ref['start'])
        if projected is None:
            continue
        estimate, scale, bracketed = projected
        if not 0 <= estimate < duration:
            continue
        k = bisect_left(starts, estimate)
        prev = result[k-1] if k else None
        limit = starts[k] if k < len(result) else duration
        if (prev and (prev['end'] > estimate+.52 or prev['words'][-1]['start'] > estimate+.12)
                or limit-estimate < .4):
            continue
        key = _key(ref['text'])
        near = [(r, ''.join(_words(r))) for r in result[max(0,k-2):k+2]]
        if any((abs(r['start']-estimate) < 2.4 and key == text) or
               (r['start']-.4 < estimate < r['end']+.4 and key in text)
               for r, text in near):
            continue
        end = min(limit, estimate+min(6., max(.45, scale*(ref['end']-ref['start']))))
        candidate = dict(start=round(estimate, 3), end=round(end, 3),
                         words=[dict(text=w['text']) for w in ref['words']])
        times = _confirm(candidate, local, transcript, bracketed)
        if times is None and exact and len(candidate['words'])==3:
            repeated = bracketed and sum(_words(s)==_words(ref) for s in src)>=2
            times = _short_phrase(candidate,local,transcript,repeated)
        if times is None:
            # A deleted verse or a long instrumental break is not an error.
            # Flag possible missing words only when the unprompted full pass
            # actually heard tokens outside the neighbouring lyric rows.
            first = max(estimate-.2, prev['end'] if prev else 0)
            if sum(first <= u < end and confidence >= .45 and bool(_key(token))
                   for u, token, confidence in transcript) >= 2:
                issues.append(dict(kind='补词依据不足',start=candidate['start'],end=candidate['end'],
                                   _expected=[w['text'] for w in candidate['words']]))
            continue
        start, last = times[0], times[-1]
        if (start < 0 or last+.14 > limit or prev and
                (prev['end'] > start+.23 or prev['words'][-1]['start']+.133 > start)):
            issues.append(dict(kind='候选歌词与邻句冲突',start=candidate['start'],end=candidate['end'],
                               _expected=[w['text'] for w in candidate['words']]))
            continue
        if prev and prev['end'] > start:
            result[k-1] = dict(prev, end=start)
            if changes and changes[-1]['start'] == prev['start']:
                changes[-1]['end'] = start
        stop = round(min(limit, last+(.98 if len(times)==3 and end-estimate>=3 else .55)), 3)
        result.insert(k, dict(start=start, end=stop,
                              words=[dict(text=w['text'], start=s)
                                     for w, s in zip(ref['words'], times)]))
        starts.insert(k, start)
        changes.append(dict(kind='补回前半句' if i in prefixes else '原词补行',
                            start=start, end=stop, words=len(times)))
    return result, changes, issues

