"""Synchronize the selected review row and the counters above the playlist."""
import json
import html
import re

import review
import rhythm_report as rr

_EVENT=re.compile(r'<div class="event( alert)?"><button [^>]*data-time="([\d.]+)"[^>]*>'
                  r'<time>(.*?)</time></button>([^<]*)(?:<small>.*?</small>)?</div>',re.S)
_TIMELINE=re.compile(r'(<script type="application/json">).*?(</script>)',re.S)
_KINDS=(('拍序由','splice'),('与同曲相似','repeat'),('连续起音区','untracked'),
        ('开头空档','missingPulse'),('间隔近两拍','missingPulse'),('连续拍距','phaseAmbiguity'),('起音明确','phaseAmbiguity'),
        ('相邻拍距','spacing'),('此处由每组','meter'),('局部计数','phaseAmbiguity'))

def _item(match, pulse):
    alert, at, span, text=match.groups()
    start=end=float(at)
    if ' – ' in span:
        minutes, sec=span.split(' – ')[-1].split(':')
        end=int(minutes)*60+float(sec)
    detail=html.unescape(text)
    if pulse:
        kind=next((k for prefix,k in _KINDS if detail.startswith(prefix)),None)
        if not kind:
            if '小节位置未定' in detail:kind='unknown'
            elif '接近半拍' in detail:kind='fastRun'
            else:kind='phaseAmbiguity' if alert else 'note'
    else:
        kind=detail.split(' · ')[0]
    return dict(start=start,end=end,kind=kind,detail=detail)

def diagnostics(row,song=None):
    data=(song or {}).get('reviewData')
    if data is not None:
        return data.get('rhythm',[]),data.get('lyrics',[])
    panel=rr._PANEL.search(row)
    if not panel:
        raise ValueError('核对页缺少本曲节拍记录。')
    pulse=[_item(m,True) for m in _EVENT.finditer(panel[0])]
    timing=[]
    for block in re.findall(r'<section><b>[^<]*(?:时间与拖音|逐字对唱|未完整显示|未配词复查)[^<]*</b>.*?</section>',row,re.S):
        for m in _EVENT.finditer(block):
            if not m[1]:continue
            e=_item(m,False)
            title=block.partition('</b>')[0]
            if '未完整显示' in title:
                e['kind']=review._SOURCE_GAP
            elif '时间与拖音' in title or any(w in m[4] for w in ('校时','起唱','亮字','拖音')):
                e['kind']='历史校时提示'
            elif not review._pending(e):
                e['kind']='空白唱段待辨' if '未配词复查' in title else '历史回听提示'
            timing.append(e)
    return pulse,timing

def _recount(header,body):
    groups=[m[1].split() for m in rr._TRACK.finditer(body)]
    def count(tag):return sum(tag in g for g in groups)
    def tally(prefix,number):
        nonlocal header
        header=re.sub(re.escape(prefix)+r'\d+',lambda _:prefix+str(number),header,count=1)
    # Older linked players predate the unmatched filter.
    if count('unmatched') and '<button data-mode="unmatched"' not in header:
        header=header.replace('<button data-mode="listen">',
                              '<button data-mode="unmatched">未匹配歌词 · 0</button><button data-mode="listen">',1)
    for tag in ('listen','pulse','gaps','restored','unmatched',*review._EDITIONS):
        header=re.sub('(<button data-mode="'+tag+r'">[^<>]*? · )\d+',
                      lambda m:m[1]+str(count(tag)),header,count=1)
    tally('歌词或节拍待回听 ',count('listen'))
    for tag,label in [('beats','仅节拍'),('check','演唱者待核')]:
        header=re.sub(r'\d+ 首'+label,str(count(tag))+' 首'+label,header,count=1)
    scores=re.findall(r'<div class="score">([^ <]+) / ([^ <]+)<small>',body)
    for k,label in enumerate(('节拍已查 ','歌词已查 ')):
        if len(scores)==len(groups):
            tally(label,sum(v[k]!='—' for v in scores))
    return header

def record(song,pulse,issues,action,lyric_changed):
    """Store typed residuals independently of the wording of the HTML report."""
    state=dict(song.get('reviewData') or {})
    if lyric_changed:
        if not song.get('lrc'):
            from refine_lyrics import empty_lyrics
            manual_empty=action=='remove' or (state.get('meta') or {}).get('manualEmpty')
            song.update(empty_lyrics(song,manual_empty))
            song['reviewData']['rhythm']=pulse
            return
        song.pop('instrumental',None)
        if action=='version':
            state=song.pop('_selection',{})
        from third_pass import update_gaps
        detail=dict(song['fullReview']['lyrics'])
        update_gaps(detail,issues)
        if action in ('replace','remove','insert') and (detail.get('sourceAudit') or {}).get('policy'):
            # The installed player contains no duplicate copy of the source.
            # A manual text change invalidates the earlier automatic percentage.
            detail['sourceAudit']=dict(detail['sourceAudit'],incomplete=True)
        if detail.get('complete'):
            detail['status']='已更新，仍有片段待回听' if any(map(review._pending,issues)) else '已更新'
        song['fullReview']=dict(song['fullReview'],lyrics=detail)
    song['reviewData']=dict(state,lyrics=issues,rhythm=pulse)


def _lyric_row(original,song,task,pulse,issues,version):
    data=song['fullReview']
    state=song['reviewData']
    has_lyrics=bool(song.get('lrc'))
    lyrics=dict(data['lyrics'],issues=issues if has_lyrics else [],changes=state.get('changes',[]) if has_lyrics else [])
    task=dict(task,identity=task.get('identity') or dict(title=song['title'],singer=song['singer'],dance=song['dance']),
              clues=task.get('clues',[]))
    audio=dict(duration=song['duration'],fullRhythm=dict(data['rhythm'],issues=pulse))
    evidence=song.get('lyricEvidence') or {}
    online=evidence.get('status') in ('partial','online')
    choice=dict(song,fullLyrics=lyrics,mode='online' if online else 'local',
                stats=state.get('flags',{'partial':evidence.get('status')=='partial'}),
                record=dict(provider=evidence.get('source'),artistConflict=evidence.get('checkArtist')),
                local_name=song.get('label') or '单曲歌词',lines=lyrics['lines'])
    choice.update(state.get('meta',{}))
    if not has_lyrics:
        choice.update(mode='beats',instrumental=bool(song.get('instrumental')),record={},stats={})
    elif choice['mode']=='beats':
        choice['mode']='local'
    row=rr._TRACK.search(review.page_html([(task,audio,choice)],{},True))[0]
    if not version and has_lyrics:
        # Preserve the original A/B draft and candidate table, neither of
        # which should change when a single displayed line is corrected.
        draft=re.search(r'<script class="draft".*?</script><button class="switch".*?</button>',original,re.S)
        if draft:
            row=row.replace('<button class="show"',draft[0]+'<button class="show"',1)
        mark='<p>检索依据'
        if mark in original and mark in row:
            row=row.partition(mark)[0]+mark+original.partition(mark)[2]
    return row


def update(raw,item,song,task,action,label,pulse,lyrics,regions,beat_changed,lyric_changed):
    head,_,body=raw.decode('utf8').partition('<main>')
    body,_,tail=body.partition('</main>')
    row=item[0]
    if lyric_changed:
        if song.get('lrc') and not review._timeline(song):raise ValueError('本曲校词后没有可用时间轴。')
        row=_lyric_row(row,song,task,pulse,lyrics,action=='version')
    elif beat_changed:
        rows=json.loads(_TIMELINE.search(row)[0].split('>',1)[1].split('</script>',1)[0])
        r=dict(song['fullReview']['rhythm'],issues=pulse)
        audit=review._audit({'fullRhythm':r},{'fullLyrics':{'skipped':True}},rows)
        panel=rr._PANEL.search(audit)[0]
        row=rr._replace(rr._PANEL,row,lambda _:panel)
        row=rr._update_flags(row,song,r,item[1].split())[0]
    row=re.sub(r'<p class="third-pass">.*?</p>','',row,flags=re.S)
    row=row.replace('</script>','</script><p class="third-pass">'+review.e(label)+'</p>',1)
    body=body[:item.start()]+row+body[item.end():]
    return (_recount(head,body)+'<main>'+body+'</main>'+tail).encode('utf8')
