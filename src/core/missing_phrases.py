"""Measure individual omitted phrases in a locally anchored, selected edition.

Search a short window at the actual line, not the next occurrence of the
refrain. A release timestamp is a hint and never becomes a word timestamp.
Freeze the candidate set before making changes, including clipped line ends.
"""
from bisect import bisect_left
from collections import Counter
from difflib import SequenceMatcher
from statistics import median
import re

from backing_parts import _FORBIDDEN, _duplicate, _norm, _printed
from ctc_clock import cues
from full_gaps import _supported, _valid
from gap_recovery import _target_language
from reprise import _audible
from timeline_repair import _CREDITS


def _tokens(row):
    return tuple(_norm(w['text']) for w in row['words'])


def _clock(s,near):
    left=[(s-x,y-x) for _,x,y in near if .5<s-x<=25 and abs(y-x)<=.83][-3:]
    right=[(x-s,y-x) for _,x,y in near if .5<x-s<=25 and abs(y-x)<=.83][:3]
    if left and right:
        if abs(median(d for _,d in left)-median(d for _,d in right))>.57:return
    elif not (s<14 and len(right)>=2 and right[0][0]<=8 and
              max(d for _,d in right)-min(d for _,d in right)<.43):return
    return median(d for _,d in left+right),bool(left and right)


def _lead(r):
    text=_printed(r).strip()
    if not text or _CREDITS.search(text) or _FORBIDDEN.search(text):return
    if re.search('[()（）]',text):
        # Ignore a parenthesised response unless it is a separate short
        # code switch. It must then pass the same test on its own syllables.
        tail=re.fullmatch(r'([^()（）]+?)\s*[(（]([^()（）]+)[)）]',text)
        if not tail:return
        if not (re.fullmatch('[一-龥]{2,4}',tail[2]) and re.fullmatch(r"[^一-龥]+",tail[1])):return
    return r


def _jobs(p,a,t,rows):
    layout=next((z for z in p['_layouts'] if z[0]=='selected'),None)
    if not layout:return []
    _,src,near,direct=layout
    if not (6<=len(src)<=350 and len(near)>=6 and len(direct)>=3
            and len({_tokens(src[j]) for j,_,_ in near})>=4):return []
    starts=[r['start'] for r in rows]
    live=[_tokens(r) for r in rows]
    known=Counter(live)
    guide=[(w['start'],_norm(w['text'])) for r in cues(a.get('lrc','')) for w in r['words']]
    matched={j for j,_,_ in near}
    result=[]
    for i,raw in enumerate(src):
        if i in matched or raw.get('_unmapped') or raw.get('background') or raw.get('echo'):continue
        s,e=raw['start'],raw['end']
        if not .5<=s<a['duration']-.55 or not .85<=e-s<=10:continue
        clock=_clock(s,near)
        if not clock:continue
        delta,bounded=clock
        r=_lead(raw)
        if not r:continue
        key=_tokens(r)
        n=len(key)
        if (not 3<=n<=15 or not all(key) or len(set(key))<2
                or not re.fullmatch('[a-z一-龥가-힣]+',''.join(key))):continue
        # Language is a property of the passage. Testing a short English
        # response alone often rejects an otherwise well-identified song.
        if t.get('groupDance'):
            pre=[w for z in src[max(0,i-2):i] for w in _tokens(z)]
            post=[w for z in src[i+1:i+3] for w in _tokens(z)]
            if not (_target_language(pre+list(key)+post,len(pre),len(pre)+n) or
                    bounded and n>=4 and known[key]>=2 and len(set(key))>=3):continue
        j=bisect_left(starts,s+delta-.64)
        kept=0
        if j<len(rows) and starts[j]<s+delta+.7:
            prefix=live[j]
            if not (3<=len(prefix)<=n-3 and key[:len(prefix)]==prefix):continue
            kept=len(prefix)
            j+=1
        prev=rows[j-1] if j else None
        lo=(prev['words'][-1]['start']+(.12 if kept else .34)) if prev else 0.
        hi=starts[j] if j<len(rows) else a['duration']
        if hi-lo<.65 or hi-s<.63 or not kept and s<lo-.45:continue
        if not kept and _duplicate(_printed(r),s+delta,min(e-.19,hi),rows[max(0,j-2):j+2]):
            continue
        # Reject conflicting words from another version at the same time.
        if any(abs(q['start']-s)<.46 and len(q['words'])==n and
               sum(u!=v for u,v in zip(_tokens(q),key))==1
               for kind,other,*_ in p['_layouts'] if kind=='parallel' for q in other
               if q.get('words') and not q.get('_unmapped')):continue
        hints=[(u,k) for u,k in guide if max(s-.78,lo-.15)<=u<min(e,hi)]
        weight=(bool(kept),bool(hints),bool(known[key]),bounded,-s)
        donors=[rows[k] for k,q in enumerate(live) if q==key and abs(starts[k]-s)>9]
        result.append((weight,dict(row=r,prev=prev,lo=lo,hi=hi,kept=kept,
                                   hints=hints,bounded=bounded,delta=delta,donors=donors)))
    return [z for _,z in sorted(result,key=lambda pair:pair[0],reverse=True)[:10]]


def _matching(pair):
    x,y=pair
    return abs(x[0]-y[0])<=.145


def _spoken(r):
    """Keep provider spelling but align English hyphenated words in parts."""
    words=[];indices=[]
    for w in r['words']:
        indices.append(len(words))
        parts=re.split(r'(?<=[a-zA-Z])[-‐‑](?=[a-zA-Z])',w['text'])
        words.extend(dict(w,text=part) for part in parts)
    return (r if len(words)==len(indices) else dict(r,words=words)),indices


def _measure(job,local,tx,budget):
    r,indices=_spoken(job['row'])
    keys=_tokens(r)
    n=len(keys)
    keep=indices[job['kept']]
    if n>18:return
    if budget[0]<2:return
    budget[0]-=1
    first=local(r,1.,1.31)
    if (not _valid(first,n) or abs(first[0][0]-r['start'])>.83
            or sum(v>=-7 and rank<=14 for _,v,rank in first)<max(1,.38*n)):return
    budget[0]-=1
    second=local(r,.95,1.57)
    if not _valid(second,n):return
    pairs=list(zip(first,second))
    split=[j for j,pair in enumerate(pairs) if not _matching(pair)]
    if split:
        if len(split)>max(1,.39*n) or not budget[0]:return
        budget[0]-=1
        third=local(r,.96,1.52)
        if not _valid(third,n):return
        for j in split:
            hit=min(pairs[j],key=lambda v:abs(v[0]-third[j][0]))
            if not _matching((hit,third[j])):return
            pairs[j]=(hit,third[j])
    times=[round((x[0]+y[0])/2,3) for x,y in pairs]
    if (abs(times[0]-r['start']-job['delta'])>.74 or times[keep]<job['lo'] or
            times[-1]+.11>job['hi'] or times[-1]>r['end']+.20 or
            any(not .064<=y-x<=1.85 for x,y in zip(times[keep:],times[keep+1:])) or
            times[-1]-times[0]<max(.31,.118*(n-1)) or not _audible(local.x,times)):return
    if keep and any(abs(times[i]-w['start'])>.21
                    for i,w in zip(indices,job['prev']['words'])):return
    new=keys[keep:]
    prob=[min(u[1],v[1]) for u,v in pairs[keep:]]
    rank=[max(u[2],v[2]) for u,v in pairs[keep:]]
    strong=[q>=-6.7 and h<=12 for q,h in zip(prob,rank)]
    fair=[q>=-8.7 and h<=45 or q>=-9.5 and h<=12 for q,h in zip(prob,rank)]
    m=len(new)
    hits=sum(any(abs(t-u)<.39 and (z==w or min(len(z),len(w))>=3
                 and SequenceMatcher(None,w,z).ratio()>=.74) for u,z in job['hints'])
             for w,t in zip(new,times[keep:]))
    if (sum(strong)<max(2,.5*m) or sum(fair)<m-1
            or not any(strong[:(m+1)//2]) or not any(strong[m//2:])
            or min(prob)<-11.6 or max(rank)>310 or sum(prob)/m<-5.55):return
    if not job['bounded'] and (not all(fair) or sum(strong)<m-1 and max(rank)>12):return
    if not hits and not keep and sum(strong)<max(2,.65*m):return
    if any(h>14 and w in ('not','never','no','he','she','不','沒','没','他','她','你','我','别')
           for w,h in zip(new,rank)):return
    test=dict(r,words=r['words'][keep:])
    measured=times[keep:]
    if not _supported(test,measured,tx)[0]:
        # A weak ASR fragment can span only the first sounds of a repeated
        # line. Also require the articulation of every syllable in a known
        # take and keep any confident contradiction as a veto.
        if (keep or not job['bounded'] or m<5 or not all(strong) or max(rank)>12
                or any(q>=.61 and measured[0]-.15<=u<=measured[-1]+.2
                       and _norm(w) and _norm(w) not in new for u,w,q in tx)
                or not any(len(z['words'])==m and all(
                    abs((w['start']-z['start'])-(s-measured[0]))<=.25
                    for w,s in zip(z['words'],measured)) for z in job['donors'])):return
    if any(q>=.66 and measured[0]-.06<=u<=measured[-1]+.15 and _norm(w) not in new
           and _norm(w) in ('not','never','he','she','不','没','他','她','你','我','别') for u,w,q in tx):return
    return [dict(start=times[k],text=w['text']) for k,w in zip(indices,job['row']['words']) if k>=keep]


def _prefix(job):
    # A phrase switching languages may be interrupted by a second singer.
    # Only retry an independently intelligible run, never its untranslated
    # suffix, and require clean evidence on every word of the shorter run.
    r=job['row']
    if job['kept'] or not job['bounded'] or re.search('[()（）]',_printed(r)):return
    keys=_tokens(r)
    k=next((j for j,w in enumerate(keys) if not re.fullmatch('[a-z]+',w)),len(keys))
    if not 3<=k<=len(keys)-3 or not all(re.fullmatch('[一-龥]+',w) for w in keys[k:]):return
    e=round(min(r['end'],r['start']+max(1.6,.57*k)),3)
    return dict(job,row=dict(r,words=r['words'][:k],end=e),bounded=False)


def restore(p,a,t,rows,local,transcript):
    """Insert measured text only into an unoccupied interval. Keep all onsets."""
    if (not rows or not local or not p.get('_layouts') or p.get('mode')!='online'
            or t.get('sidecar') or t.get('borrowed') or p.get('noteOverlap') or p.get('backing')
            or (p.get('fullLyrics') or {}).get('locked') or a.get('source')!='asr'
            or not (p.get('record') or {}).get('titleMatch') or p['record'].get('artistConflict')
            or (p.get('recovery') or {}).get('partialOffset') is not None
            or not 15<=a.get('duration',0)<=900 or not a.get('lrc')):return rows,[],[]
    from full_lyrics import _wrap
    candidates=[];budget=[21]
    for job in _jobs(p,a,t,rows):
        local.cancel()
        words=_measure(job,local,transcript,budget)
        if not words:
            short=_prefix(job)
            if short:words=_measure(short,local,transcript,budget)
        if words:candidates.append(words)
    result=list(rows);changes=[]
    for words in sorted(candidates,key=lambda words:words[0]['start']):
        start=words[0]['start'];last=words[-1]['start']
        j=bisect_left([r['start'] for r in result],start)
        right=result[j]['start'] if j<len(result) else a['duration']
        end=round(min(last+.52,right),3)
        if end-last<.09:continue
        text=''.join(w['text'] for w in words)
        if _duplicate(text,start,end,result[max(0,j-2):j+2]):continue
        if j and result[j-1]['end']>start:
            prev=result[j-1]
            if prev['words'][-1]['start']+.35>start or prev.get('echo'):continue
            result[j-1]=dict(prev,end=start)
        parts=_wrap([dict(start=start,end=end,words=words)])
        result[j:j]=parts
        changes.append(dict(kind='同版补句',start=start,end=end,addedRows=len(parts),words=len(words),
                            detail='本版邻句位置吻合，缺少的字词经原声多次定位，保留已有字的起点。'))
    return result if changes else rows,changes,[]
