"""Verify a clipped edge against a full phrase elsewhere in this recording.

The repeated fragment fixes the search window, never the text decision.
Two local alignments and either unprompted words or a three-part spectral
match of the missing section must agree. Existing word onsets are immutable.
"""
from collections import defaultdict
from statistics import median
import re

import numpy as np

from ctc_clock import cues
from full_gaps import _key, _parse, _supported, _valid, _words
from repeat_clock import _align
from reprise import _audible


# A subject or a negation can change just one occurrence of a chorus.
_SENSITIVE = set(("i im ive ill id me my mine myself we us our you your yours youre "
                  "he hes his him she shes her hers they them their it its mr mrs miss sir "
                  "no not nor none never nobody nothing neither without cannot dont wont "
                  "isnt arent wasnt werent didnt doesnt havent hasnt hadnt wouldnt couldnt shouldnt cant mustnt "
                  "너 나 내 네 그 넌 난 안 못 없").split())


def _sensitive(keys):
    return (any(w in _SENSITIVE for w in keys)
            or bool(re.search(r'[我你妳您他她它祂咱俺哥姐爸妈爹娘不没沒無无未勿别別非莫否]|'
                              r'没有|從未|아니|않|없|너희|우리|彼女|ない', ''.join(keys))))


def _sources(p,t,rows):
    initial = cues(p.get('lrc') or '') or rows
    # Never let a repair made in this pass become a donor.
    retimed = defaultdict(list)
    for r in rows:
        retimed[tuple(_words(r))].append(r)
    for r in initial:
        if not r.get('echo'):
            near = [q for q in retimed[tuple(_words(r))] if abs(q['start']-r['start'])<.65]
            yield (near[0] if len(near)==1 else r), True
    selected = next((lines for kind,lines,*_ in p.get('_layouts') or []
                     if kind == 'selected'), None)
    if not selected and (p.get('record') or {}).get('titleMatch'):
        selected = _parse(p.get('fullReference'), t.get('title',''))
    for r in selected or []:
        if not r.get('_unmapped'):
            yield r, False


def _plan(p,t,rows,duration):
    by_edge = defaultdict(list)
    for row,live in _sources(p,t,rows):
        words = row['words']
        if not 5 <= len(words) <= 28 or not all(_words(row)):
            continue
        if re.search(r'[()（）\[\]<>]', ''.join(w['text'] for w in words)):
            continue
        keys = tuple(_words(row))
        for head in (True,False):
            anchor = keys[-3:] if head else keys[:3]
            by_edge[head,anchor].append((keys,row,live))
    items=[]
    for i,row in enumerate(rows):
        words = row['words']
        keys = tuple(_words(row))
        n = len(keys)
        if not 3 <= n <= 24 or len(set(keys)) < 2 or not all(keys):
            continue
        for head in (True,False):
            prev = rows[i-1] if i else None
            nxt = rows[i+1] if i+1 < len(rows) else None
            low = (prev['end'] if prev else 0.) if head else row['end']
            high = row['start'] if head else (nxt['start'] if nxt else duration)
            if high-low < .55:
                continue
            choices = defaultdict(list)
            anchor = keys[-3:] if head else keys[:3]
            for whole,source,live in by_edge.get((head,anchor),()):
                count = len(whole)-n
                if not 2 <= count <= 11 or (whole[-n:] if head else whole[:n]) != keys:
                    continue
                donor = source['words']
                common = donor[-n:] if head else donor[:n]
                edge = donor[:count] if head else donor[n:]
                aligned = list(zip(words,common))
                aligned = aligned[:3] if head else aligned[-3:]
                deltas = [x['start']-y['start'] for x,y in aligned]
                lag = median(deltas)
                if live and (abs(lag)<7 or max(deltas)-min(deltas)>.32):
                    continue
                if not live and abs(lag)>1.2:
                    continue
                extra = whole[:count] if head else whole[n:]
                nearby = tuple(_words(prev if head else nxt)) if (prev if head else nxt) else ()
                if (nearby[-count:] if head else nearby[:count]) == extra:
                    continue
                times = [w['start']+lag for w in edge]
                if times[0]<low-.32 or times[-1]>high-.05 or times[-1]-times[0]>6:
                    continue
                choices[extra].append((live,max(deltas)-min(deltas),edge,lag))
            if len(choices)!=1:
                continue
            extra,options=next(iter(choices.items()))
            if _sensitive(extra) or len(set(extra))<2:
                continue
            live,spread,edge,lag=min(options,key=lambda x:(not x[0],x[1]))
            items.append((i,head,edge,lag,live,spread))
    return sorted(items,key=lambda x:(not x[4],x[5],-len(x[2])))[:8]


def _direct(events,times,keys):
    nearby = [(t,_key(w)) for t,w,q in events if q>=.48 and times[0]-.17<=t<=times[-1]+.17 and _key(w)]
    if _sensitive([w for _,w in nearby]):
        return False
    if len(nearby)<len(keys):
        return False
    return any(all(k==w and abs(t-u)<=.23 for (t,k),u,w in zip(nearby[i:],times,keys))
               for i in range(len(nearby)-len(keys)+1))


def _check(row,head,edge,lag,live,local,tx,duration):
    old=row['words'][:3] if head else row['words'][-3:]
    sample=edge+old if head else old+edge
    # Projector and recogniser must compare the same glyphs. The model
    # includes many traditional forms as labels but rarely emits them.
    # Keep the donor text untouched and convert only the acoustic query.
    if any(re.search('[一-龥]',w['text']) for w in sample) and not any(
            re.search('[ぁ-ヺ가-힣]',w['text'])for w in sample):
        from backing_parts import _norm
        def acoustic(w):
            k=_key(w['text'])
            if len(k)==1 and re.fullmatch('[一-龥]',k):
                simplified=_norm(k)
                if len(simplified)==1 and simplified!=k:return dict(w,text=simplified)
            return w
        sample=[acoustic(w) for w in sample]
    expected=[w['start']+lag for w in edge]
    missing=[_key(w['text']) for w in (sample[:-3] if head else sample[3:])]
    start=max(0.,expected[0] if head else old[0]['start'])
    end=min(duration,old[-1]['start']+.4 if head else expected[-1]+.55)
    if end-start>10. or end-start<.65:
        return
    probe=dict(start=round(start,3),end=round(end,3),words=sample)
    views=[local(probe,1.,1.31),local(probe,.965,1.54)]
    if not all(_valid(v,len(sample)) for v in views):
        return
    parts=[]
    for view in views:
        context=view[-3:] if head else view[:3]
        if sum(abs(v[0]-w['start'])<=.18 and v[2]<=12 and v[1]>=-7
               for v,w in zip(context,old))<2:
            return
        parts.append(view[:-3] if head else view[3:])
    if any(abs(u[0]-v[0])>.145 for u,v in zip(*parts)):
        return
    times=[round((u[0]+v[0])/2,3) for u,v in zip(*parts)]
    if (not _audible(local.x,times) or max(abs(u-v)for u,v in zip(times,expected))>.46
            or any(not .08<=v-u<=1.9 for u,v in zip(times,times[1:]))):
        return
    reliable=[all(h[1]>=-6 and h[2]<=10 for h in pair) for pair in zip(*parts)]
    if not reliable[0] or not reliable[-1] or sum(reliable)<.6*len(edge):
        return
    if not _supported(dict(words=edge),times,tx)[0]:
        return
    # A conflicting local subject or negative takes precedence over a
    # similar instrumental passage, even if all timing checks pass.
    if _sensitive([_key(w) for t,w,q in tx if times[0]-.08<=t<=times[-1]+.1 and q>=.62]):
        return
    if _direct(tx,times,missing):
        return times,'独立听写与两次局部对齐吻合。'
    if not live or times[-1]-times[0]<.90 or len(edge)<3:
        return
    # Evaluate only the proposed edge, not the already-visible chorus.
    # The two identical views are a zero-copy mono input to the existing
    # spectrum checker. It removes stationary energy and checks each third.
    mono=np.asarray(local.x)
    if mono.ndim!=1:
        return
    support=_align(np.broadcast_to(mono[:,None],(len(mono),2)),
                   np.array([w['start']for w in edge]),lag)
    if not support or support[1]<.52:
        return
    if any(abs(w['start']+support[0]-t)>.235 for w,t in zip(edge,times)):
        return
    return times,'同曲另一次演唱的三段频谱与两次局部对齐吻合。'


def repair(p,a,t,rows,local,transcript):
    """Only add independently verified words in the free space near a line."""
    if (not rows or not local or t.get('sidecar') or t.get('borrowed')
            or a.get('embedded') or p.get('mode')!='online' or p.get('noteOverlap')
            or p.get('backing') or (p.get('fullLyrics') or {}).get('locked')
            or any(r.get('echo') for r in rows)
            or any(x['end']>y['start']+.0001 for x,y in zip(rows,rows[1:]))):
        return rows,[],[]
    duration=a['duration']
    out=list(rows)
    changes=[]
    jobs=_plan(p,t,rows,duration)
    done=set()
    for i,head,edge,lag,live,_ in sorted(jobs,key=lambda x:-x[0]):
        if i in done:
            continue
        answer=_check(rows[i],head,edge,lag,live,local,transcript,duration)
        if not answer:
            continue
        times,detail=answer
        row=out[i]
        low=(out[i-1]['end'] if i else 0.) if head else row['end']
        high=row['start'] if head else (out[i+1]['start'] if i+1<len(out) else duration)
        if times[0]<low or times[-1]+.10>high:
            continue
        words=[dict(start=u,text=w['text'])for u,w in zip(times,edge)]
        stop=round(min(high,times[-1]+.52),3)
        piece=dict(start=times[0],end=stop,words=words)
        combined=words+row['words'] if head else row['words']+words
        width=sum(1 if ord(c)>255 else .46 for w in combined for c in w['text'])
        separate=width>16 or (high-times[-1] if head else times[0]-low)>1.
        if separate:
            out.insert(i if head else i+1,piece)
        else:
            old=row['words'][0 if head else -1]['text']
            new=words[-1 if head else 0]
            x,y=(new['text'],old) if head else (old,new['text'])
            if re.search('[a-zA-Z]$',x) and re.match('[a-zA-Z]',y):
                new['text']=x+' ' if head else ' '+y
            out[i]=dict(row,start=times[0] if head else row['start'],
                        end=row['end'] if head else stop,words=combined)
        done.add(i)
        changes.append(dict(kind='复唱首尾',
                            start=times[0],end=stop,words=len(words),
                            addedRows=int(separate),detail=('补回句首。' if head else '补回句尾。')+detail))
    return out if changes else rows,changes,[]

