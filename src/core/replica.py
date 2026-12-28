"""Transfer supported word times between duplicate audio passages of one recording.

Uses a constrained, constant-offset self-similarity path. Different performances,
time-stretching and change points are intentionally not warped onto one another.
Inspiration: https://www.audiolabs-erlangen.de/resources/MIR/FMP/C4/C4S2_SSM.html
https://github.com/groupmm/synctoolbox
"""
import re
import unicodedata
from pathlib import Path
from collections import defaultdict
from statistics import median

_TAG = re.compile(r'<(\d+):([0-9.]+)>([^<]*)')
_RATE = 8000


def _key(s):
    return ''.join(c for c in unicodedata.normalize('NFKC', s).lower() if c.isalnum())


def _read(text):
    lines = []
    words = []
    times = []
    for line in text.splitlines():
        toks = [(round(60000*int(m)+1000*float(s)), w) for m,s,w in _TAG.findall(line)]
        if len(toks)<2 or toks[-1][1].strip() or any(b[0]<=a[0] for a,b in zip(toks,toks[1:])):
            return [], [], []
        lines.append((len(words),len(words)+len(toks)-1,toks[-1][0]))
        words.extend(w for _,w in toks[:-1])
        times.extend(t for t,_ in toks[:-1])
    return words,times,lines


def _stamp(t):
    return f'{t//60000:02}:{t//1000%60:02}.{t%1000:03}'


def _runs(times, lines):
    # Include a run split over two rows as well as a uniform prefix of a row.
    intervals = [0]*len(times)
    for lo,hi,end in lines:
        for i in range(lo,hi):
            intervals[i] = (times[i+1] if i+1<hi else end)-times[i]
    lo = 0
    for k in range(1,len(times)+1):
        if k<len(times) and abs(intervals[k]-intervals[lo])<=2 and abs(times[k]-times[k-1]-intervals[k-1])<=2:
            continue
        if k-lo>=3 and intervals[lo]>=100:
            yield lo,k
        lo = k


def _decode(path):
    import numpy as np
    import miniaudio
    frame = miniaudio.decode(Path(path).read_bytes(), output_format=miniaudio.SampleFormat.FLOAT32,
                             nchannels=1, sample_rate=_RATE)
    return np.diff(np.asarray(frame.samples, dtype=np.float32))


def _match(y, start, end, offset):
    """Normalized waveform correlation. Reject different takes and local edits."""
    import numpy as np
    r = _RATE//1000
    a,b = max(0,(start-200)*r), (end+350)*r
    if b-a<1800*r or b-a>27000*r:
        return None
    j = max(0,a+(offset-1800)*r)
    z = min(len(y),b+(offset+1800)*r)
    p,q = y[a:b],y[j:z]
    if len(p)<b-a or len(q)<len(p):
        return None
    n = 1<<(len(q)-1).bit_length()
    # Circular correlation equals linear correlation at these valid offsets.
    corr = np.fft.irfft(np.fft.rfft(q,n)*np.conj(np.fft.rfft(p,n)),n)[:len(q)-len(p)+1]
    ss = np.r_[0.,np.cumsum(q*q,dtype=np.float64)]
    corr /= np.sqrt((p@p)*(ss[len(p):]-ss[:-len(p)])+1e-18)
    k = int(corr.argmax())
    if corr[k]<.58 or max(corr[:max(k-640,0)].max(initial=0),corr[k+640:].max(initial=0))>corr[k]-.17:
        return None
    # Confirm that both the start and the end carry the same alignment. A
    # shared drum loop or a partial splice should not move a whole passage.
    m = max(3,round(len(p)/(.50*_RATE)))
    score = []
    for s,t in zip(np.array_split(p,m),np.array_split(q[k:k+len(p)],m)):
        score.append(float(s@t)/((float(s@s)*float(t@t))**.5+1e-10))
    if min(score)<.23 or median(score)<.54:
        return None
    return round((j+k-a)/r),round(float(corr[k]),3),round(min(score),3)


def repair(lrc, guide, path, *, audio=None):
    """Return (enhanced LRC, evidence) without changing text, ordering or line count."""
    if not lrc or not guide or len(lrc)>200000 or len(guide)>200000:
        return lrc,[]
    words,times,lines = _read(lrc)
    gw,gt,_ = _read(guide)
    if not times or not gt or any(a>=b for a,b in zip(times,times[1:])):
        return lrc,[]
    keys = [_key(w) for w in words]
    evidence = defaultdict(list)
    for w,t in zip(gw,gt):
        evidence[_key(w)].append(t)
    direct = [bool(w) and any(abs(t-g)<=80 for g in evidence[w]) for w,t in zip(keys,times)]
    pos = defaultdict(list)
    for j,w in enumerate(keys):
        pos[w].append(j)
    result = times.copy()
    estimated = {k for lo,hi in _runs(times,lines) for k in range(lo+1,hi) if not direct[k]}
    changes = []
    for lo,hi in _runs(times,lines):
        count = hi-lo
        if count>60 or len(set(keys[lo:hi]))<3 or '' in keys[lo:hi]:
            continue
        candidates = []
        for j in reversed(pos[keys[lo]]):
            stop = j+count
            if stop>lo or times[lo]-times[stop-1]<3500 or keys[j:stop]!=keys[lo:hi]:
                continue
            anchors = [k for k in range(j,stop) if direct[k]]
            if len(anchors)<max(3,.4*count):
                continue
            # For short prefixes verify the adjacent text and extend audio
            # matching to its next two independently heard words when possible.
            ctx = stop
            if count<5:
                if hi+2<=len(keys) and keys[stop:stop+2]==keys[hi:hi+2]:
                    ctx += 2
                elif not (j>=2 and keys[j-2:j]==keys[lo-2:lo]):
                    continue
            gaps = [times[k]-times[k-1] for k in range(j+1,ctx)]
            if max(gaps)>2350 or min(gaps)<70 or max(gaps)-min(gaps)<100:
                continue
            offset = round(median(times[lo+k]-times[j+k] for k in range(count)))
            if audio is None:
                audio = _decode(path)
            match = _match(audio,times[j],times[ctx-1]+350,offset)
            if not match:
                continue
            delta,score,weakest = match
            x = next(k for k in range(j,stop) if times[anchors[0]]-times[k]<=1100)
            y = next((k for k in range(anchors[-1]+1,stop) if times[k]-times[anchors[-1]]>850),stop)
            left,right = lo+x-j,lo+y-j
            fixed = [times[lo+k-j] if k in estimated and not any(
                         abs(times[h]-times[k])<=850 for h in anchors)
                     else times[k]+delta for k in range(x,y)]
            if any(b-a<70 for a,b in zip(fixed,fixed[1:])):
                continue
            if len(fixed)<3 or fixed[0]<(result[left-1]+70 if left else 0):
                continue
            if right<len(times) and fixed[-1]+70>times[right]:
                continue
            diffs = [abs(t-s) for t,s in zip(fixed,times[left:right])]
            if not 200<=max(diffs)<=1650:
                continue
            if any(direct[k] and diffs[k-left]>200 for k in range(left,right)):
                continue
            candidates.append((score,weakest,x,left,right,fixed,delta))
            if len(candidates)>=4:
                break
        if not candidates:
            continue
        score,weakest,x,left,right,fixed,delta = max(candidates)
        result[left:right] = fixed
        changes.append(dict(source=times[x]/1000,start=times[left]/1000,end=times[right-1]/1000,
                            delay=delta/1000,correlation=score,min_corr=weakest,
                            moved=sum(abs(t-s)>=200 for t,s in zip(fixed,times[left:right]))))
    if not changes:
        return lrc,[]
    out = []
    original = lrc.splitlines()
    for index,(lo,hi,end) in enumerate(lines):
        if hi<len(times) and end>=times[hi]-2 and result[hi]!=times[hi]:
            end = result[hi]
        if hi<len(times):
            end = min(end,result[hi])
        if result[hi-1]>=end:
            return lrc,[]
        if result[lo:hi]==times[lo:hi] and end==lines[index][2]:
            out.append(original[index])
        else:
            out.append('['+_stamp(result[lo])+']'+''.join(
                '<'+_stamp(result[k])+'>'+words[k] for k in range(lo,hi))+'<'+_stamp(end)+'>')
    return '\n'.join(out),changes
