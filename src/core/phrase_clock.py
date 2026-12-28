"""Reopen phrase boundaries after completion. Evidence stays in recording time."""
from copy import deepcopy
from bisect import bisect_left, bisect_right
from full_retime import normalized as key


def _events(transcript):
    out=[]
    for t,x,p in transcript:
        if x.startswith('<') or not key(x) or p<.22: continue
        word=key(x)
        if out and word==out[-1][1] and t-out[-1][0]<.092:
            if p>out[-1][2]:out[-1]=(t,word,p)
        else:out.append((t,word,p))
    return out


def _runs(words,seq):
    """Only contiguous matches, including their stable neighbours. Never choose
    an arbitrary occurrence of a repeated word or a match across a cut."""
    keys=[key(w['text']) for w in words]
    n=len(keys)
    for i,x in enumerate(keys):
        for a,(_,y,_) in enumerate(seq):
            if not x or x!=y or (i and a and keys[i-1]==seq[a-1][1]):continue
            m=1
            while i+m<n and a+m<len(seq) and keys[i+m]==seq[a+m][1]:m+=1
            if m<3 or len(set(keys[i:i+m]))<3:continue
            parts=seq[a:a+m]
            if any(v[0]-u[0]>3.9 for u,v in zip(parts,parts[1:])):continue
            offsets=[z[0]-words[i+k]['start'] for k,z in enumerate(parts)]
            anchors={k for k,d in enumerate(offsets) if abs(d)<=.16 and parts[k][2]>=.6}
            move=[k for k,d in enumerate(offsets) if abs(d)>=.29]
            if not move or max(map(abs,offsets))>3.8:continue
            lo,hi=move[0],move[-1]
            if move!=list(range(lo,hi+1)) or any(offsets[k]*offsets[lo]<=0 for k in move):continue
            edge=(lo+i==0 or hi+i==n-1)
            if not edge and not (min(anchors,default=m)<lo and max(anchors,default=-1)>hi):continue
            if not anchors and not (edge and len(move)>=4 and len(move)==m):continue
            if len(move)==1 and (len(anchors)<2 or parts[lo][2]<.76):continue
            if min(parts[k][2] for k in move)<.33 or sum(parts[k][2]>=.68 for k in move)<max(1,len(move)-1):continue
            if any(any(abs(t-words[i+k]['start'])<.19 and word==parts[k][1] and p>.48
                       for t,word,p in seq) for k in move):continue
            # A repeated prefix/suffix can slide by an entire refrain. Require
            # uniqueness in both sequences, not just the best match score.
            sub=keys[i:i+m];heard=[x for _,x,_ in seq]
            if any(sum(z[q:q+m]==sub for q in range(len(z)-m+1))!=1 for z in (keys,heard)):continue
            yield {i+k:parts[k][0] for k in move}


def retime(rows,transcript,local,duration,cancel):
    """Require free decoding, lexical context and independent local re-alignment.
    This stage cannot add, delete, or substitute lyrics. It never crosses a row."""
    seq=_events(transcript);ates=[v[0] for v in seq]
    out=deepcopy(rows);changes=[];issues=[]
    for j,r in enumerate(out):
        cancel()
        words=r['words'];n=len(words)
        if n<3 or n>40:continue
        left=out[j-1]['end'] if j else 0.
        right=out[j+1]['start'] if j+1<len(out) else duration
        lo=max(left,r['start']-3.8);hi=min(right-.1,r['end']+3.8)
        nearby=seq[bisect_left(ates,lo):bisect_right(ates,hi)]
        proposals=list(_runs(words,nearby))
        if len(proposals)!=1:continue
        move=proposals[0]
        times=[round(move.get(k,w['start']),3) for k,w in enumerate(words)]
        end=round(min(right,max(r['end'],times[-1]+.46)),3) if n-1 in move else r['end']
        if (times[0]<left-.0001 or end>right+.0001 or end-times[0]>26 or
            end-times[-1]<.14 or any(b-a<.084 for a,b in zip(times,times[1:]))):continue
        old=[w['start'] for w in words]
        probe=dict(r,start=min(old[0],times[0]),end=max(end,r['end']))
        # For a two-voice mix, let a conflicting second view veto the change.
        confirmed=False
        for speed,pad in ((.968,1.47),(1.032,1.18)):
            hits=local(probe,speed,pad)
            if len(hits)!=n:continue
            if any(hits[k] and hits[k][1]>-2 and hits[k][2]<=2 and
                   abs(hits[k][0]-old[k])<.14 for k in move):break
            if all(hits[k] and abs(hits[k][0]-t)<=.155 and hits[k][2]<=8 and
                   hits[k][1]>=-7 for k,t in move.items()):
                if any(hits[k][2]<=2 and hits[k][1]>-4.2 for k in move):
                    confirmed=True;break
        a=round(min(min(move.values()),min(old[k] for k in move)),3)
        b=round(max(max(move.values()),max(old[k] for k in move)),3)
        if not confirmed:
            issues.append(dict(kind='句界起唱待辨',start=a,end=b,words=len(move),
                               detail='录音有同词发声，但局部复听位置不一致，保留原时间。'))
            continue
        for k,v in move.items():words[k]['start']=round(v,3)
        r.update(start=times[0],end=end)
        k=min(move)
        changes.append(dict(kind='乐句起止校时',start=a,end=b,words=len(move),
                            detail='连续唱词与变速复听吻合，首个变动字从 %.3f 秒调整至 %.3f 秒。'%(old[k],times[k])))
    return out,changes,issues
