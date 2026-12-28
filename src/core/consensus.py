"""Combine CTC and re-sung phrases without flattening overlapping lead-ins.
Tempo, playback speed and beat grids are never modified.
"""
import re
from statistics import median
from copy import deepcopy
from second_look import parallels,key,probe
from follow import apply
from clock_scan import scan
from ctc_clock import cues

def agree(line,rec,trials,refs):
    words=line['words'];n=len(words);original=[w['start'] for w in words]
    if len(set(map(key,words)))<.60*n:return
    windows=[r for r in [rec.get('a'),rec.get('b'),*trials] if r and len(r)==n]
    if len(windows)<3:return
    times=[];good=[];tight=[];strong=[];counts=[]
    for scores in zip(*windows):
        # The letter prediction may be wrong even when time is stable. Never
        # count two adjacent peaks as one. Prefer agreement across contexts.
        groups=[[q for q in scores if abs(p[0]-q[0])<=.115] for p in scores]
        group=max(groups,key=lambda g:(len(g),sum(p[2]<=5 for p in g),sum(p[1] for p in g)))
        high=[p for p in group if p[2]<=6 and p[1]>=-6.3]
        best=[p for p in high if p[2]<=1 and p[1]>=-3.6]
        times.append(round(median(p[0] for p in (best if len(best)>=2 else group)),3))
        counts.append(len(group));tight.append(max(p[0] for p in scores)-min(p[0] for p in scores)<=.115)
        good.append(len(high)>=2 and len(group)>=3)
        strong.append(len(best)>=2)
    # Neighboring syllables and the other rendition must corroborate an
    # estimated weak syllable. Do not assume one delay across a whole chorus.
    roman=[bool(re.search('[A-Za-z]',w['text'])) for w in words]
    if any(roman) and not all(roman):return
    lang='en' if all(roman) else 'zh'
    support=[];patterns=[]
    for ref in refs:
        diffs=[x-y for x,y in zip(times,ref)]
        offsets=[v for v,g in zip(diffs,good) if g]
        if len(offsets)<2:continue
        delta=median(offsets)
        near=[abs(x-delta)<.21 for x in diffs]
        if sum(near)>=max(4,n*.7) and sum(g and k for g,k in zip(near,good))>=2:
            support.append(near)
            patterns.append([p+delta for p in ref])
    ends=[sum(s[k] for s in support) for k in range(n)]
    estimated=[]
    reason=''
    if lang=='en':
        if all(strong) and "'" in words[0]['text'].replace('’',"'") and tight[0]:
            reason='spelling'
        elif support and sum(good)>=n*.55 and sum(strong)>=2:
            reason='parallel'
        elif len(support)>=2 and sum(strong)>=2 and min(counts)>=4:
            reason='parallel'
        else:return
        for k in range(n):
            if abs(original[k]-times[k])<.11:
                times[k]=original[k];continue
            if reason=='spelling':continue
            if good[k] and ends[k] and counts[k]>=4:
                if not strong[k]:estimated.append(k)
                continue
            if k==0 and ends[k] and tight[k] and counts[k]>=5 and len(support)>=2 and strong[1] and strong[2]:
                estimated.append(k);continue
            if tight[k] and (ends[k]>=2 or (len(support)>1 and k==n-1 and counts[k]>=4 and
                all(abs((times[k]-times[k-1])-(r[k]-r[k-1]))<=.23 for r in refs))):
                estimated.append(k);continue
            return
    elif support and n>=6 and sum(strong)>=2 and min(counts)>=2:
        reason='parallel'
        for k in range(n):
            if counts[k]<3 or (k>0 and times[k]-times[k-1]<.08):
                # A doubled vocal / unvoiced consonant can split the votes.
                # Use only observed peaks near a locally corroborated time.
                center=median(p[k] for p in patterns)
                peaks=[r[k][0] for r in windows if abs(r[k][0]-center)<=.16]
                if not peaks or sum(ends)<n*.85:return
                times[k]=round(median(peaks),3)
                estimated.append(k);continue
            if good[k]:continue
            if ends[k] or (k in (0,n-1) and (tight[k] or counts[k]>=4) and sum(ends)>=n-1):
                estimated.append(k)
            elif abs(original[k]-times[k])<=.13:times[k]=original[k]
            else:return
    elif (refs and len(windows)>=6 and min(counts)>=5 and sum(good)>=.7*n
            and any(sum(v[2]<=2 for v in side)>=.75*n for side in windows[-2:])
            and all(any(v[k][2]<=3 for v in windows) for k in range(n))):
        # One stereo channel may carry a much clearer vocal part. Use the
        # consensus times only when the channel and mix agree throughout.
        reason='stereo';estimated=[k for k in range(n) if not strong[k]]
    elif n>=7 and sum(strong)>=n-2 and all(tight):
        # A short internal weak syllable pair, enclosed by clear words.
        weak=[k for k in range(n) if not strong[k]]
        if not weak or min(weak)<2 or max(weak)>n-3 or max(weak)-min(weak)>1:return
        if any(abs(times[k]-o)>.115 for k,o in enumerate(original) if k not in weak):return
        if max(times[k] for k in weak)-min(times[k] for k in weak)>.45:return
        for k in range(n):
            if k not in weak:times[k]=original[k]
        estimated=weak;reason='enclosed'
    else:return
    if max(abs(t-u) for t,u in zip(times,original))<.22:return
    if any(t-s<.075 for s,t in zip(times,times[1:])):return
    return times,reason,estimated

def merge(rows,diag,raw,cache,extra,duration):
    rows=deepcopy(rows);diag=diag.copy();meta=[];refs=parallels(raw)
    for idx in sorted(map(int,extra)):
        if idx in diag:continue
        row=rows[idx];w=row['words']
        result=agree(row,cache[str(idx)],extra[str(idx)],refs.get(idx,[]))
        if not result:continue
        t,reason,estimated=result
        stop=rows[idx+1]['start'] if idx+1<len(rows) else duration
        if t[0]<0 or t[-1]+.14>stop:continue
        detail={'line':idx,'mode':reason,'estimated':estimated}
        if idx and rows[idx-1]['end']>t[0]:
            prev=rows[idx-1]
            if idx-1 in diag and diag[idx-1]=='repeat':continue
            if prev['words'][-1]['start']+.13<=t[0]:
                prev['end']=t[0]
            else:
                # Store superposition separately, since LRC editors impose
                # strictly sequential lines. Never squash the previous words.
                tail=[v for v in prev['words'] if v['start']>=t[0]]
                if not (reason=='parallel' and 0<len(tail)<=3 and len(w)>=8 and
                     len(tail)<len(prev['words']) and prev['end']-t[0]<1.15 and t[0]-prev['start']>1.0 and
                     t[0]>prev['words'][-len(tail)-1]['start']+.14):continue
                detail['tail']=tail
                detail['until']=round(max(prev['end'],tail[-1]['start']+.255),3)
                detail['times']=t
        for v,p in zip(w,t):v['start']=p
        row.update(start=t[0],end=min(stop,max(row['end'],t[-1]+.30)))
        diag[idx]=reason;meta.append(detail)
    return rows,diag,meta

def calibrate(song,path,clock=None,cache=None,extra=None):
    if cache is None:cache=scan(clock,path,cues(song['lrc']))
    raw,rows,diag=apply(song,path,cache,False)
    if extra is None:extra=probe(clock,path,raw,diag,cache)
    fixed,diag,meta=merge(rows,diag,raw,cache,extra,song['duration'])
    return raw,fixed,diag,meta

