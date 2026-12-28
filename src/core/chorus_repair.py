"""Check missing sung sections against distinct occurrences in the *same* MP3.
Use trusted timed text only. Raw speech recognition is never projected.
"""
import re
import json
from pathlib import Path
from statistics import median
from difflib import SequenceMatcher

def _key(s):
    return ''.join(c for c in s.lower() if c.isalnum())

def _parse(matcher,text,seconds):
    parse=matcher.ctx.eval('(text,sec)=>JSON.stringify(parseLyrics(text,sec,[]).lines)')
    if not text or len(text)>130000:return []
    rows=json.loads(parse(text,seconds))
    if len(rows)>1200:return []
    for row in rows:
        row['key']=_key(row['text'])
    return rows

def _anchors(reference,actual):
    # Long source lines are often displayed as two or three short lines.
    anchors=[]
    for i,r in enumerate(reference):
        if len(r['key'])<4:continue
        possible=[]
        for j,p in enumerate(actual):
            if abs(p['start']-r['start'])>3.1:continue
            if not r['key'].startswith(p['key']):continue
            val=''
            for q in actual[j:j+4]:
                val+=q['key']
                if val==r['key']:
                    possible.append(p['start']-r['start'])
                    break
                if len(val)>=len(r['key']):break
        if len(possible)==1:anchors.append((i,possible[0]))
    if not anchors:return [],0
    center=median(d for _,d in anchors)
    return [(i,d) for i,d in anchors if abs(d-center)<=.55],center

def _parts(t,a,rows,pick,matcher,anchor_text=None):
    source=pick['record']
    if (pick['mode']!='online' or not source.get('titleMatch') or source.get('artistConflict')
            or t['identity'].get('edited') or not 40<=a['duration']<=600
            or pick['stats'].get('parts')!=3 or pick['stats'].get('score',0)<.7):return
    rec=next((v for v in rows if v.get('provider')==source.get('provider') and v.get('id')==source.get('id')),None)
    if not rec or not rec.get('syncedLyrics') or abs((rec.get('duration') or 0)-a['duration'])>3.1:return
    ref=_parse(matcher,rec['syncedLyrics'],rec['duration'])
    known=_parse(matcher,pick['lrc'],a['duration'])
    original=_parse(matcher,anchor_text,a['duration']) if anchor_text and anchor_text!=pick['lrc'] else known
    anchors,center=_anchors(ref,original)
    if (len(anchors)<9 or len(set(ref[i]['key'] for i,_ in anchors))<7 or
        len(set(min(2,int(ref[i]['start']*3/a['duration'])) for i,_ in anchors))<3):return
    return ref,known,anchors,center

def _clock(s):
    t=round(max(0,s)*1000)
    return f'{t//60000:02}:{t//1000%60:02}.{t%1000:03}'

def serialize(rows):
    return '\n'.join('['+_clock(l['start'])+']'+''.join('<'+_clock(w['start'])+'>'+w['text'] for w in l['words'])+'<'+_clock(l['end'])+'>' for l in rows)

def _audio(path):
    import numpy as np,miniaudio as ma
    buf=ma.decode(Path(path).read_bytes(),output_format=ma.SampleFormat.FLOAT32,nchannels=1,sample_rate=8000)
    return np.frombuffer(buf.samples,np.float32)

def _compare(samples,t,k,dur,pad=.68):
    """Estimate sample offset. Demand a unique peak and support across the clip."""
    import numpy as np
    sr=8000
    s0=round(t*sr); j0=round(max(0,k-pad)*sr)
    a=samples[s0:s0+int(dur*sr)].astype(float)
    b=samples[j0:int((k+dur+pad)*sr)].astype(float)
    n=len(a)
    if n<.95*sr or len(b)<n+.15*sr or a.std()<.004:return
    size=1<<(len(b)+n-2).bit_length()
    z=np.fft.irfft(np.fft.rfft(a[::-1],size)*np.fft.rfft(b,size),size)[n-1:len(b)]
    cs=np.r_[0,np.cumsum(b*b)]
    z/=np.sqrt(np.maximum(1e-12,(cs[n:]-cs[:-n])*np.sum(a*a)))
    m=int(z.argmax())
    if z[m]<.49 or z[m]-max(z[abs(np.arange(len(z))-m)>.025*sr])<.18:return
    u=b[m:m+n]
    for x,y in zip(np.array_split(a,3),np.array_split(u,3)):
        if min(x.std(),y.std())<.003 or np.sum(x*y)<.31*np.linalg.norm(x)*np.linalg.norm(y):return
    return (m+j0-s0)/sr,round(float(z[m]),3)

def _ranges(ref,known,anchors,center,seconds):
    for i,r in enumerate(ref):
        if (not r['key'] or i+1<len(ref) and ref[i+1]['start']-r['start']<.58
            or not re.fullmatch(r"[a-zA-ZÀ-ÿ가-힣 \t'’!?,…().\-]+",r['text'])):continue
        if not any(abs(ref[k]['start']-r['start'])<45 for k,_ in anchors):continue
        s=round(r['start']+center,3)
        next_time=ref[i+1]['start']+center if i+1<len(ref) else seconds
        e=min(seconds-.04,next_time,s+max(1.32,min(7.2,(len(r['words'])+.3)*.76)))
        if s<0 or e-s<.64:continue
        active=[p for p in known if p['end']>s+.32 and p['start']<e-.34]
        prefix=None
        if active:
            if len(active)!=1:continue
            p=active[0]
            if (not r['key'].startswith(p['key']) or abs(p['start']-s)>1.6 or
                    len(p['key'])<5 or len(p['key'])>=.67*len(r['key'])):continue
            prefix=p
        left=max([p['end'] for p in known if p is not prefix and p['end']<=s+.32]+[0])
        right=min([p['start'] for p in known if p is not prefix and p['start']>=e-.34]+[seconds])
        if right-left<1.15:continue
        if not prefix and any(abs(p['start']-s)<1.25 and p['key']==r['key'] for p in known):continue
        yield i,s,e,left,right,prefix

def _echoes(path,ref,known,anchors,center,seconds,spans):
    import numpy as np
    samples=None
    pairs={}
    origins={i:delta for i,delta in anchors}
    matches={}
    for i,s,e,left,right,prefix in spans:
        r=ref[i]
        candidates=[j for j,q in enumerate(ref) if q['key']==r['key'] and
                abs(q['start']-r['start'])>8]
        candidates.sort(key=lambda j:(j not in origins,
            -sum(1 for k in (-1,1,2) if 0<=i+k<len(ref) and 0<=j+k<len(ref)
                        and ref[i+k]['key']==ref[j+k]['key']),abs(ref[j]['start']-r['start'])))
        for j in candidates[:4]:
            if len(pairs)>=115:break
            other=ref[j]['start']+center
            if other<0:continue
            pair=(min(i,j),max(i,j))
            if pair not in pairs:
                if samples is None:samples=_audio(path)
                d=max(1.45,min(3.1,e-s+.25))
                pairs[pair]=_compare(samples,min(s,other),max(s,other),d)
            if not pairs[pair]:continue
            distance,quality=pairs[pair]
            shift=distance if j<i else -distance
            if abs(s-other-shift)>.51:continue
            matches.setdefault(i,[]).append((j,shift,quality))
    verified={}
    for i,options in matches.items():
        for j,shift,quality in options:
            # Several distinct windows must agree on the *same* recording offset.
            group=[k for k,others in matches.items() if k!=i and abs(ref[k]['start']-ref[i]['start'])<=16
                    and any(abs(sh-shift)<.038 and abs(abs(k-i)-abs(j-l))<=1 for l,sh,q in others)]
            if not (quality>=.72 and j in origins or group and
                    (quality>=.70 or len(group)>=2 or j in origins)):continue
            start=ref[i]['start']+center
            if j in origins:start=ref[j]['start']+origins[j]+shift
            if abs(start-ref[i]['start']-center)>.52:continue
            verified[i]=(start,'audio')
            break
    return verified

def _tokens(guide):
    return [(int(m)*60+float(s),_key(word)) for m,s,word in
        re.findall(r'<(\d+):(\d{1,2}(?:\.\d+)?)>([^<\n]+)',guide) if _key(word)]

def _rehear(path,start,expected):
    """A short, language-directed second listen for a mixed-language ending."""
    import numpy as np,miniaudio as ma,transcribe as speech
    from audio_engine import _MODEL_LOCK
    rate=speech.RATE
    data=ma.decode(Path(path).read_bytes(),output_format=ma.SampleFormat.FLOAT32,nchannels=1,sample_rate=rate)
    x=np.frombuffer(data.samples,np.float32)
    i=max(0,round(start)-5)
    with _MODEL_LOCK:
        rec=speech.recognizer('en',2)
        words=speech.transcribe(rec,x[i*rate:(i+12)*rate])
    text=''.join(_key(w) for t,w in words if -.46<i+t/100-start<4.75)
    return SequenceMatcher(None,text,expected,autojunk=False).ratio()>=.76

def _tail(ref,spans,guide,center,seconds,last,path):
    # In bilingual songs an English refrain may be transcribed phonetically.
    # Require two independent occurrences and agreement of their start times.
    found={}
    segments={}
    for i,s,e,left,right,prefix in spans:
        r=ref[i]
        if (s<last-.4 or len(r['key'])<7 or len(r['words'])>7 or not r['text'].isascii()):continue
        words=[(t,v) for t,v in _tokens(guide) if s-.45<=t<e+.21]
        if not words or words[0][0]-s>1.4:continue
        x=''.join(v for t,v in words)
        coverage=SequenceMatcher(None,r['key'],x,autojunk=False).ratio()
        if coverage<.48 and not (len(x)>=6 and r['key'].endswith(x)):continue
        segments.setdefault(r['key'],[]).append((i,s,x,coverage))
    for key,items in segments.items():
        if len(items)<2:continue
        if not any(q>=.7 or len(x)>=7 and key.endswith(x) for _,_,x,q in items):
            if (len({x for _,_,x,_ in items})!=1 or not items[0][2].startswith(key[:3])
                or len(items[0][2])<7 or items[0][3]<.5 or not _rehear(path,items[0][1],key)):continue
        for i,s,x,q in items:
            if (q>=.69 or len(x)>=6 and key.endswith(x) or
                  q>=.48 and len(x)>=6 and len(set(v for _,_,v,_ in items))==1):
                found[i]=(s,'vocal')
    return found

def _fit(row,start,end):
    ws=row['words']
    if not ws or end-start<.12*len(ws):return []
    width=max(.01,row['end']-row['start'])
    words=[dict(text=w['text'],start=start+(end-start)*(w['start']-row['start'])/width) for w in ws]
    if words[0]['start']<start-.001 or words[-1]['start']>=end:return []
    pieces=1 if len(row['text'])<=35 else 2
    out=[]
    for j in range(pieces):
        lo,hi=round(j*len(ws)/pieces),round((j+1)*len(ws)/pieces)
        if lo>=hi:continue
        out.append(dict(start=words[lo]['start'],words=words[lo:hi],end=end if hi==len(ws) else words[hi]['start']))
    return out

def repair(t,a,rows,pick,matcher,anchor_text=None):
    parts=_parts(t,a,rows,pick,matcher,anchor_text)
    if not parts:return pick
    ref,known,anchors,center=parts
    seconds=a['duration']
    spans=list(_ranges(*parts,seconds))
    if not spans:return pick
    verified=_tail(ref,spans,a.get('lrc',''),center,seconds,known[-1]['end'],t['path'])
    verified.update(_echoes(t['path'],*parts,seconds,spans))
    if not verified:return pick
    # A repeated non-lexical response alternating with three or more directly
    # heard instances of the same hook. Do not infer a verse or a new word.
    if len(verified)>=3:
        for i,s,e,*_ in spans:
            if i in verified or i+1 not in verified or verified[i+1][1]!='vocal':continue
            words=[_key(w['text']) for w in ref[i]['words']]
            if not 3<=len(words)<=8 or len(set(words))!=1 or len(words[0])>3:continue
            same=[k for k in verified if k>0 and ref[k-1]['key']==ref[i]['key']
                  and ref[k]['key']==ref[i+1]['key'] and verified[k][1]=='vocal']
            if len(same)>=3 and .8<e-s<4.1:verified[i]=(s,'response')
    added=[]
    result=list(known)
    for i,s,e,left,right,prefix in spans:
        if i not in verified:continue
        start,why=verified[i]
        start=max(start,left,0)
        if verified.get(i+1):right=min(right,verified[i+1][0])
        finish=min(e+start-s,right,seconds)
        if why=='response':
            widths=[ref[j+1]['start']-q['start'] for j,q in enumerate(ref[:-1]) if q['key']==ref[i]['key']]
            if len(widths)>=3:finish=min(finish,start+median(widths))
        if (why=='vocal' and i==len(ref)-1 and i-1 in verified and
                ref[i-1]['key']==ref[i]['key'] and 3.5<=start-verified[i-1][0]<=6):
            finish=min(right,seconds,start+(start-verified[i-1][0])*.92)
        if finish-start<.65:continue
        if any(x is not prefix and x['end']>start and x['start']<finish for x in result):continue
        more=_fit(ref[i],start,finish)
        if not more:continue
        if prefix:result.remove(prefix)
        result.extend(more)
        added.append([round(start,2),round(finish,2),why])
    if not added:return pick
    result.sort(key=lambda r:r['start'])
    text=serialize(result)
    return dict(pick,lrc=text,lines=len(result),stats=dict(pick['stats'],lines=len(result)),
                recovery=dict(pick.get('recovery') or {},chorus=added))
