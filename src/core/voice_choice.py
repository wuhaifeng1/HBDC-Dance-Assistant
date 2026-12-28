"""Recover the leading phrase in a repeat or a simultaneous two-part passage.

The catalogue supplies words, never proof that a take was sung. A repeat
needs matching source context, local phrase clocks and three-part audio
agreement. Competing voices are checked against the actual stereo channels.
"""
from bisect import bisect_left
from collections import defaultdict
from statistics import median
import re

import numpy as np

from backing_parts import _norm, _printed
from ctc_clock import samples
from full_evidence import Local
from full_gaps import _parse, _supported, _valid
from repeat_clock import _align
from reprise import _audible


def _text(row):
    return _norm(_printed(row))


def _plain(row):
    return (not row.get('background') and not row.get('_unmapped') and
            re.fullmatch(r'[\u3400-\u9fff]{3,16}',_text(row)) and
            len(row['words'])==len(_text(row)) and len(set(_text(row)))>=3)


def _window(rows,starts,donor,successor,lag):
    """Distinguish a clipped line from a short competing voice or early cue."""
    times=[round(w['start']+lag,3) for w in donor['words']]
    s,e=times[0],times[-1]
    key=_text(donor)
    j=bisect_left(starts,s-.40)
    if j and rows[j-1]['end']>s+.27:
        return
    if j>=len(rows) or starts[j]>e+.12:
        return 'gap',j,0
    old=rows[j]
    seen=_text(old)
    if len(seen)<2 or len(seen)>=len(key) or len(seen)!=len(old['words']):
        return
    if j+1<len(rows) and starts[j+1]<e+.06:
        return
    cut=len(key)-len(seen)
    if key.startswith(seen) or key.endswith(seen):
        off=0 if key.startswith(seen) else cut
        if all(abs(w['start']-u)<.27 for w,u in zip(old['words'],times[off:])):
            return 'clip',j,off
        return
    if len(seen)>.60*len(key) or len(seen)<3 or old['end']>e+1.15:
        return
    if successor and _text(successor).startswith(seen):
        if (j+1<len(rows) and _text(successor)==seen+_text(rows[j+1])
                and abs(rows[j+1]['start']-successor['words'][len(seen)]['start']-lag)<.25):
            return 'early',j,0
        return
    if not set(seen).isdisjoint(key) or old['start']<s+.18:
        return
    return 'conflict',j,0


def _runs(src,rows,duration):
    # Source time may belong to an uncut or slower publication. Test only
    # repeated, contiguous text pairs and derive the lag from this recording.
    # Printed rows may wrap at different characters than the provider's LRC.
    source=''.join(_text(r) for r in src if not r.get('background'))
    texts=[_text(r) for r in rows]
    starts=[r['start'] for r in rows]
    loc=defaultdict(list)
    for i,t in enumerate(texts):
        if len(t)>=4 and len(set(t))>=3 and t in source:
            loc[t].append(i)
    pairs=[(i,starts[j]-starts[i]) for x in loc.values() if 2<=len(x)<=9
           for i in x for j in x if starts[j]-starts[i]>8]
    jobs={}
    for i,d in enumerate(rows):
        if (not _plain(d) or len(d['words'])<4 or not .9<=d['end']-d['start']<=6.2
                or not (i and source.count(texts[i-1]+texts[i])>=2 or
                        i+1<len(rows) and source.count(texts[i]+texts[i+1])>=2)):
            continue
        nearby=[(k,lag) for k,lag in pairs if k!=i and abs(starts[k]-starts[i])<=15]
        tried=[]
        for k,seed in nearby:
            if abs(starts[k]-starts[i])>8 or any(abs(seed-u)<.4 for u in tried):
                continue
            support=[(m,v)for m,v in nearby if abs(v-seed)<=.32]
            if len({texts[h] for h,_ in support})<2:
                continue
            lag=round(median(v for _,v in support),3)
            tried.append(lag)
            s=d['start']+lag
            if s+.7>duration or d['end']+lag>duration+.3:
                continue
            nxt=rows[i+1] if i+1<len(rows) else None
            match=_window(rows,starts,d,nxt,lag)
            if not match:
                continue
            kind,j,off=match
            if kind in ('conflict','early') and (len(support)<3 or not nxt):
                continue
            if kind=='gap' and j<len(rows) and _text(rows[j])==texts[i] and starts[j]-s<4.:
                continue
            jobs[i,round(s,1)]=(len(support),d,nxt,lag)
    return sorted(jobs.values(),key=lambda z:(-z[0],z[1]['start']))[:14]


def _confidence(v):
    return sum(q for _,q,_ in v)/len(v)


def _double(r,decoder):
    """Independent windows for words attributed to just one channel."""
    n=len(r['words'])
    a=decoder(r,1.,1.31)
    if (not _valid(a,n) or _confidence(a)<-4 or
            sum(q>=-6 and rank<=4 for _,q,rank in a)<.50*n):
        return
    b=decoder(r,.96,1.52)
    if not _valid(b,n) or _confidence(b)<-4.2:
        return
    if sum(max(u[2],v[2])<=22 and min(u[1],v[1])>=-8.6 for u,v in zip(a,b))<.70*n:
        return
    times=[round((u[0]+v[0])/2,3) for u,v in zip(a,b)]
    if (max(abs(u[0]-v[0]) for u,v in zip(a,b))>.14
            or any(not .07<=v-u<=1.2 for u,v in zip(times,times[1:]))
            or not _audible(decoder.x,times)):
        return
    return times


def _repeat(d,lag,x,local,channels):
    times=np.asarray([w['start'] for w in d['words']])
    match=_align(x,times,lag)
    extended=False
    if not match and len(times)<=5:
        match=_align(x,np.array([times[0]+.04,times[0]+2.30]),lag)
        extended=True
    if not match or abs(match[0]-lag)>.21:
        return
    shift,similarity=match
    expected=np.round(times+shift,3).tolist()
    r=dict(d,start=expected[0],end=round(d['end']+shift,3))
    if not _audible(local.x,expected):
        return
    for side in channels:
        if extended or similarity<.51:
            heard=_double(r,side)
            if (not heard or max(abs(u-v)for u,v in zip(heard,expected))>.27
                    or _confidence(side(r,1.,1.31))<-3.2
                    or any(_norm(w['text']) in ('不','没','无','别','未') and (h[2]>4 or h[1]<-5)
                           for w,h in zip(d['words'],side(r,1.,1.31)))):
                continue
            views=side(r,1.,1.31),side(r,.96,1.52)  # Cached by _double.
        else:
            views=_agree(r,expected,local,side)
            if not views:continue
        return expected,similarity,views


def _agree(r,expected,local,side):
    a,b=local(r,1.,1.31),side(r,1.,1.31)
    n=len(expected)
    if not (_valid(a,n) and _valid(b,n)):
        return
    agree=good=0
    for u,v,goal in zip(a,b,expected):
        agree+=abs(u[0]-v[0])<=.18 and abs((u[0]+v[0])*.5-goal)<=.22
        good+=any(h[2]<=5 and h[1]>=-6 and abs(h[0]-goal)<=.23 for h in (u,v))
    if any(_norm(w['text']) in ('不','没','无','别','未') and
           not any(h[2]<=4 and h[1]>=-5 and abs(h[0]-goal)<=.18 for h in (u,v))
           for w,u,v,goal in zip(r['words'],a,b,expected)):
        return
    if (good<.6*n or agree<.58*n or min(_confidence(a),_confidence(b))<-7.0
            or max(_confidence(a),_confidence(b))<-3.4):
        return
    return a,b


def _clip_heard(views,times,offset,kept):
    """Evidence for retained words cannot validate an unobserved pickup."""
    missing=[j for j in range(len(times)) if not offset<=j<offset+kept]
    strong=0
    for j in missing:
        hits=[v[j] for v in views if abs(v[j][0]-times[j])<=.23]
        if not any(rank<=18 and q>=-8 for _,q,rank in hits):return False
        strong+=any(rank<=5 and q>=-6 for _,q,rank in hits)
    return strong>=.6*len(missing)


def _partial_pickup(d,views,times,offset):
    # A take can omit the very first syllable. Rescue only a continuous
    # multi-word pickup, with support for EVERY included word in both views.
    if offset<4 or _norm(d['words'][0]['text']) in '不没无别未莫勿非难否又只再还':
        return False
    if _clip_heard(views,times,1,len(times)-1):return False
    for k in range(1,offset):
        stamps=[v[k] for v in views]
        if (len(stamps)<2 or any(abs(u-times[k])>.135 or rank>8 or q< -7
                                 for u,q,rank in stamps)
                or max(u for u,_,_ in stamps)-min(u for u,_,_ in stamps)>.10):
            return False
    return True


def _free(part,occupied):
    return all(part['end']<=z['start'] or z['end']<=part['start'] for z in occupied)


def _change(start,end,count,added,detail,kind='声部校正'):
    return dict(kind=kind,start=start,end=end,words=count,addedRows=added,detail=detail)


def _restore_repeat(rows,d,nxt,result,channels,local,duration,occupied,transcript,issues):
    ts,similarity,views=result
    shift=ts[0]-d['start']
    match=_window(rows,[q['start']for q in rows],d,nxt,shift)
    if not match:
        return
    kind,j,off=match
    replace=kind in ('clip','conflict')
    old=None if kind=='gap' else rows[j]
    s=ts[0]
    extra=[]
    revision=None
    partial=False
    if not _free(dict(start=s,end=ts[-1]+.55),occupied):
        return
    if kind=='clip':
        if not _clip_heard(views,ts,off,len(old['words'])):
            if not _partial_pickup(d,views,ts,off):
                issues.append(dict(kind='声部冲突待辨',start=s,end=min(duration,ts[-1]+.35),
                                   detail='复唱中已显示的部分吻合，但拟补的句首或句尾缺乏发声依据，保留原词。'))
                return
            ts=ts[1:];off-=1;partial=True
            d=dict(d,words=d['words'][1:])
        for k,w in enumerate(old['words']):
            ts[off+k]=w['start']
    elif kind=='conflict':
        if similarity<.59:
            return
        # Keep a genuinely simultaneous phrase in the second lane. A forced
        # path for an unsupported previous guess is not another singer.
        hit=_double(old,channels[0]) or _double(old,channels[1]) or _double(old,local)
        if hit:
            part=dict(start=hit[0],end=round(hit[-1]+.34,3),text=_printed(old).strip())
            if (part['start']<s-.2 or part['end']>min(duration,ts[-1]+1.1)
                    or not _free(part,occupied)):
                return
            extra.append(part)
        else:
            if _supported(old,[w['start'] for w in old['words']],transcript)[1]:
                return
            for dec in (*channels,local):
                v=dec(old,1.,1.31)
                if not _valid(v,len(old['words'])) or _confidence(v)>-6:
                    return
    elif kind=='early':
        if similarity<.59:
            return
        aligned=[round(w['start']+shift,3) for w in nxt['words'][:len(old['words'])]]
        if (not .28<=aligned[0]-old['start']<=1.25 or aligned[0]<ts[-1]+.08
                or aligned[-1]+.06>min(old['end'],rows[j+1]['start'])):
            return
        revision=dict(old,start=aligned[0],words=[dict(w,start=t)for w,t in zip(old['words'],aligned)])
    low=rows[j-1]['end'] if j else 0.
    right=j+int(replace)
    hi=revision['start'] if revision else rows[right]['start'] if right<len(rows) else duration
    # A slightly overlong previous vowel can stop at the new phrase without
    # changing any previously measured onset.
    if (ts[0]<0 or ts[0]<low-.23 or j and rows[j-1]['words'][-1]['start']+.09>ts[0]
            or ts[-1]+.09>hi or any(y-x<.08-1e-6 for x,y in zip(ts,ts[1:]))):
        return
    end=round(min(hi,ts[-1]+.55),3)
    if kind=='clip':
        end=round(min(hi,max(end,old['end'])),3)
    proposal=dict(start=ts[0],end=end,words=[dict(text=w['text'],start=u)for w,u in zip(d['words'],ts)])
    if kind=='clip':
        # Matching uses normalized words. Keep original spelling, spaces and punctuation.
        for k,w in enumerate(old['words']):
            proposal['words'][off+k]['text']=w['text']
    if low>ts[0]:
        rows[j-1]=dict(rows[j-1],end=ts[0])
    if revision:
        rows[j]=revision
    rows[j:right]=[proposal]
    delta=len(ts)-(len(old['words']) if replace else 0)
    reason='两轮原词顺序、分段频谱和本轮人声位置吻合。'
    if extra:reason+='已把同时唱出的原句移到副行。'
    if partial:reason+='首字发声不清，只补回两次听辨均支持的后续字词，请回听句首。'
    if kind=='conflict' and not extra:reason+='原短句在本轮未获发声支持，已改为本轮主唱。'
    event=_change(ts[0],end,delta,int(not replace),reason,'声部补句' if kind=='gap' else '声部校正')
    event.update(reference=d['start'],similarity=round(similarity,3))
    if partial:event['partialPickup']=True
    return event,extra


def _compressed(rows):
    """Find a long phrase squeezed into the pickup of a different voice."""
    for i,(r,q) in enumerate(zip(rows,rows[1:])):
        if not (_plain(r) and _plain(q)) or len(r['words'])<5:
            continue
        time=q['start']-r['start']
        if (.32<time<.15*len(r['words']) and q['start']-r['end']<.12
                and len(q['words'])<=10 and q['end']-q['start']<=4
                and not (_text(r) in _text(q) or _text(q) in _text(r))):
            yield i


def _separate(r,q,channels,limit,occupied):
    def view(row):
        return dict(row,end=round(min(limit,row['start']+min(4,len(row['words'])*.43+.1)),3))
    def measure(row):
        readings=[dec(row,1.,1.31) for dec in channels]
        if not all(_valid(h,len(row['words'])) for h in readings):return
        best=max(range(2),key=lambda j:_confidence(readings[j]))
        hits=readings[best]
        # Opposite channels must each favour one phrase by a clear margin.
        if (_confidence(hits)<-3 or _confidence(hits)-_confidence(readings[1-best])<3
                or sum(h[2]==0 for h in hits)<.55*len(hits)):return
        times=_double(row,channels[best])
        if not times or abs(times[0]-row['start'])>.38:return
        return best,times
    first=measure(view(r))
    if not first or first[1][-1]<q['start']+.35:return
    second=measure(view(q))
    if (not second or first[0]==second[0] or second[1][-1]>q['end']+.15
            or first[1][-1]+.15>limit or first[1][0]<0):return
    # Keep the shorter, on-time main phrase in place. The other phrase
    # no longer has to fit in the <1s left before the main pickup.
    part=dict(start=first[1][0],end=round(min(limit,first[1][-1]+.35),3),text=_printed(r).strip())
    if _free(part,occupied):return part


def restore(p,a,t,rows,local,transcript):
    """Use original channels to disambiguate simultaneous or clipped lines."""
    unchanged=rows,[],[],[]
    rec=p.get('record') or {}
    duration=a['duration']
    if (p.get('mode')!='online' or not rec.get('titleMatch') or rec.get('artistConflict')
            or t.get('sidecar') or t.get('borrowed') or a.get('embedded') or p.get('noteOverlap')
            or (p.get('fullLyrics') or {}).get('locked') or not 20<=duration<=900
            or not 4<=len(rows)<=400 or not t.get('path') or not getattr(local,'clock',None)
            or not any(_plain(r) for r in rows)):
        return unchanged
    # _runs only counts recurrences. Each candidate word comes from a row
    # already present in this recording and has to pass the local audio test.
    src=_parse(p.get('_repeatWitness') or p.get('fullReference') or '',t.get('title','')) or p.get('_mappedLines') or []
    jobs=_runs(src,rows,duration) if 4<=len(src)<=350 else []
    squeezed=list(_compressed(rows))[:3]
    if hasattr(local,'includes'):
        jobs=[job for job in jobs if local.includes(job[1]['start']+job[3],job[1]['end']+job[3])]
        squeezed=[i for i in squeezed if local.includes(rows[i]['start'],rows[i+1]['end'])]
    if not (jobs or squeezed):return unchanged
    local.cancel()
    try:x=samples(t['path'],stereo=True)
    except (OSError,RuntimeError,ValueError):return unchanged
    if abs(len(x)/16000-duration)>.075:return unchanged
    occupied=list(p.get('backing') or [])
    out=list(rows)
    additions=[];issues=[];extra=[]
    channels=[Local(local.clock,x[:,i],local.cancel) for i in range(2)]
    for i in reversed(squeezed):
        local.cancel()
        r,q=rows[i:i+2]
        limit=rows[i+2]['start'] if i+2<len(rows) else duration
        if (not _free(dict(start=r['start']-.38,end=limit),occupied)
                or limit<q['start']+.55):continue
        part=_separate(r,q,channels,limit,occupied)
        if not part:
            issues.append(dict(kind='声部冲突待辨',start=r['start'],end=q['end'],
                               detail='多字短句紧接另一句，两个声道无法确认是否同时演唱，保留原词。'))
            continue
        extra.append(part);occupied.append(part)
        del out[i]
        event=_change(part['start'],part['end'],0,0,'左右声道分别确认两句同时演唱，压缩的原句移至副行，后句时间不变。','叠唱分行')
        event['displayWords']=len(r['words'])
        additions.append(event)

    # Keep the windows and reference frozen; repairs cannot vote for any
    # further repair. Bound the number of decoder calls on dense repeats.
    for _,d,nxt,lag in jobs[:9]:
        local.cancel()
        if not _free(dict(start=d['start']+lag-.22,end=d['end']+lag),occupied):continue
        result=_repeat(d,lag,x,local,channels)
        if not result:continue
        if not _supported(d,result[0],transcript)[0]:
            issues.append(dict(kind='声部冲突待辨',start=result[0][0],end=result[0][-1],
                               detail='复唱频谱相似，但本轮听写用词有分歧，保留原词。'))
            continue
        proposal=list(out)
        change=_restore_repeat(proposal,d,nxt,result,channels,local,duration,occupied,transcript,issues)
        if not change:continue
        event,parts=change
        # Disjoint donor hypotheses may disagree about a single phrase.
        # Never let a later candidate overwrite an accepted correction.
        if any(min(e['end'],event['end'])-max(e['start'],event['start'])>.23
               for e in additions):continue
        out=proposal;additions.append(event)
        occupied.extend(parts);extra.extend(parts)
    return out,additions,issues,sorted(extra,key=lambda q:q['start'])

