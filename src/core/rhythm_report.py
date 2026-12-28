"""Update only the rhythm annotations of an existing offline review.

The player catalog omits lyric diagnostics, draft timelines and candidate
tables. Keep the original HTML for these rather than reconstructing them.
"""
import json
import re

import review


_TRACK = re.compile(r'<details data-mode="([^"]*)" data-hash="([0-9a-f]{64})"[^>]*>'
                    r'<summary><i>(\d+)</i>.*?</details>', re.S)
_PANEL = re.compile(r'<section><b>节拍与重拍</b>.*?</section>', re.S)
_SCORE = re.compile(r'<div class="score">(?:\d+|—)( / (?:\d+|—)<small>拍数 / 字词数</small></div>)'
                    r'<em>([^<]*)</em></summary>')
_WHY = re.compile(r'<div class="why"><b>待回听</b>　([^<]*)<small>([^<　]*)　([^<]*)</small></div>')
_REASON = '节拍或小节衔接待确认'
_WARNINGS = re.compile(r'<p>(?:节拍核查中断，保留原始(?:拍点|检测)。[^<]*|重拍依据不完整，未标记核查通过。)</p>')
_STRENGTH_WARNING = re.compile(r'<p>(?:节拍力度分析|听感分级)中断，本曲统一使用中拍提示。</p>')

# Only match the event's own text. Lyric contexts in <small>, quoted song
# titles or the embedded timelines can contain exactly the same phrases.
_OLD_EVENT = re.compile(
    r'<div class="event(?: alert)?"><button [^>]*><time>[^<]*</time></button>'
    r'(?:低频起音突出但原标为轻拍|原标重音但起音及音量偏弱|多次起音与节拍模型相符，将 \d+ 个轻灯调为普通灯)'
    r'[^<]*(?:<small>[^<]*</small>)?</div>')


def _require(ok):
    if not ok:
        raise ValueError('核对页与播放器曲目或节拍记录不符，已保留原播放器。')


def _replace(pattern, source, replacement):
    result, count = re.subn(pattern, replacement, source)
    _require(count == 1)
    return result


def _update_flags(row, song, rhythm, modes):
    """Merge pulse flags with existing lyric reasons, counting each track once."""
    score = _SCORE.search(row)
    why = _WHY.search(row)
    _require(score and bool(why) == ('listen' in modes))
    reasons = why[1].split(' · ') if why else []
    _require((_REASON in reasons) == ('pulse' in modes))
    base = why[2] if why else score[2]
    hint = why[3] if why else '请优先点击橙色时间，回听可疑片段。'
    if not rhythm['complete']:
        base = '核查未完成'
    elif base == '核查未完成':
        lyrics = song['fullReview'].get('lyrics', {})
        if lyrics.get('complete') or lyrics.get('skipped'):
            if 'beats' in modes:
                base = '仅节拍'
            elif 'check' in modes:
                base = '演唱者待核'
            else:
                base = '本地歌词' if song.get('lyricEvidence',{}).get('status')=='local' else '参考歌词'
    reasons = [reason for reason in reasons if reason != _REASON]
    pending = review.rhythm_pending({'fullRhythm':rhythm})
    if pending:
        reasons.append(_REASON)
    # Keep existing gap counts or timing-specific lyric badges.
    label = score[2] if why else '待回听'
    if not reasons:
        label = base
    count = str(rhythm['beats']) if rhythm['complete'] else '—'
    row = _replace(_SCORE, row, lambda m:
                   f'<div class="score">{count}{m[1]}<em>{label}</em></summary>')
    note = ('<div class="why"><b>待回听</b>　'+' · '.join(reasons)+
            f'<small>{base}　{hint}</small></div>') if reasons else ''
    if why:
        row = _replace(_WHY, row, lambda m:note)
    elif note:
        marker = re.search(r'</script>(?:<p class="source-state">[^<]*</p>)?',row)
        _require(marker)
        row = row[:marker.end()] + note + row[marker.end():]
    tags = [tag for tag in modes if tag not in ('listen','pulse')]
    pos = next((i for i,tag in enumerate(tags) if tag in ('gaps','restored','edit')),len(tags))
    tags[pos:pos] = (['pulse'] if pending else []) + (['listen'] if reasons else [])
    row = row.replace('data-mode="'+' '.join(modes)+'"', 'data-mode="'+' '.join(tags)+'"', 1)
    return row, bool(reasons), pending


def refresh(raw, songs, reviews, strength_only):
    """Reconcile a generated report with the same ordered list of recordings."""
    header, sep, body = raw.decode('utf8').partition('<main>')
    body, end, footer = body.partition('</main>')
    _require(sep and end and songs and len(songs)==len(reviews))
    rows = []
    checked = listen = pulse = 0
    cursor = 0
    for item in _TRACK.finditer(body):
        index = len(rows)
        _require(item.start()==cursor and index<len(songs))
        cursor = item.end()
        song, rhythm = songs[index], reviews[index]
        _require(item[2][:20]==song['key'] and int(item[3])==song['id']==index+1)
        row = _STRENGTH_WARNING.sub('',item[0])
        if strength_only:
            # No grid review ran. Retain all original pulse evidence and flags.
            def clean(m):
                summary, close, events = m[0].partition('</p>')
                summary = re.sub(r' · 调整 \d+ (?:个拍灯力度|拍的听感分级)(?= · |$)','',summary,count=1)
                return summary + close + _OLD_EVENT.sub('',events)
            row = _replace(_PANEL,row,clean)
        else:
            _require(rhythm and rhythm['beats']==len(song['beats']))
            _, found, script = row.partition('<script type="application/json">')
            _require(found)
            timeline = json.loads(script.partition('</script>')[0])
            _require(isinstance(timeline,list))
            # Render exactly the same panel as a full run, using the preserved
            # timeline for nearby-line context without touching its encoding.
            audit = review._audit({'fullRhythm':rhythm},{'fullLyrics':{'skipped':True}},timeline)
            panel = _PANEL.search(audit)[0]
            row = _replace(_PANEL,row,lambda m:panel)
            if rhythm['complete']:
                row = _WARNINGS.sub('',row)
                checked += 1
            row, waiting, flagged = _update_flags(row,song,rhythm,item[1].split())
            listen += waiting
            pulse += flagged
        rows.append(row)
    _require(cursor==len(body) and len(rows)==len(songs))
    if not strength_only:
        for prefix, value, suffix in (('<p>节拍已查 ',checked,' 首'),
                                      ('歌词或节拍待回听 ',listen,' 首'),
                                      ('<button data-mode="listen">待回听 · ',listen,'</button>'),
                                      ('<button data-mode="pulse">节拍待辨 · ',pulse,'</button>')):
            header = _replace(re.escape(prefix)+r'\d+'+re.escape(suffix),header,
                              prefix+str(value)+suffix)
    return (header+sep+''.join(rows)+end+footer).encode('utf8')
