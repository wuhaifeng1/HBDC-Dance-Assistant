"""Keep the bound release's words. Use the recognizer to locate them in this file.

This module only acts on machine-generated drafts. A draft used to establish
the recording's identity stays separate from the words to be projected.
"""
from copy import deepcopy
from difflib import SequenceMatcher
from statistics import median
import math
import re

from audit_pass import paired
from ctc_clock import cues
from edition_pass import _clean, prepare
from edition_map import _transform


def _flat(rows):
    return [w for r in rows for w in r['words']]


def _keys(rows):
    return [_clean(w['text']) or w['text'].strip() for w in _flat(rows)]


def _timed(rows):
    return list(zip((w['start'] for w in _flat(rows)), _keys(rows)))


def _blocks(left, right):
    return {i+k:j+k for i,j,n in SequenceMatcher(None,left,right,autojunk=False).get_matching_blocks()
            for k in range(n)}


def _vocal_rows(rows,t):
    """A heading with the title and artist isn't a verse. Keep a sung title."""
    if not rows:return []
    title=_clean(re.split(r'[(（]',t.get('title',''))[0])
    first=rows[0]
    name=first['text'].strip()
    label=_clean(name)
    if first['start']<6 and (re.match('(?i)^original title\\b',name) or
            title and ' - ' in name and (label.startswith(title) or label.endswith(title))):
        return rows[1:]
    return rows


def _plain(rows,draft,duration):
    """Use matched word positions, never the parser's synthetic row numbers."""
    words=_flat(rows)
    live=_flat(draft)
    if not words or not live or max(len(words),len(live))>5000:return []
    pairs=_blocks(_keys(rows),_keys(draft))
    if not pairs:return []
    anchors=sorted((i,live[j]['start']) for i,j in pairs.items())
    steps=[v-u for r in draft for u,v in zip([w['start'] for w in r['words']],
            [w['start'] for w in r['words'][1:]]+[r['end']]) if .06<=v-u<=1.]
    rate=median(steps) if steps else .32
    if anchors[0][0]:
        i,u=anchors[0]
        anchors.insert(0,(0,max(0.,u-rate*i)))
    last,at=anchors[-1]
    anchors.append((len(words),min(duration,max(draft[-1]['end'],at+(len(words)-last)*rate))))
    for (i,u),(j,v) in zip(anchors,anchors[1:]):
        for k in range(i,j):
            words[k]['start']=u+(v-u)*(k-i)/(j-i)
    k=0
    for r in rows:
        k+=len(r['words'])
        r['start']=r['words'][0]['start']
        r['end']=min(words[k]['start'] if k<len(words) else duration,
                     r['words'][-1]['start']+max(.45,rate))
    return rows


def _matched_direct(probe, a, t):
    """Prove the release clock with distributed, time-local evidence.

    A missing last verse in the automatic transcript is common. The selected
    original supplies it when both metadata and the surviving phrases agree.
    """
    from full_gaps import _parse
    rec=probe.get('record') or {}
    stats=probe.get('stats') or {}
    duration=a['duration']
    info=t.get('identity') or {}
    if (info.get('edited') or info.get('cutTag') or not rec.get('artistMatch')
            or not rec.get('titleMatch') or rec.get('artistConflict')
            or not rec.get('duration') or abs(rec['duration']-duration)>max(3.5,.020*duration)
            or stats.get('parts')!=3 or stats.get('coverage',0)<.55
            or (probe.get('_coverageStats') or {}).get('segments',0)>1
            or (t.get('editionProfile') or {}).get('mode') in ('cut','variant','speed')):
        return
    src=_vocal_rows(_parse(probe['fullReference'],t['title'],complete=True),t)
    if len(src)<5 or src[-1]['start']>=duration:return
    clock=_timed(src)
    guide=_timed(cues(a['lrc']))
    hits=paired(clock,guide,1.2)
    if len(hits)<max(20,.52*len(guide)):return
    offsets=[guide[j][0]-clock[i][0] for i,j in hits.items()]
    offset=median(offsets)
    if abs(offset)>.7 or median(abs(x-offset) for x in offsets)>.34:return
    # The provider often interpolates the words inside a line. Only heads
    # estimate the global offset. The within-line matches verify progression.
    heads=[];k=0
    for r in src:
        if k in hits:heads.append((r['start'],guide[hits[k]][0]-r['start'],tuple(_keys([r]))))
        k+=len(r['words'])
    if len({key for _,_,key in heads})<5:return
    if heads[-1][0]-heads[0][0]<duration*.46:return
    shift=median(d for _,d,_ in heads)
    if abs(shift)>.72:return
    consistent=[u for u,d,_ in heads if abs(d-shift)<.53]
    if len(consistent)<.75*len(heads) or len({int(u*6/duration) for u in consistent})<3:return
    if src[0]['start']+shift<-.4 or src[-1]['start']+shift>=duration:return
    seg=dict(src=src[0]['start'],end=src[-1]['end'],dst=max(0.,src[0]['start']+shift),
             stop=min(duration,src[-1]['end']+shift),anchors=len(consistent),
             scale=1.,offset=round(shift,3),beat=False)
    return dict(mode='direct',segments=[seg],restored=0,
                reason='曲名、歌手、时长和多处唱句位置一致，沿用同版完整原词。')


def _plain_prefix(rows,draft,guide,rec,stats,duration):
    """Untimed long release cut after a complete verse. Never scale by length."""
    if (not rec.get('artistMatch') or not rec.get('titleMatch')
            or (rec.get('duration') or 0)<duration+12 or stats.get('parts')!=3
            or stats.get('coverage',0)<.65 or not rows or not draft or not guide):
        return
    source=_keys(rows);aligned=_keys(draft);heard=_keys(guide)
    if max(len(source),len(aligned),len(heard))>3500 or len(aligned)<35:return
    # A continuous prefix must account for both ends of the local draft.
    # Require raw evidence of the last phrase and no later unexplained verse.
    if guide[-1]['start']>draft[-1]['end']+4:return
    pairs=_blocks(source,aligned)
    if len(pairs)<.88*len(aligned) or min(pairs)>3:return
    last=max(pairs)
    if pairs[last]<len(aligned)-3 or last>=len(source)-8:return
    indices=sorted(pairs)
    if any(b-a>max(12,pairs[b]-pairs[a]+8) for a,b in zip(indices,indices[1:])):return
    n=0
    for j,r in enumerate(rows):
        n+=len(r['words'])
        if n>last:break
    if j<5 or n-last>2 or len(pairs)<.78*n:return
    end=source[max(0,n-9):n]
    if len(_blocks(end,heard[-15:]))<5:return
    observed=_blocks(source[:n],heard)
    if (len(observed)<max(22,.52*len(heard))
            or len({int(i*4/n) for i in observed})<4):return
    # Require distinctive anchors within the retained prefix, not just a hook.
    unique={tuple(source[i:i+4]) for i in range(n-3) if
            all(observed.get(i+k)==observed.get(i,-9)+k for k in range(4))}
    if len(unique)<5:return
    return rows[:j+1]


def _positions(rows,draft,guide,duration):
    """Keep provider spacing in gaps, with small local corrections from both
    sides. Enforce strict millisecond order without dropping clipped endpoints.
    """
    flat=_flat(rows)
    n=len(flat)
    limit=math.floor(duration*1000)
    if not n or n>5000 or limit<2*n:raise ValueError('原词时间范围无效')
    target=_timed(rows)
    observed=_timed(draft)
    linked=paired(target,observed,1.35)
    raw=_timed(guide)
    local=paired(target,raw,.75)
    # A nearby independent guide match takes precedence over estimated
    # positions inside the draft. Avoid latching onto a stray repeated word.
    anchors={}
    for i,j in linked.items():
        if abs(target[i][0]-observed[j][0])<=.8:
            anchors[i]=observed[j][0]
    for i,j in local.items():
        if (abs(target[i][0]-raw[j][0])<.24 or
                any(local.get(i+d)==j+d for d in (-1,1))):
            anchors[i]=raw[j][0]
    points=sorted(anchors)
    origins=[t for t,_ in target]
    heads=set()
    parts=[r.get('_part',0) for r in rows for _ in r['words']]
    cursor=0
    for r in rows:
        heads.add(cursor)
        cursor+=len(r['words'])
    times=origins[:]
    for left,right in zip([-1]+points,points+[n]):
        if left>=0:times[left]=anchors[left]
        for i in range(left+1,right):
            if left<0 or right==n or parts[left]!=parts[right]:continue
            width=origins[right]-origins[left]
            delta=anchors[right]-anchors[left]
            if width<=0 or abs(delta-width)>.85 or not .5<=delta/width<=1.6:continue
            # A late syllable stretched across an instrumental pause cannot
            # reset the release clock for several following unrecognized lines.
            if width>4 and (left not in heads or right not in heads or abs(delta-width)>.28):
                continue
            ratio=(origins[i]-origins[left])/width
            u=anchors[left]+ratio*delta
            times[i]=origins[i]+max(-.38,min(.38,u-origins[i]))
    step=min(60,limit//n)
    prev=-step
    for i,(w,at) in enumerate(zip(flat,times)):
        stamp=max(prev+step,min(round(at*1000),limit-step*(n-i)))
        w['start']=stamp/1000
        prev=stamp
    for j,row in enumerate(rows):
        row['start']=row['words'][0]['start']
        next_start=rows[j+1]['words'][0]['start'] if j+1<len(rows) else limit/1000
        row['end']=min(next_start,max(row['words'][-1]['start']+.11,row['end']))
    return set(local)


def _layout(p,a,t,draft,probe):
    """Classify using the selected ID's unmodified observations only."""
    from full_gaps import _parse
    from retained import summary
    from phrase_check import _source
    from source_check import _supplement
    match=probe.get('_editionMatch') or {}
    profile=t.get('editionProfile') or {}
    kind=match.get('mode')
    if profile.get('mode')=='variant' or (profile.get('mode')=='cut' and kind!='cut'):return
    selected=next((layout for layout in probe.get('_layouts',[]) if layout[0]=='selected'),None)
    title=t.get('title','')
    ref=probe.get('fullReference')
    plain=probe.get('plainReference')
    if not ref and plain:
        match=summary(probe,a,t,[],False,False)
        rows=_vocal_rows(_source(None,plain,title,complete=True),t)
        if match.get('mode')!='direct' or (t.get('identity') or {}).get('cutTag'):
            if profile.get('segments'):return
            rows=_plain_prefix(rows,draft,cues(a.get('lrc') or ''),p.get('record') or {},
                               p.get('stats') or {},a['duration'])
            if not rows:return
            match=dict(mode='cut',segments=[],restored=0,
                       reason='无时间码的长版原词与本场从开头到末句连续对应，仅保留实唱至末句。')
        rows=_plain(rows,draft,a['duration'])
        return rows,match,0,0
    if not kind and not profile.get('segments') and ref:
        match=_matched_direct(probe,a,t)
        if not match:return
        kind=match['mode']
    if kind not in ('direct','speed','cut'):return
    _,mapped,near,heard=selected or ('selected',[],[],[])
    segments=match.get('segments') or []
    if kind=='cut':
        # 'restrict' already changed fullReference to the retained intervals.
        # Do not map their clocks twice or consult uncut plain lyrics.
        if not segments or not mapped or any(r.get('_unmapped') or '_part' not in r for r in mapped):return
        rows=_vocal_rows(deepcopy(mapped),t)
    else:
        if len(segments)!=1 or len(profile.get('segments',[]))>1:return
        clock=segments[0]
        # Anchor ranges can be shorter than the vocal range. Reproject ALL
        # rows, including missing first/last lines and long interior dropouts.
        original=_vocal_rows(_parse(ref,title,complete=True),t)
        rows=[_transform(r,clock['scale'],clock['offset']) for r in original]
        if plain and rows:rows=_supplement(rows,plain,title)
    return rows,match,len(near),len(heard)


def bind(p,a,t,probe=None):
    """Bind full wording to an already selected version. No external reads."""
    from full_lyrics import _encoded,_wrap
    if p.get('_referencePlan'):return p
    rec=p.get('record') or {}
    stats=p.get('stats') or {}
    if (p.get('mode')!='online' or not stats.get('pass') or stats.get('partial')
        or rec.get('artistConflict') or rec.get('titleMatch') is False
        or t.get('sidecar') or a.get('embedded') or p.get('fromDatabase')
        or a.get('source')!='asr' or not p.get('lrc')
        or not (p.get('fullReference') or p.get('plainReference'))
        or (t.get('editionProfile') or {}).get('mode')=='variant'):return
    raw=p.get('sourceDraft') or p['lrc']
    draft=cues(raw)
    if probe is None:
        probe=deepcopy(p)
        prepare(probe,a,t,deepcopy(draft))
    layout=_layout(p,a,t,draft,probe)
    if not layout:return
    expected,match,near,heard=layout
    if not expected:return
    guide=cues(a.get('lrc') or '')
    rows=deepcopy(expected)
    aligned=_positions(rows,draft,guide,a['duration'])
    # Wrap the projection independently of source line breaks, never of words.
    wrapped=_wrap(rows)
    lrc=_encoded(wrapped,a['duration'])
    if _keys(cues(lrc))!=_keys(expected):raise ValueError('原词分行后内容不符')
    overlap=[]
    for entry in p.get('noteOverlap') or []:
        old=cues(p['lrc'])[entry['line']]
        options=[j for j,r in enumerate(wrapped) if j and _keys([r])==_keys([old])
                 and abs(r['start']-old['start'])<1.2 and entry['times'][-1]<r['end']]
        if len(options)==1:overlap.append(dict(entry,line=options[0]))
    # Do not leave the same response on both tracks.
    backing=[b for b in p.get('backing') or [] if not any(
        _clean(b['text'])==_clean(''.join(w['text'] for w in r['words']))
        and abs(r['start']-b['start'])<.45 for r in wrapped)]
    count=0
    estimated=[]
    for j,r in enumerate(wrapped):
        size=len(r['words'])
        hits=sum(i in aligned for i in range(count,count+size))
        if hits<max(1,.45*size):estimated.append(j)
        count+=size
    plan=dict(match=match,near=near,heard=heard,estimated=estimated,
              initial=len(_blocks(_keys(expected),_keys(draft))),expected=expected)
    out=dict(p,lrc=lrc,lines=len(wrapped),stats=dict(stats,lines=len(wrapped)),
             sourceDraft=raw,noteOverlap=overlap,backing=backing,fillStops=[],
             _referencePlan=plan)
    for key in ('sourcePending','sourceChanges','sourceWindows','wordCorrections'):
        out.pop(key,None)
    return out


def audit(plan,rows,backing=()):
    """Compare the complete ordered text, keeping one occurrence per repeat.
    Word coverage is independent of onset accuracy, even for one-word gaps.
    """
    source=plan['expected']
    ref,shown=_keys(source),_keys(rows)
    if ref==shown:
        used=set(range(len(ref)))
    else:
        # Resolve identical repetitions by time when it preserves as many
        # words as the text-only alignment. Never count one occurrence twice.
        used=set(_blocks(ref,shown))
        nearby=set(paired(_timed(source),_timed(rows),1.5))
        if len(nearby)>=len(used):used=nearby
        if backing:
            from audit_pass import _replies,_units
            _replies(_timed(source),used,[(v['start'],v['end'],tuple(_clean(u) for u in _units(v['text'])))
                                         for v in backing],.55)
    gaps=[]
    k=0
    for row in source:
        words=row['words']
        indices=[j for j in range(len(words)) if k+j not in used]
        k+=len(words)
        for j in indices:
            if j-1 not in indices:
                gaps.append(dict(kind='原词未完整显示',start=max(0,round(words[j]['start'],3)),
                                 words=0,sourceText='',sourceLine=''.join(w['text'] for w in words).strip(),
                                 detail='投屏文字与所选版本有差异，请核对这处唱词。'))
            gaps[-1]['sourceText']+=words[j]['text']
            gaps[-1]['words']+=1
            gaps[-1]['end']=round(words[j+1]['start'] if j+1<len(words) else row['end'],3)
    count=len(used)
    return dict(policy=plan['match']['mode'],words=len(ref),matched=count,
                initialMatched=plan['initial'],restored=max(0,count-plan['initial']),
                missingSpans=len(gaps),beatAssisted=0),gaps


def same_words(raw,candidate):
    return [w['text'] for w in _flat(cues(raw))]==[w['text'] for w in _flat(cues(candidate))]


def verify(p,lrc):
    rows=cues(lrc)
    if len(rows)!=len(lrc.splitlines()) or _keys(rows)!=_keys(p['_referencePlan']['expected']):
        raise ValueError('投屏逐字内容与本曲选用的原词不一致')


def refresh(p,lrc=None):
    """Reconcile the final projection after timing or local manual edits."""
    plan=p.get('_referencePlan')
    if not plan:return
    v=p['fullLyrics']
    current=lrc if lrc is not None else p['lrc']
    metrics,gaps=audit(plan,cues(current),p.get('backing') or [])
    issues=[e for e in v['issues'] if e['kind']!='原词未完整显示']+gaps
    metrics['estimatedLines']=sum(x['kind']=='原词时间待校' for x in issues)
    v['sourceAudit']=metrics
    v['issues']=sorted(issues,key=lambda e:e['start'])
    if gaps:v['status']='仍需回听'


def calibrate(p,a,t,home,cancel):
    """Only timing passes operate on this immutable sequence of words."""
    import audit_pass
    from full_lyrics import (_secondary,_bridge,_finish_clock,_encoded,_issues,
                             fix,scan)
    from full_evidence import Local,samples,session
    from local_review import inspect_rows
    from review_plan import mismatch
    from review import needs_listen
    cancel()
    plan=p['_referencePlan']
    duration=a['duration']
    guide=cues(a.get('lrc') or '')
    rows=cues(p['lrc'])
    initial=cues(p['sourceDraft'])
    out=dict(p,reviewWarnings=list(p.get('reviewWarnings') or []))
    changes=[]
    issues=[]
    windows=[]
    checked=[]
    contexts=secondary=adjusted=0
    overlap=p.get('noteOverlap') or []
    before,_=audit_pass.inspect(dict(p,noteOverlap=[]),a,t,initial,[])
    complete=False
    tx=[]
    try:
        x=samples(t['path'])
        if abs(len(x)/16000-duration)>.075:raise ValueError('音频时长不符')
        cl=session(home)
        local=Local(cl,x,cancel)
        primary=scan(cl,x,rows,cancel)
        windows=primary['windows']
        tx=primary['transcript']
        targets=mismatch(rows,primary,guide,a)|set(plan['estimated'])
        second,extra=_secondary(rows,primary,local,duration,{},{},targets)
        spec=dict(title=t['title'],duration=duration,noteOverlap=overlap)
        fixed,ck=fix(spec,rows,primary,second,extra,guide)
        bridges=_bridge(rows,ck,local,targets)
        if bridges:fixed,ck=fix(spec,rows,primary,second,extra,guide,bridges)
        candidate=_encoded(fixed,duration)
        if not same_words(p['lrc'],candidate):raise ValueError('校时改变了歌词内容')
        if not overlap:
            fixed,candidate,adjusted,events,flags,warnings=_finish_clock(
                fixed,tx,local,duration,cancel,t['path'])
            changes.extend(events)
            issues.extend(flags)
            out['reviewWarnings'].extend(warnings)
        verify(p,candidate)
        out['lrc']=candidate
        checked=ck
        contexts=len(local.store)
        secondary=len(second)
        complete=bool(windows and windows[0][0]==0 and windows[-1][1]==len(x)
                      and len(rows)==len(ck) and all(len(c)==len(r['words']) for c,r in zip(ck,rows)))
        out['fillStops']=audit_pass.stops(cues(candidate),x,tx) if not overlap else []
        issues.extend(e for e in _issues(ck,rows,False) if not e['kind'].startswith('本句发声依据不足'))
    except Exception as err:
        cancel()
        # A missing model or bad proposal must never restore the ASR-truncated draft.
        out['reviewWarnings'].append('逐字校时未完成，已保留完整原词及现有时间。'+type(err).__name__)
    cancel()
    final=cues(out['lrc'])
    verify(p,out['lrc'])
    coverage,flags=audit_pass.inspect(out,a,t,final,tx)
    issues.extend(flags)
    estimated=set(plan['estimated'])
    for j,row in enumerate(final):
        count=len(row['words'])
        votes=checked[j] if j<len(checked) else []
        good=sum(bool(h['usable']) and abs(h['heard']-w['start'])<=.19
                 for h,w in zip(votes,row['words']))
        if not complete or (j in estimated and good<max(1,.65*count)):
            issues.append(dict(kind='原词时间待校',start=row['start'],end=row['end'],words=count,
                          detail='已保留原词，按参考时间和邻句定位，请回听起唱与收尾。'))
    issues.extend(e for e in inspect_rows(final,overlap) if e['kind']!='整行均分，需听辨拖音' or
                  not any(v['kind']=='原词时间待校' and v['start']==e['start'] for v in issues))
    total=len(_flat(final))
    restored=max(0,total-plan['initial'])
    changed=sum(w['start']!=v['start'] for w,v in zip(_flat(rows),_flat(final)))
    out['fullLyrics']=dict(complete=complete,skipped=False,locked=False,seconds=duration,
        lines=len(final),words=total,aligned=sum(bool(w['votes']) for c in checked for w in c),
        editionAnchors=plan['near'],heardAnchors=plan['heard'],editionMap={},
        editionMatch=dict(plan['match'],restored=restored),backingLines=len(out['backing']),
        editionChanges=restored,inputWords=len(_flat(initial)),verifiedPrefix=False,autoEmbedded=False,
        windows=len(windows),changed=changed,added=max(0,len(final)-len(initial)),joins=0,
        issues=issues,changes=changes,secondPass=secondary,contexts=contexts,
        quickReview=dict(timingLines=len(estimated),missingSections=0,locked=False),
        initialCoverage=before,coverage=coverage,rejected=0,stops=len(out['fillStops']),
        sourceWindows=len(plan['match'].get('segments') or []),initialLines=len(initial),
        changedDraft=out['lrc']!=p['sourceDraft'])
    out['recovery']=dict(p.get('recovery') or {},fullPass=complete,originalText=True)
    refresh(out)
    out['fullLyrics']['status']='待回听' if needs_listen(out) else '已修订并复验'
    return out
