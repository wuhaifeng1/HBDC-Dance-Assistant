"""Recover a missing short reply from another performance in the same mix.

Only the selected edition supplies text. Use a frozen displayed exemplar,
the order of the surrounding lines, and the two independent speech windows.
Beat phase and stereo similarity can veto a pair but cannot establish words.
"""
from bisect import bisect_left
from collections import defaultdict
import re

import numpy as np
from backing_parts import _CONTRAST
from ctc_clock import samples
from full_evidence import align, infer, language
from full_gaps import _key, _words, _valid
from repeat_clock import _align
from reprise import _audible


def _flank(lines,ref,left):
    """Match complete neighbouring cues, even across a projection line break."""
    need=_words(ref)
    got=[w for r in lines for w in r['words']]
    if len(need)<3 or len(got)<len(need):return False
    group=got[-len(need):] if left else got[:len(need)]
    return (abs(group[0]['start']-ref['start'])<.48 and
            [_key(w['text']) for w in group]==need)


def _slot(src,i,rows,starts,key):
    r=src[i]
    j=bisect_left(starts,r['start']-.42)
    if not 0<j<len(rows):return
    shown=abs(rows[j]['start']-r['start'])<=.42 and tuple(_words(rows[j]))==key
    k=j+int(shown)
    if k>=len(rows) or not _flank(rows[k:k+2],src[i+1],False):return
    lo,hi=rows[j-1]['end'],rows[k]['start']
    if (abs(hi-r['end'])>.5 or hi-lo<1.15 or lo>r['start']+.38
            or any(z.get('echo') or z.get('background') for z in rows[j-1:k+1])):return
    if not _flank(rows[max(0,j-2):j],src[i-1],True):
        # At most one other line may be missing in the preceding gap. In
        # this case insist on the next two anchors, not just a common hook.
        if (i<2 or i+2>=len(src) or k+1>=len(rows) or hi-lo>7
                or not _flank(rows[j-1:j],src[i-2],True)
                or not _flank(rows[k:k+1],src[i+1],False)
                or not _flank(rows[k+1:k+3],src[i+2],False)):return
    return dict(ref=r,slot=j,shown=shown,lo=lo,hi=hi)


def _candidates(layouts,rows):
    chosen=next((z for z in layouts if z[0]=='selected'),None)
    if not chosen or len(chosen[2])<5 or len(chosen[3])<3:return []
    src=chosen[1]
    groups=defaultdict(list)
    for i in range(1,len(src)-1):
        r=src[i]
        key=tuple(_words(r))
        if (not 3<=len(key)<=6 or not all(key) or len(set(key))<2
                or not 1.25<=r['end']-r['start']<=3.6
                or any(_CONTRAST.fullmatch(w) for w in key)
                or any(r.get(k) for k in ('background','echo','_unmapped'))
                or abs(src[i+1]['start']-r['end'])>.38):continue
        groups[key,tuple(_words(src[i+1]))].append(i)
    starts=[r['start'] for r in rows]
    pairs=[]
    for (key,_),ids in groups.items():
        if not 3<=len(ids)<=14:continue
        slots=[]
        for i in ids:
            point=_slot(src,i,rows,starts,key)
            if not point:continue
            if any(tuple(_words(z))!=key for kind,other,*_ in layouts if kind=='parallel'
                   for z in other if abs(z['start']-src[i]['start'])<.4 and not z.get('background')):
                continue
            slots.append(point)
        donors=[z for z in slots if z['shown']]
        for gap in slots:
            if gap['shown']:continue
            choices=[z for z in donors if abs(z['ref']['start']-gap['ref']['start'])>5 and
                     abs((z['hi']-gap['hi'])-(z['ref']['start']-gap['ref']['start']))<.44]
            if choices:
                # Do not try a succession of donors until one happens to fit.
                donor=min(choices,key=lambda z:abs(z['ref']['start']-gap['ref']['start']))
                pairs.append((donor,gap))
    return sorted(pairs,key=lambda pair:pair[1]['slot'])[:12]


def _phase(a,row,lag):
    beats=a.get('beats',[])
    conf=a.get('beatConfidence',[])
    review=a.get('fullRhythm') or {}
    if not review.get('complete') or len(conf)!=len(beats):return False
    for issue in review.get('issues') or []:
        if issue.get('kind') not in ('splice','missingPulse','phaseAmbiguity','untracked',
                'noPulse','modelUnavailable','fastRun','repeat','spacing','lowConfidence',
                'unknown','tempo','offset'):continue
        if any(issue['end']>=row['start']+shift-.12 and issue['start']<=row['end']+shift
               for shift in (0.,lag)):return False
    left=bisect_left(beats,row['start']-.12)
    right=bisect_left(beats,row['end']-.04)
    if right-left<3:return False
    other=bisect_left(beats,beats[left]+lag-.06)
    if other+right-left>len(beats):return False
    for i in range(right-left):
        j,k=left+i,other+i
        if not (conf[j]>=.65 and conf[k]>=.65 and abs(beats[k]-beats[j]-lag)<=.06):return False
        if i and (beats[j]<=beats[j-1] or beats[k]<=beats[k-1]):return False
    return True


def _listen(local,r):
    """Measure the free labels before aligning the reference in the same window."""
    local.cancel()
    lo=max(0,round((r['start']-1.31)*16000))
    audio=local.x[lo:round((r['end']+1.06)*16000)]
    raw=infer(local.clock,audio,language([r]))
    free=[]
    for frame,code in enumerate(raw.argmax(1)):
        u=lo/16000+frame*local.clock.stride*.01
        if not code or not r['start']-.1<=u<r['end']-.12:continue
        token=local.clock.vocab.get(int(code),'')
        if not re.fullmatch(r'▁?(?:[a-zA-Z]{2,}|[\u3400-\u9fff가-힣ぁ-ヺ])',token):continue
        prob=float(1./np.exp(raw[frame]-raw[frame,code]).sum())
        if prob>=.30:free.append((u,_key(token),prob))
    hits=align(local.clock,raw,lo/16000,r)
    if not _valid(hits,len(r['words'])):return
    return hits,free


def _proof(before,after,clock,lag,lo,end,transcript,key):
    if not before or not after:return
    first,left=before
    second,right=after
    if any(abs(x[0]-at)>.29 or abs(y[0]-x[0]-lag)>.12
           for x,y,at in zip(first,second,clock)):return
    # A shared beat or backing riff can line up almost perfectly. Require
    # unprompted speech in corresponding, distinct slots in both windows.
    shared=set()
    plausible=0
    for x,y in zip(first,second):
        if max(x[2],y[2])<=20 and min(x[1],y[1])>=-8.5:plausible+=1
        for u,w,_ in left:
            if abs(u-x[0])>.08:continue
            if any(w==v and lo<=s<end and abs(s-y[0])<=.08 and abs(s-u-lag)<=.12
                   for s,v,_ in right):
                shared.add(w)
                break
    if len(shared)<2 or plausible*2<len(key):return
    start=max(lo,second[0][0])
    for u,w,q in [*right,*transcript]:
        if w.startswith('<') or not start-.06<=u<end-.15:continue
        word=_key(w)
        if (_CONTRAST.fullmatch(word) and q>=.48) or (
                q>=.72 and word not in key and not any(
                    token==word and abs(s+lag-u)<=.16 for s,token,_ in left)):return
    times=[round(z[0],3) for z in second]
    if start-times[0]>.16:return
    times[0]=round(start,3)
    if not all(.12<=v-u<=1.04 for u,v in zip(times,times[1:])):return
    return times


def restore(p,a,t,rows,local,transcript):
    """Insert into empty intervals only. Never change an existing word or end."""
    rec=p.get('record') or {}
    if (not rows or not getattr(local,'clock',None) or not t.get('path')
            or p.get('mode')!='online' or a.get('source')!='asr' or a.get('embedded')
            or not rec.get('titleMatch') or not rec.get('artistMatch') or rec.get('artistConflict')
            or t.get('sidecar') or t.get('borrowed') or (p.get('fullLyrics') or {}).get('locked')
            or p.get('noteOverlap') or p.get('backing') or (p.get('stats') or {}).get('partial')
            or not (a.get('fullRhythm') or {}).get('complete') or not 20<=a['duration']<=900):
        return rows,[],[]
    pairs=_candidates(p.get('_layouts',[]),rows)
    if hasattr(local,'includes'):
        pairs=[(d,g) for d,g in pairs if local.includes(g['lo'],g['hi'])]
    if not pairs:return rows,[],[]
    local.cancel()
    try:stereo=samples(t['path'],stereo=True)
    except (ValueError,OSError,RuntimeError):return rows,[],[]
    if abs(len(stereo)-len(local.x))>800 or abs(len(local.x)/16000-a['duration'])>.075:return rows,[],[]
    seen={};inserts={};events=[]
    for donor,gap in pairs:
        local.cancel()
        slot=gap['slot']
        if slot in inserts:continue
        origin=rows[donor['slot']]
        base,r=donor['ref'],gap['ref']
        clock=np.array([w['start'] for w in origin['words']])
        if min(np.diff(clock))<.1 or not .9<=clock[-1]-clock[0]<=3.2:continue
        guess=r['start']-base['start']
        match=_align(stereo,clock,guess)
        if not match or abs(match[0]-guess)>.2 or match[1]<.54:continue
        lag,similarity=match
        if not _phase(a,origin,lag) or abs(origin['end']+lag-gap['hi'])>.32:continue
        if donor['slot'] not in seen:seen[donor['slot']]=_listen(local,base)
        witness=seen[donor['slot']]
        if not witness:continue
        end=round(min(gap['hi']-.03,origin['end']+lag),3)
        times=_proof(witness,_listen(local,r),clock,lag,gap['lo'],end,transcript,_words(r))
        if not times or not _audible(local.x,times):continue
        if end-times[-1]<.18 or times[0]<gap['lo']:continue
        words=[dict(text=w['text'],start=u) for w,u in zip(r['words'],times)]
        inserts[slot]=dict(start=times[0],end=end,words=words)
        events.append(dict(kind='复唱短应答',start=times[0],end=end,words=len(words),addedRows=1,
                           beatAssisted=True,similarity=round(similarity,3),example=origin['start'],
                           detail='同曲已有这句应答。前后句顺序、局部人声、频谱与拍点吻合，拼写沿用所选歌词。'))
    out=rows[:]
    for i in sorted(inserts,reverse=True):out.insert(i,inserts[i])
    return out,events,[]
