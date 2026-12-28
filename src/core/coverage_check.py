"""Verify residual omissions in the final display. These are *listening*
events, never permission to display an unverified transcription or reference."""
from collections import Counter
from difflib import SequenceMatcher
from bisect import bisect_left
from full_retime import normalized as key
from local_review import blank_sections
from statistics import median


def _language_ok(text):
    return bool(blank_sections([dict(words=[dict(start=i*.24,text=x)
                                            for i,x in enumerate(text)])],True))


_HOLES={'疑似缺段','原词缺口待听辨','空白唱段待辨','无歌词区间有听写线索',
        '参考唱段待辨','句间疑似漏词，未自动补入','补词依据不足','候选歌词与邻句冲突'}


def _residual(item,main,side,changes):
    """Only retire an earlier omission if the committed words explain it here."""
    from online import _han
    alert=dict(item)
    raw=alert.pop('_expected',())
    begin,end=alert.pop('_bounds',(item['start'],item.get('end',item['start'])))
    if not raw or not changes:return alert
    edits=[(u,v) for u,v in changes if u<end and v>=begin-.12]
    if not edits:return alert
    wanted=[_han(key(x)) for x in raw if key(x)]
    if not wanted:return alert
    def changed(at):
        return any(u-.16<=at<=v+.12 for u,v in edits)
    def contains(seq):
        n=len(wanted)
        return any(seq[i:i+n]==wanted for i in range(len(seq)-n+1))
    for u,v,text in side:
        if u<end and v>begin and changed(u) and contains([_han(x) for x in text]):return
    points=[(s,_han(w)) for s,w in main if begin-.45<=s<end-.035 and changed(s)]
    if not points:return alert
    words=[w for _,w in points]
    if contains(words):return
    # The reference and the performance can differ even when the display
    # is no longer empty. Keep the conflict or point at the missing part.
    blocks=SequenceMatcher(None,wanted,words,autojunk=False).get_opcodes()
    gaps=[]
    for op,i,j,k,m in blocks:
        if op!='delete':continue
        left=points[k-1][0] if k else begin
        right=points[m][0] if m<len(points) else end
        if right-left>=.36:gaps.append((max(begin,left),right))
    if gaps and all(op in ('equal','delete') for op,*_ in blocks):
        return dict(kind='原词缺口待听辨',start=gaps[0][0],end=gaps[-1][1],
                    detail='已补入部分唱词，请核对剩余字词和换句。')
    return dict(kind='同段唱词分歧',start=alert['start'],end=alert['end'],
                detail='本段已有唱词，与先前候选仍有差异，请核对版本或叠唱。')


def reconcile(issues,after,preliminary,rows,p,additions):
    """Read the final projection first. Nearby, distinct phrases stay separate."""
    from audit_pass import visible
    main,side=visible(rows,p.get('noteOverlap') or (),p.get('backing') or ())
    edits=[(e['start'],e.get('end',e['start'])) for e in additions
           if e.get('words') and '校时' not in e['kind'] and '填色' not in e['kind']
           and e['kind']!='换气停色']
    result=[]
    def add(item):
        if not item:return
        kind=item['kind']
        if kind in _HOLES or kind in ('同段唱词分歧','声部冲突待辨'):
            u,v=item['start'],item.get('end',item['start'])
            for other in result:
                if not (other['kind']==kind or other['kind'] in _HOLES and kind in _HOLES):continue
                a,b=other['start'],other.get('end',other['start'])
                if min(v,b)-max(u,a)>=.65*max(.05,v-u,b-a):return
        result.append(item)
    for item in after+issues:add(item)
    for item in preliminary:add(_residual(item,main,side,edits))
    return result


def _alternating(src,rows,group):
    """Detect a missing variant between matching neighbouring short lines.
    Compare only anchored A, A+, B pairs. A lyric provider can include a verse
    cut from this take, so this is strictly a listening hint."""
    def signature(row):
        items=tuple(key(w['text']) for w in row['words'] if key(w['text']))
        half=len(items)//2
        return items[:half] if half>=3 and items[:half]==items[half:] else items
    expected=[signature(q) for q in src]
    present=[signature(q) for q in rows]
    if len(expected)>1200 or not present:return
    variants={}
    for i,(x,y,z) in enumerate(zip(expected,expected[1:],expected[2:])):
        if not (3<=len(x)<=12 and len(set(x))>=2 and z!=x and len(z)>=3
                and y[:len(x)]==x and len(x)<len(y)<=len(x)+3):continue
        if group and not _language_ok(list(x+y+z)):continue
        span=src[i+2]['start']-src[i]['start']
        if not 1.4<=span<=12:continue
        frac=(src[i+1]['start']-src[i]['start'])/span
        if .22<frac<.78:variants.setdefault((x,z),[]).append((y,span,frac))
    for j,pair in enumerate(zip(present,present[1:])):
        votes=variants.get(pair,[])
        if len(votes)<2 or len({v[0] for v in votes})!=1 or votes[0][0] in present:continue
        span=rows[j+1]['start']-rows[j]['start']
        if not .73<=span/median(v[1] for v in votes)<=1.33:continue
        t=rows[j]['start']+span*median(v[2] for v in votes)
        yield dict(kind='重复段短词差异',start=max(rows[j]['start'],t-.35),
                   end=rows[j+1]['start'],detail='原词多次交替出现长短两种唱法，当前只排了短句。请回听句尾是否有变词。')


def _reference_holes(src,rows,group):
    """Only bracketed omissions with a consistent clock on either side."""
    from full_gaps import _anchors,_project
    hits,missing=_anchors(src,rows)
    if len(hits)<6 or len(missing)>200:return
    for i in missing:
        fit=_project(hits,i,src[i]['start'])
        if not fit or not fit[2]:continue
        at=fit[0]
        gap=next(((u['end'],v['start']) for u,v in zip(rows,rows[1:])
                   if u['end']-.12<=at<v['start']-.4 and v['start']-u['end']>=5.5),None)
        if not gap:continue
        if group and not _language_ok([key(w['text']) for w in src[i]['words']]):continue
        yield dict(kind='疑似缺段',start=round(max(gap[0],at-.2),3),end=gap[1],
                   detail='前后句时间关系稳定，参考歌词在主行空档还有唱段。请核对剪辑或漏唱，未自动填入。')


def _repeat_gaps(src,live,group):
    # Independent positions in a song can all lose the same short word. A
    # reference establishes a textual difference, not which take is sung.
    if not 9<=len(src)<=2400 or not 9<=len(live)<=2400:return
    actual=[key(w['text']) for w in live]
    expected=[key(w['text']) for r in src for w in r['words']]
    if len(expected)>3000 or len(expected)<9 or actual==expected:return
    blocks=SequenceMatcher(None,expected,actual,autojunk=False).get_matching_blocks()
    if sum(v.size for v in blocks)<.53*len(actual):return
    lost=[]
    for left,right in zip(blocks,blocks[1:]):
        j=left.b+left.size
        if right.b!=j or min(left.size,right.size)<3:continue
        section=tuple(expected[left.a+left.size:right.a])
        if not 1<=len(section)<=3 or not all(section):continue
        if section[0]==actual[j-1] or section[-1]==actual[j]:continue
        if group and not _language_ok(actual[max(0,j-8):j+8]):continue
        if live[j]['start']-live[j-1]['start']>4:continue
        lost.append((section,j))
    seen=Counter(x for x,j in lost)
    for phrase,j in lost:
        if seen[phrase]>=2:
            yield dict(kind='重复段短词差异',start=live[j-1]['start'],end=live[j]['start'],
                       detail='与所选歌词相比，多轮在相同词组间少了短词。请听辨是否为不同唱法。')


def inspect(p,a,t,rows,guide,transcript,locked,known):
    if not rows or p.get('noteOverlap'):return []
    grouped=bool(t.get('groupDance'))
    result=[]
    def add(item):
        if any(z['start'] < item.get('end',item['start']) and z['end'] > item['start']
               for z in p.get('backing') or []):return
        if any(z['start']<=item['end']+.12 and z.get('end',z['start'])>=item['start']-.12
               for z in known+result if z.get('kind') in {'空白唱段待辨','无歌词区间有听写线索',
                '原词缺口待听辨','疑似缺段','重复段短词差异'}):return
        result.append(item)
    if not locked and p.get('mode')=='online' and not (p.get('record') or {}).get('artistConflict'):
        from phrase_check import _source
        ref=_source(p.get('fullReference'),p.get('plainReference'),t.get('title','')+t.get('singer',''))
        if p.get('fullReference') and ref:
            for gap in _alternating(ref,rows,grouped):add(gap)
            for gap in _reference_holes(ref,rows,grouped):add(gap)
        for gap in _repeat_gaps(ref,[w for r in rows for w in r['words']],grouped):add(gap)
    if a.get('source')!='asr':return result
    # The guide and the independent pass can split a word differently. An
    # extended empty interval needs a coherent cluster, not a single ASR hit.
    tokens=sorted((w['start'],key(w['text'])) for r in guide for w in r['words'] if key(w['text']))
    primary=[(u,key(x)) for u,x,q in transcript if q>=.50 and not x.startswith('<') and key(x)]
    starts=[w[0] for w in tokens]
    for left,right in zip([0.]+[r['end'] for r in rows],[r['start'] for r in rows]+[a['duration']]):
        if right-left<2.1:continue
        section=tokens[bisect_left(starts,left+.19):bisect_left(starts,right-.17)]
        clusters=[]
        for pt in section:
            if not clusters or pt[0]-clusters[-1][-1][0]>2.4:clusters.append([])
            clusters[-1].append(pt)
        for band in clusters:
            if len(band)<3 or len({x for _,x in band})<3:continue
            if grouped and not _language_ok([x for _,x in band]):continue
            u=band[0][0];v=band[-1][0]
            corroborated=sum(any(x==z and abs(s-y)<.14 for y,z in primary) for s,x in band)
            if (corroborated<2 and not (len(band)>=6 and v-u>1.4
                    and (p.get('stats') or {}).get('partial'))):continue
            add(dict(kind='疑似缺段',start=u,end=min(right,v+.45),words=len(band),
                detail='主行空白处仍有连续人声线索，需区分主唱、应答与采样。已保留空白。'))
    return result
