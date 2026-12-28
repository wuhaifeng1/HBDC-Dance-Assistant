"""Repair a short omission between exact text anchors in the selected edition.
All new timings must come from THIS occurrence in the local recording.
"""
from collections import defaultdict
import re
from statistics import median
from ctc_clock import cues
from full_gaps import _parse, _words, _key, _valid, _supported
from online import _han

def _source(synced, plain, hint, *, complete=False):
    if synced:
        return _parse(synced, hint, complete=complete)
    if not isinstance(plain,str) or not 1<=len(plain)<=80000:
        return []
    lines=[s.strip() for s in plain.splitlines() if s.strip()]
    if len(lines)>500 or any(re.search(r'\[\d+:|<\d+:',s) for s in lines):
        return []
    # Supply ordinal positions only to reuse the same multilingual tokenizer.
    # No source clock (even a valid one) is used in _gap or _measure.
    return _parse('\n'.join('[%02d:%02d.00]'%divmod(j+1,60)+s for j,s in enumerate(lines)),hint,complete=complete)

def _eligible(p,a,t):
    m=p.get('stats') or {}
    r=p.get('record') or {}
    return (p.get('mode')=='online' and r.get('titleMatch') and not t.get('sidecar')
            and a.get('source')=='asr' and not a.get('embedded') and not p.get('noteOverlap')
            and not m.get('partial') and m.get('score',0)>=.65 and m.get('coverage',0)>=.60
            and m.get('parts')==3 and m.get('matched',0)>=50)

def _norm(row):
    return [_han(s) for s in _words(row)]

def _measure(test,local,transcript,lo,hi,strict=False,replace=False):
    from reprise import _audible
    n=len(test['words'])
    views=[]
    for speed,pad in ((1.,1.30),(.942,1.57),(1.035,1.22)):
        v=local(test,speed,pad)
        if not _valid(v,n) or sum(z[2]<=24 and z[1]>=-10 for z in v)<.55*n:return
        views.append(v)
    stamps=[]
    strong=good=fair=0
    for group in zip(*views):
        t=round(median(z[0] for z in group),3)
        spread=max(z[0] for z in group)-min(z[0] for z in group)
        if spread>(.19 if all(z[2]<=2 for z in group) else .165):return
        strong+=sum(z[2]<=2 and z[1]>=-5.8 for z in group)>=2
        good+=sum(z[2]<=8 and z[1]>=-8 for z in group)>=2
        fair+=sum(z[2]<=16 and z[1]>=-9 for z in group)>=2
        stamps.append(t)
    if stamps[0]<lo or stamps[-1]>hi or any(
            not .055<=v-u<=6 for u,v in zip(stamps,stamps[1:])):return
    if not _audible(local.x,stamps):return
    if any(v-u>2.2 for u,v in zip(stamps,stamps[1:])) and strong<n:return
    ok,heard=_supported(test,stamps,transcript)
    if not ok or strong<2 or fair<n-1:return
    if replace:
        if (strong<.36*n or good<.6*n or fair<.80*n or
                any(v[0][2]>3 or v[-1][2]>3 for v in views) or
                abs(stamps[0]-test['start'])>.28 or hi-stamps[-1]>.48):return
    elif strict:
        if not (good>=.8*n and strong>=.67*n and (heard or strong==n)):return
    elif n<=3:
        if strong<n and (fair<n or good<n-1 or not heard and strong<2):return
    elif good<.70*n or strong<.32*n:return
    return stamps

def _gap(keys,index,before,after):
    # Ambiguous repeated anchors must either imply identical text or fail.
    left=tuple(before[-3:])
    right=after[:3]
    if len(left)!=3 or len(right)!=3 or not all(left+tuple(right)):return
    options={}
    for k in index.get(left,()):
        for j in range(k,min(len(keys)-2,k+25)):
            if keys[j:j+3]!=right:continue
            if j-k<2:return
            options[tuple(keys[k:j])]=(k,j)
            # Never skip over an earlier exact occurrence of the right anchor.
            break
    if any(len(key)<=16 for key in options):
        options={k:v for k,v in options.items() if len(k)<=16}
    if len(options)==1:
        text,(k,j)=next(iter(options.items()))
        if all(text) and len(set(text))>=2:return k,j

def _insert(prev,nxt,words,stamps,breaks):
    # Respect long pauses. Join short tails to the next line only when sung
    # in one breath. Do not make a single isolated word flash on screen.
    extra=[dict(text=w['text'],start=s) for w,s in zip(words,stamps)]
    groups=[[]]
    for i,w in enumerate(extra):
        if i and (stamps[i]-stamps[i-1]>2.2 or i in breaks or len(groups[-1])>=14):
            if groups[-1][-1]['text'].endswith(" '"):
                groups[-1][-1]['text']=groups[-1][-1]['text'][:-2]
                w['text']="'"+w['text']
            groups.append([])
        groups[-1].append(w)
    prev=dict(prev,end=min(prev['end'],stamps[0]))
    if len(groups[0])<=2 and stamps[0]-prev['words'][-1]['start']<=.70 and len(prev['words'])<=11:
        block=groups.pop(0)
        left=[dict(w) for w in prev['words']]
        if re.search(r'[A-Za-z]$',left[-1]['text']) and re.match(r"[a-zA-Z']",block[0]['text']):
            left[-1]['text']+=' '
        prev=dict(prev,words=left+block,end=round(min(nxt['start'],groups[0][0]['start'] if groups else nxt['start'],block[-1]['start']+.85),3))
    if groups and len(groups[-1])<=2 and nxt['start']-stamps[-1]<=.8 and len(nxt['words'])<=11:
        block=groups.pop()
        if re.search(r'[a-zA-Z]$',block[-1]['text']) and re.match(r'[a-zA-Z]',nxt['words'][0]['text']):
            block[-1]['text']+=' '
        nxt=dict(nxt,start=block[0]['start'],words=block+nxt['words'])
    mid=[]
    for j,group in enumerate(groups):
        limit=groups[j+1][0]['start'] if j+1<len(groups) else nxt['start']
        stop=round(min(limit, group[-1]['start']+.86),3)
        mid.append(dict(start=group[0]['start'],words=group,end=stop))
    return [prev,*mid,nxt]

def _after_break(src,rows,local,transcript,changes):
    # Reject a short, weak fragment after an instrumental break only when a
    # unique long suffix survives and the reconstructed prefix fits the voice.
    result=list(rows)
    for j in range(1,len(rows)-1):
        prev,live,nxt=rows[j-1:j+2]
        tail=_norm(nxt)
        if (live['start']-prev['end']<8 or not 3<=len(live['words'])<=5 or
                not 1.3<nxt['start']-live['start']<4 or len(tail)<7
                or not all(re.fullmatch('[一-龥]',s) for s in tail)):continue
        proposals=[r for r in src if 6<=len(r['words'])-len(tail)<=14 and _norm(r)[-len(tail):]==tail]
        if len(proposals)!=1:continue
        words=proposals[0]['words'][:-len(tail)]
        if _norm(live)==_norm(proposals[0])[:len(live['words'])]:continue
        test=dict(start=live['start']-.12,end=nxt['start'],words=words)
        old=local(dict(test,words=live['words']),1.,1.3)
        if not _valid(old,len(live['words'])) or sum(z[2]>100 for z in old)<2:continue
        u=_measure(test,local,transcript,prev['end']+.1,nxt['start']-.1,replace=True)
        if not u:continue
        result[j]=dict(start=u[0],end=nxt['start'],words=[dict(text=w['text'],start=s) for w,s in zip(words,u)])
        changes.append(dict(kind='复核错句',detail='间奏后重新核对短句，请回听',start=u[0],end=nxt['start'],words=len(u)))
    return result

def repair(p,a,t,rows,local,transcript):
    if not _eligible(p,a,t) or not rows:return rows,[],[]
    src=_source(p.get('fullReference'),p.get('plainReference'),t['title'])
    keys=[s for r in src for s in _norm(r)]
    if not 20<=len(keys)<=4000:return rows,[],[]
    words=[w for r in src for w in r['words']]
    ends=set()
    k=0
    for r in src:
        k+=len(r['words'])
        ends.add(k)
    index=defaultdict(list)
    for j in range(3,len(keys)):index[tuple(keys[j-3:j])].append(j)
    actual=[s for r in rows for s in _norm(r)]
    issues=[];changes=[]
    strict=bool(p['record'].get('artistConflict') or not p.get('fullReference'))
    result=rows if strict else _after_break(src,rows,local,transcript,changes)
    out=list(result)
    at=len(actual)
    budget=14
    for j in range(len(rows)-1,0,-1):
        prev,nxt=rows[j-1:j+1]
        at-=len(nxt['words'])
        if result[j] is not nxt or result[j-1] is not prev:continue
        left=prev['words'][-1]['start']
        right=nxt['start']
        if not .62<=right-left<=10 or not budget:continue
        gap=_gap(keys,index,actual[max(0,at-3):at],actual[at:at+3])
        if not gap:continue
        k,e=gap
        if right-left<.084*(e-k)+.12:continue
        budget-=1
        start=round(max(left+.13,min(prev['end'],left+(.20 if right-left<1.4 else .55))),3)
        if e-k>16:
            if not strict and right-start>3:
                issues.append(dict(kind='句间疑似漏词，未自动补入',start=start,end=right,
                                   _expected=[w['text'] for w in words[k:e]]))
            continue
        test=dict(start=start,end=right,words=words[k:e])
        stamps=_measure(test,local,transcript,left+.10,right-.11,strict)
        if not stamps:
            if right-start>1.05 and (any(start<=u<right-.1 and prob>=.35 and _key(s)
                    for u,s,prob in transcript) or right-start<6 and (not strict or e-k>=5)):
                issues.append(dict(kind='句间疑似漏词，未自动补入',start=start,end=right,
                                   _expected=[w['text'] for w in words[k:e]]))
            continue
        block=_insert(out[j-1],out[j],words[k:e],stamps,{i-k for i in ends if k<i<e})
        out[j-1:j+1]=block
        changes.append(dict(kind='原词补行',detail='按前后唱词和本段录音补词',start=stamps[0],
                            end=stamps[-1],words=len(stamps),addedRows=len(block)-2))
    return out,changes,issues
