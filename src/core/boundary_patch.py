"""Small-scope serial timing conflict resolver.
Call after restoring noteOverlap's compatibility rows, before _encoded.
Never feed parallel note times into this function.
"""
from copy import deepcopy
from math import isfinite

def ms(t):
    if isinstance(t,bool) or not isinstance(t,(int,float)) or not isfinite(t):
        raise ValueError("invalid timestamp")
    return round(t*1000)

def _shape(r,duration):
    try:
        tokens=[w["text"] for w in r["words"]]
        t=[ms(w["start"]) for w in r["words"]]+[ms(r["end"])]
        if not tokens or not all(isinstance(w,str) and w.strip() for w in tokens):return
        if t[0]!=ms(r["start"]) or t[0]<0 or t[-1]>ms(duration) or any(b<=a for a,b in zip(t,t[1:])):return
        return tokens,t
    except (TypeError,ValueError,OverflowError,KeyError):return

def resolve_serial(original,candidate,duration,limit_ms=350,hold_ms=80):
    """Choose candidate or known-good row, then trim unoccupied ends only.

    Each row has at most two states. Minimise reverted proposals, then cuts,
    then total trimmed milliseconds. Incompatible neighbours never trigger a
    blanket reset. A row with changed text, junk or reversed timestamps is
    ineligible. The input must be the same-length, pre-additions row set.
    """
    if not original or len(original)!=len(candidate):raise ValueError('row count')
    opts=[];last=0
    for old,new in zip(original,candidate):
        baseline=_shape(old,duration);proposal=_shape(new,duration)
        if not baseline or baseline[1][0]<last:raise ValueError('invalid original')
        last=baseline[1][-1]
        valid=proposal and baseline[0]==proposal[0]
        if valid and baseline[1]==proposal[1]:
            opts.append([(old,baseline[1],0)])
        else:
            layer=[(old,baseline[1],1)]
            if valid:layer.insert(0,(new,proposal[1],0))
            opts.append(layer)
    back=[];scores={}
    for j,layer in enumerate(opts):
        prev=scores;scores={};links={}
        for k,(r,t,rollback) in enumerate(layer):
            if j==0:
                scores[k]=(rollback,0,0);links[k]=(-1,0);continue
            for h,(lost,trims,removed) in prev.items():
                u=opts[j-1][h][1]
                cut=max(0,u[-1]-t[0])
                if cut and (cut>limit_ms or t[0]-u[-2]<hold_ms):continue
                cost=(lost+rollback,trims+int(cut>0),removed+cut)
                if k not in scores or cost<scores[k]:
                    scores[k]=cost;links[k]=(h,cut)
        if not scores:raise ValueError('no safe serial path')
        back.append(links)
    state=min(scores,key=scores.get)
    chosen=[];notes=[];trim=0
    for j in reversed(range(len(opts))):
        row,t,rollback=opts[j][state]
        x=deepcopy(row)
        if rollback:
            notes.append(dict(kind='单行校时回退',line=j+1,start=x['start'],end=x['end'],words=len(x['words'])))
        if trim:
            original_end=x['end']
            x['end']=(t[-1]-trim)/1000
            if 'end' in x['words'][-1]:x['words'][-1]['end']=x['end']
            notes.append(dict(kind='相邻行收尾',line=j+1,start=x['end'],end=original_end,trim_ms=trim))
        chosen.append(x)
        state,trim=back[j][state]
    chosen.reverse();notes.reverse()
    assert all(ms(a['end'])<=ms(b['start']) for a,b in zip(chosen,chosen[1:]))
    return chosen,notes
