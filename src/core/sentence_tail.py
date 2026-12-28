"""Check the last syllables in the sentence that is actually projected.

Word alignment can pin an uncertain syllable to the right edge of its
window. A sustained vowel earlier in the line can produce the opposite
error. Give both hypotheses space but move only the affected suffix.
"""
from statistics import median
from copy import deepcopy
import re
from full_gaps import _key,_valid
from reprise import _audible


def _jobs(rows,tx,duration):
    jobs=[]
    for i,r in enumerate(rows):
        w=r['words']
        if len(w)<5:continue
        last=[_key(z['text'])for z in w[-5:]]
        if not all(re.fullmatch('[一-龥가-힣]',z)for z in last) or len(set(last))<4:continue
        actual=[v['start']for v in w[-5:]]
        span=actual[-1]-actual[-2]
        if not .76<=span<=2.1 or span<1.85*median(y-x for x,y in zip(actual,actual[1:])):continue
        stop=rows[i+1]['start'] if i+1<len(rows) else duration
        if r['end']-actual[-1]>.96:continue
        if any(abs(actual[-1]-u)<.16 and q>=.43 and _key(z)==last[-1] for u,z,q in tx):continue
        jobs.append((span,i,min(stop,duration),actual,last))
    return sorted(jobs,reverse=True)[:6]

def _try(r,high,old,keys,local,tx):
    views=[]
    for speed,pad,n in [(1.,1.31,6),(.95,1.31,5),(1.035,1.31,5)]:
        w=r['words'][-n:]
        test=dict(start=w[0]['start'],end=round(min(high-.08,r['end']+2.2),3),words=w)
        out=local(test,speed,pad)
        if not _valid(out,len(w)):return
        vals=out[-5:]
        if any(abs(old[k]-vals[k][0])>.135 for k in (0,1,2)):return
        if sum(z[2]<=5 and z[1]>=-6 for z in vals[:3])<2:return
        if abs(old[-1]-vals[-1][0])<.34:return
        views.append(vals)
    times=[round(median(z[0]for z in q),3) for q in zip(*views)]
    if any(max(z[0]for z in q)-min(z[0]for z in q)>.11 for q in zip(*views)):return
    if not _audible(local.x,times) or times[-1]+.24>high:return
    # Earlier end: the new location must be unambiguous throughout.
    if times[-1]<old[-1]:
        if abs(times[-2]-old[-2])>.14 or not .095<=times[-1]-old[-2]<=.60:return
        if not all(z[-1][2]<=2 and z[-1][1]>=-4 and z[-2][2]<=5 for z in views):return
        start=-1
        end=r['end']
    else:
        # After a breath, require two mutually consistent new onsets and
        # enough sound on both. A competing line in the gap vetoes the move.
        if high-r['end']<2.1 or times[-2]<r['end']-.05:return
        if not (1.36<=times[-2]-old[-3]<=3.1 and .145<=times[-1]-times[-2]<=.62):return
        if any(abs(old[-2]-u)<.18 and q>=.43 and _key(z)==keys[-2] for u,z,q in tx):return
        if any(r['end']<=u<=times[-1]+.31 and q>=.68 and _key(z) and _key(z)not in keys[-2:]
               and not z.startswith('<')for u,z,q in tx):return
        if not all(z[-2][2]<=15 and z[-2][1]>=-7 and z[-1][2]<=38 and z[-1][1]>=-8.5 for z in views):return
        start=-2
        end=round(min(high,times[-1]+.82),3)
    q=deepcopy(r)
    for k in range(start,0):q['words'][k]['start']=times[k]
    q['end']=end
    return q,dict(kind='句尾复核',start=min(old[start],times[start]),end=max(r['end'],end),words=-start,
                  detail='两处句内起点和三次局部听辨一致，按本句实际收尾校时。')

def retime(rows,transcript,local,duration,cancel):
    out=list(rows);changes=[]
    for span,i,stop,old,keys in _jobs(rows,transcript,duration):
        cancel()
        result=_try(rows[i],stop,old,keys,local,transcript)
        if result:
            out[i],event=result
            changes.append(event)
    return out,changes,[]

