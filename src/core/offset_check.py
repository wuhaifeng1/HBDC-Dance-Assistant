"""Optional partial match of a shortened studio recording. No requests."""
from pathlib import Path
from statistics import median
from difflib import SequenceMatcher
import identity
from online import script
from ctc_clock import cues
from full_gaps import _parse, _words, _key, _anchors
from full_evidence import session, samples, scan
from full_lyrics import _encoded, _wrap

_HOME=Path(__file__).resolve().parent

def _fit(src,heard,cut):
    # One vote per original phrase and per independent local phrase.
    points=[]
    for j,row in enumerate(src):
        words=_words(row)
        for k,line in enumerate(heard):
            if not -cut-10<=line['start']-row['start']<=8:continue
            a,b,n=SequenceMatcher(None,words,_words(line),autojunk=False).find_longest_match()
            if n<2:continue
            y=line['words'][b]['start']
            delta=y-row['words'][a]['start']
            if -cut-1<=delta<=-1:
                points.append((j,k,tuple(words[a:a+n]),y,delta))
    best=[]
    for *_,center in points:
        group=[p for p in points if abs(p[-1]-center)<=.32]
        if (len(group)<4 or len(group)>30 or len({p[1] for p in group})!=len(group)
                or len({p[2] for p in group})!=len(group)
                or any(x[0]>=y[0] or x[1]>=y[1] for x,y in zip(group,group[1:]))
                or group[-1][3]-group[0][3]<45
                or sum(len(p[2]) for p in group)<10 or max(len(p[2]) for p in group)<4):continue
        if best and abs(best[0][-1]-group[0][-1])>1:return []
        if len(group)>len(best):best=group
    return best

def _matching_lines(src,other):
    # Require text and times from another provider, even across line breaks.
    hits,_=_anchors(src,other)
    near={j for j,x,y in hits if abs(x-y)<=1.1}
    if len(near)<.65*len(src):return set()
    return {j for j in near if _key(src[j]['text']) in ''.join(
        _key(z['text']) for z in other if src[j]['start']-1.1<=z['start']<src[j]['end']+.2)}

def _verified(rows,agree,anchors,ev):
    result=[];run=[];tokens=set();spoken=set()
    def commit():
        if len(run)>=2 and any(i in anchors for i,r in run):
            result.extend(r for i,r in run)
            for i,r in run:
                for w in r['words']:
                    if any(p>=.44 and abs(t-w['start'])<.22 and _key(v)==_key(w['text'])
                           for t,v,p in ev['transcript']):
                        tokens.add(_key(w['text']))
                        spoken.add(i)
        run.clear()
    for i,row in enumerate(rows):
        hits=ev['rows'][str(i)]
        n=len(row['words'])
        if (i not in agree or not 4<=n<=16 or len(hits)!=n or not all(hits)
                or sum(p>=-8 and rank<=8 for _,p,rank in hits)<.6*n
                or sum(p>=-5 and rank<=3 for _,p,rank in hits)<max(2,.3*n)
                or abs(hits[0][0]-row['start'])>.65 or hits[-1][0]>row['end']+.08):
            commit()
            continue
        if run and row['start']-rows[i-1]['end']>4:commit()
        words=[dict(start=h[0],text=w['text']) for h,w in zip(hits,row['words'])]
        run.append((i,dict(words=words,start=words[0]['start'],end=min(row['end'],words[-1]['start']+.65))))
    commit()
    if len(tokens)<6 or len(spoken)<3 or len(result)<4:return []
    for r,q in zip(result,result[1:]):r['end']=min(r['end'],q['start'])
    return result

def attempt(t,a,rows,pick,matcher,cancel):
    info=t.get('identity') or {}
    st=pick.get('stats') or {};rec=pick.get('record') or {}
    sec=a['duration']
    if (pick.get('mode')!='beats' or t.get('sidecar') or a.get('embedded')
            or a.get('source')!='asr' or info.get('script')!='latin' or info.get('tags')
            or not 90<=sec<=480 or not rec.get('titleMatch') or not rec.get('artistMatch')
            or not 10<=st.get('matched',0)<=55 or st.get('span',1)>.2
            or st.get('phrases',0)<3 or st.get('score',0)<.3):return pick
    cancel()
    refs=[r for r in identity.rank(info,rows,sec) if r.get('syncedLyrics')
          and r['metaScore']>=.93 and not identity.version(r['trackName'])
          and identity.norm(r['trackName'])==identity.norm(info['title'])
          and identity.norm(r['artistName'])==identity.norm(info['singer'])
          and 6<=(r.get('duration') or 0)-sec<=.35*sec and script(r['syncedLyrics'])=='latin']
    ref=next((r for r in refs if (r['id'],r['provider'])==(rec.get('id'),rec.get('provider'))),None)
    if not ref:return pick
    src=_parse(ref['syncedLyrics'],info['title'])
    heard=cues(a['lrc'])
    if not 15<=len(src)<=150 or not 4<=len(heard)<=65:return pick
    fit=_fit(src,heard,ref['duration']-sec)
    if not fit:return pick
    delta=median(p[-1] for p in fit)
    agree=set()
    witnesses=[]
    for other in refs:
        if other['provider']==ref['provider'] or abs(other['duration']-ref['duration'])>1:continue
        pair=_matching_lines(src,_parse(other['syncedLyrics'],info['title']))
        if pair:
            if not agree:agree=pair
            if len(witnesses)<2 and other['syncedLyrics'] not in witnesses:
                witnesses.append(other['syncedLyrics'])
    anchors={p[0] for p in fit}
    if len(anchors & agree)<3:return pick
    # Never extrapolate through a break, beyond the last observed phrase, or
    # through an instrumental bridge into a potentially different cut.
    part=[]
    for row in src[:max(anchors)+1]:
        if part and row['start']+delta-part[-1]['end']>18:break
        part.append(dict(row,start=row['start']+delta,end=row['end']+delta))
    if (not part or part[0]['start']<0 or part[-1]['end']>sec
            or any(r['end']-r['start']>12 for r in part)):return pick
    cancel()
    audio=samples(t['path'])[:round((part[-1]['end']+1.5)*16000)]
    ev=scan(session(_HOME),audio,part,cancel)
    result=_verified(part,agree,anchors,ev)
    if not result:return pick
    display=_wrap(result)
    try:text=_encoded(display,sec)
    except ValueError:return pick
    stats=dict(st,partial=True,lines=len(display),**{'pass':True})
    record=dict(rec,note='仅显示双源歌词与实唱均支持的片段，其他位置留空')
    reports=[(r,s,(r.get('id'),r.get('provider'))==(rec['id'],rec['provider']))
             for r,s,_ in pick.get('reports',[])]
    reports=[(r,dict(s,partial=True,**{'pass':True}) if ok else s,ok) for r,s,ok in reports]
    return dict(pick,mode='online',stats=stats,record=record,lrc=text,lines=len(display),
                reports=reports,offsetReferences=witnesses,
                recovery=dict(wordTiming=True,partialOffset=round(delta,3)))
