"""Third pass on a single recording. All edit windows are [start, end)."""
from bisect import bisect_left
from collections import Counter
from itertools import groupby
from math import isfinite
from statistics import median
from typing import NamedTuple


class Beat(NamedTuple):
    time: float
    position: int
    meter: int
    link: bool
    confidence: float
    level: str
    accent: float
    kick: float


_COLUMNS = ('beats', 'beatPositions', 'beatMeters', 'beatLinks', 'beatConfidence',
            'beatLevels', 'accents', 'kickStrength')
_DYNAMIC = {'splice', 'unknown', 'meter'}
_GRID = {'missingPulse', 'fastRun', 'untracked'}
AUTO_KINDS = _GRID | {'unknown', 'splice', 'repeat'}


def _bounds(song, start, end):
    duration = float(song['duration'])
    lo = float(start)
    hi = duration if end is None else min(float(end), duration)
    if not (isfinite(lo) and isfinite(hi) and 0 <= lo < hi):
        raise ValueError('请指定曲目时长以内的起止时间。')
    return lo, hi


def _beats(song):
    n = len(song['beats'])
    data = dict(song)
    data.setdefault('beatMeters', [song['meter']]*n)
    data.setdefault('beatLinks', [i+1<n for i in range(n)])
    data.setdefault('beatConfidence', [0.]*n)
    if any(len(data[k]) != n for k in _COLUMNS):
        raise ValueError('拍点与拍位记录不一致，请先重新检测该曲节拍。')
    return [Beat(*values) for values in zip(*(data[k] for k in _COLUMNS))]


def _parts(rows):
    """Keep each count inside one continuous passage with one meter."""
    lo = 0
    for i, row in enumerate(rows):
        if not row.link or i+1==len(rows) or row.meter != rows[i+1].meter:
            yield lo, i+1
            lo = i+1


def _protected(first, last, protected):
    return any(first < end and last >= start for start,end in protected)


def _auto(rows, left, right, issues, protected):
    """Bridge a short hole or a misplaced repeated figure on a regular pulse."""
    result = list(rows)
    times = [b.time for b in rows]
    spans, jumps, solved = [], set(), set()
    for missing, group in groupby(range(len(rows)), key=lambda i: not rows[i].position):
        if missing:
            indices = list(group)
            spans.append((indices[0], indices[-1]+1, 'unknown', None))
    for ev in issues:
        if ev.get('kind')=='repeat':
            spans.append((bisect_left(times,ev['start']-.001),
                          bisect_left(times,ev['end']+.006),'repeat',ev))
        elif ev.get('kind')=='splice':
            jumps.add(bisect_left(times,ev['start']-.001)+1)
    # A single jump may be an intentional edit. Only fix a weak run
    # bracketed by two jumps that return to the same count.
    boundaries = sorted(jumps)
    spans.extend((a,b,'splice',None) for a,b in zip(boundaries,boundaries[1:]))
    for a, b, kind, ev in spans:
        if a<left or b>right or a>=b:
            continue
        if _protected(times[a],times[b-1],protected):
            continue
        meter = rows[a].meter
        if b-a > 3*meter:
            continue
        missing = kind=='unknown'
        pickup = missing and a==0
        if pickup:
            # A metrical pickup can be counted back from two stable bars.
            # Do not extend this rule through an internal pause or a fadeout.
            if b+2*meter>len(rows):
                continue
            anchors = range(b,b+2*meter)
            around = rows[:b+2*meter]
        else:
            if a<2 or b+2>len(rows):
                continue
            around = rows[a-2:b+2]
            anchors = (a-2,a-1,b,b+1)
        support = [rows[i].confidence for i in anchors]
        if (min(support)<.4 or median(support)<.5 or any(not rows[i].position for i in anchors)
                or any(r.meter!=meter for r in around) or not all(r.link for r in around[:-1])):
            continue
        steps = [y.time-x.time for x,y in zip(around,around[1:])]
        step = median(steps)
        if max(abs(v/step-1) for v in steps)>.16:
            continue
        def expected(i):
            return (rows[b].position-1+i-b)%meter+1
        if any(rows[i].position!=expected(i) for i in anchors):
            continue
        if not missing:
            # A repeat by itself cannot overrule a continuous, measured count.
            if (max(r.confidence for r in rows[a:b]) >= (.8 if ev else .5)
                    or (ev and b-a<2)
                    or any(e['kind']=='phaseAmbiguity' and not _outside(e,times[a],times[b-1]+.001)
                           for e in issues)
                    or any(rows[i].position==expected(i) for i in range(a,b))):
                continue
            if ev:solved.add(id(ev))
        strength = min(.75,min(support))
        for i in range(a,b):
            result[i] = rows[i]._replace(position=expected(i),confidence=strength)
    return result, solved


def _fill(audio, before, after, steps):
    """Confirm every missing attack locally. Do not count through a break."""
    import beat_strength, full_rhythm
    lo,hi = before[-1].time, after[0].time
    start = max(0, round((before[0].time-1)*full_rhythm.RATE))
    clip = audio[start:round((after[-1].time+1)*full_rhythm.RATE)]
    onset,_,energy = full_rhythm._measure(clip)
    offset = start/full_rhythm.RATE
    def frame(t):return round((t-offset)*full_rhythm.FPS)
    sound = energy[frame(lo):frame(hi)]
    if not len(sound) or (sound<.026).mean()>.4:
        return
    step = (hi-lo)/steps
    radius = round(min(.045,.1*step)*full_rhythm.FPS)
    points = []
    for k in range(1,steps):
        j = frame(lo+k*step)
        window = onset[j-radius:j+radius+1]
        peak = j-radius+int(window.argmax())
        if onset[peak]<.45 or onset[peak]-median(onset[j-2*radius:j+2*radius+1])<.18:
            return
        points.append(round(offset+peak/full_rhythm.FPS,3))
    grid = [r.time for r in before]+points+[r.time for r in after]
    levels = beat_strength.analyze(clip,[t-offset for t in grid])
    out = [before[-1]._replace(link=True)]
    for i,t in enumerate(points,len(before)):
        if levels['beatLevels'][i]=='light':return
        prev = out[-1]
        out.append(Beat(t,prev.position%prev.meter+1,prev.meter,True,.5,
                        levels['beatLevels'][i],levels['accents'][i],levels['kickStrength'][i]))
    return out


def _grid(rows, issues, left, right, protected, path, duration, cancel):
    """Try a different count only in the specific intervals flagged in round two."""
    times = [r.time for r in rows]
    solved, windows = set(), []
    audio = None
    # Work backwards so the original indices to the left remain valid.
    for ev in sorted(issues,key=lambda e:e['start'],reverse=True):
        if ev['kind'] not in _GRID:continue
        i = bisect_left(times,ev['start']-.001)
        j = bisect_left(times,ev.get('end',ev['start'])-.006)
        if i<max(left,2) or j>=min(right,len(times)-2) or i>=j:continue
        lo,hi = times[i],times[j]
        if (abs(lo-ev['start'])>.006 or abs(hi-ev['end'])>.006
                or _protected(lo,hi,protected) or (windows and hi>=windows[-1][0])):
            continue
        m = rows[i].meter
        before,after = rows[max(0,i-m):i+1],rows[j:j+m+1]
        if any(r.meter!=m for r in rows[max(0,i-m):j+m+1]):continue
        if any(not r.position or r.confidence<.4 for r in before+after):continue
        edges = [(r,s) for part in (before,after) for r,s in zip(part,part[1:])]
        if not all(r.link and s.position==r.position%m+1 for r,s in edges):continue
        step = median(s.time-r.time for r,s in edges)
        if any(abs((s.time-r.time)/step-1)>.11 for r,s in edges):continue
        n = round((hi-lo)/step)
        if (not 2<=n<=2*m or abs((hi-lo)/step-n)>.13
                or rows[j].position!=(rows[i].position+n-1)%m+1):
            continue
        if ev['kind']=='fastRun':
            if j-i!=2*n or any(not r.link or abs((s.time-r.time)/step-.5)>.09
                               for r,s in zip(rows[i:j],rows[i+1:j+1])):
                continue
            odd,even = rows[i+1:j:2],rows[i:j+1:2]
            if (any(r.level!='light' or r.confidence>=.7 for r in odd)
                    or any(r.confidence>=.8 and r.position!=(rows[i].position+k-1)%m+1
                           for k,r in enumerate(even))
                    or median(r.accent for r in odd)>.45*median(r.accent for r in even)
                    or median(r.accent for r in even)<.4):
                continue
            change = [r._replace(position=(rows[i].position+k-1)%m+1)
                      for k,r in enumerate(even[:-1])]
            label = '两侧拍速一致，去除 %d 个弱细分拍。'%n
        else:
            if j!=i+1 or path is None:continue
            if audio is None:
                import full_rhythm
                cancel()
                audio = full_rhythm.decode(path,duration)
                cancel()
            change = _fill(audio,before,after,n)
            if not change:continue
            label = '原声起音和前后拍位一致，补入 %d 个拍点。'%(n-1)
        rows[i:j] = change
        solved.add(id(ev))
        windows.append((lo,hi,label))
    return solved,windows


def _count(rows, action, value, path, song, cancel):
    result = []
    if action=='phase' and (value!=int(value) or not 1<=value<=rows[0].meter):
        raise ValueError('起始拍位必须是 1 到 %d 之间的整数。'%rows[0].meter)
    for a,b in _parts(rows):
        part = rows[a:b]
        first = int(value) if a==0 and action=='phase' else part[0].position or 1
        if action=='slower':
            part = part[::2]
            part[-1] = part[-1]._replace(link=rows[b-1].link)
        elif action=='faster':
            expanded = []
            for j, beat in enumerate(part):
                expanded.append(beat)
                if j+1 < len(part):
                    following = part[j+1]
                    midpoint = round((beat.time+following.time)*.5,3)
                    # This subdivision was explicitly requested. Its timing is
                    # only as reliable as the weaker of the two linked anchors.
                    # A hard zero would prevent every bar from opening on stage.
                    support = min(beat.confidence,following.confidence)
                    expanded.append(beat._replace(time=midpoint,confidence=support))
            part = expanded
        for j,r in enumerate(part):
            result.append(r._replace(position=(first-1+j)%r.meter+1))
    if action!='phase' and len(rows)==len(result):
        raise ValueError('该段没有连续拍点，请扩大选区。')
    if action=='faster':
        # Only the inserted beats need levels. Never duplicate the loudness
        # of a neighbouring drum hit or change an existing light.
        import beat_strength, full_rhythm
        original = set(song['beats'])
        cancel()
        x = full_rhythm.decode(path,song['duration'])
        cancel()
        data = beat_strength.analyze(x,[r.time for r in result])
        for i,r in enumerate(result):
            if r.time not in original:
                result[i] = r._replace(level=data['beatLevels'][i],
                                       accent=data['accents'][i],kick=data['kickStrength'][i])
    return result


def _diagnostics(rows):
    for r,s in zip(rows,rows[1:]):
        if r.meter!=s.meter:
            yield dict(kind='meter',start=s.time,end=s.time,
                       detail='此处由每组 %d 拍转为每组 %d 拍。'%(r.meter,s.meter))
        if r.link and r.meter==s.meter and r.position and s.position and s.position!=r.position%r.meter+1:
            yield dict(kind='splice',start=r.time,end=s.time,
                       detail='拍序由 %d 转至 %d，保留两侧落拍。'%(r.position,s.position))
    for unknown, group in groupby(rows,key=lambda r:not r.position):
        if unknown:
            chunk = list(group)
            yield dict(kind='unknown',start=chunk[0].time,end=chunk[-1].time,
                       detail='%d 拍的小节位置未定，只提示节奏。'%len(chunk))


def _finish(song, rows, issues, layers, label, windows=()):
    if rows:
        rows[-1] = rows[-1]._replace(link=False)
    if (any(a.time>=b.time for a,b in zip(rows,rows[1:]))
            or any(not 0<=r.time<song['duration'] or not 0<=r.position<=r.meter for r in rows)):
        raise ValueError('拍点时间或拍位不合适，请调整所选范围。')
    out = dict(song)
    for k,column in enumerate(_COLUMNS):
        out[column] = [r[k] for r in rows]
    meter = song['meter']
    out['downbeats'] = [r.time for r in rows if r.position==1]
    first = Counter(i%meter for i,r in enumerate(rows) if r.position==1 and r.meter==meter)
    out['downbeat'] = first.most_common(1)[0][0] if first else 0
    old = dict(zip(song['beats'],song['beatPositions']))
    now = dict(zip(out['beats'],out['beatPositions']))
    changed = [v for v in now.keys()|old.keys() if old.get(v)!=now.get(v)]
    repair = song.get('beatRepair') or {}
    if repair.get('changes') and old.keys()!=now.keys():
        retained = [item for item in repair['changes']
                    if all(t in now for t in item.get('added',[]))
                    and all(t not in now for t in item.get('removed',[]))]
        if retained:
            out['beatRepair'] = dict(repair,changes=retained,
                                     added=sum(len(v.get('added',[])) for v in retained),
                                     removed=sum(len(v.get('removed',[])) for v in retained))
        else:
            out.pop('beatRepair',None)
    if layers:
        out['countLayers'] = layers
    else:
        out.pop('countLayers',None)
    bars = 0
    for a,b in _parts(rows):
        m = rows[a].meter
        for i in range(a,b-m+1):
            if all(rows[i+j].position==j+1 for j in range(m)):
                bars += 1
    counts = Counter(out['beatLevels'])
    review = dict(song.get('fullReview',{}))
    summary = dict(review.get('rhythm',{}))
    # Model diagnostics for the former grid cannot be copied to a new one.
    for key in ('issues','changes','cached','barEvidence','weakPulse','offGrid','accentChanges'):
        summary.pop(key,None)
    summary.update(beats=len(rows),intervals=max(0,len(rows)-1),meter=meter,
                   bars=bars,barsAfter=bars,countSections=len(layers),
                   unnumbered=out['beatPositions'].count(0),
                   changed=sum(old[v]!=now[v] for v in old.keys()&now.keys()),
                   inserted=len(now.keys()-old.keys()),removed=len(old.keys()-now.keys()),
                   levels={level:counts[level] for level in ('strong','normal','light')})
    summary.setdefault('complete',bool(rows))
    out['fullReview'] = dict(review,rhythm=summary)
    notes = [e for e in issues if e.get('kind') not in _DYNAMIC]
    notes.extend(_diagnostics(rows))
    if windows:
        for a,b,text in windows:
            notes.append(dict(kind='corrected',start=a,end=b,detail=text))
    elif changed:
        notes.append(dict(kind='corrected',start=min(changed),end=max(changed),detail=label))
    out['_rhythmIssues'] = sorted(notes,key=lambda e:e['start'])
    return out


def _outside(ev, lo, hi):
    return ev.get('end',ev['start']) < lo or ev['start']>=hi


def preserve(fresh, saved, start, end):
    """Overlay an earlier edit without importing its lyrics or any other track data."""
    lo,hi = _bounds(fresh,start,end)
    if lo==0 and hi>=fresh['duration']:
        from rhythm_pass import RHYTHM_FIELDS, TIMELINE_FIELDS
        out = dict(fresh)
        for name in RHYTHM_FIELDS+TIMELINE_FIELDS:
            if name in saved:
                out[name] = saved[name]
            elif name in ('countLayers','beatRepair'):
                out.pop(name,None)
        if 'rhythm' in saved.get('fullReview',{}):
            out['fullReview'] = dict(fresh.get('fullReview',{}),rhythm=saved['fullReview']['rhythm'])
            out['_rhythmIssues'] = saved.get('_rhythmIssues',[])
            return out
    rows = _beats(fresh)
    a,b = (bisect_left(fresh['beats'],v) for v in (lo,hi))
    patch = [r for r in _beats(saved) if lo<=r.time<hi]
    if not patch and a!=b:
        raise ValueError('该段未重新找到拍点，请调整所选范围。')
    # Re-analysis can shift the same attack by one or two 20 ms frames
    # across the boundary. Keep the untouched neighbour, not a double hit.
    if patch and a and patch[0].time-rows[a-1].time<.06:
        patch.pop(0)
    if patch and b<len(rows) and rows[b].time-patch[-1].time<.06:
        patch.pop()
    rows[a:b] = patch
    issues = [e for e in fresh.get('_rhythmIssues',[]) if _outside(e,lo,hi)]
    issues += [e for e in saved.get('_rhythmIssues',[]) if not _outside(e,lo,hi)]
    layers = [l for l in fresh.get('countLayers',[]) if _outside(l,lo,hi)]
    layers += [l for l in saved.get('countLayers',[]) if lo<=l['start'] and l['end']<hi]
    return _finish(fresh,rows,issues,sorted(layers,key=lambda x:x['start']),'单曲优化 · 更新所选区间的节拍。')


def needs_work(rhythm,protected=()):
    if not rhythm.get('complete'):return False
    events=rhythm.get('issues',[])
    if any(e.get('kind') in AUTO_KINDS and not _protected(
            e['start'],e.get('end',e['start']),protected) for e in events):return True
    return bool(rhythm.get('unnumbered') and not any(e.get('kind')=='unknown' for e in events))


def apply(song, plan, path, cancel):
    """Return a new catalogue row, or the original object if there is no edit."""
    cancel()
    action = plan['action']
    lo,hi = _bounds(song,plan.get('start',0.),plan.get('end'))
    a,b = (bisect_left(song['beats'],v) for v in (lo,hi))
    issues = plan.get('issues',song.get('_rhythmIssues',[]))
    if action=='rhythm':
        from rhythm_pass import compute
        from rhythm_update import revise
        fields,review = compute(path,song,False,cancel)
        replacement = revise(song,fields,review)
        replacement['_rhythmIssues'] = review.get('issues',[])
        cancel()
        out = preserve(dict(song,_rhythmIssues=issues),replacement,lo,hi)
        out['_rhythmRanges'] = [[lo,hi]]
        return out
    labels = {'phase':'调整起始拍位','slower':'每两拍数一次',
              'faster':'加密计数','auto':'按两侧稳定拍序衔接'}
    if action not in labels:
        raise ValueError('不支持该节拍操作。')
    if a==b:
        if action=='auto':
            return song
        raise ValueError('选区内没有拍点，请调整起止时间。')
    rows = _beats(song)
    ranges = [[lo,hi]]
    windows = []
    if action=='auto':
        protected = plan.get('protected',[])
        updated,solved = _auto(rows,a,b,issues,protected)
        for different,group in groupby(range(a,b),key=lambda i: rows[i]!=updated[i]):
            if different:
                span = list(group)
                windows.append((rows[span[0]].time,rows[span[-1]].time,labels[action]+'。'))
        rows = updated
        if any(e['kind'] in _GRID for e in issues):
            done,changes = _grid(rows,issues,a,b,protected,path,song['duration'],cancel)
            solved.update(done)
            windows.extend(changes)
        if not windows:return song
        issues = [e for e in issues if id(e) not in solved]
        ranges = [[u,min(hi,v+.001)] for u,v,_ in sorted(windows)]
    else:
        part = _count(rows[a:b],action,float(plan.get('value',0)),path,song,cancel)
        if rows[a:b]==part:
            return song
        rows[a:b] = part
        issues = [e for e in issues if _outside(e,lo,hi)]
    layers = song.get('countLayers',[])
    if action=='auto' and len(rows)!=len(song['beats']):
        layers = [l for l in layers if all(_outside(l,u,v) for u,v in ranges)]
    if action in ('slower','faster'):
        layers = [l for l in layers if _outside(l,lo,hi)]
    cancel()
    out = _finish(song,rows,issues,layers,'单曲优化 · '+labels[action]+'。',windows)
    out['_rhythmRanges'] = ranges
    if action in ('slower','faster') and lo==0 and hi==song['duration']:
        periods = [y.time-x.time for x,y in zip(rows,rows[1:]) if x.link]
        if periods:
            out['bpm'] = round(60/median(periods),2)
    return out
