"""Restore a missing verse in a local edit, never replace a whole recording.

Candidate lyrics are only a source of words. Public cue times never determine
the time of an inserted passage. Match both unchanged flanks first; if a splice
removed one of them, require a much longer run of locally heard words.
"""
from __future__ import annotations

from difflib import SequenceMatcher
from itertools import chain
from urllib.parse import urlencode
import re

from ctc_clock import cues
from full_gaps import _parse, _supported, _valid, _words
import online


def _eligible(t,a,p):
    rec=p.get('record') or {}
    return (p.get('mode')=='online' and rec.get('titleMatch') and p.get('fullReference')
            and a.get('source')=='asr' and not a.get('embedded') and not t.get('sidecar')
            and 30<=a.get('duration',0)<=720 and not t.get('groupDance'))


def _guide(p,a):
    return [(w['start'],k) for r in cues(p.get('guide') or a.get('lrc',''))
            for w,k in zip(r['words'],_words(r)) if k]


def _flat(rows):
    return list(chain.from_iterable(rows))


def _grams(words):
    return set(zip(words,words[1:],words[2:]))


def _library(raw,title):
    src=_parse(raw,title)
    if not 3<=len(src)<=280:return []
    if sum(len(r['words']) for r in src)>3000:return []
    return src


def _keys(src):
    return [_words(r) for r in src]


def _family(basis,other):
    return len(basis & other)>=max(10,.26*min(len(basis),len(other)))


def _common(a,b):
    return next((i for i,(x,y) in enumerate(zip(a,b)) if x!=y),min(len(a),len(b)))


def _heard(guide,left,right):
    return [w for t,w in guide if left-.03<=t<right-.08]


def _count(a,b):
    return sum(k.size for k in SequenceMatcher(None,a,b,autojunk=False).get_matching_blocks())


def _holes(rows,keys,guide):
    """Combine a hole and one short, poorly supported line between two gaps."""
    i=0
    while i<len(rows):
        left=rows[i-1]['end'] if i else 0.
        right=rows[i]['start']
        if right-left>=2 and len(_heard(guide,left,right))>=3:
            j=i
            stop=rows[i]['end']
            if (i+1<len(rows) and stop-right<3.4 and rows[i+1]['start']-stop>1.6
                    and len(keys[i])<=9 and _count(_heard(guide,right,stop),keys[i])<.64*len(keys[i])):
                j+=1
                right=rows[j]['start']
            heard=_heard(guide,left,right)
            if right-left<=29 and len(heard)<=44:
                yield i,j,left,right,heard
                i=j
        i+=1


def collect(t,a,p,rows):
    """One additional, rate-limited, public-title search on uncertain edits.

    Reuse the resolver's in-memory list before considering more LRCLIB hits.
    Do not truncate the search to the top duration/artist matches: a different
    mix may explain only a few words, making it a poor full-track match.
    """
    if not _eligible(t,a,p):return []
    rec=p['record']
    title=online._clean(rec.get('trackName',''),'')[0]
    original=online._clean((t.get('identity') or {}).get('title') or t.get('title',''),'')[0]
    if (not title or len(title)>95 or not online.title_matches(title,original)
            or online._META.search(title) or online._META.search(original)):return []
    src=_library(p['fullReference'],title)
    if not src:return []
    base=_flat(_keys(src))
    grams=_grams(base)
    guide=_guide(p,a)
    if len(grams)<14 or not 18<=len(guide)<=2400:return []
    edited=bool((t.get('editionProfile') or {}).get('mode')=='variant'
                or (t.get('identity') or {}).get('edited') or (p.get('stats') or {}).get('partial')
                or rec.get('duration') and abs(rec['duration']-a['duration'])>max(6,.04*a['duration']))
    unknown=not rec.get('artistMatch') or rec.get('artistConflict')
    if not unknown and not edited:return []
    current=cues(p.get('lrc',''))
    # Look for a locally sung run almost absent from the selected text, even
    # when the first timing pass has stretched an unrelated line over it.
    observed=[w for _,w in guide]
    novel=_grams(observed)-grams
    mismatch=any(guide[j+10][0]-guide[j][0]<=15 and
                 sum(tuple(observed[k:k+3]) in novel for k in range(j,j+9))>=8
                 for j in range(len(guide)-10))
    hole=any(len(g[-1])>=5 for g in _holes(current,_keys(current),guide))
    if not (hole or mismatch and edited):return []
    hits=list(rows or ())
    status=online.status()
    if status['enabled'] and not status['offline']:
        hits.extend(dict(r,provider='LRCLIB') for r in
                    online._request('search?'+urlencode({'q':title})))
    seen={tuple(base)}
    ranked=[]
    for r in hits[:64]:
        raw=r.get('syncedLyrics')
        if (not raw or not r.get('id') or
                not online.title_matches(title,online._clean(r.get('trackName',''),'')[0])):
            continue
        alt=_library(raw,title)
        tokens=tuple(_flat(_keys(alt)))
        if not tokens or tokens in seen:continue
        seen.add(tokens)
        other=_grams(tokens)
        if not _family(grams,other):continue
        evidence=len(novel & other)
        if evidence<2:continue
        ranked.append((evidence,dict(provider=r.get('provider','LRCLIB'),id=r['id'],lrc=raw)))
    return [r for _,r in sorted(ranked,key=lambda x:-x[0])[:3]]


def _sources(p,t,keys):
    title=t.get('title','')
    primary=_library(p.get('fullReference'),title)
    base=_grams(_flat(_keys(primary)))
    if not _family(base,_grams(_flat(keys))):return
    yield True,primary,_keys(primary)
    for obj in (p.get('verseSources') or [])[:3]:
        alt=_library(obj.get('lrc'),title)
        terms=_keys(alt)
        if _family(base,_grams(_flat(terms))):
            yield False,alt,terms


def _protected(p,i,j,left,right):
    return (any(i<=z['line']<=j for z in p.get('noteOverlap') or ()) or
            any(z['start']<right and z['end']>left for z in p.get('backing') or ()))


def _fragments(keys,library,gap):
    """Bounded whole-line candidates next to exact, contiguous local anchors."""
    i,j,left,right,heard=gap
    prefix=_flat(keys[:i])[-10:]
    suffix=_flat(keys[j:])[:10]
    old=_flat(keys[i:j])
    variants={}
    for primary,src,terms in library:
        for start in range(len(terms)):
            a=_common(prefix[::-1],_flat(terms[max(0,start-4):start])[::-1])
            for stop in range(start+1,min(len(terms),start+7)+1):
                proposed=_flat(terms[start:stop])
                n=len(proposed)
                if n>min(48,len(heard)*1.7+1):break
                if n<max(4,.57*len(heard)) or not all(proposed):continue
                b=_common(suffix,_flat(terms[stop:stop+4]))
                if max(a,b)<4:continue
                hits=SequenceMatcher(None,heard,proposed,autojunk=False).get_matching_blocks()
                nmatch=sum(h.size for h in hits)
                content={proposed[k] for h in hits for k in range(h.b,h.b+h.size)
                         if len(proposed[k])>=4 or re.search('[一-鿿ぁ-ヺ가-힣]',proposed[k])}
                ordered=any(h.size>=3 for h in hits)
                bracketed=min(a,b)>=4
                if primary and bracketed and nmatch>=2 and len(content)>=2:
                    mode='flanks'
                elif (ordered and nmatch>=max(6,.67*max(n,len(heard))) and len(content)>=2):
                    mode='passage'
                elif (not i and primary and b>=7 and nmatch>=2
                      and .75*len(heard)<=n<=1.3*len(heard)):
                    mode='prefix'
                else:continue
                if old and (mode!='passage' or nmatch<_count(old,heard)+3):continue
                seq=tuple(proposed)
                score=(primary and bracketed,2.2*nmatch-n,primary,a+b)
                if seq not in variants or score>variants[seq][0]:
                    variants[seq]=(score,mode,src[start:stop],primary)
    return sorted(variants.values(),key=lambda x:x[0],reverse=True)[:2]

def _measure(local,row):
    """Keep the local CTC peaks, even when two source versions have different tempos."""
    n=len(row['words'])
    first=local(row,1.,.57)
    if not _valid(first,n):return
    # At zero, changing left context alone would produce the very same samples.
    second=local(row,.985 if row['start']<.57 else 1.,1.37)
    if not _valid(second,n):return
    times=[];clear=[];strong=[]
    for u,v in zip(first,second):
        times.append(round((u[0]+v[0])*.5,3))
        close=abs(u[0]-v[0])<=.23
        clear.append(close and min(u[2],v[2])<=3 and max(u[2],v[2])<=12
                     and min(u[1],v[1])>-9)
        strong.append(close and max(u[2],v[2])<=2 and min(u[1],v[1])>=-5.6)
    return times,clear,strong


def _accept(src,local,tx,gap,mode,old):
    i,j,left,right,heard=gap
    if any(re.search(r"[()（）<>]|https?://|翻译|作词|作曲|录音|制作|版权|字幕|编曲",r['text'])
           for r in src):return
    row=dict(start=left,end=right,words=_flat([r['words'] for r in src]))
    n=len(row['words'])
    measured=_measure(local,row)
    if not measured:return
    times,clear,strong=measured
    if (sum(clear)<(.77 if mode=='prefix' else .65)*n or sum(strong)<.52*n or
            not clear[-1] or not any(clear[:2]) or
            times[0]>left+5.0 or times[0]<left-.05 or times[-1]>right-.12 or
            any(not .054<=b-a<=3.15 for a,b in zip(times,times[1:]))):return
    times[0]=max(times[0],left)
    if times[1]-times[0]<.05:return
    if not _supported(row,times,tx)[0]:return
    if old:
        # Never overwrite a well-attested existing row, or even a strong word
        # that is incompatible with the proposed replacement at that moment.
        evidence=_measure(local,old)
        if (not evidence or sum(evidence[1])>=.8*len(old['words'])
                or sum(evidence[2])>=.55*len(old['words'])):return
        for key,pos,ok in zip(_words(old),evidence[0],evidence[2]):
            if ok and not any(k==key and abs(pos-t)<.55 for k,t in zip(_words(row),times)):
                return
    out=[];start=0
    for line in src:
        end=start+len(line['words'])
        if sum(clear[start:end])<max(1,.50*(end-start)):return
        words=[dict(text=w['text'],start=t) for w,t in zip(line['words'],times[start:end])]
        bound=times[end] if end<n else right
        close=round(min(bound,words[-1]['start']+1.35),3)
        if close-words[0]['start']<.28:return
        out.append(dict(words=words,start=words[0]['start'],end=close))
        start=end
    return out


def _edits(keys,library,rows,guide):
    """Local substitutions at a splice, not a search for the nearest global line."""
    candidates={}
    for primary,src,terms in library:
        for j,new in enumerate(terms):
            if not 5<=len(new)<=22 or not all(new):continue
            prev=tuple(_flat(terms[max(0,j-3):j])[-4:])
            post=tuple(_flat(terms[j+1:j+4])[:4])
            if min(len(prev),len(post))==4:
                candidates.setdefault((prev,post),[]).append((new,src[j],primary))
    for i,old in enumerate(keys):
        if not 5<=len(old)<=22:continue
        context=(tuple(_flat(keys[max(0,i-3):i])[-4:]),tuple(_flat(keys[i+1:i+4])[:4]))
        # The next phrase may itself differ by one word. Still require two
        # exact immediate neighbours on each side and four on one side.
        nearby=[value for (pre,post),values in candidates.items()
                if _common(context[0][::-1],pre[::-1])>=2 and _common(context[1],post)>=2
                and (context[0]==pre or context[1]==post) for value in values]
        if not nearby:continue
        row=rows[i]
        heard=_heard(guide,row['start'],row['end'])
        support=_count(heard,old)
        if support>len(heard)-2:continue
        for new,src,primary in nearby:
            if new==old or abs(len(new)-len(old))>3:continue
            if re.search(r'[<>（）()]',src['text']):continue
            ops=[op for op in SequenceMatcher(None,old,new,autojunk=False).get_opcodes() if op[0]!='equal']
            if len(ops)!=1:continue
            kind,x,y,u,v=ops[0]
            if (kind!='replace' or not 1<=y-x<=4 or not 2<=v-u<=4
                    or len(old)-(y-x)<4 or not u or v==len(new)):continue
            if (not any(heard[k:k+v-u]==new[u:v] for k in range(len(heard))) or
                    _count(heard,new)<max(4,support+2)):continue
            yield i,src,x,y,u,v,primary


def _correct(row,ref,local,tx,x,y,u,v):
    """Only the disputed tokens may move. Keep the timing of their neighbours."""
    before=_measure(local,row)
    if not before or any(before[1][x:y]):return
    test=dict(row,words=ref['words'])
    after=_measure(local,test)
    if not after:return
    times,clear,strong=after
    if (not all(clear[u:v]) or not any(strong[u:v])
            or sum(clear)<.56*len(clear) or not _supported(test,times,tx)[0]):return
    words=row['words']
    replacement=[dict(text=w['text'],start=t) for w,t in zip(ref['words'][u:v],times[u:v])]
    merged=words[:x]+replacement+words[y:]
    if any(b['start']-a['start']<.055 for a,b in zip(merged,merged[1:])):return
    return dict(row,words=merged)


def restore(p,a,t,rows,local,transcript):
    """Return independent proposed rows, an audit trail, and unresolved high-evidence gaps."""
    if not _eligible(t,a,p) or not 4<=len(rows)<=300:return rows,[],[]
    guide=_guide(p,a)
    if not 12<=len(guide)<=2400:return rows,[],[]
    keys=_keys(rows)
    library=list(_sources(p,t,keys))
    if not library:return rows,[],[]
    changes=[];flags=[];jobs=[];occupied=set();tests=0
    # All plans refer to the input rows. Never promote a new line to an anchor.
    for gap in _holes(rows,keys,guide):
        i,j,left,right,heard=gap
        if tests>=8:break
        if _protected(p,i,j,left,right):continue
        candidates=_fragments(keys,library,gap)
        for score,mode,src,primary in candidates:
            tests+=1
            found=_accept(src,local,transcript,gap,mode,rows[i] if i<j else None)
            if not found:continue
            from full_lyrics import _wrap
            group=_wrap(found)
            if not group or min(r['end']-r['start'] for r in group)<.25:continue
            jobs.append((i,j,group))
            occupied.update(range(i,j))
            changes.append(dict(kind='补回唱段',start=found[0]['start'],end=found[-1]['end'],
                words=sum(len(r['words']) for r in group),addedRows=len(group)-(j-i),
                detail=('主选歌词' if primary else '同曲另一版')+'与本地唱词及两次原声核对相符。'))
            break
        else:
            if any(m=='passage' for _,m,_,_ in candidates):
                flags.append(dict(kind='异版唱段待复听',start=left,end=right))
    for i,src,x,y,u,v,primary in _edits(keys,library,rows,guide):
        if tests>=10:break
        row=rows[i]
        if i in occupied or _protected(p,i,i+1,row['start'],row['end']):continue
        tests+=1
        fixed=_correct(row,src,local,transcript,x,y,u,v)
        if not fixed:continue
        occupied.add(i)
        jobs.append((i,i+1,[fixed]))
        changes.append(dict(kind='复唱变词',start=fixed['words'][u]['start'],
            end=fixed['words'][v]['start'],words=v-u,addedRows=0,
            detail=('主选歌词' if primary else '同曲另一版')+'的不同唱法获连续听写及两次原声核对支持。'))
    if not jobs:return rows,[],flags
    out=list(rows)
    for i,j,part in sorted(jobs,key=lambda z:(z[0],z[1]),reverse=True):
        out[i:j]=part
    return out,sorted(changes,key=lambda x:x['start']),flags

