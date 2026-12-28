"""Check flagged omissions in the stereo difference against prior sung replies."""
from statistics import median

import numpy as np
from backing_parts import _CONTRAST
from ctc_clock import samples
from full_evidence import align,infer,language
from full_gaps import _key,_valid,_words
from reprise import _audible


def _jobs(p,a,t,rows):
    report=p.get('fullLyrics') or {}
    issues=[z for z in report.get('issues',[]) if z.get('kind')=='原词未完整显示']
    rec=p.get('record') or {}
    if (not issues or not rows or report.get('locked') or p.get('mode')!='online'
            or not rec.get('titleMatch') or not rec.get('artistMatch') or rec.get('artistConflict')
            or p.get('noteOverlap') or p.get('backing') or t.get('sidecar') or t.get('borrowed')
            or a.get('embedded') or a.get('source')!='asr' or not t.get('path')
            or (p.get('stats') or {}).get('partial')):return []
    chosen=next((z for z in p.get('_layouts',[]) if z[0]=='selected'),None)
    if not chosen or len(chosen[2])<5 or len(chosen[3])<3:return []
    src=chosen[1]
    keys=[_words(z) for z in rows]
    jobs=[]
    for i in range(1,len(src)-1):
        r=src[i]
        if not any(abs(u['start']-r['start'])<.16 for u in issues):continue
        key=_words(r)
        if (not 3<=len(key)<=6 or len(set(key))<3 or not all(key)
                or any(_CONTRAST.fullmatch(w) for w in key)
                or any(r.get(k) for k in ('background','echo','_unmapped'))
                or not 1<=r['end']-r['start']<=3.6):continue
        if any(_words(z)!=key for kind,other,*_ in p.get('_layouts',[]) if kind=='parallel'
               for z in other if abs(z['start']-r['start'])<.46 and not z.get('background')):continue
        previous=_words(src[i-1])
        if len(previous)<5:continue
        # A short interjection may be absent after the reply. It cannot supply
        # a timing anchor or be included in the recovered line.
        after=i+1
        if len(_words(src[after]))<=2:after+=1
        if after>=len(src) or len(_words(src[after]))<4:continue
        slots=[j for j in range(1,len(rows)) if keys[j-1]==previous and keys[j]==_words(src[after])
               and abs(rows[j]['start']-src[after]['start'])<1.12
               and abs(rows[j-1]['start']-src[i-1]['start'])<1.12]
        if len(slots)!=1:continue
        j=slots[0]
        lo,hi=rows[j-1]['end'],rows[j]['start']
        if not 1.15<=hi-lo<=6.5:continue
        donors=[]
        for k in range(1,j-1):
            z=rows[k]
            if (keys[k]!=key or keys[k-1]!=previous or z.get('echo') or z.get('background')
                    or z['end']>=lo-4 or not 1<=z['end']-z['start']<=3.6):continue
            if any(abs(src[h]['start']-z['start'])<=1.12 and _words(src[h])==key
                   and _words(src[h-1])==previous for h in range(1,i)):donors.append(k)
        if len(donors)<2:continue
        # Corresponding offsets from the previous lyric, independent of LRC drift.
        offsets=[[w['start']-rows[k-1]['start'] for w in rows[k]['words']] for k in donors]
        if any(max(group)-min(group)>.33 for group in zip(*offsets)):continue
        times=[round(rows[j-1]['start']+median(group),3) for group in zip(*offsets)]
        if times[0]<lo-.08 or times[-1]>hi-.25 or abs(times[0]-r['start'])>1.12:continue
        hold=median(rows[k]['end']-rows[k]['words'][-1]['start'] for k in donors)
        jobs.append((j,r,rows[donors[-1]],times,min(.8,max(.25,hold))))
    return jobs[:3]


def eligible(p,a,t,rows):
    return bool(_jobs(p,a,t,rows))


def _read(local,x,r,speed,lead):
    """Free token and forced word must be localized in the same small window."""
    local.cancel()
    lo=max(0,round((r['start']-lead)*16000))
    y=x[lo:round((r['start']+4.95)*16000)]
    if speed!=1.:
        y=np.interp(np.arange(0,len(y),speed),np.arange(len(y)),y).astype('f')
    raw=infer(local.clock,y,language([r]))
    hits=align(local.clock,raw,lo/16000,r,speed)
    if not _valid(hits,len(r['words'])):return
    free=[]
    for f,c in enumerate(raw.argmax(1)):
        if not c:continue
        token=local.clock.vocab.get(int(c),'')
        if not token or token.startswith('<'):continue
        q=float(1./np.exp(raw[f]-raw[f,c]).sum())
        if q>=.28:free.append((lo/16000+f*local.clock.stride*.01*speed,_key(token),q))
    observed=[]
    for u,score,rank in hits:
        if score<-6.6 or rank>18:return
        near=[z for z in free if abs(z[0]-u)<=.09]
        if not near:return
        observed.append(min(near,key=lambda z:abs(z[0]-u))[1])
    if any(_CONTRAST.fullmatch(w) for w in observed):return
    return [z[0] for z in hits],observed


def _verify(local,side,r,donor,predicted):
    readings=[]
    for x,line,speed,pad in ((side,r,1.,1.65),(side,r,.954,1.95),(local.x,donor,1.,1.65)):
        view=_read(local,x,line,speed,pad)
        if not view:return
        readings.append(view)
    (first,free),(second,again),(base,example)=readings
    # For ambiguous syllables, require exactly the same unprompted sound
    # in both difference readings and in an earlier centred performance.
    if not free==again==example:return
    key=_words(r)
    if len({w for w,q in zip(key,free) if w==q})<max(2,len(key)/2):return
    if any(abs(u-v)>.105 or abs(u-w)>.26 or abs(b-z['start'])>.24
           or abs((u-first[0])-(b-base[0]))>.14
           for u,v,w,b,z in zip(first,second,predicted,base,donor['words'])):return
    times=[round((u+v)/2,3) for u,v in zip(first,second)]
    if any(not .115<=v-u<=1.2 for u,v in zip(times,times[1:])):return
    return times


def restore(p,a,t,rows,local,transcript):
    jobs=_jobs(p,a,t,rows)
    if hasattr(local,'includes'):
        jobs=[v for v in jobs if local.includes(v[3][0],v[3][-1]+v[4])]
    if not jobs or not getattr(local,'clock',None):return rows,[],[]
    local.cancel()
    try:x=samples(t['path'],stereo=True)
    except (ValueError,OSError,RuntimeError):return rows,[],[]
    if abs(len(x)-len(local.x))>800 or abs(len(x)/16000-a['duration'])>.075:return rows,[],[]
    side=(x[:,0]-x[:,1])*.5
    inserts={};changes=[]
    for j,r,donor,expected,hold in jobs:
        if j in inserts or not _audible(side,expected):continue
        candidate=dict(r,start=expected[0],end=expected[-1]+hold)
        times=_verify(local,side,candidate,donor,expected)
        if not times or times[0]<rows[j-1]['end'] or not _audible(side,times):continue
        end=round(min(rows[j]['start']-.04,times[-1]+hold),3)
        if end-times[-1]<.2:continue
        if any(times[0]-.07<=u<end and q>=.72 and not w.startswith('<')
               and _key(w) not in _words(r) for u,w,q in transcript):continue
        words=[dict(start=u,text=w['text']) for u,w in zip(times,r['words'])]
        inserts[j]=dict(start=times[0],end=end,words=words)
        changes.append(dict(kind='原词复核补词',start=times[0],end=end,words=len(words),addedRows=1,
                            beatAssisted=False,detail='左右声道相减后伴唱更清楚。两次听辨的字音与其他轮次相符，按原词补入空档。'))
    out=rows[:]
    for j in sorted(inserts,reverse=True):out.insert(j,inserts[j])
    return out,changes,[]
