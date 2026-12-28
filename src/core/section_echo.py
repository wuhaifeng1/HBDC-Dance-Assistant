"""Recover a line on either side of a repeated passage in THIS performance.

Matching neighbours suggest where to listen. They never supply authority
to copy a chorus. Require strong local support or a verified waveform match.
"""
from collections import defaultdict
from difflib import SequenceMatcher
from statistics import median
import re
from edition_pass import _clean
from full_gaps import _valid, _supported
from ctc_clock import cues
from reprise import _audible,_repeat

def _tokens(row):
    return tuple(_clean(w['text']) for w in row['words'])

def _jobs(rows,guide,duration):
    keys=[_tokens(r) for r in rows]
    where=defaultdict(list)
    for i,key in enumerate(keys):
        if all(key) and len(key)>=2 and len(''.join(key))>=4:
            where[key].append(i)
    jobs=[]
    for j in range(len(rows)+1):
        a=rows[j-1]['end'] if j else 0.
        b=rows[j]['start'] if j<len(rows) else duration
        if b-a<1.1:continue
        # Use a neighbour's before/after relationship only across separate
        # passages. Never extrapolate a constant tempo over a long interlude.
        for pos,step in ((j-1,1),(j,-1)):
            if not 0<=pos<len(rows):continue
            twins=where.get(keys[pos],[])
            if not 2<=len(twins)<=18:continue
            for k in twins:
                delta=rows[pos]['start']-rows[k]['start']
                if abs(delta)<9:continue
                q=k+step
                if not 0<=q<len(rows):continue
                source=rows[q];key=keys[q]
                if not (3<=len(key)<=15 and min(map(len,key)) and len(set(key))>=2):continue
                length=source['end']-source['start']
                if not .64<=length<=7.5:continue
                text=''.join(w['text'] for w in source['words'])
                if re.search(r'[()（）]|^.{1,9}[:：]|https?://|版权所有|字幕|翻译|作词|作曲',text):continue
                if step==1 and source['start']-rows[k]['end']>1.15:continue
                if step==-1 and rows[k]['start']-source['end']>1.15:continue
                target=source['start']+delta
                if not a-.27<=target<=b-.7 or target+length>b+.58:continue
                if key in (keys[j-1:j]+keys[j:j+1]) and len(where[key])<3:continue
                at=max(a,target)
                stop=min(b,target+length+.15)
                evidence=[word for time,word in guide if at-.24<=time<stop-.04]
                agree=sum(x.size for x in SequenceMatcher(None,key,evidence,autojunk=False).get_matching_blocks())
                # Allow a different script in raw multilingual ASR if a
                # repeated line has a strong independent acoustic reading.
                if agree<2 and len(where[key])<2:continue
                other=list(dict.fromkeys(where.get(key,[q])))
                jobs.append((agree,min(5,len(other)),j,at,stop,q,a,b))
    used=set()
    for agree,count,j,at,stop,q,a,b in sorted(jobs,reverse=True):
        code=(j,keys[q],round(at*1.5))
        if code in used:continue
        used.add(code)
        yield j,dict(rows[q],start=at,end=stop),q,a,b,agree,count

def _hear(row,ref,local,tx,left,right,support,repeats):
    key=_tokens(row);n=len(key)
    p=local(row,1.,1.31)
    if not _valid(p,n) or abs(p[0][0]-row['start'])>.64:return
    if sum(z[2]<=8 for z in p)<n*.48:return
    q=local(row,.95,1.57)
    if not _valid(q,n):return
    times=[];strong=[];fair=0
    for i,(x,y) in enumerate(zip(p,q)):
        if abs(x[0]-y[0])>.14:return
        pos=round((x[0]+y[0])*.5,3)
        if times and not .075<=pos-times[-1]<=1.86:return
        times.append(pos)
        strong.append(max(x[2],y[2])<=4 and min(x[1],y[1])>=-6)
        fair+=max(x[2],y[2])<=18 and min(x[1],y[1])>=-8
        if (key[i] in {'no','not','never','cant','you','she','he','me','him','her','妳','你','他','她','我','没','不','别','无','안','못'}
                and not strong[-1]):return
    if (times[0]<left or times[-1]+.13>right or times[-1]>row['end']+.1
            or abs(times[0]-row['start'])>.62 or not _audible(local.x,times)):return
    ok,heard=_supported(row,times,tx)
    if not ok:return
    # If a word is soft, its place and duration must be corroborated by the
    # recording's own template. Do not accept a clipped first or last word.
    gaps=[t-w['start'] for t,w in zip(times,ref['words'])]
    drift=max(abs(g-median(gaps)) for g in gaps)
    strict=(sum(strong)>=max(3,n*.78) and fair>=n-1 and strong[-1] and
            (heard or support>=max(2,.6*n) or (repeats>=2 and drift<=.29 and min(x[2] for x in p)==0)))
    if not strict:
        if sum(strong)<max(2,.52*n) or drift>.24:return
        start=ref['start']
        match=_repeat(local.x[::2].astype('f8'),start,times[0],min(5.5,ref['end']-start))
        if not match or match[0]<.60 or max(abs(g-match[1])for g in gaps)>.20:return
    stop=round(min(right,times[-1]+.53),3)
    if stop-times[0]<.56:return
    return dict(start=times[0],end=stop,words=[dict(start=t,text=w['text'])for t,w in zip(times,row['words'])])

def _answers(rows,duration,local,tx):
    """Find short responses between a repeated line ending and its return.
    The first response must be very clear. A fainter return also needs
    the same articulation and agreement on every syllable, including tails."""
    proposals={};budget=5
    for j in range(1,len(rows)):
        prior,r=rows[j-1],rows[j];key=_tokens(r);n=len(key)
        if not budget:break
        if (not 3<=n<=7 or len(set(key))<2 or _tokens(prior)[-n:]!=key or
                re.search(r'[()（）]', ''.join(w['text']for w in r['words']))):continue
        start=prior['words'][-n]['start'];half=(r['start']-start)/2
        if not .81<=half<=2.8 or r['words'][-1]['start']-r['start']>half-.26:continue
        if start+half<prior['end']-.03:continue
        first=None
        for slot,guess in [(j,start+half),(j+1,r['start']+half)]:
            if slot in proposals or not budget:break
            low=rows[slot-1]['end']
            high=rows[slot]['start'] if slot<len(rows) else duration
            if guess<low-.03 or high-guess<half-.08:break
            test=dict(r,start=round(guess,3),end=round(min(high,guess+half*.72),3))
            budget-=1
            views=[local(test,1.,1.31),local(test,.95,1.57)]
            if not all(_valid(v,n)for v in views):break
            if any(abs(x[0]-y[0])>.104 for x,y in zip(*views)):break
            times=[round((x[0]+y[0])/2,3)for x,y in zip(*views)]
            if (abs(times[0]-guess)>.15 or times[0]<low or times[-1]+.19>min(high,guess+half)
                    or any(not .08<=v-u<=.74 for u,v in zip(times,times[1:]))
                    or not _audible(local.x,times) or not _supported(test,times,tx)[0]):break
            if any(abs((w['start']-r['start'])-(z-times[0]))>.16 for w,z in zip(r['words'],times)):break
            good=[sum(x[1]>=-6 and x[2]<=4 for x in v)for v in views]
            if first is None:
                if min(good)<n-1 or max(good)!=n:break
                first=times
            else:
                if (max(good)!=n or max(abs(t-u-half*2) for t,u in zip(times,first))>.09 or
                    min(min(v[1] for v in view)for view in views)<-10.0 or
                    any(x in {'不','没','无','别','她','他','你','我','he','she','not','no'} for x in key)):break
            proposals[slot]=dict(start=times[0],end=round(min(high,times[-1]+.45),3),
                words=[dict(start=u,text=w['text'])for u,w in zip(times,r['words'])])
    return proposals


def restore(p,a,t,rows,local,transcript):
    if (p.get('mode')!='online' or t.get('sidecar') or p.get('noteOverlap') or
            a.get('source')!='asr' or not a.get('lrc') or not 6<=len(rows)<=340):return rows,[],[]
    guide=[(w['start'],_clean(w['text']))for x in cues(a['lrc']) for w in x['words']]
    frozen=rows[:]
    changes=[];pending=defaultdict(list);tried=0
    for j,test,q,left,right,support,repeats in _jobs(frozen,guide,a['duration']):
        if tried>=9:break
        if any(r['start']<test['end']-.10 and r['end']>test['start']+.10 for r in pending[j]):continue
        tried+=1
        new=_hear(test,frozen[q],local,transcript,left,right,support,repeats)
        if not new or any(r['start']<new['end'] and r['end']>new['start'] for r in pending[j]):continue
        pending[j].append(new)
        changes.append(dict(kind='同曲复现',start=new['start'],end=new['end'],words=len(new['words']),addedRows=1,
                          detail='另一遍的邻句提供位置，当前空段经两种速度独立确认。'))
    for j,new in _answers(frozen,a['duration'],local,transcript).items():
        if any(r['start']<new['end'] and r['end']>new['start'] for r in pending[j]):continue
        pending[j].append(new)
        changes.append(dict(kind='同曲应答',start=new['start'],end=new['end'],words=len(new['words']),addedRows=1,
                          detail='短句前后两次出现，在空档中逐字核对另一次回答。'))
    for j in sorted(pending,reverse=True):rows[j:j]=sorted(pending[j],key=lambda r:r['start'])
    return rows,changes,[]
