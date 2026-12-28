"""Local answers and concurrent singing on a verified edition.

The L/R difference sometimes exposes a wider backing voice below a centred
lead. It is another view of the SAME recording, never a second lyric source.
Keep the serial LRC and existing words untouched when two voices coincide.
"""
from bisect import bisect_left
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from functools import lru_cache
from math import ceil, isfinite
from pathlib import Path
from threading import local as thread_local
import re

import numpy as np

from full_gaps import _key, _valid, _supported, _parse
from full_evidence import Local, RATE, samples
from gap_recovery import _target_language
from reprise import _audible
from timeline_repair import _CREDITS

_FORBIDDEN = re.compile(r'[\r\n<>{}\[\]]|https?://|www\.|翻译|字幕|歌词贡献|版权所有', re.I)
_PAREN = re.compile(r'[(（]([^()（）]+)[)）]')
_CONTRAST = re.compile(r"^(?:not|no|never|dont|cant|wont|isnt|didnt|不|没|无|别|未|안|못)$")
_cn=thread_local()


@lru_cache(maxsize=4096)
def _norm(text):
    # Keep phrase context and punctuation until after the same OpenCC
    # conversion used by the projector. Each worker owns its QuickJS context.
    if re.search(r'[\u3400-\u9fff]',text):
        if not hasattr(_cn,'convert'):
            import quickjs
            ctx=quickjs.Context()
            ctx.set_memory_limit(64*1024*1024)
            ctx.set_time_limit(2)
            ctx.eval('globalThis.window=globalThis;')
            ctx.eval((Path(__file__).resolve().parent/'投屏'/'中文.js').read_text('utf-8-sig'))
            _cn.convert=ctx.eval('window.yhCN.text')
        text=_cn.convert(text)
    return _key(text)


def _text(r):
    return r.get('text') or ''.join(w['text'] for w in r['words'])


def _printed(r):
    """Use current output units, not a stale line copied before a repair."""
    return ''.join(w['text'] for w in r['words']) if r.get('words') else _text(r)


def _duplicate(text,s,e,rows):
    """Screen whole phrases before and after measurement. A partial line may
    be split over two screen rows, broken inside a word or written differently.
    A genuinely later, non-overlapping chorus remains eligible.
    """
    key=_norm(text)
    if not key:return True
    nearby=[]
    for r in rows:
        a,b=r['start'],r['end']
        if abs(a-s)>.74 and min(e,b)-max(s,a)<.16:continue
        other=_printed(r)
        if other:nearby.append(other)
    for raw in nearby+[''.join(nearby[i:i+2]) for i in range(len(nearby)-1)]:
        other=_norm(raw)
        if not other:continue
        short,long=sorted((key,other),key=len)
        if short==long or len(short)>=2 and short in long:return True
        if len(short)<3:continue
        match=SequenceMatcher(None,short,long,autojunk=False)
        if match.ratio()>=.78:return True
        # A clipped line with a single changed word or syllable still belongs
        # to the primary line. Avoid duplicating it in the response lane.
        if len(short)>=5 and match.find_longest_match().size>=.80*len(short):return True
    return False


def _structured(p, mapped):
    """Transfer tagged responses only between two matching main lines.
    New source times may be offset; require local agreement on both sides.
    Do not let a repeated chorus alone establish the occurrence.
    """
    index=defaultdict(list)
    for row in mapped:
        if not row.get('background'):
            index[_norm(_text(row))].append(row['start'])
    for entry in (p.get('editionSources') or [])[:5]:
        src=(entry.get('rows') or [])[:350]
        if not any(r.get('background') for r in src):continue
        anchors=[]
        for r in src:
            if r.get('background') or r.get('_unmapped') or not r.get('text'):continue
            key=_norm(r['text'])
            if len(key)>=5 and len(index[key])==1:
                anchors.append((r['start'],index[key][0],key))
        counts=Counter(k for _,_,k in anchors)
        anchors=sorted((x,y) for x,y,k in anchors if counts[k]==1)
        for r in src:
            if not r.get('background') or r.get('_unmapped'):continue
            s,e,text=r['start'],r['end'],r.get('text','')
            if not text or not 0<=s<e or not .22<=e-s<=8 or len(text)>70:continue
            left=[z for z in anchors if 0<=s-z[0]<=18]
            right=[z for z in anchors if 0<z[0]-s<=18]
            if not left or not right:continue
            (x,y),(u,v)=left[-1],right[0]
            if u-x<.45 or abs((y-x)-(v-u))>.47 or not .88<=(v-y)/(u-x)<=1.12:continue
            at=y+(s-x)*(v-y)/(u-x)
            parsed=_parse('[00:01.000]'+text.strip(),'')
            if len(parsed)==1:
                yield dict(parsed[0],start=round(at,3),end=round(at+e-s,3),background=True)


def _parts(row):
    """Separate bracketed answers without interpreting all brackets as lyrics."""
    text=_text(row).strip()
    if not text or len(text)>136 or _CREDITS.search(text) or _FORBIDDEN.search(text):return
    if not re.search('[()（）]',text):
        yield row
        return
    match=_PAREN.fullmatch(text)
    tail=re.fullmatch(r'([^()（）]+?)\s*[(（]([^()（）]+)[)）]',text)
    if not match and not tail:return
    parts=[match[1]] if match else [s.strip() for s in tail.groups()]
    for i,part in enumerate(parts):
        if not part or not _norm(part):continue
        parsed=_parse('[00:01.000]'+part,'')
        if len(parsed)!=1:continue
        start=row['start']
        if i:
            # A bracket is a search hint. Never trust its subdivided LRC time.
            start+=min(1.15,.42*(row['end']-start))
        yield dict(parsed[0],start=round(start,3),end=row['end'],
                   background=bool(row.get('background') or i or match))


def _present(keys,s,flat,times):
    """Check complete text across line breaks and avoid re-adding part of
    an existing line. The same phrase at a different time remains eligible."""
    left=bisect_left(times,s-.68)
    right=bisect_left(times,s+.68)
    for j in range(left,right):
        if flat[j:j+len(keys)]==keys:return True
    return False


def _between_calls(keys,s,flat,times):
    """An intact call on both sides at the expected cadence can resolve a
    weak syllable. It must never supply text, a timing or a missing negation."""
    if not 3<=len(keys)<=8 or len(set(keys))<3:return False
    starts=[times[j] for j in range(bisect_left(times,s-6.),bisect_left(times,s+6.))
            if flat[j:j+len(keys)]==keys]
    before=[s-x for x in starts if x<s-.75]
    after=[x-s for x in starts if x>s+.75]
    return bool(before and after and abs(min(before)-min(after))<min(.46,.36*min(before+after)))


def _ranked(jobs,duration):
    """Spread a fixed inference budget over the recording. Repeated copies
    of a weak hypothesis in the intro cannot starve later, distinct answers."""
    bins=Counter()
    texts=Counter()
    pool=[]
    for score,q,keys in jobs:
        band=int(4*q['start']/duration)
        pool.append((score,q,keys,band,_norm(q['text'])))
    out=[]
    while pool and len(out)<14:
        def order(z):
            score,q,keys,band,signature=z
            return (score-3*bins[band]-3*texts[signature],score,-q['start'])
        idx=max(range(len(pool)),key=lambda j:order(pool[j]))
        score,q,keys,band,signature=pool.pop(idx)
        out.append((score,q,keys))
        bins[band]+=1
        texts[signature]+=1
    return out


def _plan(p,t,rows,duration,tx=(),embedded=False):
    mapped=[r for r in (p.get('_mappedLines') or [])[:350] if not r.get('_unmapped')]
    if not mapped:return []
    units=[(w['start'],_norm(w['text'])) for r in rows for w in r['words']]
    times=[x for x,k in units];flat=[k for x,k in units]
    anchors=[]
    for r in mapped:
        if r.get('background') or not r.get('words'):continue
        keys=[_norm(w['text']) for w in r['words']]
        if len(keys)>=3 and len(set(keys))>=2 and _present(keys,r['start'],flat,times):
            anchors.append(r['start'])
    evidence=[(u,_norm(x),v) for u,x,v in tx if v>=.48 and not x.startswith('<')]
    seen=defaultdict(list);jobs=[]
    for r in [*mapped,*_structured(p,mapped)]:
        if not (0<=r['start']<duration-.15 and .22<=r['end']-r['start']<=9):continue
        for q in _parts(r):
            s,e=q['start'],min(q['end'],duration)
            if not .21<=e-s<=8 or not q.get('words'):continue
            keys=[_norm(w['text']) for w in q['words']]
            text=_text(q).strip()
            back=bool(q.get('background'))
            edges=int(any(.25<=s-u<=15 for u in anchors))+int(any(.25<=u-s<=15 for u in anchors))
            heard={x for u,x,v in evidence if s-.72<=u<e+.25 and x in keys}
            # A lone cue needs an actual unprompted hit and either an explicit
            # role or matched neighbours. Do not create words out of a pause.
            if (not 1<=len(keys)<=16 or not all(keys) or len(text)>70 or
                    not re.search('[a-zA-Z一-龥가-힣]',text) or
                    (len(keys)==1 and (len(keys[0])<3 or not (back or edges==2)
                       or not any(x==keys[0] and v>=.78 and abs(u-s)<=.58 for u,x,v in evidence))) or
                    (t.get('groupDance') and not _target_language(keys,0,len(keys)))):continue
            if _present(keys,s,flat,times):continue
            target=_norm(text)
            if _duplicate(text,s,e,rows):continue
            nearby=[r for r in rows if s-.65<=r['start']<e-.12]
            if any(abs(r['start']-s)<.76 and (
                    _norm(_text(r)) in target or target in _norm(_text(r))) for r in nearby):continue
            if not back and any(abs(s-r['start'])<.65 and
                    sum(k==_norm(w['text']) for k,w in zip(keys,r['words']))>=max(2,len(keys)*.55)
                    for r in nearby):continue
            if any(abs(s-t0)<.55 for t0 in seen[target]):continue
            seen[target].append(s)
            occupied=any(r['start']<s+.12 and r['end']>s+.19 for r in rows)
            repeated=_between_calls(keys,s,flat,times)
            short=len(keys)<=7 and e-s<=3.9
            # Rank evidence, not release order. These are search priorities
            # only; none of them can waive the two acoustic measurements.
            priority=(3*back+3*repeated+2*edges+min(4,2*len(heard))+
                      2*int(not occupied)+short+3*int(embedded and short)+int(q.get('_precise',False)))
            jobs.append((priority,dict(q,start=s,end=e,text=text,_repeated=repeated),keys))
    return _ranked(jobs,duration)


def _side(t,local):
    if not t.get('path') or not getattr(local,'clock',None):return
    local.cancel()
    try:
        stereo=samples(t['path'],stereo=True)
    except (OSError,ValueError,RuntimeError):
        return
    if abs(len(stereo)-len(local.x))>.075*RATE:return
    return Local(local.clock,(stereo[:,0]-stereo[:,1])*.5,local.cancel)


def _verify(r,keys,decoder,tx,side=False,budget=None):
    """Require unforced high-ranking syllables as well as repeatable alignment.
    Alignment alone can assign a plausible clock even to the wrong phrase.
    """
    n=len(keys)
    sample=dict(r,end=round(min(r['end'],r['start']+max(1.65,.69*n)),3))
    if budget is not None:
        if budget[0]<2:return
        budget[0]-=1
    first=decoder(sample,1.,1.31)
    if (not _valid(first,n) or abs(first[0][0]-r['start'])>.88 or
            sum(v[2]<=8 for v in first)<.50*n):return
    if budget is not None:budget[0]-=1
    second=decoder(sample,.96,1.52)
    if not _valid(second,n):return
    stamps=[];strong=plausible=peaks=0
    for i,(a,b) in enumerate(zip(first,second)):
        if abs(a[0]-b[0])>.15:return
        stamp=round((a[0]+b[0])*.5,3)
        if stamp<0 or stamps and not .054<=stamp-stamps[-1]<=1.5:return
        stamps.append(stamp)
        rank=max(a[2],b[2]);score=min(a[1],b[1])
        if n==1 and (rank or score<-2.3 or not any(
                abs(u-stamp)<=.16 and _norm(x)==keys[i] and v>=.78 for u,x,v in tx)):return
        good=rank<=5 and score>=-6.5
        fair=rank<=32 and score>=-9.2
        if not good and (n<=2 or _CONTRAST.fullmatch(keys[i])):return
        if not fair and (i==n-1 or n<6 or rank>210 or score<-14.):return
        strong+=int(good);plausible+=int(fair)
        peaks+=int(a[2]==0 or b[2]==0)
    if (stamps[-1]>r['end']+.24 or abs(stamps[0]-r['start'])>.87
            or not _audible(decoder.x,stamps)):return
    # Korean label tokens often span several syllables; the projection has
    # one unit per syllable. Split only for this content comparison.
    if any(re.search('[가-힣]',k) for k in keys):
        tx=[(t,c,score) for t,token,score in tx if stamps[0]-.15<=t<=stamps[-1]+.2
            for c in (_key(token) if re.fullmatch('[가-힣]+',_key(token)) else [token])]
    compatible,heard=_supported(r,stamps,tx)
    if side:
        if peaks<max(1,ceil(n*.34)):return
        # The main voice can legitimately say different words. Require a
        # clearly exposed second voice to override a competing transcription.
        if not compatible and peaks<ceil(n*.70):return
    elif not compatible:return
    if n<=2:
        if peaks<n or not side and not heard:return
    elif (strong<max(2,ceil(.54*n)) or plausible<n-1 or
          not (heard or peaks>=ceil(.32*n) or strong>=ceil(.8*n) or
               r.get('_repeated') and strong>=n-1 and plausible==n)):return
    if n>1 and stamps[-1]-stamps[0]<.097*(n-1):return
    return stamps


def recover(p,a,t,rows,local,transcript):
    if (not rows or not p.get('_mappedLines') or t.get('sidecar') or
            p.get('mode')=='beats' or p.get('fullLyrics',{}).get('locked')):
        return rows,[],[],[]
    duration=a['duration']
    if not isfinite(duration) or not 1<=duration<=900:return rows,[],[],[]
    jobs=_plan(p,t,rows,duration,transcript,bool(a.get('embedded')))
    if hasattr(local,'includes'):
        # This verifier can also put entire lead refrains back on a blank
        # screen. Keep these, but do not spend extra passes on backing parts.
        def vacant(q):
            lo,hi=q['start'],q['end']
            if q.get('background') or not local.includes(lo,hi):return False
            # Most of the missing phrase must be free of existing lead
            # words, even if the screen has wrapped a lyric onto two rows.
            covered=sum(max(0.,min(r['end'],hi)-max(r['start'],lo)) for r in rows)
            return covered<.45*(hi-lo)
        jobs=[job for job in jobs if vacant(job[1])]
    if not jobs:return rows,[],[],[]
    side=None;loaded=False
    proposals=[];budget=[22]
    for _,q,keys in jobs:
        if budget[0]<2:break
        # Existing Local windows are cached by text and exact time bounds.
        stamps=_verify(q,keys,local,transcript,budget=budget)
        if not stamps and budget[0]>=2 and len(keys)>1:
            if not loaded:
                side=_side(t,local);loaded=True
            if side:
                lo=max(0,round((q['start']-.8)*RATE));hi=round((q['end']+.4)*RATE)
                band=side.x[lo:hi]
                if len(band) and np.dot(band,band)>max(1.e-7*len(band),
                                .002*np.dot(local.x[lo:hi],local.x[lo:hi])):
                    stamps=_verify(q,keys,side,transcript,True,budget)
        if stamps and stamps[-1]+.105<=duration and _audible(local.x,stamps):
            proposals.append((stamps[0],stamps,q,keys))

    result=list(rows);changes=[];backing=[]
    protected=[(e['tail'][0]['start']-.1,e['until']+.22) for e in (p.get('noteOverlap') or [])
               if e.get('tail') and e.get('until') is not None]
    protected.extend((b['start'],b['end']) for b in (p.get('backing') or []))
    for start,stamps,q,keys in sorted(proposals,key=lambda k:k[0]):
        end=round(min(duration,stamps[-1]+.48),3)
        # Reject hypotheses that landed on an existing occurrence instead of
        # the expected answer, even if the reference offset looked different.
        units=[(w['start'],_norm(w['text'])) for r in result for w in r['words']]
        if _present(keys,start,[v for _,v in units],[s for s,_ in units]):continue
        if _duplicate(q['text'],start,end,result) or _duplicate(q['text'],start,end,backing):continue
        if any(lo<end and hi>start for lo,hi in protected):continue
        if any(b['end']>start and b['start']<end for b in backing):continue
        at=bisect_left([r['start'] for r in result],start)
        left=result[at-1] if at else None
        right=result[at] if at<len(result) else None
        overlaps=left and left['end']>start or right and right['start']<stamps[-1]+.11
        if overlaps or q.get('background'):
            text=q['text'].strip()
            if (len(text)>42 or sum(1 if ord(c)>255 else .5 for c in text)>18
                    or end-start<.28 or any(_norm(b['text'])==''.join(keys) and
                      abs(b['start']-start)<.7 for b in backing)):continue
            backing.append(dict(start=start,end=end,text=text))
            changes.append(dict(kind='叠唱补显',start=start,end=end,addedRows=0,words=0,
                                displayWords=len(keys),detail='副声部有独立发声依据，保留原主行。'))
        else:
            from full_lyrics import _wrap
            if right:end=min(right['start'],end)
            words=[dict(start=s,text=w['text']) for s,w in zip(stamps,q['words'])]
            parts=_wrap([dict(start=start,end=end,words=words)])
            result[at:at]=parts
            changes.append(dict(kind='补回应答',start=start,end=end,addedRows=len(parts),words=len(keys),
                                detail='本版唱词在独立窗口重复定位，补入原有空白。'))
    return result,changes,[],backing

