"""Local checks for alternate verses and repeated phrases in synced references.

A reference is never used as a replacement clock unless this recording first
confirms it across the song. A different version may supply text only, with
each replacement line independently anchored to the local vocal transcript.
"""
import re
import unicodedata
from bisect import bisect_left
from difflib import SequenceMatcher
from statistics import median
from urllib.parse import urlencode

import online as lr


_ROW = re.compile(r'^\s*\[(\d{1,3}):([0-5]?\d(?:\.\d+)?)\](.*)$')
_TAG = re.compile(r'<(\d{1,3}):([0-5]?\d(?:\.\d+)?)>')
_WORD = re.compile(r'[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3]|[^\W_]+(?:[’\x27][^\W_]+)*',re.UNICODE)
_META = re.compile(r'^\s*(\d+|[（(【\[]|[^:：]{1,24}[:：])')


def _key(s):
    return ''.join(c for c in unicodedata.normalize('NFKD',s).casefold() if c.isalnum())


def _words(s):
    """Return original string pieces, including spaces and punctuation."""
    matches=list(_WORD.finditer(s))
    return [s[m.start() if j else 0:matches[j+1].start() if j+1<len(matches) else len(s)]
            for j,m in enumerate(matches)]


class _Line:
    def __init__(self,start,end,text,raw,tokens):
        self.start,self.end,self.text,self.raw=start,end,text,raw
        self.key=_key(text)
        self.tokens=tokens


def _parse(lrc,ref=False):
    lines=[]
    if not isinstance(lrc,str) or len(lrc)>140000:return []
    for line in lrc.splitlines():
        m=_ROW.match(line)
        if not m:continue
        t=int(m[1])*60+float(m[2])
        body=m[3]
        tags=list(_TAG.finditer(body))
        text=_TAG.sub('',body).strip()
        if not text or not _key(text):continue
        if ref and (_META.match(text) or len(text)>260):continue
        tokens=[]
        end=t
        for k,mark in enumerate(tags):
            onset=int(mark[1])*60+float(mark[2])
            until=tags[k+1].start() if k+1<len(tags) else len(body)
            piece=body[mark.end():until]
            end=onset
            tokens.extend((onset,_key(w)) for w in _words(piece) if _key(w))
        if not ref and (not tokens or end<=t):return []
        lines.append(_Line(t,end,text,line,tokens))
    if len(lines)>1000 or any(a.start>=b.start for a,b in zip(lines,lines[1:])):return []
    return lines


def _stamp(t):
    n=round(t*1000)
    return f'{n//60000:02}:{n//1000%60:02}.{n%1000:03}'


def _cue(text,start,end,anchors=None):
    parts=_words(text)
    if not parts or end-start<max(.32,.066*len(parts)):return None
    points={0:start,len(parts):end}
    for k,t in (anchors or {}).items():
        if 0<k<len(parts) and start+.04*k<t<end-.04*(len(parts)-k):points[k]=t
    keys=sorted(points)
    stamps=[]
    for x,y in zip(keys,keys[1:]):
        step=(points[y]-points[x])/(y-x)
        if step<.035:return None
        stamps.extend(points[x]+step*k for k in range(y-x))
    raw='['+_stamp(start)+']'+''.join('<'+_stamp(t)+'>'+w for t,w in zip(stamps,parts))+'<'+_stamp(end)+'>'
    rows=_parse(raw)
    return rows[0] if len(rows)==1 else None


def _flatten(rows):
    return [w for row in rows for w in row.tokens]


def _near_time(target,source):
    """Require monotone, identical line matches; do not match a distant refrain."""
    locations={}
    for i,r in enumerate(source):
        if len(r.key)>=4:locations.setdefault(r.key,[]).append(i)
    mapping={}
    last=-1
    for j,r in enumerate(target):
        candidates=[k for k in locations.get(r.key,[]) if k>last and abs(r.start-source[k].start)<2.4]
        if candidates:
            last=min(candidates,key=lambda k:abs(r.start-source[k].start))
            mapping[j]=last
    return mapping


def _clock(target,source,guide,seconds,record):
    """Recover local starts when repeated words were matched one line too early."""
    if abs((record.get('duration') or 0)-seconds)>3:return []
    mapping=_near_time(target,source)
    good={j:target[j].start-source[k].start for j,k in mapping.items()
          if abs(target[j].start-source[k].start)<=.48}
    if (len(good)<max(12,.63*len(target)) or len(mapping)<.84*len(target)
            or len({target[j].key for j in good})<6
            or len({int(3*target[j].start/seconds) for j in good})<3):return []
    center=median(good.values())
    if median(abs(v-center) for v in good.values())>.2:return []
    proposed={}
    for j,k in mapping.items():
        old=target[j]
        expected=source[k].start+center
        if abs(old.start-expected)<.55 or not 0<expected<seconds:continue
        # A cut can move the remaining bars by a constant amount. Refuse any
        # correction not bracketed by two independently timed phrases.
        sides=[min((v for v in good if 0<(v-j)*sign<=5),key=lambda v:abs(v-j),default=None)
               for sign in (-1,1)]
        if any(q is None or abs(target[q].start-expected)>16 or abs(good[q]-center)>.32 for q in sides):
            continue
        # Do not shift a real phrase onset which agrees with two or more
        # consecutive local tokens. A repeated prefix alone is ambiguous.
        words=[_key(w) for w in _words(old.text)]
        if len(words)<2:continue
        unique=not any(x.key.startswith(''.join(words[:2])) and x.key!=old.key
                       for x in target[max(0,j-1):j+2])
        if unique and any(abs(s-old.start)<.22 and w==words[0] and guide[n+1][1]==words[1]
                          for n,(s,w) in enumerate(guide[:-1])):continue
        # Only pull a line earlier when the first syllable is actually present
        # near the candidate time. Silence cannot validate a new onset.
        if expected<old.start and not any(abs(s-expected)<=.24 and w==words[0] for s,w in guide):
            continue
        first=words[0]
        onset=min((s for s,w in guide if w==first and abs(s-expected)<.24),
                  key=lambda s:abs(s-expected),default=expected)
        proposed[j]=onset
    if not proposed:return []
    changed=[]
    for j in sorted(proposed,reverse=True):
        old=target[j]
        t=proposed[j]
        if t<target[j-1].end-.001:continue
        stop=target[j+1].start
        if stop-t<.42:continue
        # Retain any word-level anchors which are still valid in the new line.
        anchors={k:x for k,(x,_) in enumerate(old.tokens) if k and x>=t+.10*k}
        end=min(stop,max(old.end,t+min(2.1,.37*len(old.tokens))))
        updated=_cue(old.text,t,end,anchors)
        if updated and updated.end<=stop:
            target[j]=updated
            changed.append([round(old.start,3),round(t,3)])
    return sorted(changed)


def _bridge_gap(target,source,guide):
    """One missing line between two identical neighbouring cues. A third
    timed neighbour must independently confirm the same local speed. Require
    in-gap ASR evidence as well; leave instrumental breaks and cuts empty.
    """
    if not source:return []
    index={}
    for j in range(1,len(source)-1):
        left,right=source[j-1],source[j+1]
        if min(len(left.key),len(right.key))>=6 and left.key!=right.key:
            index.setdefault((left.key,right.key),[]).append(j)
    fills=[]
    for k in range(1,len(target)):
        before,after=target[k-1],target[k]
        if not 1.2<=after.start-before.end<=11:continue
        words=[(s,w) for s,w in guide if before.end<=s<after.start-.1]
        if len(words)<2:continue
        candidates={}
        for j in index.get((before.key,after.key),[])[:24]:
            left,mid,right=source[j-1:j+2]
            speed=(after.start-before.start)/(right.start-left.start)
            start=before.start+(mid.start-left.start)*speed
            if not .82<=speed<=1.26 or start<before.end or after.start-start<1.13:continue
            if words[0][0]<start-.35 or after.start-words[-1][0]>3:continue
            if all(not (0<=x<len(target) and 0<=y<len(source) and target[x].key==source[y].key
                    and abs(target[x].start-start-speed*(source[y].start-mid.start))<.63)
                   for x,y in ((k-2,j-2),(k+1,j+2))):continue
            parts=[_key(w) for w in _words(mid.text)]
            if not 3<=len(parts)<=14 or len(parts)*.42>len(words):continue
            heard=[w for _,w in words]
            matching=SequenceMatcher(None,parts,heard,autojunk=False).get_matching_blocks()
            anchors={a+n:words[b+n][0] for a,b,size in matching for n in range(size)}
            # A short repeated hook may have only its opening syllables in
            # the guide. Accept only if the ending and opening context recur.
            repeated=sum(r.key==mid.key for r in target)>=2
            opening=SequenceMatcher(None,''.join(parts[:2]),''.join(heard[:2])).ratio()
            ending=SequenceMatcher(None,''.join(parts[-2:]),''.join(heard[-2:])).ratio()
            matched=len(anchors)>=max(3,len(parts)*.59)
            if repeated and opening>=.81 and abs(words[0][0]-start)<.37:
                start=max(before.end,words[0][0])
            elif (len(parts)>=6 and len(parts[-1])>=3 and heard[-1]==parts[-1]
                  and ending>=.90 and after.start-words[-1][0]<1.5
                  and words[-1][0]-words[0][0]>(after.start-start)*.48):
                anchors[len(parts)-2]=words[-2][0]
            elif not matched:continue
            if 0 in anchors and abs(anchors[0]-start)<.39:start=anchors[0]
            if min(s for s,_ in words)<start-.3:continue
            if any(abs(t-(start+(after.start-start)*n/len(parts)))>1.1 for n,t in anchors.items()):continue
            cue=_cue(mid.text,start,after.start,anchors)
            if cue:candidates[mid.key]=cue
        if len(candidates)==1:fills.append((k,next(iter(candidates.values()))))
    for j,cue in reversed(fills):target.insert(j,cue)
    return [[cue.start,cue.end] for _,cue in fills]


def _disagreement(guide,target):
    """A locally weak run in an otherwise recognisable recording."""
    if len(guide)<40 or len(guide)>2400:return []
    times={}
    for t,key in _flatten(target):times.setdefault(key,[]).append(t)
    support=[]
    for t,key in guide:
        li=times.get(key,[])
        j=bisect_left(li,t-1.3)
        support.append(j<len(li) and li[j]<=t+1.3)
    if sum(support)<.51*len(guide):return []
    bad=[]
    for i in range(len(guide)-13):
        if (sum(support[i:i+14])<=4 and 7<=guide[i+13][0]-guide[i][0]<=24
                and len(set(w for _,w in guide[i:i+14]))>=8):
            bad.append(i)
    return bad


def _match_span(source,guide,target,bad):
    """A bridge requires two consecutive well-supported lines of one version.
    The new source clock may be completely different from the edited audio."""
    starts={k for i in bad for k in range(max(i-8,0),min(i+7,len(guide)))}
    first={}
    for k in starts:first.setdefault(guide[k][1],[]).append(k)
    best=None
    for left,right in zip(source,source[1:]):
        if not .7<right.start-left.start<15:continue
        a,b=[[_key(w) for w in _words(r.text)] for r in (left,right)]
        ref=a+b
        if not (3<=len(a)<=18 and 3<=len(b)<=18 and 10<=len(ref)<=28):continue
        if len(set(ref))<8:continue
        for k in first.get(ref[0],[]):
            # Limit the local ASR window. Never search arbitrarily far into a chorus.
            heard=guide[k:k+len(ref)+4]
            if len(heard)<.73*len(ref):continue
            keys=[w for t,w in heard]
            if len(set(keys).intersection(ref))<7:continue
            blocks=SequenceMatcher(None,ref,keys,autojunk=False).get_matching_blocks()
            pairs={i+x:j+x for i,j,n in blocks for x in range(n)}
            if pairs.get(0)!=0 or len(ref)-1 not in pairs or len(a) not in pairs:continue
            if (len(pairs)<max(9,.74*len(ref)) or sum(z<len(a) for z in pairs)<.64*len(a)
                    or sum(z>=len(a) for z in pairs)<.64*len(b)):continue
            last=pairs[len(ref)-1]
            if len(pairs)<.68*(last+1):continue
            start,second,final=heard[0][0],heard[pairs[len(a)]][0],heard[last][0]
            if not 5.0<=final-start<=26 or not 1.15<=second-start<=14 or final-second<1.2:continue
            # Reject overlapping fragments, or a local text whose own ASR
            # support is almost as good as the proposed replacement.
            affected=[i for i,r in enumerate(target) if start-.7<=r.start<=final+.18]
            if len(affected)<2 or not affected[0] or affected[-1]+1>=len(target):continue
            lo,hi=affected[0],affected[-1]+1
            if target[lo-1].end>start or target[hi].start<final+.18:continue
            if target[lo].start-start>5 or target[hi-1].end-final>2.3:continue
            old=[w for _,w in _flatten(target[lo:hi])]
            prior=sum(b.size for b in SequenceMatcher(None,old,keys[:last+1],autojunk=False).get_matching_blocks())
            if prior>=.52*(last+1) or len(pairs)-prior<5:continue
            stop=min(target[hi].start,final+.65)
            anchor={i:heard[j][0] for i,j in pairs.items()}
            one=_cue(left.text,start,second,{i:t for i,t in anchor.items() if i<len(a)})
            two=_cue(right.text,second,stop,{i-len(a):t for i,t in anchor.items() if i>=len(a)})
            score=(len(pairs)-prior,len(pairs)/(last+1),len(pairs))
            if one and two and (best is None or score>best[0]):best=(score,lo,hi,[one,two])
    return best


def _alternates(rows,title,chosen,guide,target,bad):
    best=None
    for row in rows[:30]:
        if not row.get('id') or not row.get('syncedLyrics'):continue
        if (row.get('id'),row.get('provider'))==(chosen.get('id'),chosen.get('provider')):continue
        if not lr.title_matches(title,row.get('trackName') or ''):continue
        ref=_parse(row['syncedLyrics'],True)
        if not ref:continue
        found=_match_span(ref,guide,target,bad)
        if found and (best is None or found[0]>best[0]):best=(*found,row)
    return best


def _lookup(title):
    # One extra title-only search. Never send the transcript or an audio sample.
    safe=lr._clean(title,'')[0]
    if not safe or len(safe)>100 or lr._META.search(safe) or not lr.status().get('enabled'):return []
    try:
        return [dict(row,provider='LRCLIB') for row in lr._request('search?'+urlencode({'q':safe}))]
    except (OSError,ValueError,TypeError,KeyError):return []


def repair(t,a,rows,pick,matcher):
    """Operate only on machine-matched web results. Local choices always win."""
    if (pick.get('mode')!='online' or a.get('source')!='asr' or not pick.get('lrc')
            or t.get('sidecar') or a.get('embedded') or (pick.get('stats') or {}).get('partial')
            or not 40<=a.get('duration',0)<=600):return pick
    rec=pick.get('record') or {}
    source=next((r for r in rows if r.get('id')==rec.get('id') and
                 r.get('provider')==rec.get('provider')),None)
    target=_parse(pick['lrc'])
    speech=_parse(a.get('lrc'))
    if not source or not target or not speech:return pick
    guide=_flatten(speech)
    ref=_parse(source.get('syncedLyrics'),True)
    report={}
    info=t.get('identity') or {}
    title=info.get('title') or t.get('title')
    if not title or not lr.title_matches(title,source.get('trackName') or ''):return pick
    if ref and not info.get('edited'):
        fixed=_clock(target,ref,guide,a['duration'],source)
        if fixed:report['retimed']=fixed
    if ref:
        extra=_bridge_gap(target,ref,guide)
        if extra:report['inserted']=extra
    bad=_disagreement(guide,target)
    if bad:
        chosen=_alternates(rows,title,rec,guide,target,bad)
        if not chosen and len(bad)>=2:
            chosen=_alternates(_lookup(title),title,rec,guide,target,bad)
        if chosen:
            score,lo,hi,new,row=chosen
            # Different scripts, spacing or line wraps alone are not a cover version.
            chars=matcher.ctx.eval('chars')
            table=str.maketrans(chars[::2],chars[1::2])
            if ''.join(r.key for r in target[lo:hi]).translate(table)==''.join(r.key for r in new).translate(table):
                chosen=None
        if chosen:
            target[lo:hi]=new
            report['alternate']=dict(id=row['id'],provider=row.get('provider') or 'LRCLIB',
                start=new[0].start,end=new[-1].end,matched=score[2])
    if not report:return pick
    if any(x.end>y.start+.005 for x,y in zip(target,target[1:])):return pick
    recovery=dict(pick.get('recovery') or {},version=report,adjusted=(pick.get('recovery') or {}).get('adjusted',0)+len(report.get('retimed',[])))
    recovery['added']=recovery.get('added',0)+len(report.get('inserted',[]))
    return dict(pick,lrc='\n'.join(x.raw for x in target),lines=len(target),
                stats=dict(pick.get('stats') or {},lines=len(target)),recovery=recovery)

