"""Proof the local edit. Verified pulses may aid weak phrases, never replace vocals."""
import re,copy,math
from pathlib import Path
from ctc_clock import cues
from replica import _stamp
from full_evidence import session,samples,scan,Local
from review_workers import ordered,probes
from full_retime import fix,gaps,normalized
from full_gaps import fill, auto_embedded, _parse, _anchors, _words
from second_pass import validate
from local_review import refine,inspect_rows,blank_sections
import audit_pass

def _encoded(rows,duration):
    out=[];last=0
    for r in rows:
        stamps=[round(w['start']*1000) for w in r['words']]+[round(r['end']*1000)]
        if (stamps[0]<last or stamps[-1]>duration*1000+.51 or
            any(t>=u for t,u in zip(stamps,stamps[1:]))):raise ValueError('逐字时间交叉')
        last=stamps[-1]
        out.append('['+_stamp(stamps[0])+']'+''.join('<'+_stamp(s)+'>'+w['text']
              for s,w in zip(stamps,r['words']))+'<'+_stamp(last)+'>')
    result='\n'.join(out)
    validate(result,duration)
    if len(cues(result))!=len(rows):raise ValueError('逐字时间格式无效')
    return result

def _baseline(p,a,t,cl,cancel,targets):
    # Keep proven V7 stereo/repeated-voice handling. Reuse its independent
    # measurements as secondary votes, never as a substitute for the full pass.
    if p.get('noteOverlap') or (p.get('recovery') or {}).get('wordTiming'):return {},{}
    from clock_scan import scan as extra_scan
    from follow import apply
    from second_look import probe
    from consensus import merge
    from apply_timing import update
    d=dict(lrc=p['lrc'],guide=p.get('guide') or a.get('lrc',''),duration=a['duration'])
    lines=cues(d['lrc'])
    cache=extra_scan(cl,t['path'],lines,skip=set(range(len(lines)))-targets)
    cancel()
    raw,rows,diag=apply(d,t['path'],cache,False)
    trials=probe(cl,t['path'],raw,diag,cache)
    fixed,diag,meta=merge(rows,diag,raw,cache,trials,a['duration'])
    update(p,(raw,fixed,diag,meta))
    return cache,trials

def _secondary(rows,primary,local,duration,prior,trials,targets):
    detail={};extended={}
    def measure(j):
        r=rows[j]
        key=str(j);w=r['words'];n=len(w);ts=[v['start'] for v in w]
        result=primary['rows'][key]
        steps=[u-v for v,u in zip(ts,ts[1:])]
        flat=n>=4 and max(steps)-min(steps)<.008
        suspect=(flat or len(result)!=n or any(not h or abs(t-h[0])>=.145 for t,h in zip(ts,result)))
        if not suspect:return
        rec=prior.get(key,{})
        views=[v for v in [rec.get('a'),rec.get('b'),*trials.get(key,[])] if v and len(v)==n]
        if not views:
            other=local(r,1.035,1.31)
            if len(other)==n:views.append(other)
        # Two independent views suffice for well-supported displacements.
        # Keep the third vote for conflicts, large moves and uncertain words.
        if len(views)==1 and (not result or any(
                (not s or not z or abs(z[0]-s[0])>.15 or max(z[2],s[2])>6
                 or abs(u['start']-s[0])>.65)
                and (not z or abs(u['start']-z[0])>=.145 or s and abs(u['start']-s[0])>=.16)
                for s,z,u in zip(views[0],result,w))):
            other=local(r,.944,1.12)
            if len(other)==n:views.append(other)
        extra=None
        limit=rows[j+1]['start'] if j+1<len(rows) else duration
        # A reference can end before the last two words are actually sung.
        # Re-open the boundary but never take the next phrase as a new ending.
        if (limit>r['end']+.45 and (j+1==len(rows) or any(
               s and s[-1] and s[-1][0]>=r['end']-.18 for s in [result,*views]))):
            stretched=dict(r,end=min(limit-.29,r['end']+2.1))
            more=[local(stretched,speed,lead) for speed,lead in [(1.,1.33),(.938,1.71)]]
            if j+1==len(rows) and any(v and v[-1] and abs(v[-1][0]-ts[-1])>.35 for v in more):
                more.extend(local(stretched,speed,lead) for speed,lead in [(1.011,1.67),(.979,1.57)])
            extra=[v for v in more if len(v)==n]
        return key,views,extra
    # Read only the original rows. Commit measurements in lyric order.
    for result in ordered(measure,(j for j in range(len(rows)) if j in targets)):
        if result is None:continue
        key,views,extra=result
        detail[key]=views
        if extra is not None:extended[key]=extra
    return detail,extended

def _bridge(rows,checks,local,targets):
    """Join phrases straddling a cut before judging their conflicting words."""
    plan=[];out={}
    for j,ck in enumerate(checks):
        if j not in targets or not any(e.get('flag') and abs(e['old']-e['heard'])>=.25 for e in ck):continue
        if (plan and j-plan[-1][-1]<3 and
            sum(len(rows[h]['words']) for h in range(plan[-1][0],j+1))<25):plan[-1].append(j)
        else:plan.append([j])
    for ids in plan:
        s,e=ids[0],ids[-1]
        left=rows[s-1]['words'][-4:] if s and rows[s]['start']-rows[s-1]['end']<1.2 else []
        right=rows[e+1]['words'][:4] if e+1<len(rows) and rows[e+1]['start']-rows[e]['end']<1.2 else []
        words=left+[w for j in range(s,e+1) for w in rows[j]['words']]+right
        if len(words)>48:continue
        line=dict(start=words[0]['start'],end=max(rows[e]['end'],words[-1]['start']+.6),words=words)
        if line['end']-line['start']>24:continue
        for v in probes(local,line,[(1.,1.04),(.91,1.53)]):
            if not v or len(v)!=len(words):continue
            k=len(left)
            for j in range(s,e+1):
                n=len(rows[j]['words'])
                if j in ids:out.setdefault(str(j),[]).append(v[k:k+n])
                k+=n
    return out

def _connect(rows):
    out=[];changes=[]
    for r in rows:
        prev=out[-1] if out else None
        if (prev and 0<r['start']-prev['words'][-1]['start']<.081 and
            len(prev['words'])+len(r['words'])<=20 and
            sum(len(w['text']) for w in prev['words']+r['words'])<=27):
            changes.append(round(r['start'],3))
            w=prev['words'][-1]
            if re.search('[a-zA-Z가-힣]$',w['text'].rstrip()):w['text']=w['text'].rstrip()+' '
            prev['words'].extend(r['words']);prev['end']=r['end']
        else:out.append(r)
    return out,changes

def _issues(checks,rows,locked):
    output=[]
    for j,(ck,r) in enumerate(zip(checks,rows)):
        shaky=[v for v in ck if v.get('flag') or (locked and v.get('action'))]
        weak=sum(not v['usable'] for v in ck)
        if len(ck)>=4 and weak>=len(ck)*.8:
            output.append(dict(kind='本句发声依据不足，需核对版本',start=r['start'],end=r['end']))
        elif shaky:
            kind='本地时间保留，发声位置有分歧' if locked else shaky[0]['flag']
            output.append(dict(kind=kind,start=shaky[0]['old'],end=shaky[-1]['old'],words=len(shaky)))
    return output

def _tail_edit(cl,x,local,rows,t,a,cancel):
    """A longer tag may cover an intact opening. Never infer this from
    duration alone. Reject the entire proposal at a splice or a weak phrase."""
    duration=a['duration']
    src=_parse(a['embedded'],t['title'])
    if not src or src[-1]['start']<duration+8 or not 40<=duration<=600:return
    # Ignore an initial file title. A lyric at zero must not be discarded.
    if src[0]['start']<.5:
        if ' - ' not in src[0]['text'] or rows[0]['start']<1:return
        src=src[1:]
    keep=[r for r in src if r['start']<duration]
    if (not 10<=len(keep)<=150 or keep[-1]['end']>duration+.06
            or any(not 3<=len(r['words'])<=22 or r['end']-r['start']>12 for r in keep)):
        return
    hits,_=_anchors(keep,rows)
    close={j for j,u,v in hits if abs(u-v)<=.85}
    if (len(close)<max(8,.7*len(hits)) or len({keep[j]['text'] for j in close})<6
            or len({int(keep[j]['start']*3/duration) for j in close})!=3):return
    from difflib import SequenceMatcher
    old=[s for r in rows for s in _words(r)]
    new=[s for r in keep for s in _words(r)]
    if len(new)<=len(old) or len(new)>2*len(old) or not all(new):return
    common=sum(z.size for z in SequenceMatcher(None,old,new,autojunk=False).get_matching_blocks())
    if common<.94*len(old):return
    primary=scan(cl,x,keep,cancel)
    proposed=[];support=0;views={}
    for j,r in enumerate(keep):
        v=primary['rows'][str(j)]
        n=len(r['words'])
        if len(v)!=n or not all(v):return
        times=[z[0] for z in v]
        fair=sum(p>=-8 and rank<=8 for _,p,rank in v)
        support+=fair
        if (fair<.40*n or sum(p>=-5.6 and rank<=2 for _,p,rank in v)<2
                or abs(times[0]-r['start'])>.8 or times[-1]>r['end']+.15
                or times[-1]+.13>duration or times[0]<0
                or any(not .055<=b-a<=1.95 for a,b in zip(times,times[1:]))):return
        # Newly recovered or displaced phrases need independent local timing.
        if j not in close:
            other=local(r,.944,1.12)
            if (len(other)!=n or not all(other)
                    or sum(p>=-8 and rank<=8 for _,p,rank in other)<max(2,.25*n)
                    or sum(abs(z[0]-s)<=.20 for z,s in zip(other,times))<.75*n
                    or abs(other[0][0]-times[0])>.25):return
            views[str(j)]={'a':other}
        if proposed:
            prev=proposed[-1]
            if prev['words'][-1]['start']+.12>times[0]:return
            prev['end']=min(prev['end'],times[0])
        proposed.append(dict(start=times[0],end=min(duration,max(times[-1]+.35,r['end'])),
                     words=[dict(text=w['text'],start=s) for w,s in zip(r['words'],times)]))
    if support<.70*len(new):return
    _encoded(proposed,duration)
    return proposed,primary,views

def _wrap(rows):
    # Preserve measured timings at display breaks.
    output=[]
    for r in rows:
        w=r['words']
        width=sum(1 if ord(c)>255 else .46 for u in w for c in u['text'])
        n=min(len(w),max(1,math.ceil(width/16)))
        for i in range(n):
            lo,hi=round(i*len(w)/n),round((i+1)*len(w)/n)
            if (lo and re.search(r"\s['’]$",w[lo-1]['text'])
                    and re.match('[a-zA-Z]',w[lo]['text'])):
                w[lo]['text']=w[lo-1]['text'][-1]+w[lo]['text']
                w[lo-1]['text']=w[lo-1]['text'][:-1]
            output.append(dict(start=w[lo]['start'],words=w[lo:hi],
                         end=w[hi]['start'] if hi<len(w) else r['end']))
    return output

def _finish_clock(filled,transcript,local,duration,cancel,path):
    """Validated post-repair timing. Only commit proposals on their own line."""
    issues=[];additions=[];warnings=[]
    changed=0
    text=_encoded(filled,duration)
    from repeat_clock import repair as repeat_timing
    from phrase_clock import retime
    for method in ('发声起止','复唱乐句','局部人声','句尾复核','复唱起句'):
        cancel()
        try:
            if method=='发声起止':
                proposal,events,flags=retime(filled,transcript,local,duration,cancel)
                issues.extend(flags)
            elif method=='复唱乐句':
                proposal,events,_=repeat_timing(filled,path,cancel)
            elif method=='句尾复核':
                from sentence_tail import retime as tail_clock
                proposal,events,_=tail_clock(filled,transcript,local,duration,cancel)
            elif method=='复唱起句':
                from chorus_bridge import retime as chorus_clock
                proposal,events,_=chorus_clock(filled,transcript,local,duration,cancel)
            else:
                from onset_clock import refine_onsets
                proposal,events,flags=refine_onsets(filled,transcript,local,duration,cancel,path)
                issues.extend(flags)
            if not events:continue
            if ([[w['text'] for w in row['words']] for row in proposal]!=
                    [[w['text'] for w in row['words']] for row in filled]):
                raise ValueError('校时不可修改文字')
            # A sound already confirmed by exact words must never be
            # shifted a second time solely by a similar backing track.
            good=[];accepted=[]
            for row,candidate in zip(filled,proposal):
                delta=[(w,v) for w,v in zip(row['words'],candidate['words'])
                       if round(w['start']*1000)!=round(v['start']*1000)]
                conflict=method=='复唱乐句' and any(
                    abs(w['start']-u)<.115 and q>=.73 and normalized(w['text'])==normalized(tok)
                    for w,_ in delta for u,tok,q in transcript)
                if conflict:
                    issues.append(dict(kind='句界起唱待辨',start=row['start'],end=row['end'],words=len(row['words']),
                                       detail='复唱声谱与本段发声不同，沿用本段字词时间。'))
                elif delta or round(row['end']*1000)!=round(candidate['end']*1000):
                    points=[min(w['start'],v['start']) for w,v in delta]
                    if not points:points=[row['words'][-1]['start'],row['end']]
                    chosen=[e for e in events if any(e['start']-.002<=x<=e['end']+.002 for x in points)]
                    if not chosen:raise ValueError('缺少校时记录')
                    accepted.extend(e for e in chosen if e not in accepted)
                good.append(row if conflict else candidate)
            value=_encoded(good,duration)
            changed+=sum(e['words'] for e in accepted)
            filled,text=good,value
            additions.extend(accepted)
        except Exception as err:
            cancel()
            warnings.append(method+'核查未完成，已保留此前结果。'+type(err).__name__)
    return filled,text,changed,additions,issues,warnings


def review(pick,a,t,home,cancel=lambda:None):
    """Check every line and the spaces between lines. Publish only a validated result."""
    p=copy.deepcopy(pick);raw=p.get('lrc') or ''
    cancel()
    if p.get('mode')=='beats' or not raw:
        summary,flags=audit_pass.inspect(p,a,t,[],[])
        p['fullLyrics']=dict(complete=False,skipped=True,issues=flags,words=0,lines=0,
                status='原词待定位' if (p.get('sourceComparison') or {}).get('pending') else '未配词',coverage=summary)
        return p
    duration=a['duration'];automatic=auto_embedded(p,a,t)
    locked=bool(t.get('sidecar') or ((p.get('mode')=='local' or a.get('embedded')) and not automatic))
    validate(raw,duration)
    if len(cues(raw))!=len(raw.splitlines()):raise ValueError('原歌词缺少逐字时间')
    from review_plan import mismatch,missing,Targets,timing_regions,locked_scan
    cl=None if locked else session(home)
    prior={};trials={}
    x=samples(t['path'])
    if abs(len(x)/16000-duration)>.075:raise ValueError('音频时长不符')
    guide=cues(p.get('guide') or a.get('lrc',''))
    draft=cues(raw)
    from source_priority import preserves, outside
    source_windows=p.get('sourceWindows') or []
    # Inherited lines must never count as independent evidence of a match.
    evidence=cues(p['sourceDraft']) if source_windows else draft
    primary=locked_scan(x,draft) if locked else None
    targets=set()
    cancel()
    plan=None
    if not locked and not automatic and not source_windows:
        from edition_sections import edition
        try:plan=edition(p,a,t)
        except (ValueError,KeyError,TypeError,IndexError):
            p.setdefault('reviewWarnings',[]).append('版本分段检查未完成，已保留原匹配。')
    if not locked and not automatic and not p.get('noteOverlap'):
        primary=scan(cl,x,draft,cancel)
        targets=mismatch(draft,primary,guide,a)
        try:
            if targets and not source_windows:prior,trials=_baseline(p,a,t,cl,cancel,targets)
        except (ValueError,RuntimeError,IndexError,AssertionError,KeyError,TypeError) as err:
            p=copy.deepcopy(pick)
            p.setdefault('reviewWarnings',[]).append('重复声部核对未应用。'+type(err).__name__)
    cancel()
    if not locked:
        if plan:p['_editionPlan']=plan
        from edition_pass import prepare
        try:prepare(p,a,t,copy.deepcopy(evidence))
        except Exception as err:
            cancel()
            p.setdefault('reviewWarnings',[]).append('扩展版本核查未应用。'+type(err).__name__)
        plan=p.get('_editionPlan')
    rows=cues(p['lrc'])
    d=dict(title=t['title'],duration=duration,noteOverlap=p.get('noteOverlap') or [])
    serial=copy.deepcopy(rows) if d['noteOverlap'] else None
    for entry in d['noteOverlap']:
        ix=entry['line']
        if ix<=0 or ix>=len(rows) or len(entry['times'])!=len(rows[ix]['words']):raise ValueError('叠唱索引不符')
        # The projection brings in the next voice earlier than serial LRC.
        # Measure that voice at the time the note actually appears on screen.
        stamps=list(entry['times'])+[rows[ix]['end']]
        if stamps[0]<0 or any(u>=v for u,v in zip(stamps,stamps[1:])):raise ValueError('叠唱时间不符')
        rows[ix]['start']=stamps[0]
        for w,s in zip(rows[ix]['words'],stamps):w['start']=s
    local=Local(cl,x,cancel)
    rebuilt=_tail_edit(cl,x,local,rows,t,a,cancel) if automatic else None
    if rebuilt:
        rows,primary,prior=rebuilt
    elif primary is None:
        primary=scan(cl,x,rows,cancel)
    if not locked:targets.update(mismatch(rows,primary,guide,a))
    # Freeze both the original screen and audio evidence before proposing edits.
    before_stats,alerts=audit_pass.inspect(dict(pick,_layouts=p.get('_layouts',[])),
                                                a,t,evidence,primary['transcript'])
    holes=[] if locked else missing(p,a,t,draft,guide,primary,alerts)
    holes=outside(holes,source_windows+[(e['start'],e['end']) for e in p.get('sourcePending') or []])
    words_local=Targets(local,holes)
    rejected=[]
    def decline(changes,label):
        for event in changes:
            rejected.append(dict(kind='保留原段',start=event['start'],end=event.get('end',event['start']),
                       detail=label+'可能盖掉已听清的原词或挤短邻字，已取消这组改动。'))
    def approve(old,new,side,label,changes):
        if audit_pass.protected(old,new,primary['transcript'],side):return True
        decline(changes,label)
        return False
    second,extra=_secondary(rows,primary,local,duration,prior,trials,targets)
    fixed,ck=fix(d,rows,primary,second,extra,guide)
    bridges=_bridge(rows,ck,local,targets)
    if bridges:fixed,ck=fix(d,rows,primary,second,extra,guide,bridges)
    cancel()
    original=rows if rebuilt else cues(raw)
    if len(original)!=len(fixed):raise ValueError('原始行数不符')
    issues=[] if locked else _issues(ck,rows,locked)
    if locked:fixed=rows
    if serial:
        for entry in d['noteOverlap']:
            j=entry['line']
            fixed[j]=serial[j]
    if not locked and any(round(r['end']*1000)>round(s['words'][0]['start']*1000)
                          for r,s in zip(fixed,fixed[1:])):
        from boundary_patch import resolve_serial
        fixed,repairs=resolve_serial(original,fixed,duration)
        issues.extend(repairs)
    changed=sum(round(w['start']*1000)!=round(q['start']*1000)
                for r,b in zip(original,fixed) for w,q in zip(r['words'],b['words']))
    # Keep the serial LRC compatible with players without overlapping voices.
    # The separate overlay is the actual word timeline used by projection.
    for z in d['noteOverlap']:
        issues.append(dict(kind='叠唱分声部显示',start=z['times'][0],end=z['until']))
    additions=list(p.get('sourceChanges') or []);joins=[]
    if not locked:
        if rebuilt:
            filled,notes=_wrap(fixed),[]
        else:
            from phrase_check import repair
            from reprise import restore
            from gap_recovery import recover
            from sparse_sections import restore as restore_sparse
            from edition_sections import complete_sections
            if plan:p['_editionPlan']=plan
            filled,notes=fixed,[]
            steps=[(fill,'逐行补词'),(repair,'句间对词'),(restore,'重复唱段'),
                   (recover,'局部缺词核查'),(restore_sparse,'稀疏唱段核查')]
            if p.get('_repeatWitness'):
                # A validated complete chorus takes precedence over isolated
                # fragments, which would hide the original two-sided gap.
                from chorus_bridge import restore as whole_chorus
                steps.append((whole_chorus,'剪辑版完整复唱'))
            for fn,label in steps+[(complete_sections,'同版唱段核查')]:
                if d['noteOverlap'] or not holes:break
                cancel()
                try:
                    proposal,added,flags=fn(p,a,t,copy.deepcopy(filled),words_local,primary['transcript'])
                    if added:
                        proposal,added,refused=audit_pass.separate(filled,proposal,added,primary['transcript'],
                                                                  p.get('backing') or [])
                        decline(refused,label)
                        if added and not preserves(p,draft,proposal):
                            decline(added,label)
                            continue
                        if added:
                            _encoded(proposal,duration)
                            filled=proposal
                            additions.extend(added)
                    notes.extend(flags)
                except Exception as err:
                    cancel()
                    p.setdefault('reviewWarnings',[]).append(label+'核查未完成，保留此前结果。'+type(err).__name__)
            p.pop('_editionPlan',None)
        # Corrections below reuse the frozen pre-repair evidence, not the
        # new words, to decide which occurrence is in this recording.
        from edition_pass import complete,safe_overlay
        from section_echo import restore as verify_repeat
        from repeated_edges import repair as check_edges
        from alternate_verse import restore as use_verse
        from linked_verses import restore as verify_blocks
        from section_proof import restore as verify_section
        from round_answers import restore as check_answers,chants
        from chorus_bridge import restore as bridge_chorus,restore_middle
        from group_lines import restore as grouped
        from missing_phrases import restore as recover_missing
        from closing_lines import restore as close_song
        from backing_parts import recover as recover_voices
        from voice_choice import restore as check_parts
        from phrase_head import restore as check_head
        from short_refrain import restore as check_short
        from response_echo import restore as check_response
        from source_check import restore as check_source
        from retained import recover_words
        confirmed_calls=[]
        for operation,label in [(complete,'分段核词'),(use_verse,'分段版本核对'),
                                (verify_blocks,'连续唱段'),(verify_section,'漏段复核'),(check_edges,'复唱首尾核词'),
                                (verify_repeat,'同曲复现'),(bridge_chorus,'跨行复唱'),
                                (grouped,'连句核词'),(recover_missing,'同版补句'),
                                (check_answers,'复唱应答'),(close_song,'末段补词'),
                                (recover_voices,'空白唱段核词'),(check_parts,'主副声部复核'),
                                (check_head,'快唱句首复核'),(restore_middle,'中间复唱复核'),
                                (check_short,'短句复唱复核'),(chants,'连续口号核词'),
                                (check_response,'复唱短应答'),(check_source,'原词逐句反查'),
                                (recover_words,'保留唱段核词')]:
            cancel()
            if not holes:break
            if not p.get('_layouts') and operation in (complete,recover_voices):continue
            try:
                extra_args=(confirmed_calls,) if operation is chants else ()
                result=operation(p,a,t,copy.deepcopy(filled),words_local,primary['transcript'],*extra_args)
                proposal,added,flags=result[:3]
                extra=result[3] if len(result)>3 else []
                if added and not extra:
                    proposal,added,refused=audit_pass.separate(filled,proposal,added,primary['transcript'],
                                                              p.get('backing') or [])
                    decline(refused,label)
                if added or extra:
                    if not preserves(p,draft,proposal):
                        decline(added,label)
                        continue
                    _encoded(proposal,duration)
                    overlays=safe_overlay(filled,proposal,d['noteOverlap'])
                    if extra:
                        extra=sorted(list(p.get('backing')or[])+extra,key=lambda z:z['start'])
                        last=0.
                        for item in extra:
                            if not (last<=item['start']<item['end']<=duration+.001 and
                                    0<len(item['text'].strip())<=160):raise ValueError('声部时间不符')
                            last=item['end']
                    if extra and not approve(filled,proposal,extra,label,added):
                        notes.extend(flags)
                        continue
                    if overlays:d['noteOverlap']=p['noteOverlap']=overlays
                    if extra:p['backing']=extra
                    if operation is complete:
                        confirmed_calls=[r for r in proposal if any(
                            z.get('kind')=='分段核词' and z.get('addedRows')==1 and
                            abs(z['start']-r['start'])<.001 and z['words']==len(r['words'])
                            for z in added)]
                    filled=proposal;additions.extend(added)
                notes.extend(flags)
            except Exception as err:
                cancel()
                p.setdefault('reviewWarnings',[]).append(label+'未应用。'+type(err).__name__)
        preliminary=notes
        if not d['noteOverlap'] and not source_windows:filled,joins=_connect(filled)
        text=_encoded(filled,duration)
        if not d['noteOverlap'] and not rebuilt and guide and a.get('source')=='asr' and not source_windows:
            try:
                proposal,notes=refine(filled,primary['transcript'],guide)
                if notes and approve(filled,proposal,p.get('backing') or [],'局部校时',notes):
                    text=_encoded(proposal,duration)
                    filled=proposal
                    changed+=sum(z['words'] for z in notes if z['kind']=='连续字局部校时')
                    additions.extend(notes)
            except (ValueError,TypeError,IndexError,KeyError):
                issues.append(dict(kind='局部校时未采用',start=0,end=0))
        # The last timing pass sees the words that will actually be shown,
        # including words recovered since the first acoustic pass.
        if not d['noteOverlap'] and not rebuilt and (targets or holes or additions):
            clock_local=Targets(local,timing_regions(rows,targets,holes,duration))
            filled,text,counted,applied,pending,failures=_finish_clock(
                filled,primary['transcript'],clock_local,duration,cancel,t['path'])
            changed+=counted
            additions.extend(applied);issues.extend(pending)
            if failures:p.setdefault('reviewWarnings',[]).extend(failures)
            # Earlier proposals may have collided with an uncorrected tail.
            # Check the settled projection, retaining the original edition
            # anchors and cached local measurements for every new word.
            if p.get('_layouts') and not (p.get('stats') or {}).get('partial'):
                from source_check import summarize,restore_between
                from echo_tail import restore as hear_side
                for operation in (check_source,restore_between,check_response,hear_side):
                    cancel()
                    try:
                        _,unshown=summarize(pick,p,a,t,draft,filled,additions)
                        if not unshown:break
                        ctx=dict(p,fullLyrics=dict(issues=unshown))
                        pending_local=Targets(local,[(e['start']-.85,e['end']+.85) for e in unshown])
                        candidate,edits,_=operation(ctx,a,t,copy.deepcopy(filled),pending_local,primary['transcript'])
                        if not edits:continue
                        candidate,edits,refused=audit_pass.separate(filled,candidate,edits,primary['transcript'],
                                                                    p.get('backing') or [])
                        decline(refused,'最终逐句核词')
                        if not edits or not preserves(p,draft,candidate):continue
                        value=_encoded(candidate,duration)
                        filled,text=candidate,value
                        additions.extend(edits)
                    except Exception as err:
                        cancel()
                        p.setdefault('reviewWarnings',[]).append('最终逐句核词未完成，已保留此前歌词。'+type(err).__name__)
        if automatic and not d['noteOverlap']:
            from recordings import inserts
            spoken=inserts(t,a,filled+(p.get('backing') or []))
            if spoken:
                filled=sorted(filled+spoken,key=lambda r:r['start'])
                text=_encoded(filled,duration)
                additions.extend(dict(kind='同录音短句',start=r['start'],end=r['end'],words=len(r['words']),
                                      detail='补入同一录音中已听辨、未显示的短句。') for r in spoken)
        if source_windows and not preserves(p,draft,filled):
            # Retain the validated source even if a late repair changes a
            # protected row or moves it into a different occurrence.
            filled,text=copy.deepcopy(draft),raw
            p['backing']=pick.get('backing',[])
            d['noteOverlap']=p['noteOverlap']=pick.get('noteOverlap',[])
            additions=list(p.get('sourceChanges') or [])
            changed=0
            p.setdefault('reviewWarnings',[]).append('后续校时与原曲位置冲突，保留原词和初始时间。')
        p.update(lrc=text,lines=len(filled))
        if p.get('stats'):p['stats']['lines']=len(filled)
        fixed=filled
    cancel()
    # Re-read the serialized result. Check all final words (including new ones),
    # backing parts, the leading and trailing silence and every interior gap.
    final=cues(p['lrc'])
    if len(final)!=len(fixed) or (locked and (p['lrc']!=raw or
            p.get('noteOverlap')!=pick.get('noteOverlap') or p.get('backing')!=pick.get('backing'))):
        raise ValueError('成品与核查稿不一致')
    after_stats,after_flags=audit_pass.inspect(p,a,t,final,primary['transcript'])
    issues.extend(rejected)
    issues.extend(inspect_rows(final,d['noteOverlap']))
    if not locked and not d['noteOverlap']:
        p['fillStops']=audit_pass.stops(final,x,primary['transcript'])
        for z in p['fillStops']:
            additions.append(dict(kind='换气停色',start=z['start'],end=z['end'],words=1,
                                 detail='混音持续趋静，提前停止填色，保留下一字原起唱。'))
    screen=[dict(start=r['start'],end=r['end']) for r in final]
    for z in d['noteOverlap']:screen[z['line']]['start']=z['times'][0]
    screen.extend(dict(start=v['start'],end=v['end']) for v in p.get('backing') or [])
    screen.sort(key=lambda r:r['start'])
    for lo,hi,_,_ in gaps(primary,screen,guide,duration):
        if t.get('groupDance'):
            nearby=[r for r in guide if any(lo<=w['start']<=hi for w in r['words'])]
            issues.extend(blank_sections(nearby,True))
        else:
            issues.append(dict(kind='无歌词区间有听写线索',start=lo,end=hi))
    try:
        from coverage_check import inspect
        issues.extend(inspect(p,a,t,fixed,guide,primary['transcript'],locked,issues))
    except Exception as err:
        cancel()
        p.setdefault('reviewWarnings',[]).append('缺段复核未完成。'+type(err).__name__)
    if locked and (t.get('identity') or {}).get('edited'):
        for prev,nxt in zip(fixed,fixed[1:]):
            if nxt['start']-prev['end']>=15:
                issues.append(dict(kind='剪辑版较长空白，已保留本地歌词',start=prev['end'],end=nxt['start']))
    from coverage_check import reconcile
    issues=reconcile(issues,after_flags,[] if locked else preliminary,final,p,additions)
    source_audit={}
    if not locked:
        try:
            from source_check import summarize
            source_audit,remaining=summarize(pick,p,a,t,draft,final,additions)
            # Prefer one source-specific listening target to another generic
            # alert for the same blank. Keep other vocal/version conflicts.
            if remaining:
                from source_check import prioritize
                issues=prioritize(issues,remaining)
        except Exception as err:
            cancel()
            p.setdefault('reviewWarnings',[]).append('原词投屏对照未完成。'+type(err).__name__)
    issues.extend(p.get('sourcePending') or [])
    for e in issues:
        for key in ('start','end'):
            if key in e:e[key]=round(float(e[key]),3)
    issues.sort(key=lambda e:e['start'])
    windows=primary['windows'];count=sum(len(r['words']) for r in rows)
    if (not windows or windows[0][0]!=0 or windows[-1][1]!=len(x) or
        any(u[1]!=v[0] for u,v in zip(windows,windows[1:])) or
        any(len(r['words'])!=len(z) for r,z in zip(rows,ck)) or len(ck)!=len(rows)):
        raise ValueError('整曲核查未覆盖全部时间或字词')
    before=sum(len(r['words']) for r in evidence)
    total=sum(len(r['words']) for r in fixed)
    detail_clock=plan[1] if plan else []
    details=dict(complete=True,skipped=False,locked=locked,seconds=round(len(x)/16000,4),
        lines=len(fixed),words=total,aligned=min(total,sum(bool(w['votes']) for c in ck for w in c)),
        editionAnchors=len(detail_clock),heardAnchors=len(plan[2]) if plan else 0,
        editionMap=p.get('_coverageStats',{}),sourceAudit=source_audit,backingLines=len(p.get('backing',[])),
        editionChanges=sum(z.get('words',0) for z in additions if z['kind'] in
                         ('复唱变词','补全断句','补回唱段','原词补行','补回前半句','原词补字','分段核词','补回应答',
                          '同曲复现','同曲应答','复唱首尾','轮次应答','整段补词','连续唱段',
                          '跨行复唱','连句核词','同版补句','末段补词','声部校正','声部补句','补回中间复唱','短句复唱','连续口号',
                          '原词复核补词','复唱短应答')),
        inputWords=before,verifiedPrefix=bool(rebuilt),autoEmbedded=automatic,
        windows=len(windows),changed=changed,added=sum(v.get('addedRows',int(v['kind'] in ('补回前半句','原词补行'))) for v in additions),
        joins=len(joins)+sum(v['kind']=='合并重叠片段' for v in additions),issues=issues,
        changes=additions,secondPass=len(second),contexts=len(local.store),
        quickReview=dict(timingLines=len(targets),missingSections=len(holes),locked=locked))
    # Keep completion (the checks ran) separate from unresolved evidence.
    details.update(initialCoverage=before_stats,coverage=after_stats,
                   rejected=len(rejected),stops=len(p.get('fillStops') or []),
                   sourceWindows=len(source_windows),initialLines=len(evidence),changedDraft=pick.get('sourceDraft',raw)!=p['lrc'] or
                   bool(p.get('fillStops')) or pick.get('backing')!=p.get('backing')
                   or pick.get('noteOverlap')!=p.get('noteOverlap'))
    from retained import summary
    details['editionMatch']=summary(p,a,t,additions,locked,automatic)
    p['fullLyrics']=details
    p['recovery']=dict(p.get('recovery') or {},fullPass=True)
    return p

