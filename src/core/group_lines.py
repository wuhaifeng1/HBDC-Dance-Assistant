"""Decode a bracketed group of lines as ONE utterance.

An echo printed in parentheses may belong to a different singer. Resolve
the uninterrupted main part against the local audio and keep both outer
phrases fixed. Never infer a missing line from its time alone.
"""
from collections import Counter
from statistics import median
import re
from ctc_clock import cues
from full_gaps import _parse,_valid,_words
from reprise import _audible


def _keys(r):
    return tuple(_words(r))


def _find(src,rows):
    known=Counter(_keys(r) for r in rows)
    keys=[_keys(r) for r in src]
    for j in range(1,len(rows)):
        prev,nxt=rows[j-1:j+1]
        lo,hi=prev['end'],nxt['start']
        if not 1.04<=hi-lo<=15.2:continue
        pk,nk=_keys(prev),_keys(nxt)
        first=nk[:min(3,len(nk))]
        if len(first)<2 or not all(first):continue
        end=[e for e,r in enumerate(src) if abs(r['start']-hi)<1.8 and
             keys[e][:len(first)]==first]
        if len(end)!=1:continue
        e=end[0]
        shift=hi-src[e]['start']
        options=[]
        for k in range(max(0,e-6),e):
            prefix=0
            if 3<=len(pk)<=len(keys[k])-4 and keys[k][:len(pk)]==pk:
                if abs(prev['start']-src[k]['start']-shift)>1.08:continue
                prefix=len(pk)
            else:
                if k<1 or len(pk)<2 or abs(src[k]['start']+shift-lo)>1.12:continue
                # The preceding displayed phrase may include a backing part.
                raw=''.join(w['text'] for w in prev['words'])
                prior=_keys(prev)
                if re.search('[（(]',raw):
                    prior=tuple(x for x in re.findall(r"[a-z0-9]+",re.split('[（(]',raw.lower())[0]))
                if not prior or not any(keys[k-1][h:h+len(prior)]==prior for h in range(len(keys[k-1]))):continue
                if len(keys[k-1])==len(pk) and abs(prev['start']-src[k-1]['start']-shift)>1.18:continue
            block=src[k:e]
            if any(not z or not all(z) or len(z)>18 for z in keys[k:e]):continue
            n=sum(map(len,keys[k:e]))-prefix
            if not 2<=n<=49 or not .125*n<=hi-lo<=1.5*n:continue
            # Only short, established responses or a phrase with enough
            # distinctive syllables to verify unambiguously.
            # A clipped line already has a verified leading phrase. Require
            # both its retained part and the missing tail to be substantial.
            if n<6 and not (prefix>=4 and n>=4 and k+1==e or
                            not prefix and k+1==e and known[keys[k]]>=2):continue
            if n>=6 and len(set(w for group in keys[k:e] for w in group))<3:continue
            if any(r.get('background') or re.search(r'[{}<>:：()（）]',r['text']) for r in block):continue
            options.append((j,block,prefix,shift))
        if len(options)==1:yield options[0]
        elif len(options)==2 and not any(opt[2] for opt in options):
            # If two identical exclamations can serve as the left edge,
            # only test the suffix shared by both readings.
            long,short=options
            if long[1][1:]==short[1] and _keys(long[1][0])==pk:yield short


def _listen(rows,j,block,keep,shift,local,guide):
    prev,nxt=rows[j-1:j+1]
    low=prev['start'] if keep else prev['end']
    high=nxt['start']
    words=[w for r in block for w in r['words']]
    seq=[z for r in block for z in _keys(r)]
    target=dict(start=low,end=high,words=words)
    size=len(words)
    if keep:
        # Anchor a clipped ending to the following consonants. Otherwise
        # the last shared syllable may move into the next sentence.
        tail=nxt['words'][:3]
        target.update(end=tail[-1]['start']+.35,words=words+tail)
    from review_workers import probes as measure
    settings=[(1.,1.08),(.95,1.51)] if size<=3 else [(1.,.58),(.95,.79),(1.035,.45)]
    probes=measure(local,target,settings)
    if not all(_valid(x,len(target['words'])) for x in probes):return
    if keep and abs(median(x[size][0] for x in probes)-high)>.64:return
    times=[];strong=[];fair=[]
    for index,(key,hit) in enumerate(zip(seq,zip(*probes))):
        t=round(median(x[0] for x in hit),3)
        near=[x[2] for x in hit if abs(x[0]-t)<.135]
        # Keep a complete clause up to a punctuation boundary when the
        # trailing pickup is ambiguous or bleeds into the following voice.
        if (keep and len(block)==1 and 1<=size-index<=3 and index>=keep+4
            and re.search(r'[,，.!?。！]$',words[index-1]['text'].strip())
            and (len(near)<2 or t>high-.1) and strong[-1]):
            block=[dict(block[0],words=words[:index])]
            size=index
            break
        if len(near)<2:return
        grades=sorted(near)
        if key in {'not','never','cant','dont','no','you','he','she','me','his','her','不','没','别','她','我','你','他','못','안'}:
            if grades[0]>6 or grades[1]>12:return
        strong.append(grades[0]<=5 and grades[1]<=11)
        fair.append(grades[0]<=12 and grades[1]<=30)
        times.append(t)
    if not _audible(local.x,times):return
    if keep:
        if any(abs(x['start']-t)>.17 for x,t in zip(prev['words'],times)):return
        times[:keep]=[w['start'] for w in prev['words']]
    elif low-.34<=times[0]<low:
        times[0]=low
    if times[0]<low or times[-1]>high-.07 or any(not .055<=v-u<=1.6 for u,v in zip(times,times[1:])):return
    if min(times[keep]-prev['words'][-1]['start'],high-times[-1])<.075:return
    if size<=3:
        if not all(fair) or not any(strong) or not any(key==w and abs(t-s)<.35 for key,t in zip(seq,times) for s,w in guide):return
    elif (sum(fair[keep:])<.62*(size-keep) or sum(strong[keep:])<.4*(size-keep)):return
    cursor=0;out=[]
    for r in block:
        n=len(r['words']);first=times[cursor]
        if abs(first-r['start']-shift)>1.1:return
        if (not any(strong[cursor:cursor+n]) or sum(fair[cursor:cursor+n])<.45*n):return
        line=[dict(text=w['text'],start=t) for w,t in zip(r['words'],times[cursor:cursor+n])]
        cursor+=n
        stop=min(times[cursor] if cursor<size else high,round(line[-1]['start']+.66,3))
        out.append(dict(start=first,end=stop,words=line))
    return out


def restore(p,a,t,rows,local,transcript):
    if (p.get('mode')!='online' or p.get('noteOverlap') or t.get('sidecar')
        or a.get('source')!='asr' or not p.get('fullReference')
        or (p.get('record') or {}).get('artistConflict')
        or (p.get('stats') or {}).get('partial')):return rows,[],[]
    raw=re.sub(r'[（(][^（）()\r\n]{1,55}[）)]','',p['fullReference'])
    src=_parse(raw,t.get('title',''))
    if not 8<=len(src)<=320:return rows,[],[]
    guide=[(w['start'],k) for r in cues(a['lrc']) for w,k in zip(r['words'],_words(r))]
    changed=[];out=rows[:]
    from full_lyrics import _wrap
    jobs={job[0]:job for job in _find(src,rows)}
    if (hasattr(local,'includes') and (p.get('_editionMatch') or {}).get('mode')!='cut'
        and any(j not in jobs and 1.04<=rows[j]['start']-prev['end']<=15.2
                and local.includes(prev['end'],rows[j]['start']) for j,prev in enumerate(rows[:-1],1))):
        # The original clock can put two repeats equally close to the next
        # line. Recheck unassigned slots on the recording's verified clock.
        # Strip parenthetical backing from the same reference as above.
        from replica import _stamp
        for kind,lines,near,direct in p.get('_layouts') or ():
            if kind!='selected' or len(near)<5 or len(direct)<3:continue
            if any(r.get('_unmapped') or r['start']<0 for r in lines):continue
            timed='\n'.join('['+_stamp(round(r['start']*1000))+']'+r['text'] for r in lines)
            mapped=_parse(re.sub(r'[（(][^（）()\r\n]{1,55}[）)]','',timed),t['title'])
            if [_keys(r) for r in mapped]!=[_keys(r) for r in src]:continue
            for job in _find(mapped,rows):jobs.setdefault(job[0],job)
    for j,block,keep,shift in sorted(jobs.values(),key=lambda job:job[0])[:9][::-1]:
        if out[j-1:j+1]!=rows[j-1:j+1]:continue
        lines=_listen(rows,j,block,keep,shift,local,guide)
        if not lines:continue
        part=_wrap(lines)
        out[j-int(bool(keep)):j]=part
        changed.append(dict(kind='连句核词',start=lines[0]['words'][keep]['start'],end=lines[-1]['end'],
                            words=sum(len(r['words'])for r in lines)-keep,addedRows=len(part)-int(bool(keep)),
                            detail='两端原词限定当前轮次，多次局部定位核对主唱与应答。'))
    return out,changed,[]

