"""Word timing for trailing syllables, long pauses and echoed line endings.
Confirm text already in a matched lyric using a second short local decode.
"""
from pathlib import Path
import re
from chorus_repair import _parse, _key, serialize

def _plans(lines,duration,guide):
    for i,row in enumerate(lines):
        words=row['words']
        if (not 3<=len(words)<=14 or not all(re.fullmatch(r'[\u3400-\u9fff]',_key(w['text'])) for w in words)):continue
        following=lines[i+1]['start'] if i+1<len(lines) else duration
        if following-row['end']<2.65:continue
        parts=row['text'].strip().split()
        # A long line of short, regularly spaced groups may be slow singing.
        spaced=(len(parts)>=3 and max(map(len,parts))<=3 and
                7.4<=following-row['start']<=12.0 and following-row['start']>len(words)*1.15)
        tail=(i==len(lines)-1 and len(words)>=5 and following-row['end']>4 and
              any(abs(r['start']-row['start'])<.45 and 3<=len(r['key'])<=len(row['key'])-2
                  and row['key'].startswith(r['key']) for r in guide))
        if (row['text'].endswith(' ') and len(words)>=5 and following-row['end']>4
                and any(p['key'].startswith(row['key']) and len(p['key'])>=len(row['key'])+3 for p in lines)):
            yield i,'fragment',0,int(row['start']),12,following
        elif tail or spaced:
            yield i,'sustain',0,max(0,int(row['start'])-(2 if tail else 1)),12,following
        elif len(parts)>1 and 3<=len(parts[-1])<=5 and following-row['end']>=3.6:
            # A separately articulated ending can be repeated later in a rest.
            j=len(words)-len(parts[-1])
            if (j>=1 and words[j]['start']-words[j-1]['start']>.60 and
                    words[-1]['start']-words[j]['start']<=1.7):
                yield i,'echo',j,int(words[j]['start']),7,following

def _read(path,plans):
    import transcribe as sp
    from audio_engine import _MODEL_LOCK
    import miniaudio,numpy as np
    data=Path(path).read_bytes()
    result={}
    with _MODEL_LOCK:
        rec=sp.recognizer('zh',2)
        for rate in (16000,18600):
            audio=miniaudio.decode(data,output_format=miniaudio.SampleFormat.FLOAT32,nchannels=1,sample_rate=rate)
            x=np.frombuffer(audio.samples,np.float32)
            for i,kind,j,start,span,stop in plans:
                for offset in ([start,start-1] if kind=='sustain' and rate==16000 and start>0 else [start]):
                    raw=sp.transcribe(rec,x[offset*rate:(offset+span)*rate])
                    result.setdefault(i,[]).append([(round(offset+t*sp.RATE/rate/100,3),token)
                        for t,token in raw if len(token)==1 and offset+t*sp.RATE/rate/100<stop-.08])
    return result

def _windows(x,n):
    for index in range(len(x)-n+1):
        p=x[index:index+n]
        yield [t for t,_ in p],''.join(k for _,k in p)

def _sustain(words,observations,stop):
    target=''.join(_key(w['text']) for w in words)
    good=[]
    for obs in observations:
        candidates=[]
        for times,value in _windows(obs,len(words)):
            exact=sum(v==w for v,w in zip(target,value))
            if (exact<max(3,len(words)-2) or value[-2:]!=target[-2:] or
                    abs(times[0]-words[0]['start'])>.62 or times[-1]<words[-1]['start']+1.45
                    or not all(.10<=b-a<=5 for a,b in zip(times,times[1:]))):continue
            candidates.append((exact,times))
        if candidates:good.append(max(candidates))
    good.sort(reverse=True)
    if len(good)<2 or good[0][0]!=len(words):return
    good[1]=min(good[1:],key=lambda p:max(abs(x-y) for x,y in zip(good[0][1],p[1])))
    if max(abs(x-y) for x,y in zip(good[0][1],good[1][1]))>.38:return
    times=[round((x+y)/2,3) for x,y in zip(good[0][1],good[1][1])]
    end=round(min(stop, times[-1]+1.17),3)
    if end-times[-1]<.35:return
    return dict(start=times[0],end=end,words=[dict(text=w['text'],start=t) for w,t in zip(words,times)])

def _echo(row,j,observations,stop):
    # The first and later occurrence must sound alike *in both decodes*.
    # This also covers consistent homophone errors in a sung word.
    words=row['words'][j:]
    target=''.join(_key(w['text']) for w in words)
    evidence=[]
    for obs in observations:
        starts=[(ts,x) for ts,x in _windows(obs,len(words)) if max(abs(s-w['start']) for s,w in zip(ts,words))<.25]
        if not starts:return
        first,sound=starts[0]
        if sound[0]!=target[0] or [sound.index(v) for v in sound]!=[target.index(v) for v in target]:return
        more=[ts for ts,x in _windows(obs,len(words))
              if x==sound and ts[0]>row['end']+.45 and ts[-1]<stop-.35 and
                all(abs((s-ts[0])-(t-first[0]))<=.19 for s,t in zip(ts,first))]
        if len(more)!=1:return
        evidence.append((more[0],sound))
    if evidence[0][1]!=evidence[1][1] or max(abs(v-w) for v,w in zip(evidence[0][0],evidence[1][0]))>.18:return
    ts=evidence[0][0]
    return dict(start=ts[0],end=min(stop,ts[-1]+.8),words=[dict(text=w['text'],start=t) for w,t in zip(words,ts)])

def repair(t,a,rows,pick,matcher):
    if (t['identity'].get('script')!='han' or pick.get('mode')!='online'
            or (pick.get('record') or {}).get('artistConflict') or
            not 40<=a['duration']<=600 or pick['stats'].get('parts')!=3):return pick
    live=_parse(matcher,pick['lrc'],a['duration'])
    guide=_parse(matcher,a['lrc'],a['duration'])
    chars=matcher.ctx.eval('chars')
    han=str.maketrans(chars[::2],chars[1::2])
    for line in live+guide:line['key']=line['key'].translate(han)
    plans=list(_plans(live,a['duration'],guide))[:5]
    if not plans:return pick
    observed=_read(t['path'],plans)
    changes=[]
    for i,kind,j,start,span,stop in reversed(plans):
        row=live[i]
        if kind=='fragment':
            section=_fragment(live,i,observed[i],stop,matcher)
            if section:
                live[i:i+1]=section
                changes.append([kind,row['end'],section[-1]['end']])
            continue
        if kind=='echo':
            new=_echo(row,j,observed[i],stop)
            if new:live.insert(i+1,new)
        else:
            new=_sustain(row['words'],observed[i],stop)
            if new and i>0 and new['start']<live[i-1]['end']:continue
            if new:live[i]=new
        if new:changes.append([kind,new['start'],new['end']])
    if not changes:return pick
    return dict(pick,lrc=serialize(live),lines=len(live),stats=dict(pick['stats'],lines=len(live)),
                recovery=dict(pick.get('recovery') or {},shortListen=changes[::-1]))

def _fragment(live,i,observations,stop,matcher):
    """Only use the part of a repeated lyric actually sung before a cut."""
    row=live[i]
    chars=matcher.ctx.eval('chars')
    han=str.maketrans(chars[::2],chars[1::2])
    start=len(row['words'])
    if len(observations)!=2 or any(not x or abs(x[0][0]-row['start'])>.34 for x in observations):return
    for j,p in enumerate(live):
        if (abs(row['start']-p['start'])<12 or not p['key'].startswith(row['key'])
                or len(p['key'])<start+3):continue
        key=p['key']
        words=p['words'][start:]
        if j+1<len(live) and live[j+1]['start']-p['end']<.5:
            key+=live[j+1]['key']
            words=words+live[j+1]['words']
        key=key.translate(han)
        if len(key)!=start+len(words):continue
        ok=[]
        for n,(char,a,b) in enumerate(zip(key,*observations)):
            if abs(a[0]-b[0])>.32 or n and a[0]-observations[0][n-1][0]>1.45:break
            ok.append(char in (a[1],b[1]))
        while ok and not ok[-1]:ok.pop()
        if len(ok)<start+3 or sum(ok)<len(ok)*.89:continue
        add=[dict(text=w['text'],start=observations[0][n][0]) for n,w in enumerate(words[:len(ok)-start],start)]
        if add[0]['start']<=row['words'][-1]['start']+.06:continue
        cut=len(p['words'])-start
        if 0<len(add)-cut<3:add=add[:cut]
        end=min(stop,add[-1]['start']+.65)
        out=[dict(start=row['start'],end=add[cut]['start'] if len(add)>cut else end,words=row['words']+add[:cut])]
        if len(add)>cut:out.append(dict(start=add[cut]['start'],end=end,words=add[cut:]))
        return out
