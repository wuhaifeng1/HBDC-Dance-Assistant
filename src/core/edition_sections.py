"""Derive missing passages from a single selected edition, then check the mix.

Source time is a search hint. Never let repaired rows become evidence of
edition identity, never use another performance as a timing template.
"""
from bisect import bisect_left
from collections import Counter
from copy import deepcopy
from statistics import median
import re

from ctc_clock import cues
from full_gaps import _parse, _words, _valid, _supported, _key
from reprise import _audible
from online import _han


def _tokens(row):
    return [_han(w).replace('妳','你') for w in _words(row)]


def _local_anchors(src,rows):
    """Require a unique nearby occurrence across display line breaks.

    Global subsequence matching can pair the last refrain with a deleted
    earlier one. Ambiguous repeats cannot vote on the recording's offset.
    """
    actual=[(w['start'],v) for row in rows for w,v in zip(row['words'],_tokens(row))]
    times=[u for u,_ in actual]
    text=[w for _,w in actual]
    near=[]
    used=-1
    for j,r in enumerate(src):
        keys=_tokens(r)
        n=len(keys)
        if not 3<=n<=32 or not all(keys):continue
        lo=bisect_left(times,r['start']-.85)
        hi=bisect_left(times,r['start']+.85)
        loc=[i for i in range(lo,hi) if text[i:i+n]==keys]
        if len(loc)==1 and loc[0]>used:
            used=loc[0]+n-1
            near.append((j,r['start'],times[loc[0]]))
    return near


def edition(p,a,t):
    """Freeze the text and its local clock before any word-time corrections."""
    meta=p.get('record') or {}
    stats=p.get('stats') or {}
    if (p.get('mode')!='online' or not p.get('fullReference') or not meta.get('titleMatch')
            or t.get('sidecar') or p.get('noteOverlap') or a.get('embedded')
            or a.get('source')!='asr' or not stats.get('pass')
            or not 45<=a['duration']<=600 or not meta.get('duration')
            or abs(meta['duration']-a['duration'])>3
            or (p.get('recovery') or {}).get('partialOffset') is not None):
        return
    src=_parse(p['fullReference'],t['title'])
    if not 10<=len(src)<=240:return
    near=_local_anchors(src,cues(p['lrc']))
    if (len(near)<max(9,len(src)*.20) or len({_key(src[i]['text']) for i,_,_ in near})<7
            or near[-1][2]-near[0][2]<a['duration']*.46):return
    # An artist alias may be unresolved. Require a tight full-length fit and
    # original unprompted vocal evidence even when the titles are identical.
    guide=[(w['start'],_key(w['text'])) for r in cues(a['lrc']) for w in r['words']]
    direct=set()
    for i,x,y in near:
        if any(abs(u-y)<.6 and w in _words(src[i])[:2] for u,w in guide if w):
            direct.add(i)
    if len(direct)<4:return
    if meta.get('artistConflict') and (len(near)<16 or len(direct)<8 or
            len({int(y*3/a['duration']) for i,x,y in near})<3):return
    return src,near,direct


def _echo(row):
    # A doubled, parenthesised response is not necessarily another main line.
    m=re.fullmatch(r'\s*([^()（）]+?)\s*[(（]([^()（）]+)[)）]\s*',row['text'])
    if not m:return
    keys=_words(row)
    n=len(keys)//2
    if (not 2<=n<=9 or len(keys)!=2*n or not all(keys) or
            _key(m[1])!=''.join(keys[:n]) or _key(m[2])!=''.join(keys[n:])):return
    return keys[:n],keys[n:]


def _pairs(src,rows):
    """A short call followed by its longer variant. Check each tail separately."""
    pairs=[]
    for i,(r,s) in enumerate(zip(src,src[1:])):
        left,right=_echo(r),_echo(s)
        if not left or not right:continue
        a,b=left[0],right[0]
        if (a!=left[1] or len(set(a))<2 or not 1<=len(b)-len(a)<=2 or
                b[:len(a)]!=a or len(set(b)-set(a))<1 or
                not 1.15<=s['start']-r['start']<=4.8):continue
        if right[1]!=b and right[1][1:]!=b[1:]:continue
        js=[j for j,z in enumerate(rows) if abs(z['start']-r['start'])<.72 and _words(z)==a+a]
        if len(js)!=1:continue
        j=js[0]
        if j+1<len(rows) and rows[j+1]['start']-s['start']<.80:continue
        pairs.append((i+1,j,tuple(b),len(a)))
    counts=Counter(z[2] for z in pairs)
    for i,j,b,n in pairs:
        if counts[b]<2 or len(pairs)>40:continue
        r=src[i]
        words=[dict(text=w['text']) for w in r['words'][:len(b)]]
        words[-1]['text']=words[-1]['text'].rstrip(' (（')
        yield j,dict(start=r['start'],end=r['end'],words=words),n


def _measure(r,local,tx,*,tail=None,anchored=False,fragment=False):
    """Two context windows must locate the same words. An extra variant
    syllable needs its own local acoustic support, even in a repeated hook."""
    n=len(r['words'])
    if not 3<=n<=18 or not all(_words(r)) or not .68<=r['end']-r['start']<=10:return
    test=r
    if tail is not None:
        # Keep the previous bracketed echo out of the free-prefix CTC path.
        test=dict(r,start=r['start']+.53,end=min(r['end'],r['start']+2.6))
    from review_workers import probes
    views=probes(local,test,[(1.,1.31),(.95,1.57)])
    if not all(_valid(v,n) for v in views):return
    if any(abs(u[0]-v[0])>.14 for u,v in zip(*views)):
        third=local(test,1.03,1.12)
        if not _valid(third,n):return
        views.append(third)
    times=[];strong=fair=0
    for k,group in enumerate(zip(*views)):
        u=round(median(v[0] for v in group),3)
        close=[v for v in group if abs(v[0]-u)<=.105]
        if len(close)<2:return
        if any(v[1]>=-6.5 and v[2]<=4 for v in close):strong+=1
        votes=sum(v[2]<=20 and v[1]>=-9 for v in close)
        fair+=bool(votes)
        if tail is not None and k>=tail and (votes<2 or min(v[2] for v in close)>10):return
        times.append(u)
    if (abs(times[0]-r['start'])>.74 or times[-1]>r['end']+.28 or
            any(not .054<=v-u<=2.15 for u,v in zip(times,times[1:])) or
            not _audible(local.x,times)):return
    compatible,heard=_supported(r,times,tx)
    if not compatible:return
    # Letter-level similarity can be high even when every English word
    # differs. Match complete independent tokens, ignoring sub-word fragments.
    if all(re.fullmatch('[a-z]+',w) for w in _words(r)):
        actual={_key(x) for u,x,q in tx if times[0]-.09<=u<=times[-1]+.14
                and q>=.75 and re.fullmatch('[a-z]{2,}',_key(x)) and not x.startswith('<')}
        if len(actual)>=3 and actual.isdisjoint(_words(r)):return
    if tail is not None:
        if strong<max(2,n-2) or fair<n-1 or times[-1]-times[0]<.13*(n-1):return
    elif not anchored:
        if strong<max(2,.56*n) or fair<.78*n or not (heard or strong>=.70*n or fragment):return
    elif strong<max(2,.39*n) or fair<.65*n:return
    return times


def _mixed(r,local,tx):
    """A Korean or Chinese context can obscure a sung English pickup.
    Re-check each half in its own language and require a consistent boundary.
    """
    keys=_words(r)
    cut=next((i for i,x in enumerate(keys) if not re.fullmatch('[a-z]+',x)),0)
    if not (3<=cut<=8 and 3<=len(keys)-cut<=10 and
            re.fullmatch('[가-힣]+|[一-龥]+',''.join(keys[cut:]))):return
    seam=r['words'][cut]['start']
    lead=dict(start=r['start'],end=seam,words=r['words'][:cut])
    rest=dict(start=seam,end=r['end'],words=r['words'][cut:])
    a=_measure(lead,local,tx,anchored=True)
    b=_measure(rest,local,tx,anchored=True)
    if a and b and .08<=b[0]-a[-1]<=.85:
        return a+b


def _gaps(src,near,rows,duration,group):
    """Search empty intervals and source lines cut in half at their edges."""
    starts=[r['start'] for r in rows]
    for i,r in enumerate(src):
        s=r['start'];keys=_tokens(r)
        if (s<1 or s>duration-.7 or not 3<=len(keys)<=18 or
                re.search(r'版权|未经|提供|字幕|original title|www\.|制作|翻译',r['text'],re.I)):continue
        if group:
            from gap_recovery import _target_language
            if not (len(re.findall('[가-힣]',r['text']))>=4 or _target_language(keys,0,len(keys))):continue
        # Disallow projecting a single offset across a local edit.
        left=[y-x for k,x,y in near if k<i and 0<s-x<=26][-3:]
        right=[y-x for k,x,y in near if k>i and 0<x-s<=26][:3]
        if len(left+right)<2 or left and right and abs(median(left)-median(right))>.64:continue
        anchored=bool(left and right)
        at=bisect_left(starts,s-.67)
        prev=rows[at-1] if at else None
        nxt=rows[at] if at<len(rows) else None
        lo=prev['end'] if prev else 0.
        hi=nxt['start'] if nxt else duration
        replace=None;offset=0
        if nxt:
            seen=_tokens(nxt)
            if keys==seen:continue
            if 2<=len(seen)<=len(keys)-2 and hi<r['end']+.35:
                if keys[-len(seen):]==seen and hi-s>.58 and hi-lo>=1.05:
                    replace=at;offset=len(keys)-len(seen)
                elif (keys[:len(seen)]==seen and abs(hi-s)<.62 and
                      (starts[at+1] if at+1<len(rows) else duration)-nxt['end']>=1.2):
                    replace=at
        if replace is None and (hi-lo<2 or s<lo-.43 or hi-s<.87 or not prev and hi-s>3.5):continue
        if replace is not None and s<lo-.46:continue
        if not anchored and replace is None and not (prev and nxt) and min(abs(s-x) for _,x,_ in near)>8:continue
        yield at,replace,offset,r,anchored


def _other_clock(p,r,src,fragment,local,tx):
    """Retry the same lead words in a neighbouring verified time window.

    A short partial line or a pair of adjacent identical hooks can push a
    word into the next line. Never import alternate wording or cross a cut.
    """
    if ((p.get('_editionMatch') or {}).get('mode')=='cut' or r.get('background')
            or r.get('_unmapped') or (p.get('record') or {}).get('artistConflict')
            or not hasattr(local,'includes') or not local.includes(r['start'],r['end'])):return
    keys=_tokens(r)
    if not fragment and not any(.65<abs(q['start']-r['start'])<7 and _tokens(q)==keys
                              for q in src):return
    from edition_pass import _bracket
    for kind,lines,near,direct in p.get('_layouts') or ():
        if kind in ('selected','embedded','parallel') or len(direct)<5:continue
        candidates=[(i,q) for i,q in enumerate(lines)
                  if abs(q['start']-r['start'])<=.75 and abs(q['end']-r['end'])<=.95
                  and not q.get('background') and not q.get('_unmapped') and _tokens(q)==keys]
        if len(candidates)!=1:continue
        i,q=candidates[0]
        if max(abs(q[k]-r[k]) for k in ('start','end'))<.12:continue
        fit=_bracket([a for a in near if lines[a[0]].get('_part')==q.get('_part')],i,q['start'])
        if not fit or not fit[1] or abs(fit[0])>.62:continue
        # The selected text stays unchanged. Preserve all acoustic tests.
        yield dict(r,start=q['start'],end=q['end'])


def complete_sections(p,a,t,rows,local,transcript):
    plan=p.get('_editionPlan')
    if not plan or not rows or t.get('sidecar') or p.get('noteOverlap'):return rows,[],[]
    src,near,direct=plan
    changes=[];out=deepcopy(rows)
    proposals=[];variants=[];retries=3
    for j,r,tail in _pairs(src,rows):
        variants.append(r)
        times=_measure(r,local,transcript,tail=tail)
        if times:proposals.append((j+1,None,r,times,'复唱变词'))
    if not (p.get('stats') or {}).get('partial'):
        for j,replace,offset,r,anchored in list(_gaps(src,near,rows,a['duration'],t.get('groupDance')))[:30]:
            times=_measure(r,local,transcript,anchored=anchored,fragment=replace is not None)
            if not times and anchored:times=_mixed(r,local,transcript)
            if not times and anchored and retries:
                for alt in _other_clock(p,r,src,replace is not None,local,transcript):
                    retries-=1
                    times=_measure(alt,local,transcript,anchored=True,fragment=replace is not None)
                    if times or not retries:break
            if not times:continue
            if replace is not None:
                # Never rewrite existing text or its measured word times.
                old=rows[j]['words']
                if sum(abs(times[k+offset]-v['start'])<.23 for k,v in enumerate(old))<.72*len(old):continue
                times[offset:offset+len(old)]=[v['start'] for v in old]
                if any(y-x<.055 for x,y in zip(times,times[1:])):continue
                r=deepcopy(r)
                for w,v in zip(r['words'][offset:],old):
                    sep=' ' if w['text'].endswith(' ') or v['text'].endswith(' ') else ''
                    w['text']=v['text'].rstrip()+sep
            proposals.append((j,replace,r,times,'补全断句' if replace is not None else '补回唱段'))
    # Commit independently, from the end. An incompatible neighbour must not
    # roll back all earlier non-overlapping edits or shift the source indices.
    for j,replace,r,times,kind in sorted(proposals,key=lambda z:(z[0],z[3][0]),reverse=True):
        prev=out[j-1] if j else None
        right=j+int(replace is not None)
        limit=out[right]['start'] if right<len(out) else a['duration']
        if (times[0]<0 or times[-1]+.11>limit or
                prev and (prev['words'][-1]['start']+.075>times[0] or prev['end']>times[0]+.92)):continue
        if replace is not None and _words(out[j])!=_words(rows[j]):continue
        if kind=='复唱变词' and times[0]-prev['end']>.60:continue
        words=[dict(start=u,text=w['text']) for w,u in zip(r['words'],times)]
        stop=round(min(limit,times[-1]+.53),3)
        if replace is not None and offset_is_suffix(words,out[j]):
            stop=min(limit,out[j]['end'])
        if stop-times[-1]<.055:continue
        if prev:prev['end']=min(prev['end'],times[0])
        from full_lyrics import _wrap
        part=_wrap([dict(start=times[0],end=stop,words=words)])
        out[j:right]=part
        changes.append(dict(kind=kind,start=times[0],end=stop,
                            addedRows=len(part)-int(replace is not None),
                            words=len(times)-(len(rows[j]['words']) if replace is not None else 0),
                            detail=kind+'，选中版本与本段两次人声定位吻合。'))
    remaining=[dict(kind='重复段短词差异',start=r['start'],end=min(a['duration'],r['end']),
                    detail='参考版此处有不同的句尾，本轮缺少足够的人声依据，未补入。')
               for r in variants if not any(_words(z)==_words(r) and
                     abs(z['start']-r['start'])<=.75 for z in out)]
    return out,changes,remaining


def offset_is_suffix(words,row):
    return words[-1]['start']==row['words'][-1]['start']

