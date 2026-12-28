"""Portable local beat analysis, fingerprints and lyrics for the dance player.

The audio clock is seconds on the actual recording. No melody or pitch data
are generated. Decoding and singing transcription both remain local.
"""
from __future__ import annotations

import base64
import os
import re
from pathlib import Path
from threading import Lock

import miniaudio
import numpy as np

RATE = 16000
_BINS = np.asarray([16,18,20,22,24,27,29,33,36,40,44,49,54,60,67,74,82,
                    91,100,111,123,136,151,167,185,205,227,251,278,308,341,377,418])
_MODEL = None
_MODEL_LOCK = Lock()
_STAMP = re.compile(r'\[(\d{1,4}):([0-5]?\d)(?:[.:,](\d{1,3}))?\]')
_TOKEN = re.compile(r'<\d{1,4}:\d{1,2}(?:[.:,]\d{1,3})?>')


def _gaussian(x, sigma):
    r = max(1, int(4 * sigma + 0.5))
    y = np.exp(-.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    return np.convolve(np.pad(x, r, mode='edge'), y / y.sum(), mode='valid')


def _mean(x, n):
    # Moving mean along time; one extra row makes the endpoints inclusive.
    padding = [(n//2+1, n//2)] + [(0, 0)] * (x.ndim-1)
    a = np.pad(x, padding, mode='edge').cumsum(axis=0, dtype=np.float64)
    return (a[n:] - a[:-n]) / n


def _spectrum(signal, size, hop, block=512):
    if len(signal) < size:
        signal = np.pad(signal, (0, size - len(signal)))
    frames = np.lib.stride_tricks.sliding_window_view(signal, size)[::hop]
    window = np.hanning(size).astype(np.float32)
    for i in range(0, len(frames), block):
        yield np.abs(np.fft.rfft(frames[i:i+block]*window, axis=1)).astype(np.float32)


def _fingerprint(mono):
    """Same 32 band hash and 32 ms frames as the projection's localIdentify."""
    pieces = []
    for s in _spectrum(mono,1024,256):
        power = s[:, :_BINS[-1]]**2
        pieces.append(np.log(np.add.reduceat(power,_BINS[:-1],axis=1)+1e-14))
    bands = np.concatenate(pieces)
    z = bands - _mean(bands,17)
    bits = z > .65*z.mean(axis=1,keepdims=True)
    return base64.b64encode(np.packbits(bits, axis=1, bitorder='little').tobytes()).decode('ascii')


def _onsets(mono):
    # Four bands of positive spectral flux, sampled at 100 Hz.
    idx = np.unique(np.round(np.geomspace(1,255,84)).astype(np.int32))
    widths = np.diff(np.r_[idx,257]).astype(np.float32)
    prev = None
    blocks = []
    for s in _spectrum(np.pad(mono,256),512,80):
        e = np.log1p(8*np.add.reduceat(s,idx,axis=1)/widths)
        if prev is not None:
            e = np.vstack((prev, e))
        prev = e[-2:].copy()
        onset = np.maximum(0, e[2:]-e[:-2])
        blocks.append(np.stack([v.mean(axis=1) for v in np.split(onset,[7,20,40],axis=1)]))
    result = []
    for y in np.concatenate(blocks,axis=1):
        if y.size < 2:
            return np.zeros((4,2))
        y = np.maximum(0,y-_gaussian(y,10))
        y /= .35*y.std()+np.sqrt(np.maximum(0,_mean(y*y,601)))+1e-8
        result.append(np.pad(y.clip(0,4),(0,2)))
    return np.asarray(result)


def _prior(dance):
    # Only resolve meter / octave ambiguities. The BPM still comes from the audio.
    for pattern,center,spread,meter in (
        ('快三|维也纳',179,.145,3),
        ('中三',125,.155,3),
        ('慢三|华尔兹',94,.17,3),
        ('慢四',68,.19,4),
        ('中四|并四|吉特巴',106,.20,4),
        ('伦巴',107,.18,4),
        ('恰恰|平四|步|桑巴',128,.19,4),
        ('快四|牛仔',160,.22,4),
        ('蒙古舞',96,.24,4),
    ):
        if re.search(pattern,dance or ''):
            return center,spread,meter
    return 111,.31,4


def _tempo(o,dance):
    center,spread,meter = _prior(dance)
    sr = 6000.
    num = o.shape[1]
    if num < 100 or not np.max(o)>1e-5:
        return float(center), False
    z = np.stack([_gaussian(y,1.35) for y in o])
    z -= z.mean(axis=1,keepdims=True)
    n = 1 << (max(8192,2*num)-1).bit_length()
    ac = np.fft.irfft(abs(np.fft.rfft(z,n=n,axis=1))**2,n=n,axis=1)[:,:1024]
    ac /= ac[:,:1]+1e-10
    ac = ac.mean(axis=0)
    modes = np.arange(48.,234.,.1)
    period = sr/modes
    # Periodic accents can repeat every two, three, four or six beats.
    weights = [(1,.95),(meter,.74),(meter*2,.48),(2,.36),(3,.12)]
    reinforce = sum(w*np.interp(period*k,np.arange(len(ac)),ac) for k,w in weights)
    prior = np.exp(-.5*(np.log(modes/center)/spread)**2)
    support = (.18+.82*prior) * reinforce
    candidate = modes[np.argmax(support)]
    # An almost perfectly periodic click / drum stem has no half-time
    # accent. Use its first strong recurrence instead of imposing a dance prior.
    peaks = np.flatnonzero((ac[1:-1] > ac[:-2]) & (ac[1:-1] >= ac[2:])) + 1
    clicks = peaks[(peaks >= 26) & (peaks <= 125) & (ac[peaks] > .86)]
    if len(clicks):
        candidate = sr / clicks[0]
    # Sharpen the pulse using the first four harmonics over the entire song.
    f = np.array([.34,.14,.24,.28]) @ o
    n = 1 << (max(16384,8*num)-1).bit_length()
    spec = np.abs(np.fft.rfft(f-f.mean(),n=n))
    freq = np.arange(0, int(n*1100/sr)+1)
    local = candidate*np.arange(.977,1.023,.00004)
    harmonics = sum(w*np.interp(local*k*n/sr,freq,spec[:len(freq)])
                    for k,w in [(1,1.),(2,.76),(3,.6),(4,.5)])
    peak = float(local[harmonics.argmax()])
    # A live or edited performance can have a wider local tempo distribution.
    flexible = (np.interp(period[np.argmax(support)],np.arange(len(ac)),ac)<.24 or
                abs(peak-candidate)>max(.8,candidate*.008))
    return peak, bool(flexible)


def _track_beats(o,bpm,duration,flexible):
    period = 6000./bpm
    y = _gaussian((o*np.array([.47,.13,.19,.21])[:,None]).sum(axis=0),2.1)
    if len(y)<100 or y.mean()<1e-7:
        return np.arange(0,duration,60./bpm).round(3).tolist()
    y /= y.mean()+1e-8
    # Viterbi over half-frame onset times with an edit-friendly transition cost.
    ticks = np.arange(0,len(y),.5)
    f = np.interp(ticks,np.arange(len(y)),y)
    steps = np.arange(int(2*period*.79),int(2*period*1.21))
    penalty = ((steps/(2*period)-1)/(.045 if flexible else .026))**2
    m = steps.min()
    offsets = np.arange(m)[:,None]-steps[None,:]
    trace = np.zeros(len(f),np.int32)
    score = np.zeros(len(f)+steps.max())
    for a in range(m,len(f),m):
        length = min(m,len(f)-a)
        costs = score[a+offsets[:length]] - penalty
        k = costs.argmax(axis=1)
        trace[a:a+length] = steps[k]
        score[a:a+length] = costs[np.arange(length),k]+f[a:a+length]
    last = max(0,len(f)-round(1.7*period))
    t = last+score[last:len(f)].argmax()
    result = []
    while t>=0:
        result.append(t*.5)
        if not trace[t]:
            break
        t -= trace[t]
    grid = np.array(result[::-1])
    if len(grid)>3 and grid[1]-grid[0]<period*.80:
        grid=grid[1:]
    residual = grid-np.arange(len(grid))*period
    grid += _gaussian(residual,1.05 if flexible else 1.8)-residual
    grid += 1. # positive flux is centered between the two comparison frames
    while grid[0]>=period:
        grid=np.r_[grid[0]-period,grid]
    while grid[-1]+period<duration*100:
        grid=np.r_[grid,grid[-1]+period]
    return (grid[(grid>=0)&(grid<duration*100)]/100).round(3).tolist()




def _accent_strengths(mono,onsets,grid,meter):
    """Measure per-beat attack plus 30–140 Hz drum energy and estimate bar phase.

    The fallback phase is a global hint. A rolling context can follow a splice
    where the next section starts on another beat of the bar.
    """
    if not grid or mono.size<2 or not np.max(np.abs(mono))>1e-5:
        return [0.0]*len(grid),0
    times=np.asarray(grid)
    fpos=np.rint(times[:,None]*100).astype(int)+np.arange(-5,6)
    flux=onsets[:,fpos.clip(0,onsets.shape[1]-1)].max(axis=2)
    # Evaluate bass and total power in the first 100 ms of each beat.
    level=[]
    bass=[]
    for first in range(0,len(times),512):
        indices=(times[first:first+512,None]*8000+np.arange(-80,720)).astype(int)
        window=mono[indices.clip(0,len(mono)-1)]*np.hanning(800)[None,:]
        sp=np.abs(np.fft.rfft(window,axis=1))**2
        bass.append(np.sqrt(sp[:,3:15].sum(axis=1)))
        level.append(np.sqrt(sp[:,2:].sum(axis=1)))

    def norm(values):
        return np.clip(values/(np.percentile(values,91)+1e-7),0,1.16)
    bass=norm(np.concatenate(bass))
    level=norm(np.concatenate(level))
    # Each band has an independent scale, so a treble-heavy mix still
    # reflects quiet kicks instead of treating every hi-hat as a downbeat.
    low=norm(flux[0])
    attack=norm(.15*flux[1]+.35*flux[2]+.5*flux[3])
    evidence=(.38*bass+.31*low+.22*attack+.09*level)*np.clip(2.6*level,0,1)
    indices=np.arange(len(times))
    phases=indices%meter
    averages=np.asarray([evidence[k::meter].mean() if k<len(times) else 0.
                         for k in range(meter)])
    downbeat=int(np.argmax(averages))
    local=evidence.copy()
    for k in range(min(len(times),meter)):
        local[k::meter]=_mean(evidence[k::meter],9)
    peer=local[np.minimum((indices//meter*meter)[:,None]+np.arange(meter),len(times)-1)]
    rank=(local-peer.mean(axis=1))/(.03+peer.std(axis=1))
    # The accent remains dynamic even when every beat has the same kick.
    strength=.71*norm(evidence)+.13*np.clip(rank,-1,1)+.18*(phases==downbeat)
    strength*=np.clip(3.0*level,0,1)
    return np.clip(strength,0,1).round(3).tolist(),downbeat


def _clock(ms):
    return f"{ms//60000:02d}:{ms//1000%60:02d}.{ms%1000:03d}"


def _sylt(frame):
    # SYLT format 2 is in milliseconds. Format 1 depends on the MPEG frame rate.
    if getattr(frame,'format',None)!=2 or getattr(frame,'type',None)!=1:
        return ''
    tags,rows = [],[]
    for token,ms in frame.text:
        token = token.replace('\r','\n')
        if tags and (token.startswith('\n') or ms-tags[-1][0]>1250 or
                     ms-tags[0][0]>5400 or len(tags)>=14):
            rows.append(tags)
            tags = []
        if token.strip() and ms>=0:
            tags.append((ms,token.replace('\n','')))
        elif token.isspace() and '\n' not in token and tags:
            tags[-1] = (tags[-1][0],tags[-1][1]+token)
        if token.endswith('\n') and tags:
            rows.append(tags)
            tags = []
    if tags:
        rows.append(tags)
    return '\n'.join('['+_clock(row[0][0])+']'+''.join(
        '<'+_clock(ms)+'>'+s for ms,s in row) for row in rows)


def embedded_lyrics(path):
    """Best available timed or plain embedded lyric. A bad tag never blocks decoding."""
    try:
        import mutagen
    except ImportError:
        return ''
    options = []
    try:
        stream = mutagen.File(str(path))
        tags = getattr(stream,'tags',None)
        for key,value in (tags or {}).items():
            key = str(key).upper().replace(' ','')
            if key.startswith('SYLT:'):
                options.append(_sylt(value))
            elif key.startswith('USLT:') or 'LYRICS' in key or '歌词' in key or key=='LRC':
                options.append('\n'.join(map(str,value)) if isinstance(value,list) else str(value))
    except Exception:
        pass
    if Path(path).suffix.lower()=='.mp3':
        try:
            from mutagen.apev2 import APEv2
            for key,value in APEv2(str(path)).items():
                if 'LYRICS' in key.upper() or key.upper()=='LRC':
                    options.append(str(value))
        except Exception:
            pass
    choices = [s.replace('\x00','').strip() for s in options if 0<len(s)<=100000]
    return max(choices,key=lambda s:(bool(_TOKEN.search(s)),len(_STAMP.findall(s)),len(s)),default='')


def _recognize(stereo):
    import transcribe as speech
    global _MODEL
    seconds=len(stereo)/RATE
    if seconds<.5 or np.max(abs(stereo))<.001:
        return ''
    voice=speech.focus(stereo)
    with _MODEL_LOCK:
        if _MODEL is None:
            threads=max(1,min(6,int(os.getenv('DANCE_ASR_THREADS','2'))))
            _MODEL=speech.recognizer('auto',threads)
        words=speech.transcribe(_MODEL,voice)
    words=[(at,token) for at,token in words if 0<=at<int(seconds*100)]
    lines=speech.lyrics(words,seconds)
    return '\n'.join(lines)


def retry_vocals(path,language):
    """A second, unfiltered mix at a slightly quicker speed for sparse vocals.
    Map every token back onto the original clock before constructing lines.
    """
    import transcribe as speech
    if language not in ('zh','en','ja','ko'):return ''
    rate=14400
    snd=miniaudio.decode(Path(path).read_bytes(),output_format=miniaudio.SampleFormat.FLOAT32,
                          nchannels=1,sample_rate=rate)
    samples=np.frombuffer(snd.samples,dtype=np.float32)
    with _MODEL_LOCK:
        rec=speech.recognizer(language,max(1,min(6,int(os.getenv('DANCE_ASR_THREADS','2')))))
        raw=speech.transcribe(rec,samples)
    words=[(round(ts*RATE/rate),s) for ts,s in raw if 0<=ts*RATE<len(samples)*100]
    return '\n'.join(speech.lyrics(words,len(samples)/rate))


def combine_vocals(first,second):
    """Preserve the first-pass line times. Only fill unoccupied intervals."""
    def timed(line):
        tags=re.findall(r'[<\[](\d+):(\d+(?:\.\d+)?)[>\]]',line)
        if len(tags)<2:return None
        times=[60*int(m)+float(s) for m,s in tags]
        if times[-1]<=times[0] or any(t<u for u,t in zip(times,times[1:])):return None
        return times[0],times[-1],line
    rows=[r for line in first.splitlines() if (r:=timed(line))]
    if not rows:return first
    for line in second.splitlines():
        item=timed(line)
        if not item:continue
        start,end,_=item
        if not any(start<b+.09 and end>a-.09 for a,b,_ in rows):
            rows.append(item)
    return '\n'.join(line for _,_,line in sorted(rows))


def _analyze_rhythm(path, dance):
    """First pass shared by complete processing and a fresh beat analysis.

    Return the decoded samples too, so complete processing can reuse them for
    fingerprinting and transcription without a second decode.
    """
    sound=miniaudio.decode(path.read_bytes(),output_format=miniaudio.SampleFormat.FLOAT32,
                           nchannels=2,sample_rate=RATE)
    stereo=np.frombuffer(sound.samples,dtype=np.float32).reshape(-1,2)
    if not len(stereo):
        raise ValueError('文件内没有可解码的音频')
    if not np.isfinite(stereo).all():
        raise ValueError('音频采样值无效')
    seconds=len(stereo)/RATE
    mono=stereo[:len(stereo)//2*2].reshape(-1,4).mean(axis=1)
    import rhythm
    o=_onsets(mono)
    bpm,flex=_tempo(o,dance)
    scores=None
    beat_warning=''
    if (seconds>=.7 and len(mono) and np.max(np.abs(mono))>=1e-5
            and rhythm._isolated(mono) is None):
        try:
            import beat_model
            scores=beat_model.predict(path)
        except Exception as err:
            beat_warning='AI 节拍分析失败，使用本机频谱分析。'+type(err).__name__+' '+str(err)[:150]
    rhythm_info=rhythm.track(mono,o,dance,seconds,bpm,_prior(dance)[2],
                             lambda:_track_beats(o,bpm,seconds,flex),scores)
    from full_rhythm import evidence
    rhythm_info['pulseEvidence']=evidence(scores)
    return dict(duration=round(seconds,4),**rhythm_info,beatWarning=beat_warning),mono,stereo


def analyze(path,title='',singer='',dance='',transcribe=True):
    """Analyze one file without modifying it. The base64 fingerprint is little-endian.

    lrc contains actual vocal timing for network alignment, with embedded
    lyrics returned separately for comparison. When singing transcription is
    skipped, lrc contains the embedded source instead, if present.
    """
    path=Path(path)
    embedded=embedded_lyrics(path)
    rhythm_info,mono,stereo=_analyze_rhythm(path,dance)
    fp=_fingerprint(mono)
    lrc,warning='',''
    if transcribe:
        try:
            lrc=_recognize(stereo)
        except Exception as e:
            warning='离线听写失败，仍保留节拍和指纹。'+type(e).__name__+' '+str(e)[:200]
    return dict(**rhythm_info,
                fp=fp,lrc=lrc or embedded,embedded=embedded,
                source='asr' if lrc else 'embedded' if embedded else 'none',
                warning=warning)

