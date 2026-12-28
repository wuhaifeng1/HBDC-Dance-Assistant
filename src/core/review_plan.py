"""Freeze the main-vocal evidence before any second-round word is inserted.

The independent continuous pass covers the recording once. Only the marked
lines and time intervals can request another acoustic inference. A mark is
never itself permission to move a word or supply missing text.
"""
from bisect import bisect_left
from collections import defaultdict

import audit_pass
from edition_pass import _clean
from full_retime import normalized, gaps


def mismatch(rows,primary,guide,a):
    """Return line indices with displaced vocal evidence, not a reading-speed test."""
    by_word=defaultdict(list)
    for r in guide:
        for w in r['words']:
            key=_clean(w['text'])
            if key:by_word[key].append(w['start'])
    for times in by_word.values():times.sort()
    onsets=sorted(u for ts in by_word.values() for u in ts) if a.get('source')=='asr' else []
    selected=set()
    for j,row in enumerate(rows):
        words=row['words']
        hits=primary['rows'][str(j)]
        strong=shifted=nearby=0
        uncertain=[]
        for k,w in enumerate(words):
            at=w['start']
            h=hits[k] if k<len(hits) else None
            candidates=by_word.get(_clean(w['text']),())
            pos=bisect_left(candidates,at)
            closest=min((abs(u-at) for u in candidates[max(0,pos-1):pos+1]),default=99.)
            if .22<=closest<1.2:nearby+=1
            if not h:continue
            delta=h[0]-at
            if abs(delta)<.145:continue
            if h[2]<=8 and h[1]>=-8:
                shifted+=1
                if abs(delta)>=.20 or (h[2]<=2 and h[1]>=-5.6):strong+=1
            elif (abs(delta)>=.20 and h[2]<=160 and onsets
                  and (h[1]>=-12 or (h[2]<=16 and abs(delta)>=.30))
                  and bisect_left(onsets,h[0]-.075)<bisect_left(onsets,h[0]+.075)):
                # A mixed-language recording may be transcribed phonetically
                # in the wrong script. Agreement on the onset merits a local
                # check only. It cannot supply text or a second timing vote.
                strong+=1
            elif abs(delta)>=.24:
                uncertain.append(delta)
        # A group of similarly displaced words can still describe a
        # displaced phrase, e.g. a fast refrain obscured by percussion.
        uncertain.sort()
        coherent=any(v-u<.24 for u,v in zip(uncertain,uncertain[1:]))
        if strong or shifted>=2 or nearby>=2 or coherent or (
                uncertain and (nearby or max(map(abs,uncertain))>=.48)):
            selected.add(j)
    return selected


def _merge(points,duration):
    out=[]
    for start,end in sorted(points):
        start=max(0.,start);end=min(duration,end)
        if end<=start:continue
        if out and start<=out[-1][1]+.18:
            out[-1]=(out[-1][0],max(out[-1][1],end))
        else:out.append((start,end))
    return out


def _unclocked(p,a,t,rows,transcript):
    """Use the actual neighbours' times for untimed or unaligned lyrics."""
    from gap_recovery import _holes,_token
    from phrase_check import _source
    rec=p.get('record') or {}
    if (p.get('mode')!='online' or not rows or t.get('sidecar') or a.get('embedded')
            or p.get('noteOverlap') or rec.get('artistConflict') or rec.get('titleMatch') is False
            or (p.get('stats') or {}).get('partial')
            or (p.get('_editionMatch') or {}).get('mode')=='cut'):return
    source=_source(p.get('fullReference'),p.get('plainReference'),t.get('title',''))
    raw=[_token(w['text']) for r in source for w in r['words']]
    shown=[w for r in rows for w in r['words']]
    if not raw or not 4<=len(shown)<=4000 or len(raw)>4000:return
    live=[_token(w['text']) for w in shown]
    if raw==live:return
    for slot,i,j in _holes(raw,live):
        # Both flanks must select one reading. With just one flank (intro
        # or outro), require actual vocal evidence from the scan instead.
        if j-i>16:continue
        if slot in (0,len(shown)):
            anchor=0 if not slot else len(shown)-1
            at=shown[anchor]['start']
            if not any(abs(u-at)<=.15 and q>=.48 and _token(w)==live[anchor]
                       for u,w,q in transcript):continue
            hits=[u for u,w,q in transcript if q>=.58 and _token(w) in raw[i:j]
                  and .047<((at-u) if not slot else (u-at))<10]
            if hits:yield min(hits)-.3,max(hits)+.3
            continue
        left,right=shown[slot-1]['start'],shown[slot]['start']
        if max(.16,.073*(j-i+1))<=right-left<=15:
            yield left-.3,right+.3


def missing(p,a,t,rows,guide,primary,alerts):
    """Locate uncovered lyrics in this edition, including partial and repeated lines.

    Reference words are compared across display wraps and only within retained
    sections. Also check the actual vocal stream when a reference has no clock
    or differs from the dance arrangement.
    """
    from source_check import _source,_comparison
    duration=a['duration']
    spans=[(v['start']-.7,v['end']+.7) for v in alerts]
    src,_=_source(p,a,t)
    if src:
        for i,parts,keep in _comparison(src,rows,p)[2]:
            r=src[i]
            # A time from a provider with line-only LRC is not a word start.
            # Keep the whole phrase for the local check.
            spans.append((r['start']-1.25,r['end']+1.25))
    else:
        spans.extend(_unclocked(p,a,t,rows,primary['transcript']))
    # The selected LRC may omit a chant that the aligned word-level source
    # for the same recording includes. Check only candidate insertions,
    # bounded by matching phrases of this retained section.
    from edition_pass import _candidate,_bracket
    starts=[r['start'] for r in rows]
    for kind,source,near,direct in p.get('_layouts') or ():
        if kind in ('selected','embedded') or len(direct)<3:continue
        if (p.get('_editionMatch') or {}).get('mode')=='cut':continue
        for i,r in enumerate(source):
            if r.get('_unmapped') or r.get('background') or not _candidate(r,rows,starts,duration):continue
            same=[z for z in near if source[z[0]].get('_part')==r.get('_part')]
            fit=_bracket(same,i,r['start'])
            if not fit or abs(fit[0])>.62 or (kind=='parallel' and not fit[1]):continue
            spans.append((r['start']-.5,min(r['end'],r['start']+10)+.5))
    main,side=audit_pass.visible(rows,p.get('noteOverlap') or (),p.get('backing') or ())
    times=[at for at,key in main]
    heard=audit_pass.visible(guide)[0]
    tx=primary['transcript']
    independent=[(at,w) for at,w,q in tx if q>=.55 and not w.startswith('<')]
    def absent(observed,other):
        witness=defaultdict(list)
        for at,w in other:
            if normalized(w):witness[_clean(w)].append(at)
        seq=[(at,_clean(word)) for at,word in observed if normalized(word)]
        used=set(audit_pass.paired(seq,[(u,_clean(w)) for u,w in main],.95))
        audit_pass._replies(seq,used,side)
        runs=[]
        for i,(at,key) in enumerate(seq):
            if i in used:continue
            if not runs or i!=runs[-1][-1]+1 or at-seq[i-1][0]>1.6:runs.append([])
            runs[-1].append(i)
        for run in runs:
            left,right=seq[run[0]][0],seq[run[-1]][0]
            terms=[seq[j][1] for j in run if seq[j][1] not in audit_pass.FILLERS]
            pos=bisect_left(times,left)
            blank=all(abs(u-left)>.48 for u in times[max(0,pos-1):pos+1])
            # An isolated ASR substitution or a backing response is not
            # enough to reopen a line already covered by the lead.
            support=sum(any(abs(seq[j][0]-u)<.32 for u in witness[seq[j][1]])
                        for j in run if seq[j][1] not in audit_pass.FILLERS)
            if (blank and (support or len(terms)>=2)) or (support>=2 and len(terms)>=3):
                spans.append((left-1.1,right+1.35))
    absent(heard,independent)
    absent(independent,heard)
    for u,v,*_ in gaps(primary,rows,guide,duration):
        spans.append((u-.7,v+.7))
    return _merge(spans,duration)


class Targets:
    """Filter local probes without changing their audio, timing or acceptance tests."""
    def __init__(self,local,spans):
        self.local=local
        self.spans=spans
        self.x=local.x
        self.clock=local.clock
        self.cancel=local.cancel

    def includes(self,start,end):
        return any(lo<end and hi>start for lo,hi in self.spans)

    def __call__(self,r,speed=1.,lead=1.31):
        if not self.includes(r['start'],r['end']):return []
        return self.local(r,speed,lead)


def timing_regions(rows,which,extra,duration):
    return _merge([(rows[j]['start']-.25,rows[j]['end']+.25) for j in which]+list(extra),duration)


def locked_scan(x,rows):
    # A supplied clock is immutable. Check every sample for valid audio and
    # every displayed word against the timeline; do not force a second ASR
    # language onto local phonetics, and never count these as acoustic votes.
    import numpy as np
    if not len(x) or not np.isfinite(x).all():raise ValueError('音频采样值无效')
    return dict(samples=len(x),seconds=len(x)/16000,windows=[[0,len(x)]],
                rows={str(j):[] for j in range(len(rows))},transcript=[])
