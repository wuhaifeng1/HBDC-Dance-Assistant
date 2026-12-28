"""Independent review stages. A failed check cannot corrupt the previous pass."""
import re
from collections import Counter

_TAG=re.compile(r'\[(\d+):(\d{1,2}(?:\.\d+)?)\]|<(\d+):(\d{1,2}(?:\.\d+)?)>')
_ROLE=re.compile(r'^\[\d+:\d+(?:\.\d+)?\]<\d+:\d+(?:\.\d+)?>\s*([a-zA-Z0-9\u3400-\u9fff]{1,9})\s*[:：]\s*(?=<(\d+:\d+(?:\.\d+)?)>[^<])')

def _roles(t,a,rows,pick,matcher):
    # Only remove recurring *separate timed tokens* attributed to singers.
    # Dialogue, punctuation within a verse and user-supplied LRC are retained.
    lines=pick['lrc'].splitlines()
    hits=[_ROLE.match(x) for x in lines]
    singers=(t.get('singer','')+' '+str(pick['record'].get('artistName') or '')).lower()
    labels=Counter(m[1].lower() for m in hits if m)
    if len(labels)<2 or sum(labels.values())<4:return pick
    from recordings import role_labels
    recognized=role_labels(labels,singers)
    if len(recognized)<2:return pick
    count=0
    for i,m in enumerate(hits):
        if m and m[1].lower() in recognized:
            lines[i]='['+m[2]+']'+lines[i][m.end():]
            count+=1
    if not count:return pick
    return dict(pick,lrc='\n'.join(lines),recovery=dict(pick.get('recovery') or {},roles=count))

def validate(text,duration):
    if not text or len(text)>250000:raise ValueError('size')
    last=0.
    for line in text.splitlines():
        tags=[60*int(m or mm)+float(s or ss) for m,s,mm,ss in _TAG.findall(line)]
        if (len(tags)<3 or not line.startswith('[') or abs(tags[0]-tags[1])>.002 or
                tags[-1]<=tags[0] or tags[-1]>duration+.01 or tags[0]<last-.002
                or any(u>v for u,v in zip(tags,tags[1:])) or not _TAG.sub('',line).strip()):
            raise ValueError('time')
        last=tags[-1]

def review(t,a,rows,pick,matcher,cancel):
    # A sparse match authorizes only its directly supported phrases.
    if (pick.get('stats') or {}).get('partial'):return pick
    import timeline_repair,version_repair,chorus_repair,slow_vocals
    current=pick
    warnings=[]
    for step in (version_repair.repair,timeline_repair.repair,chorus_repair.repair,_roles,slow_vocals.repair):
        cancel()
        try:
            if step is chorus_repair.repair:
                proposed=step(t,a,rows,current,matcher,anchor_text=pick['lrc'])
            else:
                proposed=step(t,a,rows,current,matcher)
            if proposed.get('lrc')==current['lrc']:continue
            validate(proposed['lrc'],a['duration'])
            n=len(proposed['lrc'].splitlines())
            current=dict(proposed,lines=n,stats=dict(proposed['stats'],lines=n),
                         recovery=dict(current.get('recovery') or {},**(proposed.get('recovery') or {})))
            if proposed.get('timelineRepair'):
                current['recovery']['timeline']=proposed['timelineRepair']
        except Exception as e:
            warnings.append(step.__module__+'.'+step.__name__+' '+type(e).__name__+' '+str(e)[:60])
    if current is not pick:current['recovery']['reviewed']=True
    if warnings:current=dict(current,reviewWarnings=warnings)
    return current
