"""Final vocal checks. No new words, lyric substitutions or beat-based shifts."""
from collections import Counter, defaultdict
from copy import deepcopy
from statistics import median

from full_retime import normalized as key
from phrase_clock import _events, retime
from vocal_clock import BAND, scan_vocals


def _cycles(rows):
    """Return a repeated phrase split between the preceding line and a line
    made exclusively of its repeats. Check for a compressed first copy."""
    for j in range(1,len(rows)):
        left, right = rows[j-1], rows[j]
        if right['start']-left['end']>.25:
            continue
        keys = [key(w['text']) for w in right['words']]
        for size in (2,3,4):
            if (len(keys)%size or not 2<=len(keys)//size<=4 or len(left['words'])<=size
                    or len(set(keys))<2 or not all(keys) or keys!=keys[:size]*(len(keys)//size)):
                continue
            prev = left['words'][-size:]
            if [key(w['text']) for w in prev]!=keys[:size]:
                continue
            first = right['start']-prev[0]['start']
            second = right['words'][size]['start']-right['start']
            if 0<first<.6*second and 0.5<=second<=3.5:
                yield j,size
            break


def _windows(rows, transcript, duration):
    """Prioritise heads and tails with room for a missing pause, an
    implausibly long penultimate word or rigid equal spacing next to a gap."""
    anchors = defaultdict(list)
    for t,x,q in transcript:
        if q >= .42:
            anchors[key(x)].append(t)
    def supported(word):
        return any(abs(t-word['start']) <= .16 for t in anchors[key(word['text'])])
    jobs = Counter()
    for j,size in _cycles(rows):
        jobs[int(rows[j]['start']//BAND)] += 6
    for j,r in enumerate(rows):
        w = r['words']
        if not 5 <= len(w) <= 32 or len(set(key(a['text']) for a in w)) < 3:
            continue
        left = rows[j-1]['end'] if j else 0.
        right = rows[j+1]['start'] if j+1 < len(rows) else duration
        ts = [v['start'] for v in w]
        steps = [b-a for a,b in zip(ts,ts[1:])]
        hold = r['end'] - ts[-1]
        # A short, separate terminal word after an apparent long hold.
        if (.74 <= steps[-1] <= 2.25 and steps[-1] > 1.8*median(steps)
                and hold <= .68 and not supported(w[-1])):
            jobs[int((ts[-2]+.25)//BAND)] += 4
        for head in (True, False):
            gap = r['start']-left if head else right-r['end']
            edge = w[0] if head else w[-1]
            if gap < 1.50 or supported(edge) or (not head and hold > .85):
                continue
            spacing = steps[:3] if head else steps[-3:]
            if median(spacing) < .30:
                continue
            score = 1 + (max(spacing)-min(spacing)<.085)*3 + (gap>=2.75)
            if gap>=2.75 and right-r['end']>=2.75 and r['start']-left>=2.75:
                score += 1
            if len(w)>=7 and gap>2.8 and median(spacing)>.35:
                score += 2
            if head and j==0:
                continue
            point = max(left,ts[0]-1.25) if head else r['end']+.8
            jobs[int(min(duration-.01,point)//BAND)] += score
    return [j for j,score in jobs.most_common(4) if score >= 2]


def _readable(rows, duration):
    """Give very short colour transitions up to 90 ms. Only borrow unused
    time or a few milliseconds from neighbours that can spare it.
    Never change a line's first onset or move an onset by more than 35 ms.
    A line may extend into otherwise unused space by up to 60 ms.
    Work in integer milliseconds, the precision of the player's LRC."""
    changes = []
    for j,r in enumerate(rows):
        words = r['words']
        old = [round(w['start']*1000) for w in words] + [round(r['end']*1000)]
        ts = list(old)
        limit = round(1000*(rows[j+1]['start'] if j+1<len(rows) else duration))
        for k in range(len(words)):
            gap = ts[k+1]-ts[k]
            if gap >= 80:
                continue
            need = 90-gap
            right = min(35,ts[k+2]-90-ts[k+1]) if k+2<len(ts) else min(60,limit-ts[k+1])
            left = min(ts[k]-old[k]+35, ts[k]-ts[k-1]-90) if k else 0
            if max(0,left)+max(0,right) < need:
                continue
            give = min(max(0,right),max(need-max(0,left),need if k==len(words)-1 else need//2))
            ts[k+1] += give
            ts[k] -= need-give
        if ts==old:
            continue
        for k,w in enumerate(words):
            w['start'] = ts[k]/1000
            if 'end' in w:
                w['end'] = ts[k+1]/1000
        r.update(start=ts[0]/1000,end=ts[-1]/1000)
        diff = [k for k,(x,y) in enumerate(zip(old,ts)) if x!=y]
        changes.append(dict(kind='短字填色调整', start=min(ts[diff[0]],old[diff[0]])/1000,
                            end=max(ts[diff[-1]],old[diff[-1]])/1000,
                            words=len(diff),detail='亮字起点最多调整 35 毫秒，行尾只向空白延伸。'))
    return changes


def _prefix(r, left, nearby, local):
    """When a sung prefix is missing from the original window, the usual
    forced alignment cannot see it. Require a unique earlier phrase in
    the independent view, two matching local decodes and stable later words."""
    words = r['words']
    keys = [key(w['text']) for w in words]
    old = [w['start'] for w in words]
    if not 5<=len(keys)<=24 or len(set(keys[:3]))<2 or old[0]-left<.65:
        return
    starts = []
    for k in (0,1):
        pair = keys[k:k+2]
        if not all(pair) or pair[0]==pair[1]:
            continue
        if sum(keys[i:i+2]==pair for i in range(len(keys)-1))!=1:
            continue
        hits = [(a,b) for a,b in zip(nearby,nearby[1:]) if [a[1],b[1]]==pair
                and b[0]-a[0]<1.8 and min(a[2],b[2])>=.36]
        if len(hits)!=1:
            continue
        a,b = hits[0]
        if .55<=old[k]-a[0]<=3.6 and .45<=old[k+1]-b[0]<=3.6:
            starts.append((k,a[0],b[0]))
    if not starts:
        return
    k,first,second = starts[0]
    probe = dict(r,start=max(left,first-.32*k))
    views = [local(probe,speed,pad) for speed,pad in ((.968,1.47),(1.032,1.18))]
    if any(len(v)!=len(words) for v in views):
        return
    revised = []
    anchors = 0
    for i,(a,b) in enumerate(zip(*views)):
        if (not a or not b or abs(a[0]-b[0])>.125 or max(a[2],b[2])>2
                or min(a[1],b[1]) < -5.6):
            break
        new = round((a[0]+b[0])/2,3)
        if min(a[1],b[1]) < -4.2:
            normal = local(probe,1.,1.31)
            if (len(normal)!=len(words) or not normal[i] or normal[i][1]<-2.
                    or normal[i][2]>1 or abs(normal[i][0]-new)>.10):
                break
        if abs(new-old[i])<.16:
            anchors += 1
            if anchors==2:
                break
        elif not anchors and .34<=old[i]-new<=3.7:
            revised.append(new)
        else:
            break
    if (anchors<2 or not k+2<=len(revised)<=6 or len(revised)>k+4
            or revised[0]<left or abs(revised[k]-first)>.15 or abs(revised[k+1]-second)>.15
            or any(not .095<=b-a<=3.5 for a,b in zip(revised,revised[1:]+[old[len(revised)]]))):
        return
    return revised


def _has_conflict(w,heard):
    return any(key(w['text'])==token and q>=.68 and abs(w['start']-t)<.15
               for t,token,q in heard)


def _cycle_timing(rows, events, local, duration):
    applied = []
    for j,size in _cycles(rows):
        a,b = rows[j-1],rows[j]
        limit = rows[j+1]['start'] if j+1<len(rows) else duration
        words = a['words'][-size:]+b['words']
        anchor = a['words'][-size-1]
        keys = [key(w['text']) for w in words]
        nearby = [h for h in events if anchor['start']+.09<h[0]<min(limit-.09,b['end']+2.)]
        if ([h[1] for h in nearby]!=keys or min(h[2] for h in nearby)<.36
                or not any(h[2]>=.75 for h in nearby)):
            continue
        times = [t for t,_,_ in nearby]
        shifts = [t-w['start'] for t,w in zip(times,words)]
        if (min(shifts)<.18 or max(shifts)>2. or times[-1]-words[-1]['start']<.55
                or min(y-x for x,y in zip(times,times[1:]))<.095):
            continue
        # Confirm the entire chain, including an unchanged word before it,
        # in two independent local views. Never pick occurrences separately.
        end = min(limit,max(b['end'],times[-1]+.42))
        if end-times[-1]<.15:
            continue
        probe = dict(start=anchor['start'],end=end,words=[anchor]+words)
        target = [anchor['start']]+times
        def valid(hits):
            return len(hits)==len(target) and all(h and abs(h[0]-t)<=.14 and h[2]<=3
                    and h[1]>-4 for h,t in zip(hits,target))
        if not all(valid(local(probe,speed,pad)) for speed,pad in ((1.,1.31),(.968,1.47))):
            continue
        applied.append(dict(kind='连续复唱校时',start=words[0]['start'],end=end,words=len(words),
                            detail='跨行复唱次数与发声序列一致，两次局部对齐均支持完整唱段。'))
        for w,t in zip(words,times):
            w['start'] = t
        a['end'] = b['start'] = times[size]
        b['end'] = end
    return applied


def _enhanced(rows, transcript, extra, local, duration, cancel):
    """Existing exact-match correction first, then a narrower prefix test.
    Strong matches in the original mix veto conflicting proposals."""
    heard = _events(transcript)
    foreground = _events(extra)
    proposed, events, flags = retime(rows,extra,local,duration,cancel)
    applied = []
    for j,(r,p) in enumerate(zip(rows,proposed)):
        cancel()
        left = rows[j-1]['end'] if j else 0.
        right = rows[j+1]['start'] if j+1<len(rows) else duration
        moved = [w for w,v in zip(r['words'],p['words']) if w['start']!=v['start']]
        if moved:
            if any(_has_conflict(w,heard) for w in moved):
                continue
            rows[j] = p
            for e in events:
                if any(e['start']-.001<=w['start']<=e['end']+.001 for w in moved):
                    applied.append(dict(e,kind='增强人声起止校时'))
            continue
        nearby = [h for h in foreground if max(left,r['start']-3.8)<=h[0]<min(right,r['end']+.35)]
        times = _prefix(r,left,nearby,local)
        if times and not any(_has_conflict(w,heard+nearby) for w in r['words'][:len(times)]):
            applied.append(dict(kind='起唱跨窗校时',start=times[0],end=r['words'][len(times)-1]['start'],
                                words=len(times),detail='前半句与两次局部复听一致，后续字保持原位。'))
            r['start'] = times[0]
            for w,t in zip(r['words'],times):
                w['start'] = t
    applied.extend(_cycle_timing(rows,foreground,local,duration))
    return applied, flags


def refine_onsets(rows, transcript, local, duration, cancel, path):
    if (not rows or any(r.get('echo') for r in rows)
            or any(a['end']>b['start']+.0001 for a,b in zip(rows,rows[1:]))):
        return rows, [], []
    out = deepcopy(rows)
    changes, flags = [], []
    if 10<duration<=600 and getattr(local,'clock',None) is not None:
        windows = _windows(rows,transcript,duration)
        if hasattr(local,'includes'):
            windows=[i for i in windows if local.includes(i*BAND,(i+1)*BAND)]
        extra = scan_vocals(path,rows,local,cancel,windows)
        if extra:
            changes,flags = _enhanced(out,transcript,extra,local,duration,cancel)
    changes.extend(_readable(out,duration))
    return out, changes, flags
