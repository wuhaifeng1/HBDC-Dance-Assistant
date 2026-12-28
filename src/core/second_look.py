"""Short, gated follow-up on uncertain phrases. All times refer to the user's audio."""
import re
from pathlib import Path
from statistics import median
import numpy as np
from ctc_clock import cues, samples
from voices import infer

def key(w):
    return ''.join(c for c in w['text'].lower() if c.isalnum())

def parallels(rows):
    words=[];index=[];keys=[]
    for r in rows:
        index.append(len(words))
        words.extend(r['words'])
    keys=[key(w) for w in words]
    out={}
    for j,r in enumerate(rows):
        m=len(r['words']);s=index[j]
        if not 4<=m<=32 or len(set(keys[s:s+m]))<3:continue
        for k in range(len(words)-m+1):
            if abs(s-k)<m or keys[k:k+m]!=keys[s:s+m] or '' in keys[k:k+m]:continue
            z=[w['start'] for w in words[k:k+m]]
            gaps=np.diff(z)
            if min(gaps)<.075 or np.ptp(gaps)<.09 or max(gaps)>3 or abs(z[0]-r['start'])<4:continue
            out.setdefault(j,[]).append(z)
    return out

def plan(rows,diag,evidence):
    refs=parallels(rows)
    for j,line in enumerate(rows):
        rec=evidence.get(str(j),{})
        if j in diag or not rec.get('a'):continue
        w=line['words']
        a=rec['a'];b=rec.get('b') or []
        if len(a)!=len(w) or max(abs(p[0]-q['start']) for p,q in zip(a,w))<.235:continue
        stable=sum(abs(p[0]-q[0])<=.14 for p,q in zip(a,b))
        anglophone=any(re.search('[a-zA-Z]',v['text']) for v in w)
        if not (j in refs or (stable>=max(.7*len(w),3) and
                 (not anglophone or "'" in w[0]['text'].replace('’',"'")))):continue
        yield j

def probe(clock,path,rows,diag,evidence):
    ids=list(plan(rows,diag,evidence))
    if not ids:return {}
    audio=samples(path,stereo=True)
    repeated=parallels(rows)
    trials={}
    for j in ids:
        line=rows[j]
        words=line['words']
        lang='zh' if re.search('[\u3400-\u9fff]',''.join(w['text'] for w in words)) else 'en'
        alt=lang=='en' and "'" in words[0]['text'].replace('’',"'")
        out=[]
        for sc in ((.90,1.12,.82) if lang=='en' else (.90,1.12)):
            raw,st,f=infer(clock,audio,line['start']-1.25,line['end']+1.25,sc,lang)
            a=clock.align(raw,st,line,f)
            if alt:
                b=clock.align(raw,st,line,f,True)
                if a and b and b[0][1]>a[0][1]+1 and all(abs(u[0]-v[0])<.10 for u,v in zip(a[1:],b[1:])):a=b
            if len(a)==len(words):out.append(a)
        if lang=='zh' and j in repeated and len(out)==2 and len(words)>=6 and all(
                sum(p[2]<=1 for p in window)<len(words)*.4 for window in out):
            # A doubled vocal can be clearer on one channel. Use both, and
            # require agreement with the mix; no separated audio is written.
            for side in ('left','right'):
                raw,st,f=infer(clock,audio,line['start']-2,line['end']+1,1.,lang,side)
                a=clock.align(raw,st,line,f)
                if len(a)==len(words):out.append(a)
        trials[str(j)]=out
    return trials
