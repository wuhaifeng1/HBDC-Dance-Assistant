"""Match a selected edition to the surviving intervals in the recording.

Clocks are for locating lyrics.  Their votes come from the unprompted audio
transcript, never from automatically inserted words.  Text in the first draft
is a separate cross-check of which occurrence we found.
"""
from collections import Counter
from statistics import median
from math import isfinite
from ctc_clock import cues
from edition_map import _clock,_pairs,_fit_rate,_transform,_aligned
from edition_sections import _local_anchors

def _rates(voice,display,old):
    rates=[1.]
    for seq in (voice,display):
        rate=_fit_rate(seq)
        if rate:rates.append(rate)
        # A missing verse biases all long baselines crossing the edit.
        slopes=[(v-y)/(u-x) for i,(x,y) in enumerate(seq) for u,v in seq[i+1:i+36]
                if 12<=u-x<=44 and .78<=(v-y)/(u-x)<=1.26]
        if len(slopes)>=8:rates.append(median(slopes))
    rates.extend(c['scale'] for c in old.get('clocks',()))
    return sorted(set(1. if abs(s-1)<.006 else round(s,5) for s in rates if .78<=s<=1.26))

def _path(pairs,scale):
    """Maximum scoring ordered path, charging for each change of offset.

    A split must skip source time and advance the recording. An unrecognised
    word can simply be skipped at no cost. A jump to an earlier chorus cannot.
    """
    residual=[y-scale*x for x,y in pairs]
    bins=Counter(round(z*2) for z in residual)
    offsets=[]
    for k,_ in bins.most_common():
        vals=[z for z in residual if abs(z-k*.5)<.79]
        if len(vals)<3:continue
        c=median(vals)
        if all(abs(c-v)>1.50 for v in offsets):offsets.append(c)
        if len(offsets)>=12:break
    if not offsets:return 0,[]
    states=[]
    for i,(x,y) in enumerate(pairs):
        best=min(range(len(offsets)),key=lambda j:abs(residual[i]-offsets[j]))
        error=abs(residual[i]-offsets[best])
        if error>.82:continue
        add=1.-.40*error
        score,prev=0.,-1
        for k,(u,v,j,total,_) in enumerate(states):
            if v>=y or x<=u:continue
            if j==best:value=total
            elif offsets[j]-offsets[best]>=2.05 and x-u>=2.5:value=total-3.35
            else:continue
            if value>score:score,prev=value,k
        states.append((x,y,best,score+add,prev))
    if not states:return 0,[]
    k=max(range(len(states)),key=lambda j:states[j][3])
    score=states[k][3]
    runs=[];last=None
    while k>=0:
        x,y,j,_,k=states[k]
        if j!=last:runs.append([]);last=j
        runs[-1].append((x,y))
    return score,[list(reversed(r)) for r in reversed(runs)]

def _fit(src,rows,a,old):
    original=_clock(src)
    def observations(data):
        return [(x,ys[0]) for x,ys,unique in _pairs(original,_clock(data)) if unique][:650]
    voice=observations(cues(a.get('lrc') or ''))
    display=observations(rows)
    if len(voice)<5 or len(display)<4:return
    best=None
    for scale in _rates(voice,display,old):
        score,runs=_path(voice,scale)
        if not runs or sum(map(len,runs))<max(5,.60*len(voice)):continue
        groups=[]
        for seq in runs:
            if len(seq)<4 or seq[-1][0]-seq[0][0]<5:break
            delta=median(y-scale*x for x,y in seq)
            support=[(x,y) for x,y in display if abs(scale*x+delta-y)<.89]
            if len(support)<3 or support[-1][0]-support[0][0]<5:break
            # Long drifts at either end invalidate a constant offset estimate.
            if abs(median(y-scale*x for x,y in seq[:3])-median(y-scale*x for x,y in seq[-3:]))>1.05:break
            groups.append((delta,seq,support))
        else:
            covered=sum(len(g[2]) for g in groups)
            if covered<max(4,.54*len(display)):continue
            value=score+.31*covered+(.65 if scale==1 else 0)
            if best is None or value>best[0]:best=(value,scale,groups)
    if best:return best[1:]

def _repeat_clock(src,rows,a,p):
    """Repeated verses have few unique trigrams. Pick an offset using only
    the draft, then require a separate ordered majority in the raw transcript.
    A tied chorus, even at the centre of the file, is not a match.
    """
    prior=(p.get('recovery') or {}).get('timeline') or {}
    if not isinstance(prior,dict):return
    rate=prior.get('scale',1.) if prior.get('anchors',0)>=10 else 1.
    if not isinstance(rate,(float,int)) or not .78<=rate<=1.26:return
    source=_clock(src)
    if len(source)<10:return
    draft=_pairs(source,_clock(rows),True)
    voice=_pairs(source,_clock(cues(a['lrc'])),True)
    if len(draft)<14 or len(voice)<12:return
    votes=[y-rate*x for x,ys,_ in draft for y in ys]
    bins=Counter(round(z) for z in votes)
    options=[]
    for pos,_ in bins.most_common(18):
        cluster=[z for z in votes if abs(z-pos)<.95]
        if len(cluster)<8:continue
        off=median(cluster)
        pairs=_aligned(draft,rate,off,.92)
        options.append((len(pairs),off,pairs))
    if not options:return
    n,delta,guide=max(options)
    within=sum(0<=x*rate+delta<a['duration'] for x,_,_ in draft)
    if (n<max(13,.56*within,.42*len(draft)) or
            any(m>=n*.8 and abs(other-delta)>2 for m,other,_ in options)):return
    seq=_aligned(voice,rate,delta,.92)
    available=sum(0<=x*rate+delta<a['duration'] for x,_,_ in voice)
    if (len(seq)<max(10,.49*available,.40*len(voice)) or seq[-1][1]-seq[0][1]<a['duration']*.52
            or abs(median(y-rate*x for x,y in seq[:4])-median(y-rate*x for x,y in seq[-4:]))>.85):return
    return rate,[(delta,seq,guide)]


def _extend(src,rows,scale,groups):
    """Use matching *complete* phrases to extend each side toward a cut.
    This includes repeated choruses only on an already established clock.
    Approximate within-line LRC word stamps must not bias the line starts.
    """
    result=[]
    for k,(delta,seq,support) in enumerate(groups):
        left=groups[k-1][1][-1][0] if k else -1.
        right=groups[k+1][1][0][0] if k+1<len(groups) else float('inf')
        usable=[r for r in src if left<r['start']<right]
        options={delta,delta-.25,delta+.25}
        if abs(delta)<.64 and scale==1.:options.add(0.)
        def check(shift):
            project=[dict(r,start=r['start']*scale+shift) for r in usable]
            hits=_local_anchors(project,rows)
            score=(len(hits),-sum(abs(y-x) for _,x,y in hits)-abs(shift-delta))
            return score,shift,[(usable[i]['start'],y) for i,x,y in hits]
        _,shift,hits=max(map(check,sorted(options)))
        # A three-word match can start with the final word *before* a
        # removed verse. At a seam prefer the first full matching line.
        if k and hits and 0<hits[0][0]-seq[0][0]<=3.3:
            clean=[pt for pt in seq if pt[0]>=hits[0][0]]
            if len(clean)>=3:
                seq=clean
                support=[pt for pt in support if pt[0]>=hits[0][0]]
        result.append((shift,seq,sorted(support+hits)))
    return result


def _evidence(row,draft,guide):
    """Use the two clocks to locate source words, never to supply their text."""
    from edition_sections import _tokens
    words=row['words']
    def matches(observations):
        hits=set()
        previous=-1.
        for i,(w,key) in enumerate(zip(words,_tokens(row))):
            if not key:continue
            candidates=[t for t,token in observations if token==key and t>previous
                        and abs(t-w['start'])<=.40]
            if len(candidates)==1:
                hits.add(i)
                previous=candidates[0]
        return hits
    return sorted(matches(draft)&matches(guide))


def _observations(rows):
    from edition_sections import _tokens
    return [(w['start'],token) for r in rows for w,token in zip(r['words'],_tokens(r))]


def _slice(row,lo,hi,draft,guide):
    """Inside a retained interval, recognition dropout cannot remove a word.
    At a *real* boundary do not infer what preceded or followed a partial line.
    Require both ends of the surviving fragment in draft and unprompted voice.
    """
    if row['end']<=lo or row['start']>=hi:return
    words=row['words']
    clipped=row['start']<lo or words[-1]['start']+.06>hi
    if clipped:
        hits=[i for i in _evidence(row,draft,guide) if lo<=words[i]['start']<=hi-.06]
        if len(hits)<2:return
        first,last=hits[0],hits[-1]
        if row['start']>=lo and first!=0:return
        if words[-1]['start']+.06<=hi and last!=len(words)-1:return
        if last-first+1>2*len(hits):return
        if last+1<len(words):hi=min(hi,words[last+1]['start'])
        words=words[first:last+1]
        row.update(start=words[0]['start'],words=words,
                   text=''.join(w['text'] for w in words).strip(),_fragment=True)
    if row['end']>hi:
        row['end']=round(hi,3)
        words[-1]['end']=row['end']
    return row


def _profile_cut(src,rows,guide,spans,duration):
    """Fingerprint spans give physical splice boundaries. A single missed
    lyric cannot shrink either side; a conflicting release cannot override it.
    """
    from edition_pass import _heard,_anchor_limit
    draft=_observations(rows)
    lines=[]
    for j,s in enumerate(spans):
        vals=[s.get(k) for k in ('src','end','dst','stop','offset')]
        if not all(isinstance(v,(float,int)) and isfinite(v) for v in vals):return
        start,end,lo,hi,shift=vals
        if (s.get('scale',1.)!=1. or not 0<=start<end or not 0<=lo<hi<=duration
                or abs(start+shift-lo)>.005 or abs(end+shift-hi)>.005
                or (j and (spans[j-1]['end']>start or spans[j-1]['stop']>lo))):return
        for i,r in enumerate(src):
            if r['end']<=start or r['start']>=end:continue
            line=_slice(_transform(r,1.,shift),lo,hi,draft,guide)
            if not line:continue
            if lines and i<=lines[-1]['_sourceIndex']:return
            lines.append(dict(line,_part=j,_sourceIndex=i,_sourceTime=line['start']-shift,
                              _shift=shift,_speed=1.))
    near=_local_anchors(lines,rows)
    direct=_heard(lines,near,guide)
    if not _anchor_limit(lines,near,direct):return
    for j in range(len(spans)):
        hits=[i for i,_,_ in near if lines[i]['_part']==j]
        if len(hits)<2 or direct.isdisjoint(hits):return
    return lines,near,direct,dict(mode='cut',segments=[dict(s) for s in spans],restored=0,
        reason='录音指纹确定剪接位置，各保留段均有原词与实唱对应。')


def _project(src,scale,groups,duration,draft=(),guide=()):
    """A trigram is a clock vote inside a line, not a lyric boundary.
    Keep every source line between verified points on the *same* clock.
    There is no interpolation across different offsets.
    """
    from bisect import bisect_right
    starts=[r['start'] for r in src]
    observed=_observations(draft)
    lo=[0.]*len(groups)
    hi=[duration]*len(groups)
    first=[0]*len(groups)
    last=[len(src)-1]*len(groups)
    for j,((delta,seq,support),(d2,nextseq,support2)) in enumerate(zip(groups,groups[1:])):
        x=seq[-1][0];u=nextseq[0][0]
        left=max([x]+[a for a,b in support if x<a<u and b<nextseq[0][1]])
        right=min([u]+[a for a,b in support2 if x<a<u and b>seq[-1][1]])
        if left>=right or left*scale+delta>=right*scale+d2:return []
        a=bisect_right(starts,left)-1
        b=bisect_right(starts,right)-1
        if not 0<=a<b:return []
        # When a first or last trigram failed, check the adjacent phrase.
        # Only confirming words on both clocks may extend toward the splice.
        for step,shift in ((1,delta),(-1,d2)):
            i=a+1 if step==1 else b-1
            if not a<i<b:continue
            line=_transform(src[i],scale,shift)
            hits=_evidence(line,observed,guide)
            if len(hits)<2:continue
            if step==1 and hits[0]==0 and line['words'][hits[-1]]['start']<right*scale+d2:
                a=i
            elif step==-1 and hits[-1]==len(line['words'])-1 and line['words'][hits[0]]['start']>left*scale+delta:
                b=i
        before=_transform(src[a],scale,delta)
        after=_transform(src[b],scale,d2)
        edge=after['start']
        if before['words'][-1]['start']+.06>edge:
            # Clocks overlap inside a line. Preserve only observed prefixes
            # and suffixes, never the transcribed spelling at the splice.
            lhits=_evidence(before,observed,guide)
            rhits=_evidence(after,observed,guide)
            if not lhits or not rhits:return []
            edge=after['words'][rhits[0]]['start']
            if before['words'][lhits[-1]]['start']+.06>edge:return []
        last[j]=a
        first[j+1]=b
        hi[j]=lo[j+1]=edge
    result=[]
    for j,(delta,seq,support) in enumerate(groups):
        x0=min(seq[0][0],support[0][0])
        x1=max(seq[-1][0],support[-1][0])
        if j==0 and delta<-3.:first[j]=max(0,bisect_right(starts,x0)-1)
        if first[j]>last[j] or lo[j]>=hi[j]:return []
        for i in range(first[j],last[j]+1):
            row=src[i]
            x=row['start']
            if not x0<=x<=x1 and min(abs(x-x0),abs(x-x1))>32:continue
            line=_slice(_transform(row,scale,delta),lo[j],hi[j],observed,guide)
            if not line:continue
            line.update(_part=j,_sourceIndex=i,_sourceTime=round((line['start']-delta)/scale,3),
                        _shift=delta,_speed=scale)
            result.append(line)
    return result


def _continuous(src,rows,a,p,guide,profile):
    """Test one clock across the sung portion before assuming any splices.
    Only the uncorrected draft can nominate the line pairs. Check them again
    against the independent transcript, including repeats at the expected time.
    """
    from full_gaps import _anchors
    from edition_pass import _heard,_anchor_limit,_clean
    from recordings import pulse
    if not guide or len(src)<6 or (p.get('record') or {}).get('artistConflict'):return
    if profile and profile.get('mode')=='variant':return
    if profile and len(profile.get('segments',[]))>1:return
    def normalized(items):
        return [dict(r,words=[dict(w,text=_clean(w['text'])) for w in r['words']]) for r in items]
    pairs,_=_anchors(normalized(src),normalized(rows))
    if len(pairs)<max(6,.5*len(src)):return
    pairs=pairs[::max(1,len(pairs)//120)]
    duration=a['duration']
    base=max(15,.25*duration)
    slopes=[(v-y)/(u-x) for i,(_,x,y) in enumerate(pairs) for _,u,v in pairs[i+1:]
            if u-x>=base and .78<=(v-y)/(u-x)<=1.26]
    if len(slopes)<6:return
    scale=median(slopes)
    if abs(scale-1)<.006:scale=1.
    shift=median(y-scale*x for _,x,y in pairs)
    pulse_info=pulse(a)
    limit=max(.43,min(.85,60/pulse_info[0]*1.3)) if pulse_info else .76
    good=[z for z in pairs if abs(scale*z[1]+shift-z[2])<=limit]
    if len(good)<max(6,.78*len(pairs)) or good[-1][2]-good[0][2]<duration*.48:return
    # An early and a late cluster do not establish continuity in the middle.
    left,right=good[0][1],good[-1][1]
    if not any(.3<(x-left)/(right-left)<.7 for _,x,_ in good):return
    if profile and profile.get('segments'):
        fixed=profile['segments'][0]
        if abs(scale-1)>.012 or abs(shift-fixed['offset'])>1.5:return
        scale,shift=1.,fixed['offset']
    trial=[]
    for j,r in enumerate(src):
        if shift<-6 and j<good[0][0]:continue
        line=_transform(r,scale,shift)
        if line['start']<0 or line['words'][-1]['start']+.1>duration:continue
        if line['end']>duration:
            line['end']=duration
            line['words'][-1]['end']=duration
        trial.append(dict(line,_part=0,_speed=scale,_shift=shift,_sourceIndex=j,_sourceTime=r['start']))
    near=_local_anchors(trial,rows)
    direct=_heard(trial,near,guide)
    if not _anchor_limit(trial,near,direct) or len(near)<.55*len(src):return
    # A local match against the draft alone must never license new words.
    probes=_pairs(_clock(src),_clock(cues(a['lrc'])),True)
    votes=_aligned(probes,scale,shift,max(.62,limit))
    if (len(votes)<5 or votes[-1][1]-votes[0][1]<.24*duration) and not profile:return
    return trial,near,scale,shift


def _closing_repeat(src,rows,guide,lines,near,scale,offset,duration):
    """A final repeated chorus has no unique trigrams. Once the first clock
    is proved, test forward jumps on the unused suffix against TWO sources:
    full draft phrases propose the clock and raw repeated words confirm it.
    Never use the draft to supply the words of the repeated section.
    """
    from edition_pass import _heard
    if not near or len(near)<6 or len({r['_part'] for r in lines})!=1:return
    last=lines[near[-1][0]]['_sourceIndex']
    end=near[-1][2]
    if duration-end<16 or src[-1]['start']*scale+offset<duration+3:return
    voice=[dict(words=[dict(start=t,text=v) for t,v in guide])]
    clocks=_clock(src)
    raw=_pairs(clocks,_clock(voice),True)
    draft=_pairs(clocks,_clock(rows),True)
    residual=[y-scale*x for x,ys,_ in draft if x>src[last]['start']
              for y in ys if y>end and y-scale*x<offset-3]
    choices=[]
    for centre,n in Counter(round(v) for v in residual).most_common(10):
        if n<4:continue
        shift=median(v for v in residual if abs(v-centre)<.88)
        if any(abs(shift-o[1])<1.4 for o in choices):continue
        projected=[_transform(r,scale,shift) for r in src]
        pairs=[(i,x,y) for i,x,y in _local_anchors(projected,rows)
               if i>last+1 and y>end and y<duration]
        if len(pairs)<5 or pairs[-1][2]-pairs[0][2]<14:continue
        if pairs[-1][0]<len(src)-2 or pairs[0][2]-end>12:continue
        shift+=median(y-x for _,x,y in pairs)
        start=pairs[0][0]
        heard=[(x,y) for x,y in _aligned(raw,scale,shift,1.05)
               if x>=src[start]['start'] and end<y<duration]
        if len(heard)<5 or heard[-1][1]-heard[0][1]<12:continue
        if len({i for i,x,y in pairs if any(abs(y-v)<.85 for _,v in heard)})<3:continue
        # The closing words must be a source repeat. Never substitute a
        # different verse sharing only the refrain's first few words.
        from edition_sections import _tokens
        keys=[tuple(_tokens(r)) for r in src]
        count=len(src)-start
        copies=[i for i in range(start-count+1) if keys[i:i+count]==keys[start:]
                and i<=last<i+count]
        if len(copies)!=1:continue
        prefix=copies[0]+count
        if prefix>=start or prefix-last>3:continue
        # The first rendition may have a missing last word or line, but
        # the two editions must agree on which *whole* phrases survived.
        prev=[r for r in lines if r['_sourceIndex']<prefix]
        if not prev or prev[-1]['_sourceIndex']!=prefix-1:continue
        tail=[dict(_transform(src[i],scale,shift),_sourceIndex=i,_sourceTime=src[i]['start'],
                   _speed=scale,_shift=shift,_part=1) for i in range(start,len(src))]
        seam=tail[0]['start']
        if tail[-1]['words'][-1]['start']+.10>duration or seam-prev[-1]['start']<.40:continue
        if prev[-1]['end']>seam:
            r=prev[-1]
            # A line-only LRC spreads the words up to the next verse.
            # Cap that duration at the start of the independently heard repeat.
            if r['end']-seam>min(2.5,.35*(r['end']-r['start'])):continue
            factor=(seam-r['start'])/(r['end']-r['start'])
            prev[-1]=_transform(r,factor,r['start']*(1-factor))
        if tail[-1]['end']>duration:
            tail[-1]['end']=tail[-1]['words'][-1]['end']=duration
        trial=prev+tail
        anchors=_local_anchors(trial,rows)
        direct=_heard(trial,anchors,guide)
        if not any(i>=len(prev) for i in direct):continue
        choices.append((len(anchors)+len(heard),shift,trial,anchors,direct))
    choices.sort(key=lambda o:o[0],reverse=True)
    if not choices or len(choices)>1 and choices[1][0]>=.85*choices[0][0]:return
    return choices[0][2:]


def select(src,rows,a,p,current,ev,guide,profile=None):
    """Choose the simplest supported mapping and keep original line identity."""
    from edition_pass import _heard,_anchor_limit
    rec=p.get('record') or {}
    if (p.get('mode')!='online' or a.get('source')!='asr' or not src or
            rec.get('titleMatch') is False or not rows or not a.get('lrc')):return
    if profile and profile.get('mode')=='variant':return
    duration=a['duration']
    length=rec.get('duration')
    if profile and profile.get('mode')=='cut' and profile.get('segments'):
        if rec.get('artistConflict'):return
        return _profile_cut(src,rows,guide,profile['segments'],duration)
    if not isinstance(length,(float,int)) or not isfinite(length) or length<=0:length=None
    fit=_fit(src,rows,a,ev)
    # Independent multi-section evidence outranks a consensus over a majority
    # of the song. A short removed section near an edge must not be restored.
    continuous=None if fit and len(fit[1])>1 else _continuous(src,rows,a,p,guide,profile)
    if continuous:fit=None
    if not continuous and not fit and not ev.get('accepted') and len(current)>=10:
        fit=_repeat_clock(src,rows,a,p)
    near=_local_anchors(current,rows)
    lines=current
    scale=1.;offset=0.
    if continuous:
        lines,near,scale,offset=continuous
    elif ev.get('accepted') and len(ev.get('clocks',[]))==1:
        clock=ev['clocks'][0]
        scale,offset=clock['scale'],clock['offset']
    elif ev.get('accepted') and not fit:return
    if fit:
        speed,groups=fit
        groups=_extend(src,rows,speed,groups)
        trial=_project(src,speed,groups,duration,rows,guide)
        pairs=_local_anchors(trial,rows)
        direct=_heard(trial,pairs,guide)
        # Do not trade a stable full-song map for a few clustered coincidences.
        split=len(groups)>1
        enough=all(sum(trial[i]['_part']==j for i,_,_ in pairs)>=2 for j in range(len(groups)))
        covered=sum(any(abs(v-y)<.12 for _,_,v in pairs) for _,_,y in near)
        prefer=(split or len(pairs)>=len(near)+max(2,.09*len(near)) or
                (not ev.get('accepted') and abs(groups[0][0])>=1.2))
        if (prefer and enough and _anchor_limit(trial,pairs,direct)
                and covered>=len(near)-max(2,.18*len(near)) and len(pairs)>=len(near)):
            lines,near=trial,pairs
            scale,offset=speed,groups[0][0]
        elif split:return
        elif ev.get('accepted') and ev.get('segments',0)>1:return
    elif not continuous and ev.get('accepted') and ev.get('segments',0)>1:return
    direct=_heard(lines,near,guide)
    if not _anchor_limit(lines,near,direct):return
    if rec.get('artistConflict') and (len(near)<12 or len(direct)<6):return
    if not lines[0].get('_speed'):
        by_text={(round(r['start']*scale+offset,2),r['text']):i for i,r in enumerate(src)}
        labelled=[]
        for r in lines:
            i=by_text.get((round(r['start'],2),r['text']))
            if i is None:
                i=next((j for j,v in enumerate(src) if v['text']==r['text'] and abs(v['start']*scale+offset-r['start'])<.01),None)
            if i is None:continue
            if r['start']>=duration or r['words'][-1]['start']>=duration:continue
            labelled.append(dict(r,_part=0,_sourceIndex=i,_sourceTime=src[i]['start'],_shift=offset,_speed=scale))
        lines=labelled
        near=_local_anchors(lines,rows)
        direct=_heard(lines,near,guide)
        if not _anchor_limit(lines,near,direct):return
    if length and length*scale+offset-duration>5 and not profile and not rec.get('artistConflict'):
        closing=_closing_repeat(src,rows,guide,lines,near,scale,offset,duration)
        if closing:lines,near,direct=closing
    parts=sorted({r['_part'] for r in lines})
    spans=[]
    for part in parts:
        points=[(i,x,y) for i,x,y in near if lines[i]['_part']==part]
        if len(points)<2 or not any(i in direct for i,_,_ in points):return
        first,last=points[0],points[-1]
        i,j=first[0],last[0]
        u=lines[i]['_sourceTime']
        v=(min(duration,lines[j]['end'])-lines[j]['_shift'])/scale
        spans.append(dict(src=round(u,3),end=round(v,3),dst=round(first[1],3),
            stop=round(min(duration,lines[j]['end']),3),anchors=len(points),beat=False,
            scale=round(scale,6),offset=round(lines[i]['_shift'],3)))
    if len(spans)==1 and (near[-1][2]-near[0][2]<.36*min(duration,src[-1]['end']*scale)
                           or len(near)<6):return
    if len(parts)>1:
        mode='cut';reason='多处实唱与原词的时间差在中途改变，按保留段分别对应。'
    elif (continuous and length and abs(scale-1)>=.015 and abs(offset)<6
          and abs(length*scale+offset-duration)<=max(10,.055*duration)):
        mode='speed';reason='前、中、后段的唱句按同一倍率连续对应，未发现中间删段。'
    elif (continuous and length and length*scale-duration>10 and offset<6
          and length*scale+offset-duration>=-5):
        mode='cut';reason='唱段连续，校正速度后仍比参考录音短。按本曲实际范围限制首尾。'
    elif ((offset<-3.0 and fit and (not length or length*scale-duration>3 or offset<-9))
          or (length and length*scale-duration>5 and src[-1]['start']*scale+offset>duration+1.5)):
        mode='cut';reason='原版开头或结尾超出本曲范围，只对应录音内的唱段。'
    elif (length and (continuous or not (p.get('stats') or {}).get('partial'))
          and abs(length*scale-duration)<=max(3.5,.022*duration) and
          abs(offset)<3.1 and near[0][1]-src[0]['start']*scale<max(26,.20*duration)
          and src[-1]['start']*scale+offset-near[-1][1]<max(26,.20*duration)):
        mode='direct';reason='首尾及中间唱句可按同一时间关系对应。'
    else:return
    if mode=='direct' and abs(scale-1)>=.015:mode='speed'
    if profile and profile.get('mode')=='cut' and mode!='cut':return
    if profile and profile.get('mode')=='direct' and mode=='cut':return
    if abs(scale-1)>.006:reason+=f' 相对参考词时间轴，播放速度约为 {1/scale:.3f} 倍。'
    # A cut may resume *inside* the line just before the first retained
    # full line. It is not part of the projected reference. Only a suffix
    # independently present in the draft can lead to a local audio check.
    if len(spans)>1:
        for part in parts[1:]:
            i,x,y=next(pt for pt in near if lines[pt[0]]['_part']==part)
            j=lines[i]['_sourceIndex']
            if j and lines[i-1]['_sourceIndex']<j-1:
                lines[i]['_edge']=src[j-1]
    return lines,near,direct,dict(mode=mode,segments=spans,reason=reason,restored=0)


def restrict(p,lines):
    """Keep all subsequent text-only searches on the same cut."""
    # The full song still tells us whether a given *pair* of lines recurs.
    # It supplies no words or timing to either acoustic repeat checker.
    if len((p.get('_editionMatch') or {}).get('segments',[]))==1:
        p['_repeatWitness']=p.get('fullReference')
    def timed(row):
        ms=round(row['start']*1000)
        return f"[{ms//60000:02}:{ms//1000%60:02}.{ms%1000:03}]"+row['text']
    p['fullReference']='\n'.join(timed(r) for r in lines)
    p['plainReference']=''
    for name in ('verseSources','editionSources','extraWitness','_editionPlan'):
        p.pop(name,None)


def refine_window(r,lo,hi,duration):
    if not lo or not hi:return
    left,right=median(lo),median(hi)
    if abs(left-right)>.24:return
    shift=(left+right)/2
    if not .11<=abs(shift)<=.65 or r['start']+shift<0 or r['end']+shift>duration:return
    return _transform(r,1.,shift)


def _beat_step(delta,period):
    if not period:return False
    return min(abs(delta/period-j*.25) for j in range(1,9))<.085


def _seam_words(p,a,src,rows,local,tx):
    """The first audible words after an internal jump may be half a line.
    The previous source line is excluded from all ordinary insertion paths.
    Accept at most two immediately adjacent, independently decoded words.
    """
    from source_check import _insert,_valid,_supported,_audible,_clean
    from edition_sections import _tokens
    from bisect import bisect_left
    from re import search
    spans=p['_editionMatch']['segments']
    if len(spans)<2:return []
    events=[]
    draft=cues(p.get('lrc') or '')
    for anchor in src:
        old=anchor.get('_edge')
        if not old or search(r'[()（）【】<>:：]',old['text']):continue
        keys=_tokens(old)
        if not 5<=len(keys)<=24 or not all(keys):continue
        j=bisect_left([r['start'] for r in rows],anchor['start']-.85)
        if not 1<=j<len(rows):continue
        first=rows[j];part=rows[j-1];start=part['start']
        head=_tokens(anchor)
        got=[word for line in rows[j:j+3] for word in _tokens(line)]
        if (got[:len(head)]!=head or abs(first['start']-anchor['start'])>.85
                or first['start']-part['end']>1.3 or first['start']-start>7.):continue
        tail=_tokens(part);n=len(tail)
        if not 3<=n<=12 or len(set(tail))<3 or len(keys)<n+2 or keys[-n:]!=tail:continue
        if not any(_tokens(z)==tail and abs(z['start']-start)<.26 for z in draft):continue
        lower=max(spans[anchor['_part']-1]['stop'],rows[j-2]['end'] if j>=2 else 0)
        if start-lower<.3 or any(b['end']>lower and b['start']<start for b in p.get('backing') or ()):continue
        rate=anchor['_speed']
        query=_transform(old,rate,start-rate*old['words'][-n]['start'])
        query['words']=query['words'][-n-2:]
        query['start']=query['words'][0]['start']
        query['text']=''.join(w['text'] for w in query['words'])
        if not 0<=query['start']<start or start-query['start']>1.65:continue
        trials=[local(query,speed,pad) for speed,pad in ((1.,1.31),(.95,1.83),(1.03,1.04),(1.,2.4))]
        if not all(_valid(h,n+2) for h in trials):continue
        times=[round(median(z[0]for z in group),3)for group in zip(*trials)]
        if (any(abs(t-w['start'])>.145 for t,w in zip(times[2:],part['words']))
                or not _supported(query,times,tx)[0]):continue
        ids=[]
        for k in (1,0):
            hits=[h[k] for h in trials];token=keys[k-n-2]
            if (not .10<=times[k+1]-times[k]<=.82 or times[k]<lower
                    or start-times[k]>1.36 or abs(times[k]-query['words'][k]['start'])>.74
                    or max(abs(h[0]-times[k]) for h in hits)>.092
                    or sum(h[2]==0 and h[1]>=-1.25 for h in hits)<2
                    or any(h[2]>2 or h[1]<-2.25 for h in hits)
                    or any(abs(t-times[k])<.115 and conf>.70 and _clean(w)!=token for t,w,conf in tx)):break
            ids.insert(0,k)
        if not ids or not _audible(local.x,[times[k] for k in ids]+times[2:4]):continue
        query['words']=query['words'][ids[0]:]
        stamps=times[ids[0]:]
        idx=sum(len(r['words'])for r in rows[:j-1])
        keep={i+len(ids):idx+i for i in range(n)}
        ev=_insert(rows,query,list(range(len(ids))),keep,stamps,a['duration'])
        if ev:
            ev.update(retained=True,beatAssisted=False,detail='剪辑从句中接入，保留原有后半句，四次局部人声核对后补回相邻字词。')
            events.append(ev)
    return events


def recover_words(p,a,t,rows,local,transcript):
    """Complete a short omission inside a line already in the correct verse.
    Keep the old timestamps. A weak syllable needs both adjacent sung words
    and compatible beat subdivisions. Timing alone cannot supply new text.
    """
    from source_check import _comparison,_listen,_insert,_supported,_clean
    from edition_sections import _tokens
    import re
    layout=next((z for z in p.get('_layouts',[]) if z[0]=='selected'),None)
    if (not p.get('_editionMatch') or not layout or not rows or p.get('noteOverlap')
            or t.get('sidecar') or (p.get('record') or {}).get('artistConflict')
            or (p.get('stats') or {}).get('partial')):return rows,[],[]
    _,src,near,direct=layout
    flags=[];base=[w['start'] for q in rows for w in q['words']]
    _,_,gaps=_comparison(src,rows,p)
    # Work backwards so insertion of late words cannot invalidate earlier indices.
    for i,spans,keep in reversed(gaps):
        r=src[i]
        if (len(spans)!=1 or len(spans[0]) not in (1,2) or len(keep)<3 or r.get('echo')
                or len(spans[0])+len(keep)!=len(r['words']) or not 4<=len(r['words'])<=16
                or re.search(r'[()（）:：【】<>]',r['text'])):continue
        ids=spans[0];keys=_tokens(r);u,v=r['start'],r['end']
        if (len(set(keys))<3 or not all(keys) or ' '.join(keys).strip()==''
                or any(b['end']>u and b['start']<v for b in p.get('backing') or ())):continue
        same=[(j,x,y) for j,x,y in near if src[j].get('_part')==r.get('_part')]
        lo=[y-x for j,x,y in same if j<i and 0<u-x<16][-2:]
        hi=[y-x for j,x,y in same if j>i and 0<x-u<16][:2]
        if not lo or not hi or abs(median(lo)-median(hi))>.36:continue
        if not any(j in direct and abs(u-x)<16 for j,x,y in same):continue
        if not keep or max(keep.values())>=len(base):continue
        times={k:base[j] for k,j in keep.items()}
        if any(abs(times[k]-r['words'][k]['start'])>1.20 for k in times):continue
        probe=_listen(r,local,a)
        if not probe:
            adjusted=refine_window(r,lo,hi,a['duration'])
            if adjusted:probe=_listen(adjusted,local,a)
        if not probe:continue
        ts,strong,rank,spread,period,assisted=probe
        if (any(abs(times[k]-ts[k])>.18 for k in times)
                or not _supported(r,ts,transcript)[0]):continue
        inside=ids[0]-1 in keep and ids[-1]+1 in keep
        if inside:
            l=ids[0]-1;h=ids[-1]+1
            grid=(strong[l] and strong[h] and all(_beat_step(ts[j+1]-ts[j],period)
                  for j in range(l,h)) and all(abs(ts[k]-times[k])<.11 for k in (l,h)))
        else:grid=False
        valid=True
        for k in ids:
            heard=any(abs(at-ts[k])<.175 and prob>=.48 and _clean(w)==keys[k]
                      for at,w,prob in transcript)
            if keys[k] in ('no','not','never','别','不','没','未','无','莫') and not heard:
                valid=False;break
            if strong[k] and heard:continue
            if (not grid or spread[k]>.086 or rank[k]>12 or
                    (not strong[k] and not heard and
                     (len(ids)!=1 or len(keep)<5 or rank[k]>7))):
                valid=False;break
            assisted=True
        if not valid:continue
        if any(abs(ts[j]-ts[j-1])<.09 for j in range(1,len(ts))):continue
        event=_insert(rows,r,ids,keep,ts,a['duration'])
        if event:
            event.update(retained=True,beatAssisted=bool(assisted),
                         detail='同一保留段内前后唱句及本句人声均对应，'+
                         ('结合相邻拍距补回短词。' if assisted else '补回录音中唱出的短词。'))
            flags.append(event)
    events=list(reversed(flags))
    if len(p['_editionMatch'].get('segments',[]))>1:
        events.extend(_seam_words(p,a,src,rows,local,transcript))
    return rows,events,[]


def summary(p,a,t,edits,locked,embedded):
    match=t.get('editionProfile') or p.get('_editionMatch')
    rec=p.get('record') or {}
    stats=p.get('stats') or {}
    if (not match and not locked and p.get('mode')=='online' and not p.get('fullReference')
            and p.get('plainReference') and rec.get('artistMatch') and rec.get('titleMatch')
            and rec.get('duration') and abs(rec['duration']-a['duration'])<2
            and stats.get('parts')==3 and stats.get('pass') and stats.get('coverage',0)>=.7
            and not (t.get('identity') or {}).get('cutTag')):
        match=dict(mode='direct',segments=[],restored=0,reason='歌手、曲名、时长及前中后实唱吻合。参考歌词没有时间码，逐词时间取自实际录音。')
    if not match:
        if locked:why='保留本地指定歌词及时间。'
        elif embedded:why='按录音内嵌歌词核对，没有独立的原版时间参照。'
        elif not p.get('fullReference'):why='没有可按时间比对的原版歌词。'
        else:why='已找到歌词，录音和参考词的时间对应不足以判定是否删段。'
        return dict(mode='unknown',segments=[],reason=why,restored=0)
    out=dict(match,segments=[dict(s) for s in match['segments']])
    if (t.get('identity') or {}).get('cutTag') and out['mode']=='speed':
        out['reason']+=' 文件标签注明剪辑，未据此删词。'
    out['restored']=sum(e['words'] for e in edits if e.get('retained'))
    for event in edits:
        if not event.get('beatAssisted'):continue
        for seg in out['segments']:
            if seg['dst']<=event['start']<seg['stop']:seg['beat']=True
    return out
