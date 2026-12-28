"""Reconcile what is heard with what will be visible, before and after repair.

The acoustic guide is never used as a lyric source. A missing match is a
reason to inspect a region, not permission to add or delete any words.
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from difflib import SequenceMatcher
from statistics import median
import re
from ctc_clock import cues
from full_retime import normalized as key
from local_review import blank_sections

FILLERS=set('嗯啊哦哈喔噢唉呀哎啦喽哟呜嘿咿嗯哇') | set(
    'oh yeah la na ah hey ha woah ooh uh woo hmm eh'.split())


def _units(s):
    return tuple(key(x) for x in re.findall(r"[a-zA-Z0-9]+(?:['’][a-zA-Z]+)*|[^\W_]",s))


def visible(rows,overlap=(),backing=()):
    # Use the real note times for the earlier entrance of the second voice.
    shifts={v['line']:v['times'] for v in overlap}
    main=[]
    for i,r in enumerate(rows):
        times=shifts.get(i)
        main.extend((times[j] if times else w['start'],key(w['text']))
                    for j,w in enumerate(r['words']) if key(w['text']))
    main.sort(key=lambda z:z[0])
    return main,[(v['start'],v['end'],_units(v['text'])) for v in backing]


def paired(heard,main,slack=1.35):
    """Nearest maximum ordered match, with no reuse of a displayed token."""
    pos=defaultdict(list)
    for j,(at,s) in enumerate(main):pos[s].append((at,j))
    tree=[(0,0,-1)]*(len(main)+1)
    history=[]
    def best(k):
        z=(0,0,-1)
        while k:
            z=max(z,tree[k])
            k-=k&-k
        return z
    for i,(at,s) in enumerate(heard):
        options=pos.get(s,())
        lo=bisect_left(options,(at-slack,-1))
        hi=bisect_right(options,(at+slack,len(main)))
        for u,j in reversed(options[lo:hi]):
            count,err,parent=best(j)
            candidate=(count+1,err-abs(at-u),len(history))
            history.append((i,j,parent))
            k=j+1
            while k<len(tree):
                tree[k]=max(tree[k],candidate)
                k+=k&-k
    index=best(len(main))[2]
    matched={}
    while index>=0:
        i,j,index=history[index]
        matched[i]=j
    return matched


def _replies(heard,used,side,slack=.28):
    # Compare the whole side cue. Do not distribute its duration by word.
    for u,v,text in side:
        offset=0
        for j,(at,s) in enumerate(heard):
            if j in used or not u-slack<=at<=v+slack:continue
            try:i=text.index(s,offset)
            except ValueError:continue
            offset=i+1
            used.add(j)


def _gaps(rows,overlap,side,duration):
    spans=[(r['start'],r['end']) for r in rows]
    for z in overlap:
        spans[z['line']]=(z['times'][0],spans[z['line']][1])
    spans.extend((u,v) for u,v,_ in side)
    last=0.
    for u,v in sorted(spans)+[(duration,duration)]:
        if u-last>=.36:yield last,u
        last=max(last,v)


def _ref_gaps(p,gaps,group=False,main=()):
    # A fade-out or instrumental cut may differ from the release. An
    # extrapolated closing or opening line is only a listening suggestion.
    for kind,src,near,direct in p.get('_layouts') or ():
        if kind not in ('selected','embedded') or len(near)<5 or len(direct)<3:continue
        matched={j for j,_,_ in near}
        for j,r in enumerate(src):
            if j in matched or r.get('_unmapped') or r.get('background'):continue
            s=r['start']
            close=sorted((abs(x-s),y-x) for _,x,y in near if abs(x-s)<21)[:3]
            if len(close)<2 or close[0][0]>10:continue
            offsets=[d for _,d in close]
            if max(offsets)-min(offsets)>.52:continue
            point=s+median(offsets)
            for u,v in gaps:
                if v-u<1.05 or not u-.26<=point<=v-.59:continue
                if len(r['words'])<2:continue
                if group and not _group_phrase([(point,key(w['text'])) for w in r['words']],main):continue
                yield max(point,u),min(v,max(point+.6,r['end']+median(offsets)))
                break
        break


def _group_phrase(points,main):
    # A short, supported response may not contain enough words to identify
    # its language alone. Use neighbouring text only for language detection.
    if blank_sections([dict(words=[dict(start=u,text=w) for u,w in points])],True):
        return True
    if not points or not main:return False
    text=''.join(w for _,w in points)
    if re.search('[ぁ-ヺ]',text):return False
    lo,hi=points[0][0],points[-1][0]
    near=[w for t,w in main if lo-12<=t<=hi+12]
    if not near:return False
    if len(re.findall('[가-힣]',text))>=8:
        return len(re.findall('[가-힣]',''.join(near)))>=8
    # A Latin script alone is ambiguous. Require supporting English words
    # nearby and a local phrase in that script, never just a track title.
    if not re.fullmatch('[a-z]+',text):return False
    english=[w for w in near if w.isascii() and w.isalpha()]
    if len(english)<6:return False
    return bool(blank_sections([dict(words=[dict(start=i*.24,text=w)
                         for i,w in enumerate(english+[w for _,w in points])])],True))


def _cluster(hints,lo,hi,group,main):
    # Count support within the SAME short phrase. A repeated CTC label at the
    # start of a long break must not endorse scattered low-score tokens later.
    right=0
    for left,(u,_,_) in enumerate(hints):
        while right<len(hints) and hints[right][0]-u<4:right+=1
        if right-left<4:continue
        band=hints[left:right]
        inside=[(s,w) for s,w,q in band if s>=lo+.15]
        strong=[(s,w) for s,w,q in band if q>=.55 and s>=lo+.15 and s-u<3.8]
        if len(strong)>=4 and len({w for _,w in strong})>=3:
            points=strong
        elif (hi-lo>=7 and len({w for s,w in inside})>=4 and
              len({w for _,w,q in band if q>=.38})>=2):
            points=inside
        else:continue
        if group and not _group_phrase(points,main):continue
        return points[0][0],min(hi,points[-1][0]+.36)


def inspect(p,a,t,rows,tx):
    duration=a['duration']
    overlap=p.get('noteOverlap') or []
    main,side=visible(rows,overlap,p.get('backing') or [])
    gaps=list(_gaps(rows,overlap,side,duration))
    guide=cues(a.get('lrc') or '') if a.get('source')=='asr' else []
    heard=visible(guide)[0]
    used=set(paired(heard,main))
    _replies(heard,used,side)
    events=[]
    group=bool(t.get('groupDance'))
    def flag(kind,u,v,detail):
        u=max(0.,round(u,3));v=min(round(duration,3),round(v,3))
        if v<=u:return
        if any(x['kind']==kind and x['start']-.55<=u<=x['end']+.55 for x in events):return
        events.append(dict(kind=kind,start=u,end=v,detail=detail))
    if not rows:
        for e in blank_sections(guide,group):
            flag(e['kind'],e['start'],e['end']+.35,e['detail'])
    else:
        independent=[(u,key(w)) for u,w,q in tx if q>=.55 and not w.startswith('<') and key(w)]
        # Examine uncovered tokens even with a perfectly aligned foreground.
        runs=[]
        for i,(u,s) in enumerate(heard):
            if i in used:continue
            if not runs or i!=runs[-1][-1]+1 or u-heard[i-1][0]>1.55:runs.append([])
            runs[-1].append(i)
        for ids in runs:
            u=heard[ids[0]][0];v=heard[ids[-1]][0]
            terms=[heard[j][1] for j in ids if heard[j][1] not in FILLERS]
            if len(set(terms))<2 or round((v-u)*1000)<180:continue
            if group and not _group_phrase([heard[j] for j in ids],main):continue
            support=sum(any(abs(heard[i][0]-s)<.23 and w==heard[i][1] for s,w in independent)
                        for i in ids)
            blank=next(((lo,hi) for lo,hi in gaps if u>=lo-.20 and v<=hi+.18),None)
            if blank and (len(terms)>=4 or support>=2):
                lo,hi=blank
                # Edge tolerance can admit the first words of the next line.
                # At least two substantive words must really be off-screen.
                if sum(lo<=heard[j][0]<hi and heard[j][1] not in FILLERS for j in ids)>=2:
                    flag('空白唱段待辨',max(u,lo),min(hi,v+.42),'投屏空白期间有连续听写线索，请辨别主唱、应答或采样。')
            elif not blank and len(terms)>=5 and v-u>=1.1 and (support>=2 or len(terms)>=8):
                flank=ids[0]-1 in used and ids[-1]+1 in used
                if flank or support>=3:
                    flag('同段唱词分歧',u,v+.45,'按原词回听这段主唱，核对起唱、叠唱和换句的位置。')
        for u,v in _ref_gaps(p,gaps,group,main):
            if not any(e['start']<=v and e['end']>=u for e in events):
                flag('参考唱段待辨',u,v,'前后匹配的参考版本在此仍有唱句，请确认录音是否剪去或漏显。')
        # A second reading can hear a phrase absent from the initial guide.
        for lo,hi in gaps:
            if hi-lo<1.2:continue
            if any(e['start']<hi and e['end']>lo for e in events):continue
            # One frame at the boundary may corroborate a phrase, but never
            # contributes to the required four interior words or the alert span.
            hints=[(u,key(w),q) for u,w,q in tx if lo-.06<=u<hi-.1
                   and not w.startswith('<') and key(w) and key(w) not in FILLERS and q>=.14
                   and (u>=lo+.15 or not any(abs(t-u)<.31 and z==key(w) for t,z in main))]
            band=_cluster(hints,lo,hi,group,main)
            if band:
                flag('空白唱段待辨',*band,'整曲复听在主行及副行的空白处发现连续发声线索。')
    return dict(seconds=round(duration,3),words=len(main),heard=len(heard),matched=len(used),
                gaps=len(gaps),side=len(side),flags=len(events)),events


def protected(before,after,tx,side=()):
    """Veto a local edit if it erases an established acoustic phrase, or
    squeezes a formerly readable neighbour into a flash."""
    if not before or not after:return False
    def durations(rows):
        words=[];spans=[]
        for r in rows:
            for i,w in enumerate(r['words']):
                end=r['words'][i+1]['start'] if i+1<len(r['words']) else r['end']
                words.append((round(w['start'],3),key(w['text'])))
                spans.append(end-w['start'])
        return words,spans
    old,prior=durations(before);new,current=durations(after)
    # One new occurrence can account for at most one old occurrence, even
    # when the same word is sung twice in rapid succession.
    match=paired(old,new,.31-1e-6)
    if any(round(current[j]*1000)<60 and round(prior[i]*1000)>=100
           for i,j in match.items()):return False
    if len(match)==len(old):return True
    used=set(match)
    if side:
        _replies(old,used,[(z['start'],z['end'],_units(z['text'])) for z in side],.24)
    for i,(at,s) in enumerate(old):
        if i in used or not s:continue
        if any(abs(u-at)<.105 and q>=.88 and not w.startswith('<') and key(w)==s for u,w,q in tx):
            return False
    return True


def separate(before,after,events,tx,side=()):
    """Roll back only the suspect region when edits have independent boundaries.
    A multi-line event stays atomic. Require one unchanged boundary between
    regions, and unambiguous attribution of each edit to its evidence."""
    if protected(before,after,tx,side):return after,events,[]
    failed=(before,[],events)
    if len(events)<2:return failed
    def signature(row):
        return (row['end'],tuple((w['start'],w['text']) for w in row['words']))
    ops=SequenceMatcher(None,list(map(signature,before)),list(map(signature,after)),
                        autojunk=False).get_opcodes()
    selected=[];accepted=[];denied=[];claimed=set()
    for tag,a,b,c,d in ops:
        if tag=='equal':
            selected.extend(before[a:b])
            continue
        span=before[a:b]+after[c:d]
        lo=min(r['start'] for r in span)-.001
        hi=max(r['end'] for r in span)+.001
        ids={i for i,e in enumerate(events) if lo<=e['start']<=hi}
        if not ids or ids & claimed:return failed
        if any(events[i].get('end',hi)>hi+.3 for i in ids):return failed
        claimed.update(ids)
        part=after[c:d]
        left=before[max(0,a-1):a]
        right=before[b:b+1]
        safe=protected(left+before[a:b]+right,left+part+right,tx,side)
        selected.extend(part if safe else before[a:b])
        (accepted if safe else denied).extend(events[i] for i in sorted(ids))
    if len(claimed)!=len(events) or not denied or not protected(before,selected,tx,side):return failed
    return selected,accepted,denied


def stops(rows,x,tx):
    """A real, sustained rest in the mix may stop fill before the next
    onset. Preserve a sustained note or ambiguous accompaniment verbatim."""
    import numpy as np
    output=[]
    for j,r in enumerate(rows):
        for i,(left,right) in enumerate(zip(r['words'],r['words'][1:])):
            u,v=left['start'],right['start']
            if not 1.28<=v-u<=8.:continue
            first=round(u*16000)
            part=x[first:round(v*16000)]
            n=len(part)//640
            if n<30:continue
            level=np.sqrt(np.mean(part[:n*640].reshape(-1,640)**2,axis=1))
            start=float(np.percentile(level[:10],75))
            if start<.009:continue
            floor=min(.009,start*.14)
            active=np.flatnonzero(level>floor)
            if not len(active):continue
            k=int(active[-1])+1
            if k<5 or n-k<10:continue
            end=round(u+k*.04,3)
            if any(end+.05<s<v-.1 and q>.45 and not w.startswith('<') for s,w,q in tx):continue
            output.append(dict(line=j,word=i,start=round(u,3),end=end))
    return output
