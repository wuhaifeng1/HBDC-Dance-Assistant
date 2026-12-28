"""Read the selected lyrics back against the visible timeline, including partial lines.

A reference identifies a candidate, not proof of a performance. Each new
onset needs local vocal evidence. Beats can break ties between local readings
or corroborate a fast run, but never create a word time or change a beat.
"""
from bisect import bisect_left, bisect_right
from statistics import median
from difflib import SequenceMatcher
from copy import deepcopy
import re

from audit_pass import paired,visible,_replies,FILLERS
from edition_pass import _clean
from edition_sections import _tokens
from reprise import _audible
from full_gaps import _valid,_supported

def _source(p,a,t):
    chosen=next((x for x in p.get('_layouts',()) if x[0] in ('selected','embedded')),None)
    if not chosen or t.get('sidecar'):return [],[]
    kind,src,near,direct=chosen
    if len(near)<5 or len(direct)<3:return [],[]
    src=[r for r in src if not r.get('_unmapped') and not r.get('background')
         and r['start']<a['duration'] and r['words'] and all(_tokens(r))]
    # A tag may begin with a credit or a title-only label. It cannot
    # establish a missing entrance. Actual singing from zero stays eligible.
    title=_clean(re.split(r'[(（]',t.get('title',''))[0])
    if src and src[0]['start']<6. and title:
        first=src[0]['text']
        if (_clean(first)==title or _clean(first).startswith(title) and ' - ' in first
                or re.match(r'(?i)^original title\b',first)):src=src[1:]
    if not 5<=len(src)<=350:return [],[]
    if kind=='selected' and p.get('plainReference') and (p.get('_editionMatch') or {}).get('mode')!='cut':
        src=_supplement(src,p['plainReference'],t.get('title',''))
    return src,near


def _supplement(src,plain,hint):
    """Plain lyrics have no clock. Only entire extra lines between unique
    unchanged neighbours in this very release get a search window."""
    from phrase_check import _source as parse
    other=parse(None,plain,hint)
    if not other:return src
    original=[tuple(_tokens(r)) for r in src]
    words=[tuple(_tokens(r)) for r in other]
    if original==words:return src
    diff=SequenceMatcher(None,original,words,autojunk=False)
    if diff.ratio()<.80:return src
    output=list(src)
    for op,i,j,k,h in reversed(diff.get_opcodes()):
        if op!='insert' or h-k!=1 or not 0<i<len(src) or not 3<=len(words[k])<=14:continue
        if any(len(q)<3 or original.count(q)!=1 or words.count(q)!=1
               for q in original[i-1:i+1]):continue
        if words[k-1:k]+words[h:h+1]!=original[i-1:i+1] or words[k] in original:continue
        prev,nxt=src[i-1:i+1]
        u,v=prev['start'],nxt['start']
        if not 2.5<=v-u<=10:continue
        s=max(u+.8,min(prev['end'],(u+v)*.5))
        if v-s<1.2:continue
        row=other[k]
        output.insert(i,dict(row,start=s,end=v,_plain=True,words=[
            dict(w,start=s+(v-s)*z/len(words[k])) for z,w in enumerate(row['words'])]))
    return output


def _comparison(src,rows,p):
    main,side=visible(rows,p.get('noteOverlap') or (),p.get('backing') or ())
    main=[(u,_clean(x)) for u,x in main]
    ref=[];index=[]
    stamps=[t for t,_ in main]; keys=[w for _,w in main]
    for i,r in enumerate(src):
        index.append(len(ref))
        tokens=_tokens(r)
        # Line-timed LRC often allocates the following instrumental rest
        # to its last words. Match a unique complete phrase across display
        # wraps before comparing the fallback per-word estimates.
        pos=[]
        if len(tokens)>=3 and len(set(tokens))>=2:
            lo=bisect_left(stamps,r['start']-1.55)
            hi=bisect_right(stamps,r['start']+1.55)
            # Some paired clauses start together in the file but the singer
            # waits before the second. A complete contiguous sequence is
            # already covered unless it extends into another source line.
            until=src[i+1]['start'] if i+1<len(src) else r['end']
            pos=[j for j in range(lo,hi) if keys[j:j+len(tokens)]==tokens and
                 stamps[j+len(tokens)-1]<max(r['end']+1.48,min(until+.45,r['end']+5.))]
        if len(pos)==1:ref.extend(main[pos[0]:pos[0]+len(tokens)])
        else:ref.extend((w['start'],k) for w,k in zip(r['words'],tokens))
    found=paired(ref,main,1.48)
    used=set(found)
    _replies(ref,used,[(u,v,tuple(_clean(w) for w in words)) for u,v,words in side],.55)
    gaps=[]
    for i,r in enumerate(src):
        lo=index[i];n=len(r['words'])
        missing=[j for j in range(n) if lo+j not in used]
        if not missing:continue
        spans=[]
        for j in missing:
            if not spans or spans[-1][-1]+1!=j:spans.append([])
            spans[-1].append(j)
        keep={j:found[j+lo] for j in range(n) if j+lo in found}
        gaps.append((i,spans,keep))
    return len(ref),len(used),gaps


def _pulse(a,u,v):
    """Reject a local splice, a missing or uncertain pulse and unstable tempo."""
    review=a.get('fullRhythm') or {}
    if not review.get('complete'):return
    beats=a.get('beats') or []
    conf=a.get('beatConfidence') or []
    if len(beats)!=len(conf) or len(beats)<5 or u<beats[0] or v>beats[-1]:return
    if any(z.get('kind') not in ('corrected','alternative') and
           z.get('start',0)<v+.18 and z.get('end',z.get('start',0))>u-.18
           for z in review.get('issues') or ()):return
    l=max(0,bisect_left(beats,u)-2);h=min(len(beats),bisect_right(beats,v)+2)
    d=[y-x for x,y in zip(beats[l:h-1],beats[l+1:h])]
    if len(d)<3 or min(conf[l:h])<.60:return
    period=median(d)
    if .25<=period<=1.16 and max(abs(dt-period) for dt in d)<=.19*period:return period


def _score(views,period):
    times=[];strong=[];rank=[];spread=[]
    # In a rapid run, resolve a split vote by the neighbouring subdivisions
    # only when at least two readings actually heard that onset.
    assisted=False
    for hits in zip(*views):
        candidates=[tuple(v for v in hits if abs(v[0]-u[0])<.092) for u in hits]
        candidates=[c for c in candidates if len(c)>=2 and max(v[0] for v in c)-min(v[0] for v in c)<.15]
        if not candidates:return
        def rate(c):
            return len(c),sum(v[2]<=4 and v[1]>=-6.5 for v in c)
        tied=[c for c in candidates if rate(c)==max(map(rate,candidates))]
        chosen=min(tied,key=lambda c:sum(v[2] for v in c))
        def stamp(c):return round(median(v[0] for v in c),3)
        if period and times and len(tied)>1 and not rate(chosen)[1]:
            def error(c):
                step=(stamp(c)-times[-1])/period
                return min(abs(step-n) for n in (.25,.5,.75,1.,1.5,2.))
            best=min(tied,key=error)
            if error(best)<.085 and error(chosen)>.15:
                assisted=True;chosen=best
        times.append(stamp(chosen))
        spread.append(max(v[0] for v in chosen)-min(v[0] for v in chosen))
        strong.append(sum(v[2]<=5 and v[1]>=-6.5 for v in chosen)>=2)
        rank.append(min(v[2] for v in chosen))
    return times,strong,rank,spread,assisted


def _listen(r,local,a,narrow=False):
    n=len(r['words']);u=r['start'];v=min(r['end'],a['duration'],u+10.)
    if not 2<=n<=24 or not .46<=v-u<=10 or not 0<=u<v:return
    query=dict(r,end=v,start=u+.69 if narrow else u)
    views=[]
    for speed,pad in [(1.,1.31),(.955,1.58),(1.029,1.04)]:
        hits=local(query,speed,pad)
        if not _valid(hits,n):return
        if not views and sum(z[2]<=12 for z in hits)<2:return
        views.append(hits)
    period=_pulse(a,u,v)
    result=_score(views,period)
    if not result:return
    ts,strong,rank,spread,assisted=result
    if (abs(ts[0]-u)>(1.3 if r.get('_plain') else .64) or ts[0]<0 or ts[-1]>v+.27
            or any(not .074<=y-x<=2.25 for x,y in zip(ts,ts[1:]))
            or not _audible(local.x,ts)):return
    return ts,strong,rank,spread,period,assisted


def _precise(p,r,local,a):
    """A second layout of the chosen ID can split a mixed-language line.
    Accept only if its words include the original line in order. Refuse
    substitutions. Each added clause must still agree with the local mix."""
    target=_tokens(r)
    for kind,layout,near,direct in p.get('_layouts') or ():
        if kind!='amll' or len(near)<12 or len(direct)<5:continue
        group=[v for v in layout if r['start']-1.20<=v['start']<r['end']-.4
               and v['end']<r['end']+.30 and v.get('_precise')]
        if not 1<=len(group)<=2 or any(x['end']>y['start'] for x,y in zip(group,group[1:])):continue
        parts=[_tokens(v) for v in group]
        flat=sum(parts,[])
        if not 5<=len(flat)<=len(target)+4 or len(set(flat))<4:continue
        blocks=SequenceMatcher(None,target,flat,autojunk=False).get_matching_blocks()
        if sum(b.size for b in blocks)!=len(target):continue
        # Every source line must have substantive words in this passage.
        if any(len(set(part)&set(target))<2 for part in parts):continue
        if any(w in ('not','no','never','没','不','无','别') for w in flat):continue
        result=[]
        for z,v in enumerate(group):
            # Ignore extra pickup syllables if they precede the first
            # selected word. The main lyric begins at its own measured onset.
            if z==0 and blocks[0].b and blocks[0].size>=3:
                words=v['words'][blocks[0].b:]
                if not words:break
                v=dict(v,words=words,start=words[0]['start'])
            probe=_listen(v,local,a) or _listen(v,local,a,True)
            if not probe:break
            ts,strong,rank,spread,period,_=probe
            delta=[u-w['start'] for u,w in zip(ts,v['words'])]
            if (not period or sum(strong)<max(3,.36*len(ts)) or max(rank)>1000
                    or max(spread)>.13 or max(map(abs,delta))>.28
                    or abs(median(delta))>.22 or max(delta)-min(delta)>.34
                    or not any(abs(step-period*m)<.09 for step in
                        (y-x for x,y in zip(ts,ts[1:])) for m in (.5,1.,1.5))):break
            result.append((v,probe))
        else:
            return result
    return []


def _evidence(row,ids,probe,bracket,cluster,tx):
    times,strong,rank,spread,period,assisted=probe
    keys=_tokens(row)
    n=len(ids);a,b=ids[0],ids[-1]
    clear=sum(strong[i] for i in ids)
    best=[rank[i] for i in ids]
    if len(set(keys[i] for i in ids))<2:return
    if any(keys[i] in ('not','never','no','别','不','没','未','无') and not (
            strong[i] and any(abs(u-times[i])<.18 and q>=.5 and _clean(w)==keys[i] for u,w,q in tx))
            for i in ids):return
    if row.get('_plain') and (not bracket or clear<n or max(best)>3):return
    # Ordinary strong phrases do not need a beat grid. A lead-in can be
    # corroborated by other phrases independently heard on the same clock.
    if (clear>=max(2,.67*n) and max(best)<=55 and sum(k<=12 for k in best)>=.72*n
            and (bracket or cluster or (clear==n and max(best)<=3 and n>=4))):
        return assisted
    if not period or not (bracket or cluster):return
    if max(spread[i] for i in ids)>.114:return
    # Repeated syllables following a clear pickup: insist on independent
    # positions in the mix at the local beat spacing, not a copied loop.
    if (n>=5 and a==0 and all(strong[:2]) and len(set(keys[2:]))==1 and
            max(best)<=125 and all(abs((y-x)/period-1)<.245 for x,y in zip(times[2:],times[3:]))):
        return True
    steps=[(times[j]-times[j-1])/period for j in ids if j>a]
    regular=sum(min(abs(dt-k) for k in (.25,.5,.75,1.,1.25,1.5,2.,3.))<.105 for dt in steps)
    if regular<.55*len(steps):return
    # Permit one weak internal word between clearly articulated words.
    if (n>=5 and clear>=max(3,.50*n) and strong[a] and strong[b] and
            sum(k>16 for k in best)<=1 and max(best)<=220):return True
    # Short spoken groups often lose consonants in the accompaniment.
    if cluster and n>=3 and clear>=max(1,.33*n) and max(best)<=30 and sum(k<=10 for k in best)>=.66*n:
        return True


def _fast(r,ids,near,a,local,tx):
    """Re-open a dense run in its own narrow window. Choose an ordered
    path through measured syllable onsets, including slower readings. No
    snapping: even the weakest onset must occur in multiple local views."""
    u,v=r['start'],r['end']
    keys=_tokens(r);n=len(keys)
    # A line stamp spans rests as well as singing. Use it only to bound
    # inference. Judge the measured steps below, never seconds per word.
    if (not 5<=len(ids)<=n<=16 or len(set(keys))<5 or r.get('_plain') or
            not .46<=v-u<=10 or len(near)<14 or re.search('[()（）]',r['text'])):return
    left=[y-x for _,x,y in near if 0<u-x<10][-2:]
    right=[y-x for _,x,y in near if 0<x-u<10][:2]
    if not left or not right or max(map(abs,(left[-1],right[0])))>.24:return
    period=_pulse(a,u,v)
    if not period:return
    test=dict(r,start=u+min(.77,(v-u)*.9))
    views=[]
    for speed,lead in ((1.,1.31),(.955,1.58),(1.029,1.04),(.88,1.50),(.815,1.38)):
        hits=local(test,speed,lead)
        if not _valid(hits,n):return
        if not views and sum(hits[i][2]<=40 for i in ids)<.65*len(ids):return
        views.append(hits)
    states=[(0.,[])]
    solid=0;useful=0
    for j,hits in enumerate(zip(*views)):
        center=median(h[0] for h in hits)
        good=[h for h in hits if abs(h[0]-center)<=.086]
        if len(good)<3:return
        if j in ids:
            rank=min(h[2] for h in good)
            if rank>125:return
            solid+=sum(h[2]<=6 and h[1]>=-7. for h in good)>=2
            useful+=rank<=24
            if keys[j] in ('not','never','no','不','别','没','未','无') and (
                    sum(h[2]<=3 and h[1]>=-4.2 for h in good)<4 or
                    any(abs(u-center)<.1 and _clean(w)!=keys[j] and q>=.6 for u,w,q in tx)):return
        next_states=[]
        for at in sorted(set(h[0] for h in good)):
            if sum(abs(h[0]-at)<=.06 for h in good)<2:continue
            candidates=[]
            for loss,path in states:
                if path:
                    dt=at-path[-1]
                    if not .074<=dt<=.85*period:continue
                    penalty=min(abs(dt-period*m) for m in (.25,.333,.5,.75))
                else:penalty=0.
                candidates.append((loss+abs(at-center)+.36*penalty,path+[at]))
            if candidates:next_states.append(min(candidates))
        if not next_states:return
        states=next_states
    if solid<max(2,.38*len(ids)) or useful<len(ids)-1:return
    times=min(states)[1]
    if (abs(times[0]-u)>.18 or times[-1]>v+.10 or not _audible(local.x,times)
            or not _supported(r,times,tx)[0]):return
    return times


def _insert(rows,r,ids,keep,ts,duration):
    """Keep every old word and onset, including a prefix or tail across wraps."""
    from full_lyrics import _wrap
    starts=[q['start'] for q in rows]
    left,right=ids[0],ids[-1]+1
    begin,end=ts[left],ts[right-1]
    new=[dict(text=r['words'][i]['text'],start=ts[i]) for i in ids]
    if keep:
        # A contiguous prefix/suffix (or both) must be the exact same
        # occurrence, not words borrowed from an adjacent repeated line.
        offsets=[(j,k) for j,q in enumerate(rows) for k in range(len(q['words']))]
        if min(keep.values())<0 or max(keep.values())>=len(offsets):return
        pos=[offsets[k] for k in keep.values()]
        if len(set(j for j,k in pos))!=1:return
        j=pos[0][0];old=rows[j]
        if len(old['words'])!=len(keep) or len(keep)<2:return
        if [k for _,k in pos]!=list(range(len(keep))):return
        if any(abs(old['words'][k]['start']-ts[i])>.205 for i,(_,k) in zip(keep,pos)):return
        words=deepcopy(old['words'])
        if left and re.search(r'[a-zA-Z가-힣]\s*$',words[left-1]['text']) and r['words'][left-1]['text'].endswith(' '):
            words[left-1]['text']=words[left-1]['text'].rstrip()+' '
        words[left:left]=new
        count=1
    else:
        j=bisect_left(starts,begin)
        words=new;count=0
    if any(y['start']-x['start']<.074 for x,y in zip(words,words[1:])):return
    at=words[0]['start'];last=words[-1]['start']
    ceiling=rows[j+count]['start'] if j+count<len(rows) else duration
    if last+.124>ceiling:return
    if j and rows[j-1]['end']>at:
        prev=rows[j-1]
        if (prev['end']-at>.35 or prev['words'][-1]['start']+.12>at
                or at-prev['start']<.39):return
    stop=old['end'] if keep and right<len(ts) else min(ceiling,last+.46)
    group=_wrap([dict(start=at,end=round(stop,3),words=words)])
    if any(v['end']-v['start']<.39 for v in group):return
    if j and rows[j-1]['end']>at:rows[j-1]=dict(rows[j-1],end=at)
    rows[j:j+count]=group
    return dict(kind='原词复核补词',start=begin,end=round(min(stop,end+.4,ts[right] if right<len(ts) else stop),3),
                words=len(ids),addedRows=len(group)-count)


def _eligible(r,ids,keep):
    if len(ids)<2 or len(ids)+len(keep)!=len(r['words']):return False
    if r.get('echo') or re.search(r'[:：<>【】]|字幕|出品|原唱|翻译|发行',r['text']):return False
    if re.search(r'[()（）]',r['text']) and not re.fullmatch(r"[^()（）]*[（(][一-龥]{2,5}[）)]\s*",r['text']):return False
    tokens=_tokens(r)
    terms=[tokens[i] for i in ids]
    return len(set(terms))>=2 and any(w not in FILLERS for w in terms)


def restore(p,a,t,rows,local,transcript):
    src,near=_source(p,a,t)
    if not src or p.get('noteOverlap') or not rows or (p.get('stats') or {}).get('partial'):
        return rows,[],[]
    _,_,gaps=_comparison(src,rows,p)
    base=[w['start'] for r in rows for w in r['words']]
    proposals={};changes=[];extra=[]
    for i,spans,keep in gaps:
        r=src[i]
        if len(spans)!=1 or not _eligible(r,spans[0],keep):continue
        if t.get('groupDance') and re.search(r'[ぁ-ヺ]',r['text']):continue
        if not keep and any(r['start']+.48<u<r['end']-.48 for u in base):continue
        if any(v['end']>r['start']-.15 and v['start']<r['end']+.15 for v in p.get('backing') or ()):continue
        part=r.get('_part')
        same=[(j,x,y) for j,x,y in near if part is None or
              (j<len(src) and src[j].get('_part')==part)]
        lo=[y-x for _,x,y in same if 0<r['start']-x<20][-3:]
        hi=[y-x for _,x,y in same if 0<x-r['start']<20][:3]
        if lo and hi and abs(median(lo)-median(hi))>.57:continue
        if not lo and not hi and not (i<8 and r['start']<25 and len(same)>=12):continue
        probe=_listen(r,local,a)
        if not probe and part is not None and lo and hi:
            from retained import refine_window
            adjusted=refine_window(r,lo,hi,a['duration'])
            if adjusted:probe=_listen(adjusted,local,a)
        if probe:proposals[i]=(r,spans[0],keep,probe,bool(lo and hi))
        elif lo and hi:proposals[i]=(r,spans[0],keep,None,False)
        if (not keep and (not probe or sum(probe[1])<.5*len(probe[1])) and
                not (p.get('record') or {}).get('artistConflict') and
                (lo or hi) and len(r['words'])>=5):
            precise=_precise(p,r,local,a)
            if precise:extra.append((i,precise))
    for i,(r,ids,keep,probe,bracket) in proposals.items():
        ts=probe[0] if probe else []
        cluster=probe and any(v and other.get('_part')==r.get('_part') and 0<abs(j-i)<=2 and abs(other['start']-r['start'])<9 and
                    abs((ts[0]-r['start'])-(v[0][0]-other['start']))<.34 and
                    sum(v[1])>=max(2,.56*len(v[1])) for j,(other,_,_,v,_) in proposals.items())
        assisted=_evidence(r,ids,probe,bracket,cluster,transcript) if probe else None
        if assisted is None:
            same=[z for z in near if r.get('_part') is None or
                  (z[0]<len(src) and src[z[0]].get('_part')==r.get('_part'))]
            ts=_fast(r,ids,same,a,local,transcript)
            if not ts:continue
            assisted=True
        if re.search(r'[()（）]',r['text']) and (not probe or not all(probe[1][-2:])):continue
        if not _supported(r,ts,transcript)[0] and not (assisted and len(set(_tokens(r)[2:]))==1):continue
        # Re-establish the indices after previous insertions, never the
        # evidence for the proposal itself.
        if keep:
            flat=[w['start'] for q in rows for w in q['words']]
            keep={key:bisect_left(flat,base[val]) for key,val in keep.items()}
        event=_insert(rows,r,ids,keep,ts,a['duration'])
        if event:
            event.update(beatAssisted=assisted,detail='原词与本段多次人声定位吻合，'+
                    ('局部拍距也支持这段连唱。' if assisted else '保留相邻字词的起唱时间。'))
            changes.append(event)
    for i,group in extra:
        extra_events=[];candidate=deepcopy(rows)
        for r,probe in group:
            ts=probe[0]
            if (any(ts[0]-.12<w['start']<ts[-1]+.12 for q in rows for w in q['words']) or
                    any(v['end']>ts[0] and v['start']<ts[-1]+.12 for v in p.get('backing') or ()) or
                    not _supported(r,ts,transcript)[0]):break
            event=_insert(candidate,r,list(range(len(ts))),{},ts,a['duration'])
            if not event:break
            event.update(beatAssisted=True,detail='同版逐字词与本地分句复听一致，结合局部拍距补回。')
            extra_events.append(event)
        else:
            rows=candidate;changes.extend(extra_events)
    return rows,changes,[]


def _beat_phase(beats,at):
    k=bisect_right(beats,at)
    if 0<k<len(beats) and beats[k]>beats[k-1]:
        return (at-beats[k-1])/(beats[k]-beats[k-1])


def _between_times(r,left,right,expected,period,a,local,tx):
    """Rehear a whole line with two known words on either side. Context
    provides boundaries only. Score the missing words independently."""
    keys=_tokens(r)
    query=dict(start=left[0]['start'],end=right[2]['start'],
               words=left+r['words']+right[:2])
    views=[]
    from review_workers import probes
    settings=((1.,1.31),(.955,1.58),(1.029,1.04),(.88,1.50),
              (.815,1.38),(1.,2.4),(.95,1.83))
    for hits in probes(local,query,settings):
        if not _valid(hits,len(keys)+4):continue
        if any(abs(h[0]-w['start'])>.12 for h,w in
               zip(hits[:2]+hits[-2:],left+right[:2])):continue
        if any(min(h[2] for h in pair)>5 for pair in (hits[:2],hits[-2:])):continue
        views.append(hits[2:-2])
    if len(views)<5:return
    def phase(at):
        step=_beat_phase(a['beats'],at)
        if step is None:return 1.
        return abs(step-round(4*step)/4)
    stamps=[];strong=set();on_grid=0
    for j,col in enumerate(zip(*views)):
        # At the entrance, two different pickups can both attract the
        # decoder. Use the surrounding sung lines to select the occurrence.
        if not j:col=[h for h in col if abs(h[0]-expected)<=min(.16,period*.25)]
        if not col:return
        center=median(h[0] for h in col)
        votes=[h for h in col if abs(h[0]-center)<=.09]
        if len(votes)<(3 if not j else len(views)//2+1):return
        if min(h[2] for h in votes)>160:return
        if sum(rank<=6 and lp>=-6.5 for _,lp,rank in votes)>=2:strong.add(keys[j])
        # Prefer the pulse only among recorded onsets. A syncopated word
        # keeps its own time, even when a theoretical beat would fit better.
        at=min((h[0] for h in votes),key=lambda u:abs(u-center)+.5*period*phase(u))
        stamps.append(at)
        on_grid+=phase(at)<=.095
    if (len(strong)<max(2,.30*len(keys)) or on_grid<.65*len(keys)
            or stamps[-1]+.124>right[0]['start']
            or any(not .074<=v-u<=2*period for u,v in zip(stamps,stamps[1:]))
            or not _audible(local.x,stamps) or not _supported(r,stamps,tx)[0]):return
    # One misheard word can represent several syllables. A separate
    # competing phrase, or an unconfirmed negation, vetoes this repair.
    heard=[(u,_clean(w)) for u,w,q in tx if q>=.70 and stamps[0]-.08<=u<right[0]['start']-.12
           and not w.startswith('<') and _clean(w)]
    if sum(w not in keys for _,w in heard)>=2:return
    if any(k in ('not','never','no','别','不','没','未','无') and
           not any(w==k and abs(u-at)<.18 for u,w in heard) for k,at in zip(keys,stamps)):return
    return stamps


def _repeated_entry(src,i,anchors,rows,stereo,expected,boundary,stop,beats,local,tx):
    """A refrain may start under a previous verse. Find the same pair of
    lines elsewhere in this recording, then match the audio of the first
    line independently of the second. Require examples on both sides."""
    from repeat_clock import _align
    keys,after=map(_tokens,src[i:i+2])
    if len(keys)<5 or any(k in ('not','never','no','别','不','没','未','无') for k in keys):return
    if any(expected-.1<=u<stop-.12 and q>=.7 and _clean(w) and _clean(w) not in keys
           for u,w,q in tx):return
    pairs=[k for k in range(len(src)-1) if k+1 in anchors
           and abs(src[k]['start']-expected)>6 and _tokens(src[k])==keys and _tokens(src[k+1])==after]
    if len(pairs)<3 or not pairs[0]<i<pairs[-1]:return
    target=_beat_phase(beats,stop)
    if target is None:return
    aligned=[]
    for k in pairs[:10]:
        local.cancel()
        for line,nxt in zip(rows,rows[1:]):
            if (abs(line['start']-src[k]['start'])>.55 or abs(nxt['start']-anchors[k+1])>.24
                    or _tokens(line)!=keys or _tokens(nxt)!=after):continue
            stamps=[w['start'] for w in line['words']]
            lag=stop-nxt['start']
            # Compare phase at both occurrences, not a tempo extrapolated
            # over the intervening minutes.
            other=_beat_phase(beats,nxt['start'])
            if other is None:continue
            diff=abs(other-target)
            if min(diff,1-diff)>.25:continue
            hit=_align(stereo(),stamps,lag)
            if not hit or hit[1]<.62 or abs(hit[0]-lag)>.12:break
            times=[round(u+hit[0],3) for u in stamps]
            if abs(times[0]-expected)<=.24 and times[-1]+.12<stop:
                aligned.append((hit[1],times,k))
            break
    # Use one measured occurrence. Other occurrences must corroborate
    # every word. A regular backing loop alone cannot choose the text.
    for confidence,ts,_ in sorted(aligned,reverse=True):
        if confidence<.70 or ts[0]<boundary:continue
        agree=[k for _,us,k in aligned if max(abs(u-v) for u,v in zip(us,ts))<=.19]
        if len(agree)>=3 and min(agree)<i<max(agree) and _audible(local.x,ts):return ts


def restore_between(p,a,t,rows,local,transcript):
    """An isolated blank on an original timeline. Freeze the neighbouring
    words before inserting anything. Never borrow from a repaired line."""
    match=p.get('_editionMatch') or {}
    selected=next((x for x in p.get('_layouts',()) if x[0]=='selected'),None)
    if (match.get('mode') not in ('direct','speed') or len(match.get('segments',()))!=1 or not selected
            or (t.get('editionProfile') or {}).get('mode') in ('variant','cut')
            or p.get('mode')!='online' or a.get('source')!='asr' or p.get('noteOverlap')
            or t.get('sidecar') or (p.get('stats') or {}).get('partial')
            or (p.get('record') or {}).get('artistConflict')):return rows,[],[]
    _,src,near,direct=selected
    frozen={j:y for j,x,y in near if j in direct}
    anchors={j:y for j,x,y in near}
    from functools import lru_cache
    @lru_cache(maxsize=1)
    def stereo():
        from ctc_clock import samples
        return samples(t['path'],stereo=True)
    edits=[];original=rows[:]
    flat=[w for row in original for w in row['words']]
    starts=[w['start'] for w in flat]
    for i,spans,keep in _comparison(src,rows,p)[2]:
        if keep or not 0<i<len(src)-1:continue
        bracket=i-1 in frozen and i+1 in frozen
        if not bracket and (not t.get('path') or i+1 not in anchors):continue
        prev,r,nxt=src[i-1:i+2]
        ids=spans[0];keys=_tokens(r)
        if (not 4<=len(ids)==len(keys)<=16 or len(set(keys))<4 or not all(keys)
                or not _eligible(r,ids,keep) or re.search('[()（）]',r['text'])
                or r.get('_plain') or r.get('background') or r.get('_unmapped')
                or not .46<=r['end']-r['start']<=10 or abs(r['end']-nxt['start'])>.15
                or any(s.get('_part')!=0 or not isinstance(s.get('_sourceIndex'),int) for s in (prev,r,nxt))
                or [s.get('_sourceIndex') for s in (prev,r,nxt)]!=
                   [r['_sourceIndex']-1,r['_sourceIndex'],r['_sourceIndex']+1]):continue
        j=bisect_left(starts,r['start']+.30)
        l,h=len(prev['words']),len(nxt['words'])
        if l<3 or h<3 or j<l or j+h>len(flat):continue
        if ([_clean(w['text']) for w in flat[j-l:j+h]]!=_tokens(prev)+_tokens(nxt)
                or (bracket and abs(starts[j-l]-frozen[i-1])>.18)
                or abs(starts[j]-anchors[i+1])>.18):continue
        lo,hi=prev['start'],nxt['start']
        before=starts[j-l]-lo;after=starts[j]-hi
        if not lo<r['start']<hi or max(abs(before),abs(after))>.24:continue
        period=_pulse(a,starts[j-l],starts[j+1])
        if not period or abs(before-after)>min(.22,.40*period):continue
        expected=r['start']+before+(after-before)*(r['start']-lo)/(hi-lo)
        boundary=next((q['end'] for q in original if q['words'][-1] is flat[j-1]),None)
        if boundary is None or boundary>expected+.12 or starts[j]-boundary<.46:continue
        if any(v['end']>boundary and v['start']<starts[j] for v in p.get('backing') or ()):continue
        ts=_between_times(r,flat[j-2:j],flat[j:j+3],expected,period,a,local,transcript) if bracket else None
        repeated=False
        if not ts and t.get('path'):
            ts=_repeated_entry(src,i,anchors,original,stereo,expected,boundary,starts[j],a['beats'],local,transcript)
            repeated=bool(ts)
        if not ts or ts[0]<boundary:continue
        event=_insert(rows,r,ids,{},ts,a['duration'])
        if event:
            event.update(beatAssisted=True,retained=True,
                detail=('原版相邻歌词和拍点对应，同一录音中前后至少三遍复唱的声谱吻合，补回整句。'
                        if repeated else '原版前后两句与录音对应，结合拍点和相邻唱词复听，补回中间整句。'))
            edits.append(event)
    return rows,edits,[]


def summarize(draft,p,a,t,before,after,changes):
    src,_=_source(p,a,t)
    if not src:return {},[]
    initial=_comparison(src,before,draft)[1]
    words,matched,gaps=_comparison(src,after,p)
    events=[];points=visible(after,p.get('noteOverlap') or (),p.get('backing') or ())[0]
    for i,spans,keep in gaps:
        r=src[i]
        for span in spans:
            if len(span)<3 or not _eligible(r,span,keep):continue
            u=r['words'][span[0]]['start']
            j=span[-1]+1
            v=min(a['duration'],r['words'][j]['start'] if j<len(r['words']) else r['end'],u+6.)
            if v-u<.52 or any(u+.30<s<v-.32 for s,_ in points):continue
            if any(b['start']<v and b['end']>u for b in p.get('backing') or ()):continue
            text=''.join(r['words'][h]['text'] for h in span).strip()
            events.append(dict(kind='原词未完整显示',start=round(u,3),end=round(v,3),words=len(span),
                 sourceText=text,sourceLine=r['text'],
                 detail='原词「'+text+'」未在附近完整显示，请核对是否漏显、剪去或属于其他声部。'))
    edits=[z for z in changes if z.get('kind') in ('原词复核补词','复唱短应答')]
    return dict(words=words,matched=matched,initialMatched=initial,missingSpans=len(events),
                restored=sum(z['words'] for z in edits),
                beatAssisted=sum(bool(z.get('beatAssisted')) for z in edits)),events


def prioritize(issues,remaining):
    def redundant(e):
        if e.get('kind') not in ('参考唱段待辨','疑似缺段','原词缺口待听辨'):return False
        u,v=e['start'],e.get('end',e['start'])
        return any(abs(u-z['start'])<.65 and abs(v-z['end'])<1.2 for z in remaining)
    return [e for e in issues if not redundant(e)]+remaining
