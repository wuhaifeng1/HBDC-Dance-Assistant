"""A fast entry may lose just the first words of a longer, well-anchored line."""
from bisect import bisect_left
from statistics import median
import re

from edition_pass import _bracket, _clean
from full_gaps import _valid


def _keys(row):
    return tuple(_clean(w['text']) for w in row['words'])


def _candidates(p,rows):
    layouts=p.get('_layouts') or []
    selected=next((v for v in layouts if v[0]=='selected'),None)
    if not selected:return
    _,src,near,direct=selected
    if len(near)<6 or len(direct)<3:return
    live=[_keys(r) for r in rows]
    starts=[r['start'] for r in rows]
    matched={j for j,_,_ in near}
    for i,r in enumerate(src):
        if i in matched or r.get('_unmapped') or r.get('echo') or r.get('background'):continue
        if not 10<=len(r['words'])<=32 or not 1.6<=r['end']-r['start']<=10:continue
        key=_keys(r)
        if not all(re.fullmatch('[一-龥]',w) for w in key):continue
        if any(re.search(r'[\[\]{}<>（）()]',w['text']) for w in r['words']):continue
        fit=_bracket(near,i,r['start'])
        if not fit or abs(fit[0])>1.2:continue
        if not fit[1]:
            drift=[y-x for k,x,y in near if 0<x-r['start']<14]
            if len(drift)<3 or max(drift)-min(drift)>.42:continue
        at=round(r['start']+fit[0],3)
        j=bisect_left(starts,at-.36)
        if not 0<j<len(rows) or not .64<=starts[j]-at<=3.6:continue
        if rows[j-1]['end']>at+.12 or starts[j]-rows[j-1]['end']<.67:continue
        tail=()
        for part in live[j:j+3]:
            tail+=part
            n=len(key)-len(tail)
            if 5<=len(tail) and 5<=n<=10 and key[n:]==tail:break
        else:continue
        if len(set(key[:n]))<4 or live[j-1][-n:]==key[:n]:continue
        # The estimated start includes pickup rests. _measure checks the
        # actual sung intervals and the junction with the surviving suffix.
        # A second, incompatible rendering with the same tail is ambiguous.
        if any(abs(s['start']-r['start'])<.65 and len(s['words'])>=len(tail)+2
               and _keys(s)[-len(tail):]==tail and _keys(s)!=key
               for kind,other,*_ in layouts if kind=='parallel' for s in other):continue
        if any(u['start']<starts[j] and u['end']>at-.32 for u in p.get('backing') or []):continue
        if len(live[j])<4 or rows[j]['end']-starts[j]>5:continue
        yield j,n,dict(start=at,end=rows[j]['end'],words=r['words'][:n+4])


def _measure(test,n,prev,live,local,tx):
    views=[local(test,s,pad) for s,pad in [(1.,1.31),(.95,1.55)]]
    if not all(_valid(z,n+4) for z in views):return
    if any(abs(a[0]-b[0])>.105 for a,b in zip(views[0][:n+2],views[1])):return
    if any(max(v[i][2] for v in views)>20 for i in (0,n,n+1)):return
    # Score the missing material separately from the easy surviving suffix.
    # Require several high-scoring words, both boundaries and stable timing.
    best=[min(a[2],b[2]) for a,b in zip(*views)][:n]
    if min(best)>1 or sum(v<=12 for v in best)<.55*n:return
    if sum(a[2]<=24 and b[2]<=24 for a,b in zip(views[0][:n],views[1]))<3:return
    weak=[i for i,rank in enumerate(best) if rank>120]
    clocks=views
    if weak:
        # A compressed syllable must be internal. Verify it again at two
        # slower rates, independently proving its position between neighbours.
        if len(weak)>1 or n<6 or weak[0] in (0,n-1):return
        views.extend(local(test,s,pad) for s,pad in [(.90,1.28),(.85,1.8)])
        if not all(_valid(z,n+4) for z in views):return
        best=[min(v[i][2] for v in views) for i in range(n)]
        if max(best)>512 or sum(v<=16 for v in best)<n-1:return
        i=weak[0]
        # A shift of one analysis frame can squeeze one syllable. Only
        # take times from slowed readings which separated BOTH neighbours.
        clocks=[v for v in views[1:] if v[i][0]-v[i-1][0]>=.085
                and v[i+1][0]-v[i][0]>=.085 and v[i][2]<=512]
        if len(clocks)<2:return
    if max(best[0],best[-1])>20 or sum(v<=5 for v in best)<3:return
    times=[]
    for i in range(n+2):
        stamps=[v[i][0] for v in views]
        if max(stamps)-min(stamps)>.12:return
        if i>=n:
            if any(abs(t-live['words'][i-n]['start'])>.115 for t in stamps):return
        else:
            times.append(round(median(v[i][0] for v in clocks),3))
    if abs(times[0]-test['start'])>.31 or times[0]<prev['end']:return
    if not all(.085<=v-u<=.38 for u,v in zip(times,times[1:]+[live['start']])):return
    keys=_keys(test)
    for u,w,q in tx:
        if not times[0]-.06<=u<live['start']-.07 or q<.72 or w.startswith('<'):continue
        if _clean(w) and not any(abs(s-u)<.19 and _clean(w)==key for s,key in zip(times,keys)):return
    return times


def restore(p,a,t,rows,local,tx):
    if (p.get('mode')!='online' or p.get('noteOverlap') or (p.get('record') or {}).get('artistConflict')
        or not (p.get('stats') or {}).get('pass')):return rows,[],[]
    found={};duplicate=set();changes=[]
    for j,n,test in _candidates(p,rows):
        if j in found:duplicate.add(j)
        found[j]=(n,test)
    result=list(rows)
    for j in sorted(found,reverse=True)[:4]:
        if j in duplicate:continue
        n,test=found[j]
        times=_measure(test,n,rows[j-1],rows[j],local,tx)
        if not times:continue
        words=[dict(text=w['text'],start=u) for w,u in zip(test['words'],times)]
        end=rows[j]['start']
        result.insert(j,dict(start=times[0],end=end,words=words))
        changes.append(dict(kind='补回前半句',start=times[0],end=end,words=n,addedRows=1,
                            checkHead=True,detail='保留后半句时间，按多次局部听辨补回句首，请回听快唱处。'))
    return result,changes[::-1],[]
