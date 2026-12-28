"""Third-pass lyric edits in the original recording's clock.

The caller commits the returned song. All intervals are half-open, in seconds.
An edit selects complete lyric lines. The rest of the timed text stays intact.
"""
from copy import deepcopy
import math
from pathlib import Path
import re

from ctc_clock import cues
from second_pass import validate


def _version(song, plan, path, home, cache, offline, cancel):
    """Use the same edition resolver and word-level review as a full build."""
    from assembly import attach_source
    from flow import analysis
    from full_review import lyrics
    from local_editions import fallback
    from resolver import Resolver
    from single import digest
    import quickjs

    job = deepcopy(plan.get('task') or {})
    for field in ('id', 'title', 'singer', 'dance', 'name', 'groupDance'):
        if field in song:
            job[field] = song[field]
    job.update(path=str(path), digest=digest(path))
    job.setdefault('filename', path.name)
    job.setdefault('sidecar', '')
    job.setdefault('remarks', song.get('remarks', ''))
    a = deepcopy(plan.get('analysis') or {})
    if a.get('digest') != job['digest'] or not a.get('fp'):
        a, _ = analysis(job)
    if abs(a['duration']-song['duration']) > .075:
        raise ValueError('单曲录音时长与歌单不符。')
    cancel()
    with Resolver(offline, cache.parent, cancel) as resolver:
        pick = resolver.resolve(job, a, manual=True)
        if pick.get('mode') == 'beats':
            pick = fallback(cache, job, a, pick, resolver.matcher)
    cancel()
    if pick.get('mode') == 'beats' or not pick.get('lrc'):
        raise ValueError('没有找到能匹配这份录音的歌词版本，原词已保留。')
    pick, _ = lyrics(pick, a, job, home, cache, cancel)
    details = pick['fullLyrics']
    if not details.get('complete') or not pick.get('lrc'):
        raise ValueError('新版本未完成逐字核查，原词已保留。')
    ctx = quickjs.Context()
    ctx.eval('globalThis.window=globalThis;\n'+(Path(__file__).parent/'投屏'/'中文.js').read_text('utf-8-sig'))
    text = ctx.eval('yhCN.lrc')(pick['lrc'], song['title']+song.get('singer', ''))
    validate(text, song['duration'])
    if len(cues(text)) != len(text.splitlines()):
        raise ValueError('新版本缺少逐字时间，原词已保留。')
    if pick.get('_referencePlan'):
        from reference_first import refresh
        refresh(pick,text)
    record = pick.get('record') or {}
    stats = pick.get('stats') or {}
    online = pick['mode'] == 'online'
    evidence = dict(status='partial' if online and stats.get('partial') else pick['mode'],
                    source=record.get('provider') if online else None,
                    checkArtist=bool(online and record.get('artistConflict')),
                    recovered=pick.get('recovery', {}), segments=stats.get('segments', []))
    summary = {k:v for k,v in details.items() if k not in ('issues','changes','cached')}
    src = (record.get('provider') or '')+' #'+str(pick.get('reference'))+' · '+pick.get('candidate','')
    updated = dict(song, lrc=text, guide=pick.get('guide') or '', lyricEvidence=evidence,
                backing=pick.get('backing') or [], fillStops=pick.get('fillStops') or [],
                noteOverlap=pick.get('noteOverlap') or [], info=src if online else '',
                label='联网校准，已随包保存' if online else pick.get('local_name') or '本地歌词',
                fullReview=dict(song.get('fullReview') or {},lyrics=summary),
                _lyricIssues=details.get('issues',[]), _lyricRanges=[[0.,song['duration']]],
                _selection=dict(meta={k:pick[k] for k in ('mode','record','reviewWarnings') if k in pick},
                                flags={k:stats[k] for k in ('partial','pass') if k in stats},
                                changes=details.get('changes',[])),
                _netRequests=sum(rec.get('requests',0) for rec in resolver.status().values()))
    updated.pop('instrumental',None)
    attach_source(updated,pick)
    return updated


def _tokens(text):
    """Keep spaces and punctuation attached to adjacent highlight units."""
    if not isinstance(text,str) or not text.strip() or len(text)>180 or re.search(r'[\x00-\x1f<>\[\]]',text):
        raise ValueError('请输入一行不带时间码的歌词，最多 180 个字符。')
    text = text.strip()
    runs = re.finditer(r"[a-zA-ZÀ-ɏΑ-ϿЀ-ӿ\d]+(?:['’\-][a-zA-ZÀ-ɏΑ-ϿЀ-ӿ\d]+)*|[^\W_]",text)
    cuts = [m.start() for m in runs]
    if not cuts:
        raise ValueError('请填写替换的歌词。')
    cuts[0] = 0
    return [text[a:b] for a,b in zip(cuts,cuts[1:]+[len(text)])]


def _replace(row, text):
    # Reuse exact timings for the unchanged ends of a phrase. Divide only
    # the replaced portion when its syllable count changes.
    words = row['words']
    original = [w['text'] for w in words]
    tokens = _tokens(text)
    if ''.join(original)==''.join(tokens):
        return row
    a = b = 0
    limit = min(len(tokens),len(words))-1
    while a<limit and original[a]==tokens[a]:
        a += 1
    while a+b<limit and original[-b-1]==tokens[-b-1]:
        b += 1
    stamps = [w['start'] for w in words]+[row['end']]
    old_n, new_n = len(words)-a-b, len(tokens)-a-b
    middle = []
    for index in range(new_n):
        i, f = divmod(index*old_n,new_n)
        left, right = stamps[a+i:a+i+2]
        middle.append(round(left+(right-left)*f/new_n,3))
    starts = stamps[:a]+middle+stamps[len(words)-b:-1]
    return dict(row,words=[dict(text=v,start=s) for v,s in zip(tokens,starts)])


def _shift(row, seconds):
    return dict(start=round(row['start']+seconds,3),end=round(row['end']+seconds,3),
                words=[dict(w,start=round(w['start']+seconds,3)) for w in row['words']])


def _refine(rows, selected, song, path, home, cancel):
    """Measure just the requested lines from independently padded windows."""
    from full_evidence import Local, session, samples
    from full_lyrics import _issues
    from full_retime import fix
    overlaps = {j for cue in song.get('noteOverlap',[]) for j in (cue['line'],cue['line']-1)}
    targets = sorted(selected-overlaps)
    if not targets:
        return {}, []
    local = Local(session(home),samples(path),cancel)
    guide = cues(song.get('guide') or '')
    edits, issues = {}, []
    for i in targets:
        cancel()
        row = rows[i]
        primary = {'rows':{'0':local(row,1.,1.07)}}
        views = {'0':[local(row,.965,1.57),local(row,1.035,.88)]}
        start = rows[i-1]['end'] if i else 0.
        end = rows[i+1]['start'] if i+1<len(rows) else song['duration']
        data = dict(title=song['title'],duration=end)
        fixed, checks = fix(data,[row],primary,views,{},guide)
        proposed = fixed[0]
        if proposed['start']<start or proposed['end']>end:
            continue
        if proposed!=row:
            edits[i] = proposed
            # The caller keeps all existing diagnostics outside the edit.
            issues.extend(_issues(checks,[row],False))
    return edits, issues


def _annotations(song, edits, action, seconds, ranges):
    # The projector can override a line's clock for overlapping voices.
    # Move these offsets with that line, or retire stale indices after edits.
    extra = {}
    for key in ('noteOverlap','fillStops','backing'):
        if not song.get(key):
            continue
        changed = []
        for entry in song[key]:
            row = dict(entry)
            hit = row.get('line') in edits
            if key=='backing':
                hit = any(a<=row['start']<b for a,b in ranges)
            if hit and action=='shift':
                for k in ('start','end','until'):
                    if k in row:
                        row[k] = round(row[k]+seconds,3)
                if 'times' in row:
                    row['times'] = [round(v+seconds,3) for v in row['times']]
                if min(row.get('times') or [row['start']])<0 or row.get('end',0)>song['duration']:
                    raise ValueError('调整后应答或叠唱超出录音时间。')
            elif hit and key=='noteOverlap' and action=='replace':
                # Keep the early vocal onset when editing the overlapping voice.
                line = edits[row['line']]
                if len(row['times'])!=len(line['words']):
                    row['times']=[round(row['times'][0]+(line['end']-row['times'][0])*k/len(line['words']),3)
                                  for k in range(len(line['words']))]
            elif hit and key!='backing':
                continue
            if key=='noteOverlap' and row.get('tail') and row['line']-1 in edits:
                prev = edits[row['line']-1]
                row['tail'] = [w for w in prev['words'] if w['start']>=row['times'][0]]
                if not row['tail']:continue
                row['until'] = round(max(prev['end'],row['tail'][-1]['start']+.255),3)
            changed.append(row)
        extra[key] = changed
    return extra


def empty_lyrics(song, manual_empty=False):
    """Return beat-only state without stale projection or candidate metadata."""
    from assembly import attach_source
    instrumental = bool(song.get('instrumental'))
    label = '已确认器乐曲' if instrumental else '未匹配歌词，需人工判断'
    review = dict(complete=False,skipped=True,locked=True,lines=0,words=0,
                  aligned=0,changed=0,stops=0,backingLines=0,status=label)
    state = song.get('reviewData') or {}
    meta = dict(mode='beats')
    if manual_empty and not instrumental:
        meta['manualEmpty'] = True
    cleared = dict(song,lrc='',guide='',backing=[],noteOverlap=[],fillStops=[],
                label=label,info='',fullReview=dict(song.get('fullReview') or {},lyrics=review),
                lyricEvidence=dict(status='beats',source=None,checkArtist=False,
                                   recovered={'reviewed':True},segments=[]),
                reviewData=dict(meta=meta,flags={},changes=[],lyrics=[],rhythm=state.get('rhythm',[])))
    attach_source(cleared,{})
    # Some callers merge this patch with dict.update rather than replacing it.
    for key in ('sourceLyrics','sourceComparison'):
        if key in song:cleared[key]={}
    return cleared


def _splice(song, rows, lines, start, end, selected, plan):
    """Insert or delete one line without re-encoding the other lyric lines."""
    from full_lyrics import _encoded
    insert = plan['action']=='insert'
    was_empty = not rows
    eol = '\r\n' if '\r\n' in song.get('lrc','') else '\n'
    if insert:
        if selected:
            raise ValueError('补句时间与现有歌词重叠，请选择空白时间。')
        tokens = _tokens(plan.get('text'))
        i = sum(r['start']<start for r in rows)
        words = [dict(text=t,start=round(start+(end-start)*k/len(tokens),3))
                 for k,t in enumerate(tokens)]
        row = dict(start=words[0]['start'],end=round(end,3),words=words)
        try:
            phrase = _encoded([row],song['duration'])
        except ValueError as exc:
            raise ValueError('补句时长过短，无法分配逐字时间。') from exc
        if i and not lines[i-1].endswith(('\n','\r')):
            lines[i-1] += eol
        lines.insert(i,phrase+(eol if i<len(lines) else ''))
        rows.insert(i,row)
    else:
        i = min(selected)
        row = rows.pop(i)
        if not rows:
            cleared = empty_lyrics(song,manual_empty=True)
            return dict(cleared,_lyricRanges=[[0.,song['duration']]],_lyricIssues=[])
        lines.pop(i)
        if i==len(lines) and not song['lrc'].endswith(('\n','\r')):
            lines[-1] = lines[-1].rstrip('\r\n')
    text = ''.join(lines)
    validate(text,song['duration'])
    extra = {}
    for key in ('noteOverlap','fillStops'):
        if not song.get(key):continue
        kept = []
        for z in song[key]:
            j = z['line']
            if not insert and (j==i or (key=='noteOverlap' and j==i+1)):continue
            j += (1 if insert else -1) if j>=i else 0
            if key=='noteOverlap' and j==0:continue
            kept.append(dict(z,line=j))
        extra[key] = kept
    report = dict((song.get('fullReview') or {}).get('lyrics') or {})
    if was_empty:
        report = dict(complete=True,skipped=False,locked=True,changed=0,aligned=0)
        extra.update(label='本地校词',info='',lyricEvidence=dict(status='local',source=None,
                     checkArtist=False,recovered={'reviewed':True},segments=[]),
                     reviewData=dict(meta={'mode':'local'},flags={},changes=[],lyrics=[],
                                     rhythm=(song.get('reviewData') or {}).get('rhythm',[])))
    report.update(lines=len(rows),words=sum(len(r['words']) for r in rows),
                  stops=len(extra.get('fillStops',[])))
    updated = dict(song,lrc=text,fullReview=dict(song.get('fullReview') or {},lyrics=report),
                   _lyricRanges=[[row['start'],row['end']]],_lyricIssues=[],**extra)
    updated.pop('instrumental',None)
    return updated


def remember_edit(old,new,plan,regions):
    """Keep the affected time spans only. The player already owns the edited words."""
    from third_pass import _union
    previous = old.get('refinement') or {}
    scope = previous.get('lyricEdits') or {}
    if (not new.get('lrc') or plan['action']=='version' or scope.get('all') or
            (previous.get('lyrics') and not scope.get('ranges'))):
        return {'all':True}
    ranges = list(scope.get('ranges',[])) + list(regions)
    if plan['action'] not in ('insert','remove'):
        # Moving a line leaves a hole at its former location. Protect both
        # clocks so a later automatic match won't restore the original twice.
        for before,after in zip(cues(old['lrc']),cues(new['lrc'])):
            if before!=after:
                ranges.extend([[before['start'],before['end']],[after['start'],after['end']]])
    if not ranges:return {'all':True}
    # Main lines and responses have independent clocks. Older editors only
    # recorded main-line ranges, even for manually inserted responses.
    side = list(scope.get('backingRanges',[]))
    prior = old.get('backing') or []
    current = new.get('backing') or []
    if previous.get('lyrics') and 'backingRanges' not in scope:
        side.extend([v['start'],v['end']] for v in prior)
    for values,other in ((prior,current),(current,prior)):
        side.extend([v['start'],v['end']] for v in values if v not in other)
    return {'ranges':_union(ranges),'backingRanges':_union(side)}


def restore_edits(fresh,saved):
    """Reapply edited lines, insertions and deletions in recording time."""
    scope = (saved['refinement'].get('lyricEdits') or {})
    ranges = scope.get('ranges')
    whole = saved,[[0.,fresh['duration']]]
    if scope.get('all') or not ranges or not fresh.get('lrc') or not saved.get('lrc'):
        return whole
    def inside(t):
        return any(lo<=t<hi for lo,hi in ranges)
    # Use each line's centre so a slightly longer hold on an adjacent line
    # cannot discard that entire line. Keep the exact serialized time tags.
    kept = []
    for source in (fresh,saved):
        rows = cues(source['lrc'])
        lines = source['lrc'].splitlines()
        if len(rows)!=len(lines):return whole
        for j,row in enumerate(rows):
            if inside((row['start']+row['end'])/2)==(source is saved):
                kept.append((row,lines[j],source,j))
    # Legacy saves may contain an added response in a gap with no edited
    # main line. Recover it without replacing unrelated fresh main lines.
    side = scope.get('backingRanges')
    def crosses(cue,spans):
        return any(lo<cue['end'] and hi>cue['start'] for lo,hi in spans)
    backing = [z for z in saved.get('backing') or []
               if side is None or inside(z['start']) or crosses(z,side)]
    protected = (side or []) + [[z['start'],z['end']] for z in backing]
    backing.extend(z for z in fresh.get('backing') or []
                   if not inside(z['start']) and not crosses(z,protected))
    kept.sort(key=lambda v:v[0]['start'])
    text = fresh['lrc']
    eol = '\r\n' if '\r\n' in text else '\n'
    lines = [line for _,line,_,_ in kept]
    # A revised neighbouring hold may slightly cross the saved onset. Trim
    # the hold if all word starts still fit, preserving the rest of the song.
    for i,(row,_,owner,_) in enumerate(kept[:-1]):
        nxt = kept[i+1][0]['start']
        if owner is fresh and row['words'][-1]['start']+.07<=nxt<row['end']:
            from replica import _stamp
            lines[i]=re.sub(r'<\d+:[\d.]+>$','<'+_stamp(round(nxt*1000))+'>',lines[i])
    text = eol.join(lines)+(eol if text.endswith('\n') else '')
    try:
        validate(text,fresh['duration'])
    except ValueError:
        # A new version can rewrap across an edited line. In that case use
        # the last coherent time line rather than dropping half a sentence.
        return whole
    extra = dict(backing=sorted(backing,key=lambda z:z['start']))
    for key in ('noteOverlap','fillStops'):
        values = []
        for source in (fresh,saved):
            index = {j:i for i,(_,_,owner,j) in enumerate(kept) if owner is source}
            for z in source.get(key,[]):
                i = index.get(z['line'])
                if i is None:continue
                if key=='noteOverlap':
                    if i==0 or z['times'][0]<=kept[i-1][0]['start']:continue
                    if z.get('tail') and index.get(z['line']-1)!=i-1:
                        prev=kept[i-1][0]
                        tail=[w for w in prev['words'] if w['start']>=z['times'][0]]
                        if not tail:continue
                        z=dict(z,tail=tail,until=round(max(prev['end'],tail[-1]['start']+.255),3))
                values.append(dict(z,line=i))
        extra[key] = sorted(values,key=lambda z:z['line'])
    summary = dict(fresh['fullReview']['lyrics'],lines=len(kept),
                   words=sum(len(row['words']) for row,_,_,_ in kept),
                   stops=len(extra['fillStops']),backingLines=len(backing))
    return dict(fresh,lrc=text,fullReview=dict(fresh['fullReview'],lyrics=summary),**extra),ranges


def _selected_line(song,rows,plan,start):
    """Only main lines are selectable. An overlap may start before its LRC row."""
    onsets = [r['start'] for r in rows]
    for z in song.get('noteOverlap',[]):
        onsets[z['line']]=z['times'][0]
    if plan.get('line') is not None:
        # The UI lists main lines in the same display order as the review page.
        order = sorted(range(len(rows)),key=lambda i:round(onsets[i]*1000))
        index = plan['line']
        if not 0<=index<len(order) or abs(onsets[order[index]]-start)>.00051:
            raise ValueError('该行歌词时间已改变，请重新选择歌词。')
        return order[index]
    return next((i for i,t in enumerate(onsets) if abs(t-start)<.00051),None)


def apply(song, plan, path, cancel, home, cache, offline=True):
    """Return an independent lyric update; no player, audio, or sidecar writes."""
    cancel()
    action = plan['action']
    if action=='version':
        return _version(song,plan,Path(path),home,Path(cache),offline,cancel)
    if action not in ('auto','lyrics','shift','replace','insert','remove'):
        raise ValueError('不支持的歌词操作。')
    auto = action=='auto'
    report = (song.get('fullReview') or {}).get('lyrics') or {}
    raw = song.get('lrc') or ''
    if auto and (not raw or report.get('locked') or not plan.get('issues')):
        return song
    rows = cues(raw)
    lines = raw.splitlines(keepends=True)
    if (not rows and action!='insert') or len(rows)!=len(lines):
        raise ValueError('本曲没有可编辑的逐字歌词，请先重新匹配版本。')
    duration = song['duration']
    start = float(plan.get('start',0))
    end = duration if plan.get('end') is None else float(plan['end'])
    if not 0<=start<end<=duration+.01:
        raise ValueError('请选择歌曲时长内的有效歌词范围。')
    selected = {j for j,r in enumerate(rows) if r['end']>start and r['start']<end}
    exact = next((j for j,r in enumerate(rows) if abs(r['start']-start)<.0005),None)
    if exact is not None:
        selected = {j for j in selected if j>=exact}
    if action in ('replace','remove'):
        line = _selected_line(song,rows,plan,start)
        if line is not None:selected={line}
    if auto:
        selected = {j for j in selected if any(
            item['start']<rows[j]['end'] and
            max(item['start']+.0005,item.get('end') or item['start'])>rows[j]['start']
            for item in plan['issues']) and not any(
                lo<rows[j]['end'] and hi>rows[j]['start'] for lo,hi in plan.get('protected',[]))}
    if action=='insert' or (action=='remove' and selected):
        return _splice(song,rows,lines,start,end,selected,plan)
    if not selected:
        if auto:return song
        raise ValueError('所选时间内没有歌词，请检查开始和结束时间。')
    issues, seconds = [], 0.
    if action=='replace':
        index = min(selected)
        edits = {index:_replace(rows[index],plan.get('text'))}
    elif action=='shift':
        seconds = float(plan['value'])
        if not math.isfinite(seconds) or not round(seconds,3):
            raise ValueError('请填写调整秒数，正数延后、负数提前。')
        edits = {i:_shift(rows[i],seconds) for i in selected}
        # Lines often abut exactly. When delaying a phrase, trim only its
        # trailing hold if every word onset still fits before the next line.
        last = max(selected)
        if last+1<len(rows):
            next_start = rows[last+1]['start']
            if edits[last]['words'][-1]['start']+.07<=next_start<edits[last]['end']:
                edits[last]['end'] = next_start
    else:
        edits, issues = _refine(rows,selected,song,path,home,cancel)
        if auto and plan.get('protected'):
            edits = {j:r for j,r in edits.items() if not any(
                lo<r['end'] and hi>r['start'] for lo,hi in plan['protected'])}
    cancel()
    if auto:
        # Automatic timing review may move highlights but never rewrite lyrics.
        edits = {j:r for j,r in edits.items() if
                 [w['text'] for w in r['words']]==[w['text'] for w in rows[j]['words']]}
    edits = {j:r for j,r in edits.items() if rows[j]!=r}
    if not edits:
        return song
    from full_lyrics import _encoded
    try:
        for j,row in edits.items():
            suffix = lines[j][len(lines[j].rstrip('\r\n')):]
            lines[j] = _encoded([row],duration)+suffix
        text = ''.join(lines)
        validate(text,duration)
    except ValueError as exc:
        raise ValueError('歌词时间与邻句重叠或超出录音，请调整区间或移动秒数。') from exc
    ranges = [[rows[i]['start'],rows[i]['end']] for i in sorted(edits)]
    summary = dict(report,lines=len(rows),words=sum(len(edits.get(i,r)['words']) for i,r in enumerate(rows)))
    return dict(song,lrc=text,fullReview=dict(song.get('fullReview') or {},lyrics=summary),
                _lyricRanges=ranges,_lyricIssues=issues,
                **_annotations(song,edits,action,seconds,ranges))
