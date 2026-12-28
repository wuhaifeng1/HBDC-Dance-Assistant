"""Recover contiguous, independently timed verses on a short edit.

Handles two difficult regions: a bridge after a long instrumental break
and a chorus repeated in a different key. An exact recording reference
and a second aligned layout are mandatory. Never copy a single loose
line solely because its backing track or title is familiar.
"""
from bisect import bisect_left
from statistics import median
import re
from full_gaps import _parse,_words,_valid,_supported
from section_proof import _controls,_contrast,_pitch
from reprise import _audible


def _variants(p,t,src,off):
    keys=[tuple(_words(r)) for r in src]
    data=[]
    for item in (p.get('extraWitness') or [])[:7]:
        z=_parse(item,t.get('title',''))
        if len(z)<8:continue
        other=[tuple(_words(r))for r in z]
        v={}
        j=0
        for i,r in enumerate(src):
            hits=[k for k in range(j,len(z)) if other[k]==keys[i] and abs(z[k]['start']+off-r['start'])<3.1]
            if len(hits)==1:
                v[i]=z[hits[0]]['start']+off-r['start']
                j=hits[0]+1
        if len(v)>=.69*len(src) and median(abs(x)for x in v.values())<1.6:data.append(v)
    return data


def _islands(src,rows,layouts,duration):
    onsets=[r['start']for r in rows]
    out={}
    for i,r in enumerate(src):
        if not any(i in x for x in layouts):continue
        keys=_words(r)
        if (not 3<=len(keys)<=13 or len(set(keys))<3 or not all(re.fullmatch('[a-z]+',k) for k in keys)
                or re.search(r'[:：()（）\\<>]|www\.|lyrics|produced|composer',r['text'],re.I)
                or not 1.5<=r['end']-r['start']<=8 or not 0<=r['start']<r['end']<=duration):continue
        j=bisect_left(onsets,r['start']-.55)
        lo=rows[j-1]['end']if j else 0.
        hi=onsets[j]if j<len(onsets)else duration
        if hi-lo<8 or r['start']<lo-.18 or hi-r['end']<-.32:continue
        out.setdefault(j,[]).append(i)
    # Two missing groups can share the same display gap when a long
    # instrumental separates them. Treat each source run independently.
    for j,allids in out.items():
        ids=[allids[-1]]
        for i in reversed(allids[:-1]):
            if i!=ids[0]-1 or src[ids[0]]['start']-src[i]['end']>1.8:break
            ids.insert(0,i)
        if not 3<=len(ids)<=6:continue
        if not 8<=src[ids[-1]]['end']-src[ids[0]]['start']<=36:continue
        if not any(all(i in v for i in ids) and max(v[i]for i in ids)-min(v[i]for i in ids)<2.65 for v in layouts):continue
        yield j,ids


def _context(r,rows):
    actual=[(w['start'],k)for q in rows for w,k in zip(q['words'],_words(q))]
    target=_words(r)
    for i,(s,k) in enumerate(actual):
        if abs(s-r['start'])<.78 and [q for t,q in actual[i:i+len(target)]]==target:
            return [t for t,q in actual[i:i+len(target)]]


def _twin(src,ids,rows,local,t):
    keys=[_words(r)for r in src]
    n=len(ids)
    stereo=None
    for k in range(ids[0]-n+1):
        if keys[k:k+n]!=keys[ids[0]:ids[0]+n]:continue
        donors=[_context(src[u],rows)for u in range(k,k+n)]
        if sum(bool(z)for z in donors)<max(2,n//2):continue
        offsets=[src[i]['start']-src[k+j]['start']for j,i in enumerate(ids)]
        if min(offsets)<10 or max(offsets)-min(offsets)>.62:continue
        if stereo is None:
            from ctc_clock import samples
            local.cancel();stereo=samples(t['path'],stereo=True)
        peaks=[]
        for j,i in enumerate(ids):
            local.cancel()
            if src[k+j]['end']-src[k+j]['start']<4.25:break
            z=_pitch(stereo,src[k+j]['start'],offsets[j],5.2)
            if not z:break
            peaks.append(z)
        if (len(peaks)!=n or len({z[0]for z in peaks})>1 or
                max(x for _,x in peaks)-min(x for _,x in peaks)>.12):continue
        # If a phrase in the earlier performance was itself omitted,
        # independently measure that occurrence before testing its repeat.
        for j,stamps in enumerate(donors):
            if stamps:continue
            ref=src[k+j]
            found=local(ref,1.,1.30)
            if not _valid(found,len(ref['words'])) or abs(found[0][0]-ref['start'])>.68:break
            if sum(z[2]<=12 and z[1]>=-8 for z in found)<max(2,.35*len(found)):break
            donors[j]=[z[0] for z in found]
        if not all(donors):continue
        shift=median(x for _,x in peaks)
        return [[round(t+shift,3) for t in stamps]for stamps in donors]


def _review(src,ids,model,tx,twin):
    total=hits=0;parts=[];scores=[]
    for j,i in enumerate(ids):
        r=src[i];keys=_words(r);n=len(keys)
        left=model(r,1.,1.30)
        if not _valid(left,n):return
        if twin:
            stamps=twin[j]
            clear=sum(rank<=22 and q>=-9.4 and abs(u-v)<.49 for (u,q,rank),v in zip(left,stamps))
            if clear<max(2,.23*n):return
        else:
            right,lead=_contrast(model,r,_controls(r,src))
            if not _valid(right,n) or lead is None or lead<-.96:return
            scores.append(lead)
            stamps=[round((x[0]+y[0])/2,3)for x,y in zip(left,right)]
            conflict=[k for k,(x,y)in enumerate(zip(left,right))if abs(x[0]-y[0])>.19]
            if len(conflict)>1 or conflict and n<5:return
            if conflict:
                third=model(r,1.035,1.11)
                if not _valid(third,n):return
                k=conflict[0]
                if min(abs(view[k][0]-third[k][0])for view in (left,right))>.15:return
                stamps[k]=round(median([left[k][0],right[k][0],third[k][0]]),3)
            clear=sum(any(h[2]<=22 and h[1]>=-9.4 for h in pair) for pair in zip(left,right))
            if clear<max(1,.24*n) or min(x[2] for x in left)>10:return
        for q in range(n):
            if (keys[q] in ('not','never','no','cant','dont','without') and
                    (left[q][2]>9 or abs(left[q][0]-stamps[q])>.21)):return
        if (abs(stamps[0]-r['start'])>.72 or abs(left[0][0]-r['start'])>.73
              or stamps[-1]>r['end']+.22 or any(not .05<=b-a<=2.4 for a,b in zip(stamps,stamps[1:]))
              or not _audible(model.x,stamps) or not _supported(r,stamps,tx)[0]):return
        parts.append(stamps)
        total+=n;hits+=clear
    if not twin and (median(scores)<.42 or sum(z>0 for z in scores)<len(ids)-1):return
    if hits<total*(.35 if twin else .46):return
    return parts


def restore(p,a,t,rows,local,transcript):
    off=(p.get('recovery')or{}).get('partialOffset')
    if (off is None or p.get('mode')!='online' or not p.get('extraWitness') or
            t.get('sidecar') or t.get('borrowed') or p.get('noteOverlap') or a.get('embedded')
            or not (p.get('record')or{}).get('artistMatch') or a.get('source')!='asr'):return rows,[],[]
    layout=next((v for v in p.get('_layouts',[]) if v[0]=='selected'),None)
    if not layout or len(layout[2])<5 or len(layout[1])>180:return rows,[],[]
    from full_lyrics import _wrap
    src=layout[1]
    witnesses=_variants(p,t,src,off)
    pending={};events=[]
    for j,ids in list(_islands(src,rows,witnesses,a['duration']))[:3]:
        lo=rows[j-1]['end'] if j else 0.
        hi=rows[j]['start'] if j<len(rows)else a['duration']
        twin=_twin(src,ids,rows,local,t)
        if not twin:
            if (len(witnesses)<2 or ids[-1]+1==len(src) or hi-src[ids[-1]]['end']>1.5 or
                not _context(src[ids[-1]+1],rows) or not any(all(i in v for i in ids) for v in witnesses[1:])):continue
        parts=_review(src,ids,local,transcript,twin)
        if not parts or parts[0][0]<lo:continue
        group=[]
        for k,(i,times) in enumerate(zip(ids,parts)):
            stop=round(min(parts[k+1][0]if k+1<len(parts)else hi,times[-1]+.72),3)
            if stop-times[-1]<.10:break
            words=[dict(text=w['text'],start=x)for w,x in zip(src[i]['words'],times)]
            group.append(dict(words=words,start=times[0],end=stop))
        if len(group)!=len(ids):continue
        block=_wrap(group);pending[j]=block
        events.append(dict(kind='连续唱段',start=block[0]['start'],end=block[-1]['end'],
                words=sum(len(r['words'])for r in block),addedRows=len(block),
                detail='同版唱词与连续多句的移调、发声位置一致。'if twin else '连续多句的版本、独立对齐及下一句起音一致。'))
    out=list(rows)
    for j,block in sorted(pending.items(),reverse=True):out[j:j]=block
    return out,events,[]
