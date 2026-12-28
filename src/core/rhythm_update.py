"""Regrade an existing grid or re-detect beats, retaining the lyric timeline."""
from collections import Counter
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
import os

import display_update as player
from rhythm_pass import compute, TIMELINE_FIELDS
from rhythm_report import refresh


def revise(song, fields, review):
    result = dict(song, **fields)
    if review is None:
        counts = Counter(fields['beatLevels'])
        summary = dict(song['fullReview']['rhythm'])
        summary['levels'] = {k: counts[k] for k in ('strong','normal','light')}
        summary.pop('accentChanges', None)
    else:
        for k in ('beatRepair', *TIMELINE_FIELDS):
            if k not in fields:
                result.pop(k, None)
        summary = {k:v for k,v in review.items() if k not in ('issues','changes','cached')}
    result['fullReview'] = dict(song['fullReview'], rhythm=summary)
    if review is not None and 'reviewData' in song:
        result['reviewData']=dict(song['reviewData'],rhythm=review.get('issues',[]))
    return result


def prepare(folder, archive, mode, notify, cancel):
    from flow import free_mb, resources
    from gpu_dispatch import running
    grade = mode == 'strength-only'
    action = '听感分级' if grade else '检测节拍'
    reviews = []
    page = archive.read('歌词核对.html')

    def edit(songs):
        paths = player.check_recordings(folder, archive, songs, cancel)
        edited={}
        if not grade and any((s.get('refinement') or {}).get('beats') for s in songs):
            from third_pass import restore_beats,manual
            from refine_report import diagnostics
            from rhythm_report import _TRACK
            for m in _TRACK.finditer(page.decode('utf8')):
                s=songs[int(m[3])-1]
                fixed=manual(s)
                if fixed.get('beats') and fixed.get('digest')==m[2]:
                    edited[s['id']]=dict(s,_rhythmIssues=diagnostics(m[0],s)[0])
        n = len(songs)
        available = free_mb()
        workers = min(3, resources(n, os.cpu_count(), available)[0])
        device = nullcontext() if grade else running(player.HOME, available, notify)
        notify(f'{n} 首 · {action}，保留歌词。', 8, stage=action)
        updated = []
        with device as refresh, ThreadPoolExecutor(max_workers=workers) as pool:
            # Keep the original playlist order, including any repeated recordings.
            jobs = [pool.submit(compute, path, song, grade, cancel)
                    for path,song in zip(paths,songs)]
            try:
                for i,(song,job) in enumerate(zip(songs,jobs),1):
                    cancel()
                    if refresh:
                        from resource_policy import memory
                        refresh(*memory())
                    fields,review = job.result()
                    result=revise(song,fields,review)
                    if i in edited:
                        result,issues=restore_beats(result,edited[i],review['issues'])
                        review=dict(result['fullReview']['rhythm'],issues=issues)
                        if 'reviewData' in result:
                            result['reviewData']=dict(result['reviewData'],rhythm=issues)
                    if not grade:
                        import refine_beats
                        protected=edited[i]['refinement']['beats'] if i in edited else []
                        if refine_beats.needs_work(review,protected):
                            plan=dict(action='auto',issues=review['issues'],protected=protected)
                            try:
                                revised=refine_beats.apply(result,plan,paths[i-1],cancel)
                            except (ValueError,RuntimeError,OSError) as exc:
                                cancel()
                                notify('《'+song['title']+'》　沿用全曲核拍结果。'+str(exc)[:80])
                            else:
                                if revised is not result:
                                    result=revised
                                    issues=result.pop('_rhythmIssues')
                                    result.pop('_rhythmRanges',None)
                                    review=dict(result['fullReview']['rhythm'],issues=issues)
                                    if 'reviewData' in result:
                                        result['reviewData']=dict(result['reviewData'],rhythm=issues)
                    updated.append(result)
                    reviews.append(review)
                    notify(f"{i}/{n}　《{song['title']}》{action}完成", 8+80*i/n,
                           stage=f'{action} {i}/{n}', finished=i)
            finally:
                for job in jobs:
                    job.cancel()
        return updated

    songs, patch = player.changes(archive, cancel, edit, refresh_display=not grade)
    updated = refresh(page, songs, reviews, grade)
    if updated != page:
        patch['歌词核对.html'] = updated
    return songs, patch
