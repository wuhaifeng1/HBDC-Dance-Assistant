"""Fill internal gaps bounded by two occurrences and the current voice.

Compare sequences across line breaks. A chorus repeated with other words in
the selected edition must not supply the missing text. A local vocal test
can reject the entire proposal even when its schedule fits perfectly.
"""
from collections import defaultdict
from statistics import median
import re

from full_gaps import _key, _parse, _words, _valid
from reprise import _audible

_WINDOW=5


def _triples(src,rows):
    """Find two displayed occurrences enclosing a third in the selected take."""
    reference=defaultdict(list)
    for i in range(1,len(src)-1):
        three=src[i-1:i+2]
        if any(r.get('background') or r.get('echo') or r.get('_unmapped') for r in three):continue
        key=tuple(_words(src[i]))
        if (4<=len(key)<=14 and len(set(key))>=3 and all(key)
                and all(tuple(_words(r))==key for r in three)):
            reference[key].append([r['start'] for r in three])
    if not reference:return
    for j,(a,b) in enumerate(zip(rows,rows[1:]),1):
        key=tuple(_words(a))
        if key not in reference or key!=tuple(_words(b)):continue
        lag=(b['start']-a['start'])/2
        if not 2.6<=lag<=13 or a['end']+.2>a['start']+lag:continue
        if any(abs(v['start']-u['start']-lag*2)>.18 for u,v in zip(a['words'],b['words'])):continue
        if any(max(abs(x-a['start']),abs(z-b['start']),abs(y-a['start']-lag))<.75
               and abs(2*y-x-z)<.37 for x,y,z in reference[key]):
            yield j,a,b,lag


def _in_between(a,b,lag,stereo,local,tx):
    import numpy as np
    from repeat_clock import _align
    left,right=[np.array([w['start'] for w in r['words']]) for r in (a,b)]
    fwd,back=_align(stereo,left,lag),_align(stereo,right,-lag)
    if not fwd or not back or min(fwd[1],back[1])<.53:return
    if abs(fwd[0]+back[0])>.18:return
    first,last=left+fwd[0],right+back[0]
    if max(abs(first-last))>.135:return
    times=[round(float(v),3) for v in (first+last)/2]
    tail=median(r['end']-r['words'][-1]['start'] for r in (a,b))
    end=round(times[-1]+min(.9,tail),3)
    if (times[0]<a['end']+.1 or end>b['start']-.1 or end-times[-1]<.12
            or min(y-x for x,y in zip(times,times[1:]))<.085):return
    row=dict(start=times[0],end=end,words=[dict(w,start=u) for w,u in zip(a['words'],times)])
    views=[local(row,s,pad) for s,pad in ((1.,1.31),(.95,1.55))]
    if not all(_valid(v,len(times)) for v in views):return
    strong=0
    for u,x,y in zip(times,*views):
        if max(abs(x[0]-u),abs(y[0]-u))>.2 or min(x[2],y[2])>50:return
        strong+=max(x[2],y[2])<=8 and min(x[1],y[1])>=-6
    if strong<.70*len(times) or not _audible(local.x,times):return
    if any(times[0]-.05<=u<end and prob>=.68 and not word.startswith('<')
           and _key(word) and _key(word) not in _words(row) for u,word,prob in tx):return
    return row


def restore_middle(p,a,t,rows,local,tx):
    if (p.get('mode')!='online' or p.get('noteOverlap') or p.get('backing')
            or (p.get('record') or {}).get('artistConflict')):return rows,[],[]
    src=next((z[1] for z in p.get('_layouts',[]) if z[0]=='selected'),[])
    jobs=list(_triples(src,rows))[:3]
    if not jobs:return rows,[],[]
    from ctc_clock import samples
    stereo=samples(t['path'],stereo=True)
    result=rows[:];changes=[]
    for j,left,right,lag in reversed(jobs):
        local.cancel()
        mid=_in_between(left,right,lag,stereo,local,tx)
        if not mid:continue
        result.insert(j,mid)
        changes.append(dict(kind='补回中间复唱',start=mid['start'],end=mid['end'],
                            addedRows=1,words=len(mid['words']),
                            detail='前后两遍的声谱都与本段吻合，局部核词后补回中间一遍。'))
    return result,changes[::-1],[]


def _index(keys):
    found=defaultdict(list)
    for i in range(len(keys)-_WINDOW+1):
        k=tuple(keys[i:i+_WINDOW])
        if all(k) and len(set(k))>=3:
            found[k].append(i)
    return found


def _consistent(words, left, right, expected):
    # A plausible variant in another round means that an exact choice
    # cannot be made. Reject rather than assuming the chorus is identical.
    positions=_index(words)
    matches=0
    for k in positions.get(left,[])[:20]:
        q=next((x for x in positions.get(right,[]) if k+_WINDOW<=x<k+_WINDOW+80),None)
        if q is None:continue
        if words[k+_WINDOW:q]!=expected:return False
        matches+=1
    return matches>=2


def _jobs(rows,source):
    if not 8<=len(rows)<=300 or not 8<=len(source)<=350:return
    keys=[w for r in rows for w in _words(r)]
    ref=[w for r in source for w in _words(r)]
    if max(len(keys),len(ref))>4000:return
    starts=[w['start'] for r in rows for w in r['words']]
    index=_index(keys)
    cursor=0
    for j,r in enumerate(rows[:-1],1):
        cursor+=len(r['words'])
        if not 3.4<=rows[j]['start']-r['end']<=23 or cursor<_WINDOW:continue
        left=tuple(keys[cursor-_WINDOW:cursor])
        before=index.get(left,[])
        if not 2<=len(before)<=12:continue
        # Permit a fragment at the far end only if the matcher has repeated
        # the SAME tail it already printed immediately before the hole.
        n=len(rows[j]['words'])
        allow=(j+1<len(rows) and 2<=n<=5 and keys[cursor:cursor+n]==keys[cursor-n:cursor]
               and rows[j+1]['start']-rows[j]['end']<.55)
        for skip in ([0,n] if allow else [0]):
            end=cursor+skip
            right=tuple(keys[end:end+_WINDOW])
            after=index.get(right,[])
            if not 2<=len(after)<=12:continue
            proposals=[]
            for k in before:
                if k==cursor-_WINDOW:continue
                i=k+_WINDOW
                q=next((e for e in after if e>=i),None)
                if q is None or not 8<=q-i<=68 or not (q+_WINDOW<=cursor-_WINDOW or i>=end+2*_WINDOW):continue
                delta=[starts[cursor-_WINDOW+b]-starts[k+b] for b in range(_WINDOW)]
                delta+=[starts[end+b]-starts[q+b] for b in range(_WINDOW)]
                shift=median(delta)
                if abs(shift)<10 or max(abs(x-shift)for x in delta)>.68:continue
                if max(u-v for v,u in zip(starts[i-1:q],starts[i:q+1]))>1.55:continue
                if starts[i]+shift<r['end']-.55 or starts[q-1]+shift>starts[end]+.24:continue
                pattern=keys[i:q]
                if (len(set(pattern))<6 or not all(pattern) or
                    not _consistent(ref,left,right,pattern)):continue
                if skip and (n+10>len(pattern) or keys[cursor:end] in
                             [pattern[h:h+n] for h in range(len(pattern)-n+1)]):continue
                proposals.append((i,q,shift))
            if not proposals:continue
            i,q,shift=min(proposals,key=lambda u:abs(u[-1]))
            yield j,bool(skip),i,q,shift
            break


def _pieces(rows,i,q):
    k=0
    for row in rows:
        end=k+len(row['words'])
        if i<end and k<q:
            words=row['words'][max(i-k,0):q-k]
            yield words
        k=end
        if k>=q:return


def _measure(parts,local,shift,low,high):
    words=[w for row in parts for w in row]
    # Keep enough context for fragments split across projection lines.
    blocks=[];block=[]
    for part in parts:
        if len(block)>=5 and len(block)+len(part)>13:
            blocks.append(block);block=[]
        block.extend(part)
    if block:
        if len(block)<4 and blocks:blocks[-1].extend(block)
        else:blocks.append(block)
    if len(words)<=18 and words[-1]['start']-words[0]['start']<7:
        blocks=[words]
    result=[];strong=0;matches=0
    for chunk in blocks:
        n=len(chunk)
        if n>21 or chunk[-1]['start']-chunk[0]['start']>9:return
        guess=[w['start']+shift for w in chunk]
        row=dict(words=chunk,start=max(0.,guess[0]),end=min(high,guess[-1]+.44))
        a=local(row,1.,1.1)
        b=local(row,.95,1.55)
        if not _valid(a,n) or not _valid(b,n):return
        found=[];extra=None
        labels=_words(row)
        for k,(x,y) in enumerate(zip(a,b)):
            t=(x[0]+y[0])*.5
            stable=abs(x[0]-y[0])<.19 and abs(t-guess[k])<.47
            if stable:
                matches+=1
                if max(x[2],y[2])<=18:found.append(k)
                if min(x[2],y[2])<=3 and max(x[2],y[2])<=10:strong+=1
            if labels[k] in {'没','不','无','你','她','他','我','no','never','not','cant','you','me','he','she','안','못'}:
                if not stable:return
                if max(x[2],y[2])>10 or min(x[2],y[2])>4:
                    if extra is None:
                        wider=dict(row,start=max(0.,row['start']-.15),end=row['end']-.15)
                        extra=local(wider,.95,1.55)
                    if not _valid(extra,n) or abs(extra[k][0]-t)>.14:return
                    votes=sorted([x[2],y[2],extra[k][2]])
                    if votes[0]>4 or votes[1]>8 or votes[-1]>24:return
            result.append(round(t if stable else guess[k],3))
        if len(found)<max(2,.43*n) or not any(min(a[u][2],b[u][2])<=3 for u in found):return
    if strong<.28*len(words) or matches<.78*len(words):return
    if not _audible(local.x,result):return
    if result[0]<low-.38 or result[-1]+.09>high:return
    if any(not .065<=y-x<=1.65 for x,y in zip(result,result[1:])):return
    return result


def restore(p,a,t,rows,local,transcript):
    if (p.get('mode')!='online' or t.get('sidecar') or p.get('noteOverlap')
            or not p.get('fullReference') or a.get('source')!='asr'
            or (p.get('record') or {}).get('artistConflict')):return rows,[],[]
    # Ignore parenthetical backing parts only when testing whether a
    # lead sequence occurs twice. They never supply main-line words.
    raw=re.sub(r'[（(][^（）()\r\n]{1,42}[）)]','',p.get('_repeatWitness') or p['fullReference'])
    src=_parse(raw,t.get('title',''))
    added=[];out=rows[:]
    for j,skip,i,q,shift in list(_jobs(rows,src))[:4][::-1]:
        parts=list(_pieces(rows,i,q))
        if len(parts)>1 and len(parts[-1])==1:
            parts[-2]=parts[-2]+parts[-1]
            parts.pop()
        if any(re.search(r'[（）(){}<>:：]',w['text']) for r in parts for w in r):continue
        right=j+int(skip)
        if out[j-1:right+1]!=rows[j-1:right+1]:continue
        high=rows[right]['start']
        prev=rows[j-1]
        spans=(p.get('_editionMatch') or {}).get('segments',[])
        if len(spans)>1 and not any(s['dst']<=prev['start'] and high<s['stop'] for s in spans):continue
        times=_measure(parts,local,shift,prev['end'],high)
        if not times or times[0]<prev['words'][-1]['start']+.075:continue
        block=[];k=0
        for part in parts:
            line=[dict(text=w['text'],start=times[k+h])for h,w in enumerate(part)]
            k+=len(line)
            stop=times[k] if k<len(times) else min(high,round(times[-1]+.58,3))
            block.append(dict(words=line,start=line[0]['start'],end=stop))
        prior=dict(prev,end=min(prev['end'],times[0]))
        if len(block[0]['words'])<=5 and len(prior['words'])+len(block[0]['words'])<=12 and times[0]-prior['end']<.4:
            prior=dict(prior,words=prior['words']+block[0]['words'],end=block[0]['end'])
            block=block[1:]
        out[j-1:right]=[prior]+block
        added.append(dict(kind='跨行复唱',start=times[0],end=min(high,times[-1]+.5),
                          words=len(times)-(len(rows[j]['words']) if skip else 0),addedRows=len(block)-int(skip),
                          detail='跨行核对两侧唱词与参考的不同轮次，在当前唱段用两种速度复核人声。'))
    return out,added,[]


def retime(rows,tx,local,duration,cancel):
    """Correct an elongated lead-in only when two other phrases agree on
    the internal rhythm and three local measurements find a later onset."""
    groups=defaultdict(list)
    for j,row in enumerate(rows):
        keys=tuple(_words(row))
        if 5<=len(keys)<=13 and len(set(keys))>=4 and all(keys):groups[keys].append(j)
    out=rows[:];changes=[];budget=4
    for key,indices in groups.items():
        if not 3<=len(indices)<=12:continue
        def clock(j):
            return [w['start']-rows[j]['start'] for w in rows[j]['words']]
        for j in indices:
            r=rows[j];times=clock(j)
            other=[clock(i) for i in indices if i!=j]
            template=[median(z) for z in zip(*other)]
            if not 1.1<=times[-1]-template[-1]<=5.0:continue
            if max(abs(x-y) for z in other for x,y in zip(z,template))>.27:continue
            if min(times[h]-template[h] for h in (1,2))<.32:continue
            if not budget:return out,changes,[]
            budget-=1;cancel()
            probes=[local(r,s,pad) for s,pad in [(1.,.70),(.95,1.1),(1.035,.55)]]
            if not all(_valid(z,len(key)) for z in probes):continue
            begin=[median(z[h][0] for z in probes) for h in range(3)]
            if any(abs(z[h][0]-begin[h])>.12 for z in probes for h in range(3)):continue
            if sum(median(z[h][2] for z in probes)<=4 for h in range(3))<2:continue
            if not 1.3<=begin[0]-r['start']<=4.8:continue
            if max(abs(begin[h]-begin[0]-template[h]) for h in range(3))>.21:continue
            if any(r['start']-.08<=t<begin[0]-.24 and q>=.70 and
                _key(word) in key for t,word,q in tx):continue
            starts=[round(begin[0]+v,3) for v in template]
            starts[:3]=[round(u,3) for u in begin]
            limit=rows[j+1]['start'] if j+1<len(rows) else duration
            if not .12<=limit-starts[-1]<=1.15 or not _audible(local.x,starts):continue
            if min(y-x for x,y in zip(starts,starts[1:]))<.07:continue
            end=round(min(limit,starts[-1]+.56),3)
            out[j]=dict(r,start=starts[0],end=end,words=[dict(w,start=t) for w,t in zip(r['words'],starts)])
            changes.append(dict(kind='复唱起句',start=r['start'],end=end,words=len(key),
                                detail='另两轮句内节奏相符，本轮三个窗口定位到较晚的实际起唱。'))
    return out,changes,[]

