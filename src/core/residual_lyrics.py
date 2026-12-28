"""Resolve residual content alerts using existing candidates and local vocal windows."""
from bisect import bisect_right
from copy import deepcopy
from difflib import SequenceMatcher

import audit_pass
from ctc_clock import cues
from full_evidence import Local, samples, session
from full_lyrics import _encoded
from gap_recovery import _regional, _token, _views
from phrase_check import _source


def _lookup(task, a, pick, cancel):
    """One metadata-only query not used for this title in round one."""
    import online
    from resolver import _lr_records, _ready
    info = task.get('identity') or {}
    who = info.get('singer')
    # retry_unmatched already searched the primary name for unpaired songs.
    if (not online.status().get('enabled') or not who or not info.get('script')
            or not info.get('title') or not _ready(info)):
        return []
    title = next((v for v in info.get('alternates', []) if v and v!=info['title']), None)
    if not title and pick['mode']=='beats':
        return []
    title = title or info['title']
    cancel()
    before = online.status()['requests']
    try:
        found = online.recheck(title,who,a['duration'],info['script'],cancel)
    except (OSError, ValueError):
        return []
    finally:
        task['_thirdNet'] += online.status()['requests']-before
    if found:
        from identity import rank
        task.setdefault('channels',[]).append('第三轮版本补查')
        return rank(dict(info,title=title),_lr_records(found),a['duration'])
    return []


def _version(task, a, pick, home, cache, cancel, offline):
    from matching import Matcher, release_id
    from resolver import _bind_references
    from full_review import lyrics
    if a.get('source')!='asr' or not a.get('lrc') or a.get('embedded'):
        return pick
    old = pick.get('stats') or {}
    rows = [r for r in pick.get('_residualCandidates',[]) if r.get('titleMatch')
            and not r.get('artistConflict')]
    audio = a
    if rows and (pick['mode']=='beats' or old.get('partial')) and not a.get('gapListenV1'):
        from gap_listen import listen_gaps
        from audio_engine import combine_vocals
        lang = {'han':'zh','latin':'en','ko':'ko','ja':'ja'}.get(
            (task.get('identity') or {}).get('script'),'auto')
        cancel()
        heard = listen_gaps(task['path'],lang,a['lrc'],a['duration'])
        if heard:
            audio = dict(a,lrc=combine_vocals(a['lrc'],heard))

    def candidate(source):
        if not source:
            return None
        cancel()
        chosen = Matcher().pick(task,audio,source)
        stats = chosen.get('stats') or {}
        record = chosen.get('record') or {}
        if (chosen.get('mode')!='online' or not stats.get('pass') or stats.get('partial')
                or not record.get('titleMatch') or record.get('artistConflict')
                or stats.get('parts')!=3 or not _bind_references(chosen,source)):
            return None
        if pick.get('lrc') and (
                stats.get('matched',0)<old.get('matched',0)
                or stats.get('score',0)<old.get('score',0)-.04
                or (release_id(record)==release_id(pick.get('record') or {}) and audio is a)):
            return None
        return chosen

    chosen = candidate(rows)
    if not chosen and not offline:
        chosen = candidate(_lookup(task,a,pick,cancel))
    if not chosen:
        return pick
    # Only a better accepted release merits full word-level verification.
    revised,_ = lyrics(chosen,audio,task,home,cache,cancel)
    result = revised['fullLyrics']
    before = (pick['fullLyrics'].get('coverage') or {}).get('matched',0)
    if (not result.get('complete') or not revised.get('lrc') or revised.get('reviewWarnings')
            or (result.get('coverage') or {}).get('matched',0)<before):
        return pick
    from review import needs_listen
    result['status'] = '待回听' if needs_listen(revised) else '第三轮版本已复核'
    return revised


def _words(row):
    return tuple(_token(w['text']) for w in row['words'])


def _line(local, vocabulary, before, lo, hi, issue):
    """Find the phrase in a fresh, unprompted local reading, then measure it twice."""
    words = before['words'] if before else next(iter(vocabulary.values()))
    heard = [(u,s,q) for u,s,q in _regional(local,lo,hi,words)
             if lo<=u<hi and q>=.45]
    keys = [s for u,s,q in heard]
    if len(keys)<2:
        return
    old = _words(before) if before else ()
    # Never use the transcript as a source of text. A line must come from
    # this edition or from an earlier verified occurrence in this recording.
    ranked = []
    for text in vocabulary:
        if text==old or not set(text).intersection(keys):
            continue
        blocks = SequenceMatcher(None,text,keys,autojunk=False).get_matching_blocks()
        matches = {i+k:j+k for i,j,n in blocks for k in range(n)}
        if len(matches)<max(2,.75*len(text)) or 0 not in matches or len(text)-1 not in matches:
            continue
        if old:
            # Do not replace a complete line with a shorter substring.
            delta = SequenceMatcher(None,old,text,autojunk=False).get_opcodes()
            if any(op=='delete' or any(j not in matches for j in range(u,v))
                   for op,_,_,u,v in delta if op!='equal'):
                continue
            if not any(op=='equal' for op,*_ in delta):
                continue
        direct = {i:(heard[j][0],heard[j][2]) for i,j in matches.items()}
        if direct[0][0]>issue.get('end',issue['start'])+.35 or direct[len(text)-1][0]<issue['start']-.35:
            continue
        ranked.append(((len(matches),len(matches)/len(text)),text,direct))
    if not ranked:
        return
    ranked.sort(key=lambda v:v[0], reverse=True)
    score,text,direct = ranked[0]
    if len(ranked)>1 and ranked[1][0]==score:
        return
    choice = vocabulary[text]
    times = _views(local,choice,direct,None,None,hi)
    if not times:
        return
    if before:
        # Keep precisely the accepted timings for unchanged words.
        for i,j,n in SequenceMatcher(None,old,text,autojunk=False).get_matching_blocks():
            for k in range(n):
                times[j+k] = before['words'][i+k]['start']
    if times[0]<lo or times[-1]+.06>hi or any(y-x<.0599 for x,y in zip(times,times[1:])):
        return
    end = before['end'] if before else min(hi,times[-1]+.55)
    row = dict(start=times[0],end=round(end,3),
               words=[dict(text=w['text'],start=s) for w,s in zip(choice,times)])
    if before and not audit_pass.protected([before],[row],heard):
        return
    return row,heard


def _repair(task,a,pick,issues,home,cancel,protected):
    rows = cues(pick.get('lrc') or '')
    lines = (pick.get('lrc') or '').splitlines()
    if not rows or len(rows)!=len(lines) or not issues:
        return pick
    # Freeze the reference pool. A third-pass insertion must not serve as
    # the reference for a later insertion or alter a different occurrence.
    record = pick.get('record') or {}
    source = []
    if not record.get('artistConflict') and record.get('titleMatch') is not False:
        source = _source(pick.get('fullReference') or a.get('embedded'),
                         pick.get('plainReference'),task.get('title',''))
    vocabulary = {}
    reusable = [r for r in rows if not any(x<r['end'] and y>r['start'] for x,y in protected)]
    for item in source+reusable:
        text = _words(item)
        if 2<=len(text)<=22 and len(set(text))>=2 and all(text):
            vocabulary.setdefault(text,item['words'])
    if not vocabulary:
        return pick
    prior = pick['fullLyrics']
    new = deepcopy(rows)
    annotations = deepcopy(pick.get('fillStops') or [])
    overlaps = deepcopy(pick.get('noteOverlap') or [])
    current = []
    resolved = []
    tx = []
    local = None
    duration = a['duration']
    for issue in sorted(issues,key=lambda e:e['start']):
        cancel()
        u = issue['start']
        v = max(issue.get('end',u),u+.05)
        if v-u>12 or any(s['start']<v and s['end']>u for s in pick.get('backing') or []):
            continue
        i = bisect_right([r['end'] for r in new],u)
        before = new[i] if i<len(new) and new[i]['start']<v else None
        if any(i in (r['line'],r['line']-1) for r in overlaps):
            continue
        if before:
            lo,hi = before['start'],before['end']
            if v>hi+.4:
                continue
        else:
            lo = max(new[i-1]['end'] if i else 0.,u-.65)
            hi = min(new[i]['start'] if i<len(new) else duration,v+.65)
        if (not .2<=hi-lo<=14 or any(x<hi and y>lo for x,y in protected)
                or any(s['start']<hi and s['end']>lo for s in pick.get('backing') or [])):
            continue
        if local is None:
            local = Local(session(home),samples(task['path']),cancel)
        result = _line(local,vocabulary,before,lo,hi,issue)
        if not result:
            continue
        row,heard = result
        if before:
            new[i] = row
            lines[i] = _encoded([row],duration)
            annotations = [r for r in annotations if r['line']!=i]
        else:
            new.insert(i,row)
            lines.insert(i,_encoded([row],duration))
            for marker in annotations+overlaps:
                if marker['line']>=i:
                    marker['line'] += 1
        tx.extend(heard)
        if row['start']<=u+.35 and row['end']>=v-.35:
            resolved.append(issue)
        current.append(dict(kind='原词复核补词' if not before else '第三轮逐句核词',
                            start=row['start'],end=row['end'],addedRows=int(not before),
                            words=len(row['words']),detail='本段实唱与参考唱词及两次逐字定位相符。'))
    if not current:
        return pick
    from second_pass import validate
    text = ('\r\n' if '\r\n' in pick['lrc'] else '\n').join(lines)
    validate(text,duration)
    updated = dict(pick,lrc=text,lines=len(new),noteOverlap=overlaps,fillStops=annotations,
                   stats=dict(pick.get('stats') or {},lines=len(new)))
    coverage,flags = audit_pass.inspect(updated,a,task,new,tx)
    remaining = [r for r in prior.get('issues',[]) if r not in resolved]
    for flag in flags:
        if (any(x['start']<flag['end'] and x['end']>flag['start'] for x in current)
                and not any(x['kind']==flag['kind'] and abs(x['start']-flag['start'])<.25
                            for x in remaining)):
            remaining.append(flag)
    changes = prior.get('changes',[])+current
    audit = prior.get('sourceAudit') or {}
    if audit:
        # Re-evaluate actual source coverage so a partial repair cannot
        # silently clear a longer omission that is still visible elsewhere.
        from edition_pass import prepare
        from source_check import summarize,prioritize
        ctx = deepcopy(pick)
        prepare(ctx,a,task,rows)
        ctx.update(noteOverlap=overlaps)
        summary,missing = summarize(pick,ctx,a,task,rows,new,changes)
        if summary and summary['words']==audit.get('words'):
            summary['initialMatched'] = audit.get('initialMatched',summary['initialMatched'])
            audit = summary
            remaining = prioritize([r for r in remaining if r['kind']!='原词未完整显示'],missing)
        else:
            audit = dict(audit,missingSpans=sum(r['kind']=='原词未完整显示' for r in remaining))
    updated['fullLyrics'] = dict(prior,lines=len(new),words=sum(len(r['words']) for r in new),
        stops=len(annotations),changes=changes,issues=sorted(remaining,key=lambda r:r['start']),
        added=prior.get('added',0)+len(new)-len(rows),coverage=coverage,sourceAudit=audit)
    from review import needs_listen
    updated['fullLyrics']['status'] = '待回听' if needs_listen(updated) else '第三轮局部核词完成'
    return updated


def revise(task,a,pick,issues,home,cache,cancel,offline=True):
    """Return the original pick on no change. Never replace local or locked lyrics."""
    task['_thirdNet'] = 0
    saved = task.get('refinement') or {}
    edits = saved.get('lyricEdits') or {}
    if (not issues or task.get('sidecar') or pick['fullLyrics'].get('locked')
            or edits.get('all') or (saved.get('lyrics') and not edits)):
        return pick
    cancel()
    windows=list(pick.get('sourceWindows') or [])
    windows.extend((e['start'],e['end']) for e in pick.get('sourcePending') or [])
    if not edits and not windows and any(e['kind']=='version' for e in issues):
        revised = _version(task,a,pick,home,cache,cancel,offline)
        if revised is not pick:
            return revised
    return _repair(task,a,pick,[e for e in issues if e['kind']!='version'],home,cancel,
                   list(edits.get('ranges') or [])+list(windows))
