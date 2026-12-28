"""Issue-directed final pass and in-place edits to one linked recording.

The player is the home of the accepted edit. Only its source identity and
selected intervals are saved alongside the final data, never another copy.
"""
import json
import math
from pathlib import Path
from zipfile import ZipFile

from rhythm_pass import RHYTHM_FIELDS, TIMELINE_FIELDS

ACTIONS={'auto':'问题复核','lyrics':'歌词校时','version':'重新匹配歌词版本',
         'shift':'移动歌词时间','replace':'替换唱词','insert':'补入缺句','remove':'移除多余唱句',
         'rhythm':'重新检测节拍',
         'phase':'调整拍位','slower':'减半计数','faster':'加倍计数',
         'review-prepare':'读取逐曲精核资料','review-publish':'提交逐曲精核结果'}
LYRIC_KEYS=('lrc','guide','noteOverlap','fillStops','backing')
BEAT_KEYS=RHYTHM_FIELDS+TIMELINE_FIELDS


def read_plan(path):
    raw=json.loads(path.read_text('utf-8-sig'))
    if not isinstance(raw,dict) or raw.get('action') not in ACTIONS:
        raise ValueError('请选择单曲优化方式。')
    if type(raw.get('track')) is not int or raw['track']<1:
        raise ValueError('请选择歌单中的曲目。')
    plan=dict(track=raw['track'],action=raw['action'],text=raw.get('text',''))
    if raw['action'] in ('review-prepare','review-publish'):
        work=raw.get('work')
        if not isinstance(work,str) or not Path(work).is_absolute():raise ValueError('请指定精核工作目录。')
        plan['work']=work
    if type(raw.get('line')) is int:plan['line']=raw['line']
    for k in ('start','end','value'):
        v=raw.get(k,None if k=='end' else 0)
        if k=='end' and v is None:
            plan[k]=None
        elif type(v) in (int,float) and math.isfinite(v):
            plan[k]=v
        else:
            raise ValueError('起止时间或调整数值无效。')
    if not isinstance(plan['text'],str):
        raise ValueError('请输入要替换的唱词。')
    return plan


def _union(ranges):
    result=[]
    for a,b in sorted(ranges):
        if result and a<=result[-1][1]:
            result[-1][1]=max(result[-1][1],b)
        else:
            result.append([a,b])
    return result


def manual(song):
    saved=song.get('refinement') or {}
    # Older builds used these labels only for unattended edits.
    if saved.get('source')=='auto' or (not saved.get('source') and
            saved.get('label') in ('第三轮 · 校准歌词','第三轮 · 衔接拍位','第三轮 · 校准歌词、衔接拍位')):
        return {}
    return saved


def _remember(song,digest,label,lyric_changed,intervals,source='manual'):
    saved=manual(song)
    entry=dict(saved,digest=digest,source=source,lyrics=bool(saved.get('lyrics') or lyric_changed),
               beats=_union(saved.get('beats',[])+intervals),label=label)
    song['refinement']=entry
    if entry['lyrics']:
        evidence=dict(song.get('lyricEvidence') or {})
        evidence['recovered']=dict(evidence.get('recovered') or {},reviewed=True)
        song['lyricEvidence']=evidence


def _present(old,new,keys):
    return any(new.get(k)!=old.get(k) for k in keys)


def _target(archive,song,path,digest):
    from ingest import song_remarks
    manifest=json.loads(archive.read('播放文件/manifest.json'))
    project=manifest['project']
    rows=[v for part in project['list'] for v in part.get('music',[])]
    rows.extend(v for v in project.get('reserve',[]) if isinstance(v,dict) and 'audio' in v)
    v=rows[song['id']-1]
    item={k:song[k] for k in ('id','name','title','singer','dance')}
    item.update(filename=path.name,path=str(path),digest=digest,remarks=song_remarks(v),
                album=v.get('album') or '',sidecar='')
    return item


def _recheck_content(song,task,plan,events,home,cache,cancel):
    """Recheck the selected passage against evidence already in this player."""
    import review
    data=song['fullReview']['lyrics']
    if not song.get('lrc') or data.get('locked') or (data.get('sourceAudit') or {}).get('policy'):return song,events
    scope=[[plan['start'],plan['end']]]
    local=[v for v in events if review._pending(v) and review._pending(v) not in review._TIMING
           and intersects(v,scope) and not intersects(v,plan['protected'])]
    if not local:return song,events
    from residual_lyrics import revise
    saved=song.get('reviewData') or {}
    pick=dict(song,fullLyrics=dict(data,issues=events,changes=saved.get('changes',[])),
              stats=saved.get('flags',{}),mode='local')
    pick.update(saved.get('meta',{}))
    audio=dict(song,digest=task['digest'],source='asr',lrc=song.get('guide',''),
               fullRhythm=song['fullReview']['rhythm'])
    revised=revise(dict(task,refinement=manual(song)),audio,pick,local,home,cache,cancel)
    if revised is pick:return song,events
    details=dict(revised['fullLyrics'])
    events=details.pop('issues',[])
    updated=dict(song,reviewData=dict(saved,changes=details.pop('changes',[])),
                 fullReview=dict(song['fullReview'],lyrics=details))
    updated.update({k:revised[k] for k in LYRIC_KEYS if k in revised})
    return updated,events


def prepare(folder,archive,plan,offline,cancel,notify):
    import display_update as player
    import refine_report, rhythm_report
    from flow import HOME,CACHE
    index=plan['track']-1
    action=plan['action']
    raw=archive.read('歌词核对.html')
    body=raw.decode('utf8').partition('<main>')[2].partition('</main>')[0]
    report=raw
    summary={}
    def edit(songs):
        nonlocal report
        if not 0<=index<len(songs):
            raise ValueError('选中的曲号不在当前播放器中。')
        old=songs[index]
        path=player.check_recordings(folder,archive,songs,cancel,selected=old['name'])[index]
        row=next((m for m in rhythm_report._TRACK.finditer(body) if int(m[3])==index+1),None)
        if not row or row[2][:20]!=old['key']:
            raise ValueError('曲目与核对页不一致，请重新选择播放器。')
        task=_target(archive,old,path,row[2])
        plan['task']=task
        if action in ('review-prepare','review-publish'):
            import studio,single
            if single.digest(path)!=task['digest']:
                raise ValueError('录音与核对页的完整标识不符。')
            notify('《'+old['title']+'》　'+ACTIONS[action],30,stage='逐曲精核')
            out,report=studio.edit(folder,archive,songs,old,row,task,path,plan,raw,summary,notify)
            return out
        duration=old['duration']
        if action=='insert' and plan['end'] is None:
            raise ValueError('请指定要补入唱句的结束时间。')
        if plan['end'] is None:plan['end']=duration
        if not 0<=plan['start']<plan['end']<=duration+.001:
            raise ValueError('请填写歌曲时长内的起止时间。')
        plan['end']=min(duration,plan['end'])
        label='第三轮 · '+ACTIONS[action]
        title='《'+old['title']+'》'
        notify(title+'　'+label,18,stage='单曲优化',track=index+1)
        pulse,events=refine_report.diagnostics(row[0],old)
        import review
        saved=manual(old)
        new=old
        if action=='auto':
            plan['protected']=protected_lyrics(saved,duration)
            new,events=_recheck_content(old,task,plan,events,HOME,CACHE,cancel)
        timing=[v for v in events if review._pending(v) in review._TIMING]
        if action in ('auto','shift','replace','insert','remove','lyrics','version'):
            import refine_lyrics
            new=refine_lyrics.apply(new,dict(plan,issues=timing),path,cancel,HOME,CACHE,offline)
        if action in ('auto','phase','slower','faster','rhythm'):
            import refine_beats
            from contextlib import nullcontext
            device=nullcontext()
            if action=='rhythm':
                import os
                from flow import free_mb
                from gpu_dispatch import running
                os.environ.setdefault('DANCE_GPU','beat')
                device=running(HOME,free_mb(),notify)
            with device:
                new=refine_beats.apply(new,dict(plan,issues=pulse,protected=saved.get('beats',[])),path,cancel)
        new=dict(new)
        pulse=new.pop('_rhythmIssues',pulse)
        lyrics=new.pop('_lyricIssues',[])
        regions=new.pop('_lyricRanges',[])
        requests=new.pop('_netRequests',0)
        windows=new.pop('_rhythmRanges',[[plan['start'],plan['end']]])
        beat_changed=_present(old,new,BEAT_KEYS)
        lyric_changed=_present(old,new,LYRIC_KEYS) or (action=='version' and new!=old)
        summary.update(track=index+1,action=action,network_requests=requests,
                       lyrics_changed=lyric_changed,beats_changed=beat_changed)
        if not (beat_changed or lyric_changed):
            summary['summary']=title+(' 本次未改动。缺词或版本问题可选补词、改词或重新匹配版本。'
                                      if action=='auto' and any(review._pending(v) not in review._TIMING
                                          and review._pending(v) for v in events)
                                      else ' 本次复核未改动，沿用现有结果。')
            return songs
        if action in ('replace','remove') and regions:
            label+='　'+review.stamp(regions[0][0])
        elif action!='version' and (plan['start'] or plan['end']<duration):
            label+='　'+review.stamp(plan['start'])+' – '+review.stamp(plan['end'])
        if action=='phase':
            label+='　起始第'+str(int(plan['value']))+'拍'
        if action=='auto':
            if not saved:
                _remember(new,row[2],label,lyric_changed,windows if beat_changed else [],'auto')
        else:
            _remember(new,row[2],label,lyric_changed,windows if beat_changed else [])
            if lyric_changed:
                past=dict(old,refinement=saved)
                new['refinement']['lyricEdits']=refine_lyrics.remember_edit(past,new,plan,regions)
        if action!='version':
            lyrics=remaining_lyrics(events,regions,action)+lyrics
        refine_report.record(new,pulse,lyrics,action,lyric_changed)
        report=refine_report.update(raw,row,new,task,action,label,pulse,lyrics,
                                    regions,beat_changed,lyric_changed)
        out=list(songs)
        out[index]=new
        summary['summary']=title+' '+ACTIONS[action]+'完成，其余曲目保持原样。'
        if new.get('refinement') and manual(new):
            new['refinement']=dict(new['refinement'],localOnly=True)
        notify(title+'　正在同步核对页和投屏数据。',80,stage='单曲优化')
        return out
    songs,patch=player.changes(archive,cancel,edit)
    if report!=raw:patch['歌词核对.html']=report
    if not (summary.pop('_force',False) or summary['lyrics_changed'] or summary['beats_changed']):patch={}
    return songs,patch,summary


def restore_beats(fresh,saved,issues):
    """Merge saved intervals into a new detection, also used by rhythm-only."""
    from refine_beats import preserve
    for a,b in saved['refinement']['beats']:
        fresh=preserve(dict(fresh,_rhythmIssues=issues),saved,a,b)
        issues=fresh.pop('_rhythmIssues',issues)
        fresh.pop('_rhythmRanges',None)
    return fresh,issues


def _accepted(target,results):
    if not target.is_file():return {}
    import display_update as player
    import refine_report,rhythm_report
    import zipfile
    if not zipfile.is_zipfile(target):return {}
    with ZipFile(target) as z:
        if player.BASE+player.JS not in z.namelist():return {}
        js=z.read(player.BASE+player.JS)
        if b'"refinement":' not in js:return {}
        songs,_=player.projection(js,z.read(player.BASE+player.CSS))
        page=z.read('歌词核对.html').decode('utf8')
        details={int(m[3]):m for m in rhythm_report._TRACK.finditer(page)}
    # Prefer the original playlist slot for duplicate recordings. A unique
    # recording may also be moved to a different place in the running order.
    from collections import Counter
    counts=Counter((s['key'],s['dance']) for s in songs)
    wanted=Counter((t['digest'][:20],t['dance']) for t,_,_ in results)
    found={}
    for s in songs:
        keep=manual(s)
        if not keep:continue
        row=details.get(s['id'])
        if not row or keep.get('digest')!=row[2] or s['key']!=row[2][:20]:continue
        k=(s['key'],s['dance'])
        slot=None if counts[k]==wanted[k]==1 else s['id']
        pulse,timing=refine_report.diagnostics(row[0],s)
        s['_rhythmIssues']=pulse
        s['_lyricIssues']=timing
        found[row[2],s['dance'],slot]=s
    return found


def _song(task,a,pick):
    song={k:task[k] for k in ('id','title','singer','name','dance')}
    song.update({k:a[k] for k in BEAT_KEYS if k in a})
    song.update({k:pick[k] for k in LYRIC_KEYS if k in pick})
    song.update(duration=a['duration'],fullReview={'rhythm':a['fullRhythm'],'lyrics':pick['fullLyrics']})
    return song


def _commit_beats(a,song,issues):
    for k in BEAT_KEYS:
        if k in song:a[k]=song[k]
        elif k in ('beatRepair','countLayers'):a.pop(k,None)
    a['fullRhythm']=dict(song['fullReview']['rhythm'],issues=issues)


def _commit_lyrics(pick,song,issues,restored=False):
    for key in LYRIC_KEYS:
        if key in song:pick[key]=song[key]
    summary=dict(song['fullReview']['lyrics'],issues=issues)
    update_gaps(summary,issues)
    pick.update(fullLyrics=summary,lines=summary['lines'])
    if restored:
        pick.pop('_referencePlan',None)
        for key in ('sourceLyrics','sourceComparison','fullReference','plainReference'):
            pick.pop(key,None)
        pick.update(mode='local' if song.get('lrc') else 'beats',instrumental=bool(song.get('instrumental') and not song.get('lrc')),
                    manualEmpty=not song.get('lrc') and not song.get('instrumental'),
                    local_name='单曲优化 · 已保存歌词' if song.get('lrc') else '仅节拍',choices=[],record={},stats={},
                    recovery={'reviewed':True},reports=[])
        for k in ('draft','sourceWindows','reviewWarnings','candidate','reference','sourcePending','sourceDraft'):
            pick.pop(k,None)
    else:
        pick['recovery']=dict(pick.get('recovery') or {},reviewed=True)


def protected_lyrics(saved,duration):
    if not saved.get('lyrics'):return []
    return (saved.get('lyricEdits') or {}).get('ranges') or [[0.,duration]]


def intersects(issue,ranges):
    start=issue['start']
    end=max(issue.get('end',start),start+.0005)
    return any(lo<end and hi>start for lo,hi in ranges)


def remaining_lyrics(events,regions,action):
    """A time change cannot resolve a missing line or a wrong version."""
    import review
    def resolved(v):
        if not intersects(v,regions):return False
        if review._reason(v) in review._TIMING:return True
        if action not in ('insert','remove','replace','restore'):return False
        return any(lo<=v['start']+.05 and hi>=v.get('end',v['start'])-.05 for lo,hi in regions)
    return [v for v in events if not resolved(v)]


def _restore(task,a,pick,previous):
    import refine_lyrics
    keep=previous['refinement']
    blocked=[]
    if keep.get('lyrics'):
        merged,blocked=refine_lyrics.restore_edits(_song(task,a,pick),previous)
        if merged is previous:
            _commit_lyrics(pick,previous,previous.get('_lyricIssues',[]),True)
        else:
            detail=pick['fullLyrics']
            remaining=remaining_lyrics(detail.get('issues',[]),blocked,'restore')
            _commit_lyrics(pick,merged,remaining)
            if pick.get('_referencePlan'):
                from reference_first import refresh
                refresh(pick)
            update_gaps(pick['fullLyrics'],pick['fullLyrics']['issues'])
    if keep.get('beats'):
        merged,issues=restore_beats(_song(task,a,pick),previous,a['fullRhythm'].get('issues',[]))
        _commit_beats(a,merged,issues)
    task.update(refinement=keep,thirdLabel=keep['label'])
    return blocked


def update_gaps(detail,events):
    if detail.get('sourceAudit'):
        detail['sourceAudit']=dict(detail['sourceAudit'],
            missingSpans=sum(e.get('kind')=='原词未完整显示' for e in events))
        if detail['sourceAudit'].get('policy'):
            detail['sourceAudit']['estimatedLines']=sum(e.get('kind')=='原词时间待校' for e in events)


def tasks_for(a,pick,blocked,protected):
    """Select only remaining display issues, using the report's own predicates."""
    import review,refine_beats
    detail=pick['fullLyrics']
    rhythm=a['fullRhythm']
    timing,content=[],[]
    # An unpaired song needs a human decision. Keep any beat work independent
    # of that decision, even when ASR heard short phrases in an empty timeline.
    if (pick.get('mode')!='beats' and not pick.get('instrumental')
            and not detail.get('locked') and detail.get('complete')):
        for event in detail.get('issues',[]):
            reason=review._pending(event)
            if not reason or intersects(event,blocked):continue
            if reason in review._TIMING:
                if pick.get('lrc'):timing.append(event)
            elif event.get('kind')=='原曲位置待核' or intersects(event,pick.get('sourceWindows') or []):
                continue
            elif event.get('kind')!='保留原段':
                content.append(event)
        reasons=review.version_reasons(pick)
        if not blocked and not pick.get('sourceWindows') and reasons:
            content.insert(0,dict(kind='version',start=0.,end=a['duration'],
                detail='、'.join(reasons)))
    if (detail.get('sourceAudit') or {}).get('policy'):
        content=[]
    return content,timing,refine_beats.needs_work(rhythm,protected)


def finish_event(results,target,home,cache,cancel,notify,offline=True):
    """Restore manual changes and run a single problem-directed queue."""
    import review,refine_beats,refine_lyrics
    saved=_accepted(target,results)
    queue=[]
    restored=0
    for task,a,pick in results:
        cancel()
        key=task['digest'],task['dance']
        previous=saved.get((*key,task['id'])) or saved.get((*key,None))
        if pick.get('fromDatabase'):
            if (previous and previous.get('refinement',{}).get('localOnly')
                    and previous.get('databaseStamp',0)==task.get('databaseStamp')
                    and abs(previous['duration']-a['duration'])<.01):
                _restore(task,a,pick,previous)
                restored+=1
            continue
        blocked=[]
        if previous and abs(previous['duration']-a['duration'])<.01:
            blocked=_restore(task,a,pick,previous)
            restored+=1
        protected=manual(task).get('beats',[])
        content,timing,beats=tasks_for(a,pick,blocked,protected)
        if content or timing or beats:
            queue.append((task,a,pick,content,timing,beats,blocked,protected))
        if not content:
            for k in ('editionSources','_residualCandidates'):
                pick.pop(k,None)
    if restored:notify(f'沿用 {restored} 首的单曲修正。',88,third_restored=restored)
    total=len(queue)
    adjusted=0
    if total or any(not p.get('fromDatabase') for _,_,p in results):
        notify(f'第三轮 · {total} 首需要专项复核。',89,stage='第三轮 · 单曲优化',third_checked=total)
    for i,(task,a,pick,content,timing,beats,blocked,protected) in enumerate(queue,1):
        cancel()
        path=Path(task['path'])
        plan=dict(action='auto',start=0.,end=a['duration'])
        title='《'+task['title']+'》'
        stage=f'第三轮 · 单曲优化 {i}/{total}'
        tasks=[]
        if any(e['kind']=='version' for e in content):tasks.append('歌词版本')
        if any(e['kind']!='version' for e in content):tasks.append('缺词或唱词差异')
        if timing:tasks.append('歌词时间')
        if beats:tasks.append('节拍')
        notify(title+'　复核'+'、'.join(tasks),stage=stage,track=task['id'])
        changes=[]
        if content:
            from residual_lyrics import revise
            try:
                chosen=revise(task,a,pick,content,home,cache,cancel,offline)
                if chosen is not pick:
                    version=(chosen.get('mode')!=pick.get('mode') or
                             chosen.get('record')!=pick.get('record'))
                    pick.clear()
                    pick.update(chosen)
                    changes.append('重配版本' if version else '核对唱词')
                    # A new version has its own timing and its own audit.
                    _,timing,_=tasks_for(a,pick,blocked,protected)
            except Exception as exc:
                cancel()
                notify(title+'　保留已有歌词。'+str(exc)[:100])
        song=_song(task,a,pick)
        if timing:
            try:
                revised=refine_lyrics.apply(song,dict(plan,issues=timing,protected=blocked),path,cancel,home,cache)
                if revised.get('lrc')!=song.get('lrc'):
                    if (pick['fullLyrics'].get('sourceAudit') or {}).get('policy'):
                        from reference_first import same_words
                        if not same_words(song['lrc'],revised['lrc']):
                            raise ValueError('校时改变了原词，已撤回。')
                    rows=revised.pop('_lyricRanges',[])
                    issues=remaining_lyrics(pick['fullLyrics'].get('issues',[]),rows,'auto')
                    _commit_lyrics(pick,revised,issues+revised.pop('_lyricIssues',[]))
                    changes.append('校准歌词')
                    song=revised
            except Exception as exc:
                cancel()
                notify(title+'　保留已有时间。'+str(exc)[:100])
        changed_words=bool(changes)
        windows=[]
        if beats:
            try:
                revised=refine_beats.apply(song,dict(plan,issues=a['fullRhythm'].get('issues',[]),
                    protected=protected),path,cancel)
                if _present(song,revised,BEAT_KEYS):
                    _commit_beats(a,revised,revised.pop('_rhythmIssues',[]))
                    windows=revised.pop('_rhythmRanges',[])
                    changes.append('调整节拍')
            except Exception as exc:
                cancel()
                notify(title+'　保留已有节拍。'+str(exc)[:100])
        remaining=review.needs_listen(pick) or review.rhythm_pending(a)
        label='第三轮 · '+('、'.join(changes) if changes else '已复核，保留原结果')
        if remaining:label+='，仍有片段待回听'
        task['thirdLabel']=label
        if changes:
            if not manual(task):
                _remember(task,task['digest'],label,changed_words,windows,'auto')
            if changed_words:
                pick['fullLyrics']['status']='仍需回听' if review.needs_listen(pick) else '已局部修订'
            adjusted+=1
        notify(title+'　'+label,89+4*i/total,stage=stage,third_changed=adjusted)
    return total,adjusted
