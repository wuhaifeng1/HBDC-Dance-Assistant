"""Standalone offline review. Only user-activated HTTPS links leave the page."""
import json,re
from html import escape
from math import isfinite
from urllib.parse import urlsplit
from video_lookup import links
from collections import Counter

_SOURCE_GAP='原词未完整显示'
_GAP_REASON='已找到原词，时间段内未完整显示'
_GAP_LABEL='有原词，未完整显示'
_SOURCE_TIME='原词时间待校'
_ESTIMATE_REASON='估算时间待回听'
_AUDIT_FAILED='原词完整性核查未完成'
_UNMATCHED='未匹配歌词，需人工判断是否为器乐曲'
_RESTORED={'原词复核补词','复唱短应答'}
_TIMING={'换句或拖音待回听','字词时间待回听','多处字词时间有分歧',_ESTIMATE_REASON}
_EDITIONS={'direct':'原版时间轴','speed':'整体变速','cut':'剪辑分段','variant':'其他编排','unknown':'依据不足'}

def _source_groups(v):
    """Each event belongs to one panel. A successful repair isn't a new alert."""
    groups={'gaps':[],'restored':[],'timing':[],'other':[]}
    for item in v.get('issues',[])+v.get('changes',[]):
        kind=item.get('kind')
        if kind==_SOURCE_GAP:group='gaps'
        elif kind in _RESTORED:group='restored'
        elif _reason(item) in _TIMING:group='timing'
        else:group='other'
        groups[group].append(item)
    return groups

def _source_coverage(v):
    """Report the selected source's text coverage, independent of ASR timing."""
    data=v.get('sourceAudit') or {}
    policy=data.get('policy')
    if policy not in ('direct','speed','cut'):return ''
    n,total=data.get('matched'),data.get('words')
    if (data.get('incomplete') or not isinstance(n,int) or not isinstance(total,int)
            or total<=0 or not 0<=n<=total):
        return _AUDIT_FAILED
    scope='保留唱段原词' if policy=='cut' else '原词'
    # Never round the final missing word up to 100%.
    percent='100%' if n==total else f'{min(99.99,100*n/total):.2f}%'
    return f'{scope}覆盖率 {percent}'

def _source_summary(v):
    data=v.get('sourceAudit') or {}
    coverage=_source_coverage(v)
    if coverage:
        if coverage==_AUDIT_FAILED:
            msg=coverage+'。请对照原词核对投屏内容。'
        else:
            n,total=data['matched'],data['words']
            msg=f'{coverage}（{n} / {total} 个字词）。'
            if n<total:msg+=f'还有 {total-n} 个字词未匹配。'
        count=(sum(item.get('kind')==_SOURCE_TIME for item in v['issues'])
               if 'issues' in v else data.get('estimatedLines'))
        if count:msg+=f'有 {count} 行使用估算时间，请回听校准。'
        return '<p class="source-proof">'+e(msg)+'</p>'
    parts=[]
    if data.get('words'):
        parts.append(f"选中的原词中有 {data['words']} 个字词可按版本和时间比对。"
                     f"初稿对应 {data['initialMatched']} 个，成品对应 {data['matched']} 个。")
    if data.get('restored'):parts.append(f"本次原词复核补回 {data['restored']} 个字词。")
    if data.get('beatAssisted'):parts.append(f"其中 {data['beatAssisted']} 段用节拍辅助定位。")
    return '<p class="source-proof">'+e(''.join(parts))+'</p>' if parts else ''

def _reason(item):
    """Distinguish potential omissions and replacements from ordinary tuning."""
    kind=item.get('kind','')
    if kind==_SOURCE_TIME:return _ESTIMATE_REASON
    if kind=='历史校时提示':return '字词时间待回听'
    if kind=='历史回听提示':return '唱词待回听'
    if kind=='原曲位置待核':return '原曲位置或剪接待确认'
    if kind==_SOURCE_GAP:return _GAP_REASON
    if item.get('checkHead'):return '快唱句首补词待确认'
    if item.get('partialPickup'):return '复唱句首待辨'
    if kind=='短句复唱':return '短句复唱待确认'
    if kind=='连续口号':return '连续口号次数待确认'
    if kind=='句界起唱待辨':return '换句或拖音待回听'
    if kind in ('原词缺口待听辨','重复段短词差异','疑似缺段'):return '可能漏词'
    if kind=='原词补字':return '补回字词待确认'
    if kind in ('单行校时回退','亮字时间过短','整行均分，需听辨拖音','局部校时未采用'):return '字词时间待回听'
    if kind=='空白唱段待辨':return '空白段有发声线索，需核对'
    if kind=='同段唱词分歧':return '主唱位置待核'
    if kind=='声部冲突待辨':return '应答或叠唱待辨'
    if kind=='参考唱段待辨':return '参考版本有未显示唱句'
    if kind=='保留原段':return '修订未通过复验'
    if kind in ('无歌词区间有听写线索','补词依据不足','候选歌词与邻句冲突','句间疑似漏词，未自动补入'):
        return '可能漏词'
    if kind=='重复唱段依据不足，请复听':return '重复唱段待确认'
    if kind=='复核错句':return '换词后待确认'
    if kind=='剪辑版较长空白，已保留本地歌词':return '剪辑版有较长空白'
    if kind.startswith('本句发声依据不足'):
        return '整句发声依据不足'
    if kind in ('弱词或相邻行冲突','不同窗口结论不一致','缺少有效发声证据',
                '均分位置证据不足','叠唱冲突','本地时间保留，发声位置有分歧'):
        if (item.get('words') or 0)>=3:
            return '多处字词时间有分歧'

def _pending(item):
    # A completed edit, a breath or a single highlight is not an outstanding
    # review task. Keep the edit history available in the expanded report.
    reason=_reason(item)
    if item.get('kind') in ('历史校时提示',_SOURCE_TIME):return reason
    # A whole-line rollback or a measurable bad cue is actionable even
    # on short lines. A single weak word by itself is still not a task.
    if (item.get('kind') in ('单行校时回退','句界起唱待辨','亮字时间过短','整行均分，需听辨拖音')
            and item.get('end',0)>item.get('start',0)):
        return reason
    if reason in _TIMING and (item.get('words') or 0)<3:
        return None
    return reason

def version_reasons(p):
    if p.get('mode')=='beats':return []
    s=p.get('stats') or {}
    r=p.get('record') or {}
    why=[]
    if s.get('partial'):why.append('仅部分唱段有歌词')
    if p.get('mode')=='online':
        if r.get('artistConflict'):why.append('演唱者与参考来源不符')
        if r.get('titleMatch') is False:why.append('参考曲名待核')
    if s.get('pass') is False:why.append('实唱匹配未通过')
    return why

def _reasons(p):
    v=p.get('fullLyrics') or {}
    if p.get('mode')=='beats':
        # Absence of a transcription is not proof of an instrumental.
        if (p.get('sourceComparison') or {}).get('pending'):return ['已有多站核对的原词，待定位唱段']
        return [] if p.get('instrumental') else [_UNMATCHED]
    data=v.get('sourceAudit') or {}
    why=[_GAP_REASON] if data.get('missingSpans') else []
    coverage=_source_coverage(v)
    if coverage==_AUDIT_FAILED:why.append(_AUDIT_FAILED)
    elif coverage and not why and data['matched']<data['words']:
        why.append('部分原词未匹配')
    why.extend(version_reasons(p))
    if not v.get('complete') or any(not msg.startswith(('节拍','重拍')) for msg in p.get('reviewWarnings') or []):
        why.append('歌词核查未完成')
    for item in v.get('issues',[]):
        reason=_pending(item)
        if reason and reason not in why:why.append(reason)
    return why

_PULSE_FLAGS={'unknown','splice','missingPulse','fastRun','phaseAmbiguity','repeat','untracked','noPulse','modelUnavailable'}

def rhythm_pending(a):
    r=a.get('fullRhythm') or {}
    return bool(r.get('unnumbered')) or any(v.get('kind') in _PULSE_FLAGS for v in r.get('issues',[]))

def needs_listen(p):
    return bool(_reasons(p))

def e(s):return escape(str(s or ''),quote=True)
def seconds(d):return '%02d:%02d'%divmod(round(float(d)),60) if d else '—'
def link(u,label):
    if not isinstance(u,str) or '\\' in u or any(ord(c)<32 for c in u):return e(label)
    try:domain=(urlsplit(u).hostname or '').lower()
    except (TypeError,ValueError):return e(label)
    if not domain or not u.startswith('https://') or not any(domain==h or domain.endswith('.'+h) for h in ('lrclib.net','music.163.com','kugou.com','bilibili.com','douyin.com','so.com','bing.com')):return e(label)
    return '<a target="_blank" rel="noopener noreferrer" href="'+e(u)+'">'+e(label)+' ↗</a>'

def _selected_record(c,record):
    """Never attach a previous edition's URL or metadata to a new selection."""
    site=c.get('selected')
    number=c.get('id')
    if not site or number is None:return record
    for ref in (record,*(c.get('references') or ())):
        if isinstance(ref,dict) and ref.get('provider')==site and str(ref.get('id'))==str(number):
            return ref
    return dict(provider=site,id=number)

def _source_comparison(p):
    """One label per provider, separate from projection coverage and timing."""
    c=p.get('sourceComparison') or {}
    if not isinstance(c,dict) or (p.get('mode')=='beats' and not c.get('pending')):return '',''
    status=c.get('status')
    if status not in ('多源一致','多源互证','版本有差异','单一来源'):return '',''
    record=_selected_record(c,p.get('record') or p.get('sourceRecord') or {})
    selected=c.get('selected') or record.get('provider')
    ident=c.get('id') or record.get('id')
    if not isinstance(selected,str) or not selected:return '',''
    sites={}
    for ref in c.get('references') or ():
        if not isinstance(ref,dict):continue
        name=ref.get('provider')
        if not isinstance(name,str) or not name:continue
        if name==selected and ident and str(ref.get('id'))!=str(ident):continue
        sites.setdefault(name,ref.get('url'))
    for name in c.get('providers') or ():
        if isinstance(name,str) and name:sites.setdefault(name,None)
    url=sites.pop(selected,None) or record.get('url')
    main=link(url,selected+(' #'+str(ident) if ident else ''))
    others='、'.join(link(u,name) for name,u in sites.items())
    extra='　·　对照 '+others if others else ''
    return status,'<p class="source-comparison">原词来源　'+main+extra+'</p>'

def pct(value):return f'{value:.0%}' if value!=None else '—'
def stamp(value):
    sec,cs=divmod(round(100*float(value)),100)
    return '%02d:%02d.%02d'%(sec//60,sec%60,cs)

def _edition_mode(v):
    # Filenames, duration differences and older editionMap entries are hints only.
    mode=(v.get('editionMatch') or {}).get('mode')
    return mode if mode in _EDITIONS else 'unknown'

def _edition_label(mode):
    return _EDITIONS[mode]+('（推测）' if mode in ('speed','variant') else '')

def _edition_panel(v,mode):
    match=v.get('editionMatch') or {}
    reason=match.get('reason') or {
        'direct':'可沿用原词的时间轴定位。',
        'speed':'舞曲与参考词的时间差可能来自整体速度变化，请对照开头、中段和结尾回听。',
        'cut':'原词与舞曲需分段对应。',
        'variant':'录音的唱段顺序或重复次数可能与参考词不同，请回听衔接处。',
        'unknown':'现有记录不足以判断原词与舞曲的时间关系。'}[mode]
    head=f'<div class="edition-map"><b>{_edition_label(mode)}</b>　{e(reason)}'
    policy=(v.get('sourceAudit') or {}).get('policy')
    if policy in ('direct','speed','cut'):
        head+=(' 按剪辑保留的唱段配词。' if policy=='cut' else ' 按整首原词配词。')+'听写只用于匹配和定位。'
    elif v.get('sourceWindows'):
        head+=f" 已按原曲位置保留 {e(v['sourceWindows'])} 段原词，听写用于定位和校时。"
    if mode=='unknown':return head+'</div>'
    spans=[]
    for seg in match.get('segments') or ():
        try:
            src,end,dst,stop=(float(seg[k]) for k in ('src','end','dst','stop'))
            if not (0<=src<end and 0<=dst<stop and isfinite(end) and isfinite(stop)):continue
        except (KeyError,TypeError,ValueError,OverflowError):continue
        evidence=f"{e(seg['anchors'])} 处对应" if seg.get('anchors') else ''
        scale=seg.get('scale')
        if mode=='speed' and isinstance(scale,(int,float)) and isfinite(scale) and scale>0 and round(scale,3)!=1:
            evidence+=(' · ' if evidence else '')+f'原词每 1 秒约对应舞曲 {scale:.3f} 秒'
        if seg.get('beat'):evidence+=' · 节拍辅助' if evidence else '节拍辅助'
        spans.append((dst,f'<li><span>{stamp(src)}–{stamp(end)}</span> → '
                     f'<button class="segment-time" data-time="{dst:.3f}" title="提前 2 秒播放">'
                     f'{stamp(dst)}–{stamp(stop)}</button><small>{evidence}</small></li>'))
    if spans:
        label='参考录音时间' if match.get('title') else '原词时间'
        head+=('<small>'+label+' → 舞曲时间　仅示意可对应的大致范围，不代表精确剪辑点。</small><ol>'+
               ''.join(row for _,row in sorted(spans,key=lambda pair:pair[0]))+'</ol>')
    return head+'</div>'

def _timeline(p):
    """Compact copy of the projection's actual lyric and overlap times, in ms."""
    if p.get('mode')=='beats' or not p.get('lrc'):return []
    from ctc_clock import cues
    try:
        rows=cues(p['lrc'])
        for entry in p.get('noteOverlap') or []:
            row=rows[entry['line']]
            if len(row['words'])==len(entry['times']):
                for word,s in zip(row['words'],entry['times']):word['start']=s
        stops={(z['line'],z['word']):round(z['end']*1000) for z in p.get('fillStops') or []}
        main=[[round(r['words'][0]['start']*1000),round(r['end']*1000),
               [[round(w['start']*1000),w['text']]+([stops[i,j]] if (i,j) in stops else [])
                for j,w in enumerate(r['words'])]] for i,r in enumerate(rows)]
        side=[[round(z['start']*1000),round(z['end']*1000),
               [[round(z['start']*1000),'副行　'+z['text']]]] for z in p.get('backing') or []]
        return sorted(main+side,
                     key=lambda line:line[0])
    except (IndexError,ValueError,TypeError,KeyError,OverflowError):
        # A failed check must still produce a report and allow local playback.
        return []

def _context(rows,time):
    if not rows:return ''
    ms=round(time*1000)
    def text(row):
        return ''.join(w[1] for w in row[2]).strip()
    active=[text(row) for row in rows if row[0]<=ms<row[1]]
    if active:return ' ／ '.join(active)
    # Do not label a silent gap with words that belong to a different phrase.
    j=next((i for i,row in enumerate(rows) if row[0]>ms),len(rows))
    before='上句「'+text(rows[j-1])+'」' if j else ''
    after='下句「'+text(rows[j])+'」' if j<len(rows) else ''
    return '　'.join(s for s in (before,after) if s)

def _audit(a,p,rows):
    r=a.get('fullRhythm') or {}
    v=p.get('fullLyrics') or {}
    pending={id(item) for item in v.get('issues',[]) if _pending(item)}
    def panel(title,description,events):
        out=['<section><b>'+title+'</b><p>'+e(description)+'</p>']
        for item in sorted(events,key=lambda item:item['start']):
            time=stamp(item['start'])
            if item.get('end',0)>item['start']+.01:time+=' – '+stamp(item['end'])
            detail=item.get('detail') or item['kind']
            if item['kind']==_SOURCE_GAP and item.get('sourceText') and '原词「'+item['sourceText']+'」' not in detail:
                detail='原词「'+item['sourceText']+'」未在附近完整显示，请核对实唱与投屏。'
            if item.get('detail') and item['kind'] in ('原词补字','原词补行','原词缺口待听辨','乐句起止校时','句界起唱待辨',_SOURCE_GAP,_SOURCE_TIME,*_RESTORED):
                detail=item['kind']+' · '+detail
            if item.get('detail') and item.get('kind')=='复核错句':detail='复核错句 · '+detail
            if item.get('words'):detail+=f" · {item['words']} 个字词"
            flag=' alert' if id(item) in pending or item.get('kind') in _PULSE_FLAGS else ''
            context=_context(rows,item['start'])
            nearby='<small>'+e(context)+'</small>' if context else ''
            out.append(f'<div class="event{flag}"><button class="seek" data-time="{float(item["start"]):.3f}" title="提前 2 秒播放"><time>{time}</time></button>{e(detail)}{nearby}</div>')
        out.append('</section>')
        return ''.join(out)
    pulse='节拍核查未完成'
    if r.get('complete'):
        pulse=f"{r['beats']} 拍 · {r.get('barsAfter',r['bars'])} 个完整小节 · 调整 {r['changed']} 个拍位"
        if r.get('countSections'):pulse+=f" · 局部计数调整 {r['countSections']} 段"
        if r.get('accentChanges'):pulse+=f" · 调整 {len(r['accentChanges'])} 拍的听感分级"
        if r.get('inserted') or r.get('removed'):pulse+=f" · 补 {r['inserted']} 拍，删 {r['removed']} 拍"
        if r.get('unnumbered'):pulse+=f" · {r['unnumbered']} 拍的小节位置待定"
    if v.get('skipped'):
        if p.get('instrumental') or not v.get('issues'):
            return '<div class="audit">'+panel('节拍与重拍',pulse,r.get('issues',[]))+'</div>'
        return ('<div class="audit">'+panel('节拍与重拍',pulse,r.get('issues',[]))+
                panel('未配词复查','无可靠歌词，保留节拍。听写线索仅供定位。',v.get('issues',[]))+'</div>')
    words='歌词核查未完成'
    if v.get('complete'):
        words=f"成品 {v['lines']} 行、{v['words']} 个字词，初次逐字核查有 {v['aligned']} 个发声对应"
        if not v.get('verifiedPrefix'):
            words+=' · 沿用本地时间' if v.get('locked') else f" · 调整 {v['changed']} 个字词的时间"
        if v.get('verifiedPrefix'):words+=f" · 依据本版录音重建开头至剪辑终点的歌词，原有 {v['inputWords']} 个字词"
        elif v.get('autoEmbedded'):words+=" · 按本版录音校正内嵌词，剪接处请回听"
        if v.get('added'):words+=f" · 补 {v['added']} 行"
        if v.get('joins'):words+=f" · 合并 {v['joins']} 处相邻或重叠片段"
        quick=v.get('quickReview')
        if quick:
            if quick.get('locked'):
                words=f"成品 {v['lines']} 行、{v['words']} 个字词 · 已核对全曲时长与逐字顺序，保留指定时间"
            else:
                words+=f" · 全曲快查后复核 {quick['timingLines']} 行时间、{quick['missingSections']} 处歌词对应"
    version=p.get('local_name') if p.get('mode')=='local' else ('已选用参考歌词' if p.get('mode')=='online' else '没有通过核对的版本')
    if v.get('editionAnchors'):
        version+=f" · {v['editionAnchors']} 句与本版时间接近，其中 {v['heardAnchors']} 句另有实唱起音对应"
    if v.get('editionChanges'):version+=f" · 核对原词补入 {v['editionChanges']} 个字词"
    check=v.get('editionMap') or {}
    if check.get('layouts'):
        version+=f" · {check['layouts']} 份分行或时间记录与本曲相符"
    if check.get('accepted'):
        version+=f" · {check['mode']}，{check['segments']} 段，{check['anchors']} 处匹配"
    if check.get('tried'):
        version+=f" · 分段查词 {check['tried']} 处，其中 {check['unconfirmed']} 处声音证据不足"
    if v.get('backingLines'):version+=f" · 另显 {v['backingLines']} 句应答或和声"
    if (p.get('recovery') or {}).get('partialOffset') is not None:
        version+=f" · 剪辑片段相对参考时间 {p['recovery']['partialOffset']:+.2f} 秒，仅局部采用"
    groups=_source_groups(v)
    out=['<p>'+e(msg)+'</p>' for msg in p.get('reviewWarnings') or []]
    if groups['gaps']:
        hint=('请点击时间，对照原词和投屏内容，核对这段的唱词与换句位置。' if _source_coverage(v)
              else '请对照完整原词，回听接点前后，定位本场保留的唱段。')
        out.append('<div class="source-gaps">'+panel('原词缺口 · 优先回听',
                   hint,groups['gaps'])+'</div>')
    if groups['restored']:
        out.append('<div class="source-restored">'+panel('已补回的片段',
                   '点击时间回听补入的唱词，可对照第一轮和成品。',groups['restored'])+'</div>')
    out.append('<p><b>歌词版本</b>　'+e(version)+'</p><div class="audit">')
    out.append(panel('节拍与重拍',pulse,r.get('issues',[])))
    out.append(panel('逐字对唱',words,groups['other']))
    if groups['timing']:
        out.append(panel('字词时间与拖音','听辨亮字、收尾和换句时间。',groups['timing']))
    return ''.join(out)+'</div>'
def page_html(results,net,offline):
    counts=Counter(p['mode'] for t,a,p in results)
    pending=sum(needs_listen(p) or rhythm_pending(a) for t,a,p in results)
    rhythm_count=sum(rhythm_pending(a) for t,a,p in results)
    more=sum(bool((p.get('record') or {}).get('artistConflict')) and p['mode']=='online' for t,a,p in results)
    pulses=sum(bool(a.get('fullRhythm',{}).get('complete')) for t,a,p in results)
    lyrics=sum(bool(p.get('fullLyrics',{}).get('complete')) for t,a,p in results)
    out=[HEAD,f'<header><div class="k">舞会助手　 /　 共 {len(results)} 首</div><h1>全曲核查 · 歌词与节拍</h1><p>节拍已查 {pulses} 首　·　歌词已查 {lyrics} 首　·　{counts["beats"]} 首仅节拍　·　{more} 首演唱者待核</p></header>']
    if any(_source_coverage(p.get('fullLyrics') or {}) for _,_,p in results):
        out.append('<p class="reference-note">播放器和本页使用同一份投屏歌词。原词覆盖率按字词统计，剪辑版只统计保留的唱段。'
                   '请另行回听标记的起唱和亮字时间。</p>')
    reused=sum(bool(p.get('fromDatabase')) for _,_,p in results)
    if reused:out.append(f'<p>本次直接从舞曲库读取 {reused} 首，未对这些录音重新查词或检测节拍。</p>')
    if offline and reused<len(results):out.append('<p>本次离线处理，未发起检索。点下方的站点链接可手动联网补查。</p>')
    elif net and not offline:
        out.append('<section><b>本次检索</b>　')
        for label,info in net.items():
            if label=='中文曲库':name='网易云 '+str(info.get('ne',0))+' 次 · 酷狗 '+str(info.get('kg',0))+' 次 · iTunes 曲名 '+str(info.get('ap',0))+' 次'
            else:name=label+' '+str(info.get('requests',0))+' 次'
            out.append('<span>'+e(name)+'</span>　')
        for v in net.values():
            msg=v.get('message') or v.get('reason')
            if '抖音公开索引 HTTP' in str(msg):msg='抖音公开索引在本次查询中返回跳转或访问限制，已停止该渠道。可以在曲目下方手动查询。'
            if msg:out.append('<small>'+e(msg)+'</small>')
        out.append('</section>')
    changed=sum(bool((p.get('fullLyrics') or {}).get('changedDraft')) for _,_,p in results)
    source=[]
    for _,_,p in results:
        v=p.get('fullLyrics') or {}
        groups=_source_groups(v)
        data=v.get('sourceAudit') or {}
        source.append((data.get('missingSpans') or len(groups['gaps']),
                       bool(data.get('restored') or groups['restored']),groups['gaps']))
    gaps=sum(bool(n) for n,_,_ in source)
    restored=sum(fixed for _,fixed,_ in source)
    editions=Counter(_edition_mode(p.get('fullLyrics') or {}) for _,_,p in results
                     if p['mode']!='beats' and not p.get('fromDatabase'))
    edition_filters=''.join(f'<button data-mode="{key}">{label} · {editions[key]}</button>'
                            for key,label in _EDITIONS.items())
    filters=f'<button data-mode="gaps">原词缺口 · {gaps}</button>' if gaps else ''
    if restored:filters+=f'<button data-mode="restored">已补词 · {restored}</button>'
    missing=sum(p['mode']=='beats' and not p.get('instrumental') for _,_,p in results)
    filters+=f'<button data-mode="unmatched">未匹配歌词 · {missing}</button>'
    out.append(f'''<p>歌词较初稿有变化 {changed} 首，歌词或节拍待回听 {pending} 首。已查包括沿用的舞曲库记录。展开曲目，点击时间可提前 2 秒回听。首次播放需选择本地原曲，音频仅在本机读取。</p>
<nav aria-label="筛选曲目"><button data-mode="all" class="active">全部</button>{filters}<button data-mode="listen">待回听 · {pending}</button><button data-mode="pulse">节拍待辨 · {rhythm_count}</button><button data-mode="edit">版本线索</button><button data-mode="beats">仅节拍</button><button data-mode="check">演唱者待核</button><button data-mode="lyrics">有歌词</button><input type="search" placeholder="搜索曲名、艺人或舞种" aria-label="筛选">
<div class="edition-filters" role="group" aria-label="按原词与舞曲的时间关系筛选">{edition_filters}</div></nav><main>''')
    for (t,a,p),(gap_count,fixed,gap_events) in zip(results,source):
        r=p.get('record') or {};d=t['identity'];m=p.get('stats') or {};mode=p['mode']
        check=mode=='online' and r.get('artistConflict')
        group='beats' if mode=='beats' else 'lyrics check' if check else 'lyrics'
        unmatched=mode=='beats' and not p.get('instrumental')
        if unmatched:group+=' unmatched'
        edition=_edition_mode(p.get('fullLyrics') or {})
        show_edition=mode!='beats' and not p.get('fromDatabase')
        if show_edition:group+=' '+edition
        why=_reasons(p)
        if rhythm_pending(a):
            why.append('节拍或小节衔接待确认')
            group+=' pulse'
        if why:group+=' listen'
        if gap_count:group+=' gaps'
        if fixed:group+=' restored'
        if mode!='beats' and (edition in ('speed','variant') or d.get('edited') or (r.get('duration') and abs(r['duration']-a['duration'])>8) or (p.get('fullLyrics') or {}).get('autoEmbedded')):
            group+=' edit'
        label='演唱者待核' if check else {'beats':'仅节拍','local':'本地歌词','online':'参考歌词'}[mode]
        if mode=='beats' and p.get('instrumental'):label='已确认器乐曲'
        beat=a.get('fullRhythm') or {};voc=p.get('fullLyrics') or {}
        if not beat.get('complete') or not(voc.get('complete') or voc.get('skipped')):label='核查未完成'
        parts=(str(beat['beats']) if beat.get('complete') else '—')+' / '+(str(voc['words']) if voc.get('complete') else '—')
        candidate='' if mode=='beats' else e(r.get('provider')) or ('本地' if mode=='local' else '')
        if mode=='beats':r={}
        track=d.get('title') or t['title']
        version=_edition_label(edition) if show_edition else ''
        comparison,sources=_source_comparison(p)
        descr=' · '.join(x for x in [t['dance'],t['singer'],seconds(a['duration']),version,comparison,_source_coverage(voc)] if x)
        rows=_timeline(p)
        data=json.dumps(rows,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')
        title=e(f'原词缺口 {gap_count} 段') if gap_count else '待回听' if why else label
        if unmatched:title='原词待定位' if (p.get('sourceComparison') or {}).get('pending') else '未匹配歌词'
        out.append(f'''<details data-mode="{group}" data-hash="{e(t.get('digest'))}" data-duration="{float(a['duration']):.4f}" data-file="{e(t.get('filename'))}" data-copy="{e(t.get('name'))}"><summary><i>{t['id']:02d}</i><div><b>{e(track)}</b><small>{e(descr)}</small></div><div class="src">{candidate}<small>{e(r.get('artistName'))}</small></div><div class="score">{e(parts)}<small>拍数 / 字词数</small></div><em>{title}</em></summary><article><script type="application/json">{data}</script>''')
        if t.get('thirdLabel'):
            out.append('<p class="third-pass">'+e(t['thirdLabel'])+'</p>')
        if why:
            hint='请回听原曲，核对歌词版本和时间。'
            if rows:hint='请逐句回听，核对歌词版本和时间。'
            if rhythm_pending(a) or any(_reason(item) for item in voc.get('issues',[])+voc.get('changes',[])):
                hint='请优先点击橙色时间，回听可疑片段。'
            if gap_events:
                hint='回听标记时段。确实缺词时，可在单曲优化中补词或改词。'
            elif unmatched:
                hint='请先回听。若有主唱，可在单曲优化中重新匹配歌词。'
            elif version_reasons(p):
                hint='先核对版本，可在单曲优化中重新匹配歌词。'
            elif rhythm_pending(a) and not needs_listen(p):
                hint='点击时间核对落拍。需要时可单独调整拍位或计数速度。'
            out.append('<div class="why"><b>待回听</b>　'+e(' · '.join(why))+'<small>'+e(label)+'　'+hint+'</small></div>')
        if voc.get('initialCoverage'):
            last=voc['coverage']
            summary=(f"第一轮 {voc['initialLines']} 行　→　成品 {voc['lines']} 行，副行 {last['side']} 句"
                     f"　·　复验 {last['words']} 个主行字词和 {last['gaps']} 处空白　·　{voc.get('status','已扫描')}")
            out.append('<p class="proof">'+e(summary)+'</p>')
        out.append(sources)
        out.append(_source_summary(voc))
        out.append('<div class="listen"><button class="choose">选择本地音频</button>')
        if gap_events:
            first=min(float(item['start']) for item in gap_events)
            out.append(f'<button class="first-gap" data-time="{first:.3f}" title="提前 2 秒播放">回听首处缺口　{stamp(first)}</button>')
        else:
            first=min((float(item['start']) for item in voc.get('issues',[]) if item.get('kind')==_SOURCE_TIME),default=None)
            if first is not None:
                out.append(f'<button class="segment-time" data-time="{first:.3f}" title="提前 2 秒播放">回听首处估时　{stamp(first)}</button>')
        if voc.get('changedDraft') and p.get('draft'):
            old=json.dumps(_timeline(p['draft']),ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')
            out.append('<script class="draft" type="application/json">'+old+'</script><button class="switch" aria-pressed="false">对照第一轮</button>')
        if rows:out.append('<button class="show" aria-expanded="false">逐句回听</button>')
        out.append('<small role="status">'+e(t.get('filename'))+'</small></div><div class="lines" hidden></div>')
        if show_edition:out.append(_edition_panel(voc,edition))
        if 'edit' in group:
            hint='版本线索仅供参考。' if edition in ('speed','variant') else '版本线索来自剪辑标记、时长差异或内嵌歌词校时。'
            out.append('<p>'+hint+'请回听首尾、接段和重复唱段。</p>')
        out.append(_audit(a,p,rows))
        if mode=='beats':
            out.append('<small>没有可靠歌词，本曲仅显示节拍。</small></article></details>')
            continue
        if m.get('partial'):out.append('<p>部分唱段有可靠依据，仅展示这些唱段。</p>')
        if check:out.append('<strong>歌单与候选演唱者有差异。仅借用对上的词句，时间按本地音频计算。</strong>')
        else:out.append('<strong>'+e(p.get('local_name') if mode=='local' else '选中参考词')+' · '+e(str(p.get('lines',0)))+' 行</strong>')
        out.append('<p>检索依据　'+e(' · '.join(x for x in [track,d.get('singer'),d.get('album'),t.get('library'),*dict.fromkeys(t.get('channels',[]))] if x))+'</p>')
        if p.get('reports'):
            out.append('<small>听写匹配率仅供辨认版本和定位。唱词按选定的原词核对。</small><div class="table"><table><tr><th>来源</th><th>曲名 / 演唱者</th><th>专辑</th><th>原时长</th><th>听写匹配</th><th>结果</th></tr>')
            for record,s,top in sorted(p['reports'],key=lambda x:(not x[2],-x[1]['score'])):
                decision='采用' if top and mode=='online' else '备选' if s['pass'] else '未采用'
                out.append('<tr><td>'+link(record['url'],record['provider'])+'</td><td>'+e(record['trackName'])+'<small>'+e(record['artistName'])+'</small></td><td>'+e(record['albumName'])+'</td><td>'+seconds(record['duration'])+'</td><td>'+pct(s['coverage'])+'</td><td>'+decision+'</td></tr>')
            out.append('</table></div>')
        for h in t['clues']:
            out.append('<p>视频线索　'+link(h['url'],h['provider'])+'　'+e(h['trackName'])+'　'+e(h['artistName'])+'</p>')
        out.append('<div class="links">手动补查　'+'　'.join(link(u,k) for k,u in links(track,d['singer'],d['dance']).items())+'</div></article></details>')
    candidates={t['id']:dict(candidates=p.get('candidates',0),reports=p.get('reports'),
                             instrumental=p.get('instrumental'),manualEmpty=p.get('manualEmpty'),
                             pending=(p.get('sourceComparison') or {}).get('pending'),
                             searched=bool(t.get('channels')),noGuide=not a.get('lrc'))
                for t,a,p in results if p['mode']=='beats'}
    return clarify_page(''.join(out)+END,candidates,offline)

def report(root,results,net,offline):
    (root/'歌词核对.html').write_text(page_html(results,net,offline),'utf8')

_EXPLAIN=('<p class="reference-note">用多方核实的同版原词定字，听写只辅助定位和校时。'
          '完整原版沿用全曲原词，剪短版按接点保留对应唱段。核对页与播放器共用投屏时间线。</p>')

def _unmatched(info,offline):
    if isinstance(info,dict) and info.get('instrumental'):return '已确认器乐曲。'
    if isinstance(info,dict) and info.get('manualEmpty'):return '已手动移除全部歌词。'
    if isinstance(info,dict) and info.get('pending'):return '多站核对的原词已保存，待定位本场唱段。'
    if offline:return '本次离线，未联网查词，本地也没有可靠歌词。'
    if info is None:return '本次未配词，旧报告未记录候选情况。'
    if not isinstance(info,dict):info={'candidates':info}
    n=max(int(info.get('candidates') or 0),len(info.get('reports') or []))
    if n:return f'找到 {n} 份候选歌词，未通过本曲录音核对。'
    if info.get('searched') is False:
        return '本次未启动联网查词。'
    if 'candidates' in info or info.get('searched'):return '已联网查词，本次未取得候选歌词。'
    return '本次未配词，旧报告未记录候选情况。'

_EVENT_LABELS={
    '原词未完整显示':_GAP_LABEL,
    '原词缺口待听辨':_GAP_LABEL,
    '句间疑似漏词，未自动补入':'参考词在两句之间还有字词，录音未核实，未补入',
    '无歌词区间有听写线索':'投屏空白时，听写检测到发声',
    '补词依据不足':'候选词缺少足够的发声依据，未补入',
    '候选歌词与邻句冲突':'候选词与相邻唱句时间冲突，未补入',
    '弱词或相邻行冲突':'字词发声较弱或与邻句时间冲突',
    '疑似缺段':'参考词或听写在投屏空白处有内容',
}

def clarify_page(html_text:str,candidates=None,offline=None)->str:
    """Upgrade generated labels, preserving scripts, lyrics, times and input filenames.

    candidates maps 1-based playlist positions to counts or dictionaries with
    candidates, reports, searched and noGuide. An absent entry is unknown.
    """
    if offline is None:offline='<p>本次离线处理' in html_text
    candidates=candidates or {}
    if '<p class="reference-note">' not in html_text:
        html_text=html_text.replace('</header>','</header>'+_EXPLAIN,1)
    html_text=html_text.replace('<button data-mode="gaps">原词缺口 · ',
                                '<button data-mode="gaps">'+_GAP_LABEL+' · ',1)
    def track(match):
        row=match[0]
        pos=int(match['pos'])
        mode=match['mode'].split()
        if 'beats' in mode:
            info=candidates.get(pos,candidates.get(str(pos)))
            # Older reports omitted the whole candidate table for beat-only rows.
            note='<p class="source-state">'+_unmatched(info,offline)+'本曲仅显示节拍。</p>'
            if '<p class="source-state">' not in row:
                row=row.replace('<small>没有可靠歌词，本曲仅显示节拍。</small>','')
                row=row.replace('</script>','</script>'+note,1)
            elif info is not None:
                row=re.sub(r'<p class="source-state">[^<]*</p>',lambda _:note,row,count=1)
            row=row.replace('<p>无可靠歌词，保留节拍。听写线索仅供定位。</p>',
                            '<p>先核对同版原词，再用听写定位唱段。</p>')
        row=row.replace('<em>原词缺口 ','<em>'+_GAP_LABEL+' · ')
        row=row.replace('<b>原词缺口 · 优先回听</b>','<b>'+_GAP_LABEL+' · 优先回听</b>')
        row=row.replace('<b>字词时间与拖音</b>','<b>唱词已显示 · 核对时间与拖音</b>')
        row=row.replace('title="提前 2 秒播放">回听首处缺口　','title="提前 2 秒播放">回听首个未完整显示时段　')
        # Only event labels and the summary are UI copy. Never substitute
        # inside a title, a lyric context, or the draft and final JSON.
        def event(m):
            label,sep,rest=m[1].partition(' · ')
            if label==_SOURCE_GAP and rest.startswith('原词「') and '未在附近完整显示' in rest:
                return '</time></button>'+rest
            return '</time></button>'+_EVENT_LABELS.get(label,label)+sep+rest
        row=re.sub(r'</time></button>([^<]*)',event,row)
        why=re.search(r'<div class="why"><b>待回听</b>　([^<]*)<small>([^<]*)</small></div>',row)
        if why:
            reasons=why[1].split(' · ')
            lyric=[s for s in reasons if s!='节拍或小节衔接待确认']
            timing=bool(lyric and set(lyric)<=_TIMING)
            if timing:
                row=row.replace('<em>待回听</em>','<em>有词，待核时间</em>',1)
            evidence='参考词或听写与投屏不一致，需核对原声'
            if '可能漏词' in reasons:
                points=re.findall(r'</time></button>([^<]*)',row)
                if any(s.startswith(_GAP_LABEL) for s in points):evidence=_GAP_REASON
                elif any(s.startswith(('参考词在两句之间','候选词','与所选歌词相比')) for s in points):
                    evidence='参考词与投屏有差异，需核对原声'
                elif any('发声线索' in s or '听写检测到发声' in s for s in points):
                    evidence='投屏空白时有发声线索，需核对原声'
            labels={'已选原词在投屏中有连续缺口':_GAP_REASON,
                    '可能漏词':evidence,
                    '实唱与主行有差异':'主唱位置待核',
                    '参考版本有未显示唱句':'参考版有唱句，投屏该时段未显示',
                    '整句发声依据不足':'本句已显示，听写未能充分核实'}
            text=' · '.join(dict.fromkeys(labels.get(s,s) for s in reasons))
            hint=why[2].replace('先回听原词缺口，再检查字词时间。','先听未完整显示的时段，再核对亮字时间。')
            if timing:hint=hint.replace('请优先点击橙色时间，回听可疑片段。','唱词已显示，请核对起唱、亮字和收尾时间。')
            row=row.replace(why[0],'<div class="why"><b>待回听</b>　'+text+'<small>'+hint+'</small></div>',1)
        return row
    return re.sub(r'<details data-mode="(?P<mode>[^"]*)"[^>]*><summary><i>(?P<pos>\d+)</i>.*?</details>',
                  track,html_text,flags=re.S)

HEAD='''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer"><title>舞会助手 · 歌词匹配记录</title><style>
*{box-sizing:border-box}body{background:#f4f6f8;color:#1b3349;margin:0 auto;padding:42px 24px 80px;max-width:1050px;font:15px/1.65 "Microsoft YaHei UI",sans-serif;font-variant-numeric:tabular-nums}
.k{color:#03746c;font-weight:700;letter-spacing:2px;font-size:13px}h1{font-size:34px;line-height:1.25;margin:10px 0}p{color:#53697b;font-size:14px}header p{font-size:16px}section{padding:14px 20px;background:#e3f3ef;border-radius:10px}summary{list-style:none;display:grid;grid-template-columns:42px minmax(200px,1.7fr) minmax(120px,1fr) 130px 108px 24px;gap:10px;align-items:center;padding:15px 18px;cursor:pointer}summary:after{content:'＋';text-align:right;color:#07867b}details[open] summary:after{content:'−'}summary:hover{background:#f4fbfa}details{border-bottom:1px solid #e4eaef}main{border-radius:12px;border:1px solid #e1e8eb;background:white;overflow:hidden}nav{display:flex;gap:7px;flex-wrap:wrap;margin:24px 0 14px}button,input{color:#284056;background:white;font:inherit;font-size:14px;padding:8px 16px;border:1px solid #cdd9de;border-radius:9px}button{cursor:pointer}input{margin-left:auto}.active{background:#006e65;color:#fff;border-color:#006e65}
i,small{font-style:normal;font-size:13px;color:#617688}small{display:block;overflow-wrap:anywhere}em{font-size:13px;font-style:normal;background:#e2f4ee;border-radius:5px;font-weight:700;color:#096d5c;justify-self:start;padding:4px 10px}details[data-mode~=beats] em{background:#eef1f4;color:#526474}details[data-mode~=check] em{background:#fff1da;color:#915214}article{background:#f9fbfc;padding:18px 26px;border-top:1px solid #edf1f3}.table{overflow:auto}table{border-collapse:collapse;width:100%;font-size:13px}th,td{padding:9px;text-align:left;border-bottom:1px solid #e0e8ed;min-width:84px}th{color:#506376}a{color:#007569;text-underline-offset:3px}.links{font-size:14px;margin:17px 0 4px}#empty{text-align:center}summary div{overflow-wrap:anywhere}@media(max-width:765px){body{padding:24px 12px}summary{grid-template-columns:24px 1fr 90px 14px;padding:14px 10px;gap:7px}.src,.score{display:none}article{padding:14px}input{width:100%}button{font-size:13px;padding:7px 10px}h1{font-size:28px}}
.audit{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(310px,100%),1fr));gap:12px;margin:6px 0 20px}.audit section{background:#f0f7f6;color:#115850}.audit section+section{background:#f1f5fa;color:#244869}.event{font-size:14px;border-top:1px solid #1e485420;padding:7px 0}.event time{font-size:13px;display:block;color:#576b7f}
button:focus-visible,summary:focus-visible,input:focus-visible{outline:3px solid #3cb6a9;outline-offset:1px}
button:hover{border-color:#138979}
nav [data-mode=listen],details[data-mode~=listen] em,.why{background:#fff1da;color:#8f4300;border-color:#edbe7d}
em:empty{visibility:hidden}
nav [data-mode=listen]{font-weight:700}
nav [data-mode=listen].active{background:#914709;border-color:#914709;color:white}
.why{border-left:4px solid #db891f;border-radius:6px;padding:10px 14px;margin-bottom:12px}
.why small{color:#815329}
nav [data-mode=gaps],details[data-mode~=gaps] em,.first-gap{background:#ffe8db;color:#8f3209;border-color:#eeae8a;font-weight:700}
nav [data-mode=gaps].active,.first-gap:hover{background:#922f07;color:white}
.source-comparison,.source-proof{margin:6px 0 12px;color:#244869;overflow-wrap:anywhere}
.edition-filters{display:flex;flex-wrap:wrap;gap:7px;flex-basis:100%}
.edition-map{background:#edf3f8;border-radius:8px;margin:0 0 14px;padding:10px 14px;font-size:14px;overflow-wrap:anywhere}
.edition-map b{color:#215c80}
.edition-map ol{list-style:none;margin:6px 0 0;padding:0;max-height:240px;overflow:auto}
.edition-map li{display:flex;align-items:center;flex-wrap:wrap;gap:4px 10px;padding:5px 0;font-size:13px;border-top:1px solid #d7e3eb}
.segment-time{font-size:13px;padding:3px 8px;border-radius:6px;color:#05665f}
.segment-time:before{content:'▶';font-size:11px;margin-right:6px}
@media(max-width:520px){.edition-map li small{flex-basis:100%}.edition-map li{gap:4px}}
.source-gaps section,.source-restored section{margin:10px 0;max-height:340px;overflow:auto}
.source-gaps section{background:#fff3e8;color:#873308;border-left:4px solid #c94712}
.source-restored section{background:#e6f5ef;color:#155949}
.source-gaps p,.source-restored p{margin:4px 0 10px}
.listen{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:14px}
.listen small{flex:1 1 210px}
.choose{color:#fff;background:#006e65;border-color:#006e65}
.lines{max-height:245px;overflow:auto;margin:0 0 16px;background:white;border:1px solid #d1e1e3;border-radius:9px}
.lines button{display:block;width:100%;text-align:left;border:none;padding:6px 12px;overflow-wrap:anywhere}
.lines button+button{border-top:1px solid #e4eaef}
.lines button:hover,.lines button.current{background:#dcf2ee;color:#065a4f}
.lines button time{display:inline-block;width:82px;color:#547187;font-size:13px}
.audit section{max-height:560px;overflow:auto;padding:14px 16px}
.audit section p{margin:4px 0 12px}
.event{overflow-wrap:anywhere}
.event button{display:block;text-align:left;padding:3px 8px;margin:1px 0 4px;border-radius:6px}
.event time{color:#066e65;font-weight:bold}
.seek time:before{content:'▶';margin-right:7px;font-size:11px}
.event.alert{color:#8e4303}
.event.alert button{background:#fff6e7;border-color:#f0c88b}
.event.alert time{color:#94480b}
.event small{color:#39546b}
#dock{position:fixed;bottom:0;left:0;right:0;z-index:2;background:#fff;border-top:1px solid #cbdadc;box-shadow:0 -3px 24px #162b3a12}
#dock>div{margin:auto;max-width:1050px;padding:13px 24px;display:grid;grid-template-columns:minmax(280px,360px) 1fr auto;gap:12px 22px;align-items:center}
#dock b,#dock small{overflow-wrap:anywhere}
#dock audio{display:block;width:100%;height:38px;margin-top:5px}
#now{font-size:20px;font-weight:700;line-height:1.4;color:#344d64;white-space:pre-wrap;overflow-wrap:anywhere;max-height:24vh;overflow:auto}
#now .sung{color:#047469}
#now .word{background:#006e65;color:white;border-radius:4px}
#now:empty{display:none}
#next{font-size:15px}
#close{padding:6px 11px;font-size:16px}
body.playing{padding-bottom:210px}
@media(max-width:765px){
  #dock>div{grid-template-columns:1fr auto;padding:10px 14px;gap:8px}
  #lyrics{grid-area:2 / 1 / 3 / 3}
  #now{font-size:18px}
  #next{font-size:13px}
  body.playing{padding-bottom:300px}
  .audit section{max-height:420px}
}
</style><body>'''
END='''</main><p id="empty" hidden>未找到符合条件的歌曲。</p>
<input id="file" type="file" accept="audio/*,.mp3,.flac,.wav,.ogg,.m4a,.aac" hidden>
<aside id="dock" hidden aria-label="本地回听"><div>
<div><b id="track"></b><audio controls preload="metadata"></audio></div>
<div id="lyrics"><div id="now"></div><small id="next"></small></div>
<button id="close" aria-label="关闭回听" title="关闭回听">×</button></div></aside>
<script>
'use strict'
const $=selector=>document.querySelector(selector)
const items=Array.from(document.querySelectorAll('main>details')),buttons=Array.from(document.querySelectorAll('nav button')),q=$('nav input')
let mode='all'
function filter(){
  let n=0
  for(const row of items){
    row.hidden=!(mode==='all'||row.dataset.mode.split(' ').includes(mode))||!row.querySelector('summary').textContent.toLowerCase().includes(q.value.trim().toLowerCase())
    if(!row.hidden)n++
  }
  $('#empty').hidden=n>0
}
buttons.forEach(b=>b.onclick=()=>{mode=b.dataset.mode;buttons.forEach(el=>el.classList.toggle('active',el===b));filter()})
q.oninput=filter
const file=$('#file'),audio=$('audio'),dock=$('#dock'),now=$('#now'),nextLine=$('#next')
const statusOf=row=>row.querySelector('.listen small')
function linesOf(row){return JSON.parse(row.querySelector(row.dataset.first==='1'?'script.draft':'script').textContent)}
function stamp(s){
  const n=Math.round(s*100),pad=x=>String(x).padStart(2,'0')
  return pad(Math.floor(n/6000))+':'+pad(Math.floor(n/100)%60)+'.'+pad(n%100)
}
function showLines(row,button){
  const list=row.querySelector('.lines')
  if(!list.childElementCount){
    for(const [start,,words] of linesOf(row)){
      const b=document.createElement('button'),t=document.createElement('time')
      b.dataset.time=start/1000
      t.textContent=stamp(start/1000)
      b.append(t,document.createTextNode(words.map(w=>w[1]).join('')))
      list.append(b)
    }
  }
  list.hidden=!list.hidden
  button.textContent=list.hidden?'逐句回听':'收起歌词'
  button.setAttribute('aria-expanded',!list.hidden)
  if(row===owner){renderKey='';render()}
}
let owner=null,request=null,url='',timeline=[],renderKey='',frame=0,serial=0
function render(){
  if(!owner)return
  const ms=audio.currentTime*1000
  let current=[],after=-1
  for(let i=0;i<timeline.length;i++){
    const [start,end,words]=timeline[i]
    if(start>ms){after=i;break}
    if(ms<end){
      const j=words.findIndex(w=>w[0]>ms)
      const k=(j<0?words.length:j)-1
      current.push([i,k,words[k]?.[2]<=ms])
    }
  }
  const key=after+'/'+JSON.stringify(current)
  if(renderKey===key)return
  renderKey=key
  const list=owner.querySelector('.lines')
  list.querySelectorAll('.current').forEach(b=>b.classList.remove('current'))
  now.replaceChildren()
  for(const [i,k,stopped] of current){
    const line=document.createElement('div')
    timeline[i][2].forEach((w,j)=>{
      const span=document.createElement('span')
      span.className=j===k&&!stopped?'word':j<=k?'sung':''
      span.textContent=w[1]
      line.append(span)
    })
    now.append(line)
    if(list.children[i])list.children[i].classList.add('current')
  }
  nextLine.textContent=after>=0?'下句　'+timeline[after][2].map(w=>w[1]).join(''):
    current.length?'':timeline.length?'此处没有显示歌词':''
}
function tick(){
  render()
  if(!audio.paused)frame=requestAnimationFrame(tick)
}
audio.onplay=()=>{cancelAnimationFrame(frame);tick()}
audio.onpause=()=>{cancelAnimationFrame(frame);render()}
audio.onseeked=audio.ontimeupdate=render
function reset(){
  cancelAnimationFrame(frame)
  audio.onloadedmetadata=audio.onerror=null
  if(owner){
    owner.querySelectorAll('.current').forEach(b=>b.classList.remove('current'))
    statusOf(owner).textContent=owner.dataset.file
  }
  owner=null
  audio.pause()
  audio.removeAttribute('src')
  audio.load()
  if(url)URL.revokeObjectURL(url)
  url='';timeline=[];renderKey=''
  dock.hidden=true
  document.body.classList.remove('playing')
}
$('#close').onclick=()=>{serial++;reset()}
function seek(row,time){
  audio.currentTime=Math.min(audio.duration,Math.max(0,time-2))
  render()
  audio.play().catch(()=>{if(owner===row)statusOf(row).textContent='已定位，请按下方播放键开始回听。'})
}
$('main').onclick=event=>{
  const button=event.target.closest('button')
  if(!button)return
  const row=button.closest('details')
  if(button.classList.contains('switch')){
    const first=row.dataset.first!=='1'
    row.dataset.first=first?'1':'0'
    button.setAttribute('aria-pressed',String(first))
    button.textContent=first?'返回成品':'对照第一轮'
    const list=row.querySelector('.lines')
    list.replaceChildren()
    if(row===owner){timeline=linesOf(row);renderKey=''}
    list.hidden=true
    showLines(row,row.querySelector('.show'))
    if(row===owner)render()
    return
  }
  if(button.classList.contains('show'))return showLines(row,button)
  const time=button.hasAttribute('data-time')?Number(button.dataset.time):null
  if(time!==null&&row===owner&&audio.readyState>=1)return seek(row,time)
  audio.pause()
  request={row,time}
  file.value=''
  file.click()
}
file.onchange=async()=>{
  const media=file.files[0]
  if(!request||!media)return
  const {row,time}=request,token=++serial
  request=null
  reset()
  const status=statusOf(row),expected=row.dataset.hash
  status.textContent='正在核对原曲…'
  function fail(message){
    if(token!==serial)return
    reset()
    status.textContent=message+'　请选择 '+row.dataset.file
    status.scrollIntoView({block:'nearest'})
  }
  let checked=false
  if(expected&&window.crypto&&crypto.subtle&&media.arrayBuffer){
    try{
      const bytes=await crypto.subtle.digest('SHA-256',await media.arrayBuffer())
      if(token!==serial)return
      const hash=Array.from(new Uint8Array(bytes),x=>x.toString(16).padStart(2,'0')).join('')
      if(hash!==expected.toLowerCase())return fail('音频与处理时的文件不同。')
      checked=true
    }catch(error){return fail('无法读取文件。')}
  }else if(media.name!==row.dataset.file&&media.name!==row.dataset.copy){
    return fail('当前浏览器只能按原文件名和时长核对。')
  }
  owner=row
  timeline=linesOf(row)
  audio.onerror=()=>fail('浏览器无法播放这份音频。')
  audio.onloadedmetadata=()=>{
    if(token!==serial)return
    if(!Number.isFinite(audio.duration)||(!checked&&Math.abs(audio.duration-Number(row.dataset.duration))>1))return fail('音频时长不符。')
    $('#track').textContent=row.querySelector('summary b').textContent
    status.textContent=(checked?'已核对原曲　':'仅核对了文件名和时长　')+media.name
    dock.hidden=false
    document.body.classList.add('playing')
    if(time!==null)seek(row,time)
    else render()
  }
  url=URL.createObjectURL(media)
  audio.src=url
}
</script></body></html>'''
