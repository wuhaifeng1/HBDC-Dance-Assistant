"""One recording, several line layouts. Freeze all evidence before adding text."""
from bisect import bisect_left
from copy import deepcopy
from statistics import median
from difflib import SequenceMatcher
import re
from ctc_clock import cues
from full_gaps import _parse,_key,_valid,_supported,auto_embedded
from edition_sections import _tokens,_local_anchors
from reprise import _audible
from online import _han


def _clean(text):
    return _han(_key(text)).replace('妳','你')


def _shift(src, offset):
    def move(v):
        return dict(v,start=round(v['start']+offset,3),end=round(v.get('end',v['start'])+offset,3))
    return [dict(move(r),words=[move(w) for w in r['words']]) for r in src]


def _main(raw):
    return [r for r in raw if r.get('words') and r.get('text') and not r.get('_unmapped')
            and 0<=r['start']<r['end'] and not r.get('background')]


def _structured(entry,title):
    # Use the same tokenizer as the projection. Restore provider word starts
    # only for a lossless correspondence. Never infer words from annotations.
    if entry.get('lrc'):return _parse(entry['lrc'],title)
    result=[]
    for row in (entry.get('rows') or [])[:350]:
        if row.get('background') or not row.get('text') or not 0<=row['start']<row['end']:continue
        a,b=row['start'],row['end']
        text=row['text'].strip()
        if re.search(r'[\r\n<>\[\]]|https?:|制作|版权所有|字幕|作词|作曲|词曲|编曲|录音师|混音师|歌词贡献',text):continue
        stamp=round(a*1000)
        parsed=_parse(f'[{stamp//60000:02}:{stamp//1000%60:02}.{stamp%1000:03}]'+text,title)
        if len(parsed)!=1:continue
        r=parsed[0]
        if not r['words']:continue
        worddata=row.get('words') or []
        exact=bool(worddata and [_clean(w['text']) for w in worddata]==_tokens(r)
                   and all(a-.025<=w['start']<b for w in worddata)
                   and all(w['start']<q['start'] for w,q in zip(worddata,worddata[1:])))
        for j,w in enumerate(r['words']):
            left=worddata[j]['start'] if exact else a+(b-a)*j/len(r['words'])
            right=worddata[j+1]['start'] if exact and j+1<len(worddata) else b if exact else a+(b-a)*(j+1)/len(r['words'])
            w.update(start=round(left,3),end=round(right,3))
        r.update(start=a,end=b,_precise=exact)
        result.append(r)
    return sorted(result,key=lambda r:r['start'])


def _heard(src,near,guide):
    hits=set()
    for j,x,y in near:
        head=_tokens(src[j])[:2]
        if any(w in head and abs(u-y)<.60 for u,w in guide if w):hits.add(j)
    return hits


def _anchor_limit(src,near,direct):
    return (len(near)>=max(5,.13*len(src)) and len(direct)>=3 and
            len({tuple(_tokens(src[i]))for i,_,_ in near})>=4 and near[-1][2]-near[0][2]>=14)


def prepare(p,a,t,original):
    """Choose clocks on the unmodified first match. Candidate layouts are
    scored separately, even if two sources use exactly the same words."""
    from edition_map import map_edition
    duration=a['duration']
    embedded=auto_embedded(p,a,t)
    if (t.get('sidecar') or not original or not 20<=duration<=900 or
            (not embedded and p.get('mode')!='online')):return
    guide=[(w['start'],_clean(w['text'])) for r in cues(a.get('lrc') or '')for w in r['words']]
    rec=p.get('record') or {}
    clock=(p.get('recovery') or {}).get('partialOffset')
    if not embedded and not rec.get('titleMatch') and not (p.get('stats') or {}).get('pass'):return
    raw=a.get('embedded') if embedded else p.get('fullReference')
    if not embedded:
        from recordings import voice_text,plain_clock
        raw=voice_text(raw,str(rec.get('artistName') or '')+' '+str(t.get('singer') or ''))
        if not raw:
            raw=plain_clock(p.get('plainReference'),rec)
        if raw:p['fullReference']=raw
    src=_main(_parse(raw,t['title']))
    lockedtext=''.join(_clean(r['text']) for r in src) or _clean(p.get('plainReference',''))
    options=[('embedded' if embedded else 'selected',src,True)]
    for entry in (p.get('editionSources') or [])[:5]:
        other=_main(_structured(entry,t['title']))
        if not other or not lockedtext:continue
        kind=entry['kind']
        if not entry.get('selected') and ''.join(_clean(r['text']) for r in other)!=lockedtext:
            # The source collector has already required matching artist,
            # edition, duration and most of the lyrics. Additional wording
            # still needs unique neighbouring phrases AND unprompted words.
            if not entry.get('sameRelease'):continue
            kind='parallel'
        options.append((kind,other,False))
    layouts=[];seen=set()
    evidence=dict(examined=0,accepted=False,mode='原时刻',anchors=0,segments=0)
    for kind,rawrows,main in options:
        if not 5<=len(rawrows)<=350:continue
        key=tuple((round(r['start'],3),round(r['end'],3),_clean(r['text']),
                   tuple(w['start'] for w in r['words']) if r.get('_precise') else ()) for r in rawrows)
        if key in seen:continue
        seen.add(key);evidence['examined']+=1
        mapped,ev=map_edition(deepcopy(rawrows),original,a,p,duration)
        lines=_main(mapped);near=_local_anchors(lines,original)
        unshifted=_local_anchors(rawrows,original)
        if ev['accepted'] and (len(near)<len(unshifted) or
            (unshifted and sum(1 for _,_,y in unshifted if not any(abs(y-u)<.08 for _,_,u in near))>max(2,.12*len(unshifted)))):
            lines=rawrows;near=unshifted;ev={'accepted':False}
        if clock is not None and main and ev.get('segments',0)<2:
            shifted=_main(_shift(rawrows,clock))
            matched=_local_anchors(shifted,original)
            if len(matched)>=len(near) and len(matched)>=3:
                lines,near=shifted,matched
                ev=dict(accepted=True,mode='片段偏移',anchors=len(matched),segments=1,
                        clocks=[dict(scale=1.,offset=clock)])
        if main and kind=='selected':
            from retained import select
            path=select(rawrows,original,a,p,lines,ev,guide,t.get('editionProfile'))
            if path:
                lines,near,direct,match=path
                p['_editionMatch']=match
                if match['mode']=='speed':
                    ev=dict(accepted=True,mode='整体变速',anchors=len(near),segments=1)
                if match['mode']=='cut':
                    ev=dict(accepted=True,mode='剪辑保留段',anchors=len(near),segments=len(match['segments']))
                    # No downstream phrase search may look up the removed
                    # verse in the uncut text, even when repeated words match.
                    from retained import restrict
                    restrict(p,lines)
        direct=_heard(lines,near,guide)
        sparse=bool(main and clock is not None and len(near)>=3 and p.get('offsetReferences'))
        if not sparse and not _anchor_limit(lines,near,direct):continue
        if rec.get('artistConflict') and (len(near)<12 or len(direct)<6):continue
        if main:
            p['_mappedLines']=lines
            if ev.get('accepted'):
                evidence.update({k:ev[k] for k in ('accepted','mode','anchors','segments')})
            if (not p.get('_editionPlan') or p.get('_editionMatch')) and not sparse and not p.get('noteOverlap'):
                p['_editionPlan']=(lines,near,direct)
        layouts.append((kind,lines,near,direct))
        if main and p.get('_editionMatch',{}).get('mode')=='cut':break
    evidence.update(layouts=len(layouts))
    p['_layouts']=layouts
    p['_coverageStats']=dict(evidence,tried=0,unconfirmed=0)
    # A structured exact-ID source can supply usable words if the original
    # release only had a plain text reference.
    if not p.get('_mappedLines'):
        p['_mappedLines']=next((z[1] for z in layouts if z[0]!='parallel'),[])


def _bracket(near,i,s,span=23):
    left=[y-x for k,x,y in near if k<i and 0<s-x<span][-3:]
    right=[y-x for k,x,y in near if k>i and 0<x-s<span][:3]
    if len(left)+len(right)<2 or (left and right and abs(median(left)-median(right))>.64):return
    if not (left and right) and min(abs(y-s)for _,_,y in near)>8.5:return
    return median(left+right),bool(left and right)


def _strict(r,local,tx,allow_weak=False):
    """Check an entire line with a local omission. A few soft syllables
    may be indistinct, so long as the order is independently supported."""
    n=len(r['words'])
    if not 3<=n<=20 or not .48<=r['end']-r['start']<=11:return
    v=local(r,1.,1.31)
    if not _valid(v,n) or abs(v[0][0]-r['start'])>.86 or sum(z[2]<=12 for z in v)<n*.4:return
    views=[v,local(r,.95,1.57)]
    if not _valid(views[1],n):return
    if any(abs(u[0]-w[0])>.13 for u,w in zip(*views)):
        third=local(r,1.03,1.12)
        if _valid(third,n):views.append(third)
    times=[];strong=0;medium=0;clear=[]
    for j,group in enumerate(zip(*views)):
        at=round(median(u[0]for u in group),3)
        agree=[u for u in group if abs(at-u[0])<=.115]
        if len(agree)<2:return
        good=sum(z[2]<=4 and z[1]>=-6.5 for z in agree)>=2
        clear.append(good)
        strong+=good
        medium+=sum(z[2]<=16 and z[1]>=-9 for z in agree)>=2
        times.append(at)
    if (abs(times[0]-r['start'])>.8 or times[-1]>r['end']+.32 or not _audible(local.x,times)
            or any(not .08<=b-a<=2.8 for a,b in zip(times,times[1:]))):return
    compatible,heard=_supported(r,times,tx)
    if not compatible:return
    if allow_weak and heard:
        if strong<max(2,.38*n) or medium<.55*n:return
    elif strong<max(3,.65*n) or medium<.82*n:return
    return times,clear,heard


def _nearby(r,rows,starts):
    j=bisect_left(starts,r['start']-.73)
    return j,rows[j] if j<len(rows) else None


def _proposal(r,rows,j,times,clear,duration,tx,heard,bracket,oldline):
    keys=_tokens(r)
    words=deepcopy(r['words'])
    added=len(keys)
    replace=False
    if oldline is not None:
        old=_tokens(oldline)
        if len(old)<2 or len(old)>=len(keys):return
        # Match a unique unchanged sequence inside a longer phrase, allowing
        # one or more new words in its middle, head or tail.
        if sum(keys.count(x)==1 for x in old)<min(2,len(old)):return
        pairs=SequenceMatcher(None,old,keys,autojunk=False).get_matching_blocks()
        matched=[(x+i,y+i) for x,y,n in pairs for i in range(n)]
        if len(matched)!=len(old):return
        used=set(y for _,y in matched)
        if any(abs(oldline['words'][x]['start']-times[y])>.27 for x,y in matched):return
        new=[i for i in range(len(keys))if i not in used]
        if (not new or not any(clear[i] for i in new) or
                sum(clear[i]for i in new)<.60*len(new)):return
        if not bracket and not heard:return
        for i in new:
            if (len(new)<=2 or keys[i] in ('not','no','never','不','没','無','无','别','你','我','他','她')):
                if not clear[i] or not any(abs(t-times[i])<.23 and q>=.42 and _clean(x)==keys[i] for t,x,q in tx):return
        for x,y in matched:
            pre=oldline['words'][x]
            times[y]=pre['start']
            sep=' ' if words[y]['text'].endswith(' ') or pre['text'].endswith(' ') else ''
            words[y]['text']=pre['text'].rstrip()+sep
        added-=len(old)
        replace=True
    elif not bracket and not heard and not all(clear):return
    if any(v-u<.080 for u,v in zip(times,times[1:])):return
    left=rows[j-1]['end'] if j else 0.
    right=rows[j+int(replace)]['start'] if j+int(replace)<len(rows) else duration
    if times[0]<left or times[-1]+.15>right:return
    stop=min(right,times[-1]+.53)
    if replace and times[-1]==oldline['words'][-1]['start']:stop=oldline['end']
    if stop-times[-1]<.08:return
    result=dict(start=times[0],end=round(stop,3),words=[dict(start=u,text=w['text'])for w,u in zip(words,times)])
    return result,added,replace


def _candidate(row,rows,starts,duration):
    j,nxt=_nearby(row,rows,starts)
    keys=_tokens(row)
    start=row['start']
    if not 3<=len(keys)<=20 or not all(keys) or not 0<=start<duration-.55:return
    left=rows[j-1]['end'] if j else 0
    right=nxt['start'] if nxt else duration
    if left>start+.42:return
    # Compare all nearby rows to avoid repeating text already wrapped
    # across two display lines.
    nearby=[k for v in rows[max(0,j-1):j+4] if v['start']<row['end']+.52 and v['end']>start-.32 for k in _tokens(v)]
    if ''.join(keys) in ''.join(nearby):return
    if nxt and right-start<.86:
        old=_tokens(nxt)
        if len(old)<2 or len(old)>=len(keys) or not set(old)<=set(keys):return
        return j,nxt
    if right-left<.88:return
    if any(part in ''.join(keys) and len(part)>=3
           for h in rows[max(0,j-1):j+2] if h['start']<row['end']-.20 and h['end']>start+.32
           for part in [''.join(_tokens(h))]):return
    return j,None


def _variants(src,near,rows,local,tx,protected):
    """One changed word between two otherwise matching performances.
    Require a different occurrence with the original wording, a confident
    unprompted token, and two acoustic comparisons on identical audio."""
    if not tx:return []
    events=[];budget=6
    starts=[r['start'] for r in rows]
    versions={tuple(_tokens(r)) for r in src}
    for i,r in enumerate(src):
        if not budget:break
        new=_tokens(r)
        if not 4<=len(new)<=16 or len(set(new))<3 or re.search(r'[()（）]',r['text']):continue
        j,old=_nearby(r,rows,starts)
        if not old or id(old) in protected or abs(r['start']-old['start'])>.54:continue
        prior=_tokens(old)
        if len(prior)!=len(new) or tuple(prior) not in versions:continue
        diff=[k for k,(u,v) in enumerate(zip(prior,new)) if u!=v]
        if len(diff)!=1:continue
        k=diff[0];w=old['words'][k];mark=w['start']
        if new[k] in prior or not prior[k] or not new[k]:continue
        if not any(abs(u-mark)<.22 and prob>=.72 and _clean(x)==new[k] for u,x,prob in tx):continue
        if any(abs(u-mark)<.26 and prob>=.32 and _clean(x)==prior[k] for u,x,prob in tx):continue
        fit=_bracket(near,i,r['start'])
        if not fit or not fit[1] or abs(fit[0])>.47:continue
        proposed=deepcopy(old)
        proposed['words'][k]['text']=r['words'][k]['text'].rstrip()+(' ' if w['text'].endswith(' ') else '')
        budget-=1
        for speed,lead in ((1.,1.31),(.95,1.57)):
            v=local(proposed,speed,lead);u=local(old,speed,lead)
            if not (_valid(v,len(new)) and _valid(u,len(new))):break
            if (v[k][2]>3 or v[k][1]<-5 or v[k][1]-u[k][1]<3 or u[k][2]<8 or
                    abs(v[k][0]-mark)>.145 or not _audible(local.x,[mark])):break
            if any(abs(v[h][0]-old['words'][h]['start'])>.21 or v[h][2]>16
                   for h in (k-1,k+1) if 0<=h<len(new)):break
        else:
            w.update(proposed['words'][k])
            events.append(dict(kind='复唱变词',start=mark,end=old['end'],words=1,addedRows=0,
                               detail='复唱词不同，独立听写和两组原声检验均支持本次唱法。'))
    return events


def complete(p,a,t,rows,local,transcript):
    from full_lyrics import _wrap
    state=p.get('_coverageStats') or {}
    if t.get('sidecar') or not p.get('_layouts') or not rows:return rows,[],[]
    changes=[];seen=set();duration=a['duration']
    protected={id(rows[j]) for z in p.get('noteOverlap') or [] for j in (z['line']-1,z['line']) if 0<=j<len(rows)}
    if p['_layouts'][0][0] in ('selected','embedded'):
        _,src,near,_=p['_layouts'][0]
        changes.extend(_variants(src,near,rows,local,transcript,protected))
    for kind,src,near,direct in p['_layouts']:
        starts=[r['start']for r in rows]
        for i,r in enumerate(src):
            if state['tried']>=26:break
            s=r['start']
            if (not 0<=s<duration or re.search(r'版权|未经|制作人|原唱|字幕|翻译|发行|出品|编曲|混音师|作词|作曲|录音师|^[:：]|[:：]$',r['text'])
                    or re.search(r'[()（）]',r['text'])):continue
            if t.get('groupDance'):
                from gap_recovery import _target_language
                if not _target_language(_tokens(r),0,len(r['words'])) and not re.search('[가-힣]{3}',r['text']):continue
            same=[point for point in near if src[point[0]].get('_part')==r.get('_part')]
            fit=_bracket(same,i,s)
            if fit is None:continue
            delta,bracket=fit
            if abs(delta)>.62:continue
            if kind=='parallel':
                if not bracket or abs(delta)>.35 or len(direct)<5:continue
                if not (any(i-3<=h<i and s-src[h]['start']<=14 for h in direct) and
                        any(i<h<=i+3 and src[h]['start']-s<=14 for h in direct)):continue
            stop=min(r['end'],duration,s+10.)
            if not .48<=stop-s<=10:continue
            proposal=dict(r,end=stop)
            query=_candidate(proposal,rows,starts,duration)
            if not query:continue
            j,old=query
            if old is not None and id(old) in protected:continue
            if j and j<len(rows) and all(id(v) in protected for v in rows[j-1:j+1]):continue
            key=(_clean(r['text']),round(s*3))
            if key in seen:continue
            seen.add(key);state['tried']+=1
            tested=_strict(proposal,local,transcript,allow_weak=bracket)
            if not tested:
                state['unconfirmed']+=1;continue
            times,clear,heard=tested
            if kind=='parallel' and (not heard or sum(clear)<.8*len(clear)):continue
            accepted=_proposal(r,rows,j,times,clear,duration,transcript,heard,bracket,old)
            if not accepted:continue
            row,added,replace=accepted
            if not replace and not heard and (kind!='selected' and not all(clear)):continue
            if row['end']-row['start']<.48:continue
            group=_wrap([row])
            if min(v['end']-v['start'] for v in group)<.26:continue
            rows[j:j+int(replace)]=group
            starts[j:j+int(replace)]=[z['start']for z in group]
            changes.append(dict(kind='分段核词',start=row['start'],end=row['end'],words=added,
                addedRows=len(group)-int(replace),detail='保留原词和已有起点，局部听写与参考唱段核对。'))
    return rows,changes,[]


def safe_overlay(before,after,overlays):
    """A prior duet owns both its rows. Re-index them only if not touched."""
    if not overlays:return []
    def sig(r):
        return round(r['end']*1000),tuple((round(w['start']*1000),w['text']) for w in r['words'])
    indices={sig(r):i for i,r in enumerate(after)}
    ret=[]
    for cue in overlays:
        k=cue['line']
        pos=indices.get(sig(before[k]))
        if not pos or indices.get(sig(before[k-1]))!=pos-1:raise ValueError('原叠唱段受保护')
        ret.append(dict(cue,line=pos))
    return ret

