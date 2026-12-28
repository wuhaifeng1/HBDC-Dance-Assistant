"""Whole-recording rhythm audit for the portable assistant.

Beat This! evidence is saved from the first inference. A separate 5 ms spectral
pass checks the actual edit, including intros, rests and unnumbered beats.
Model scores are logits, not probabilities. Accent, kick and meter are distinct.
"""
from pathlib import Path
import base64
import numpy as np
import miniaudio
from audio_engine import _spectrum, _mean, _gaussian

VERSION = 1
RATE = 8000
FPS = 200
MODEL_FPS = 50


def evidence(scores):
    """Quantize once, before a repair might add or remove pulses.

    Keeping all 20 ms frames rather than values only at detected beats makes
    omissions and later edits auditable without repeating neural inference.
    """
    if scores is None:
        return dict(version=VERSION, frames=0)
    raw = np.asarray(scores)
    if raw.ndim != 2 or len(raw) != 2 or not np.isfinite(raw).all():
        raise ValueError('节拍模型输出不完整')
    data = np.rint(np.clip(raw, -327, 327)*100).astype('<i2').tobytes()
    return dict(version=VERSION, frames=raw.shape[1], scores=base64.b64encode(data).decode('ascii'))


def _model(cache, t, seconds):
    if not cache:
        return None
    if 'frames' not in cache:
        # Existing time-indexed measurements may be replayed only when every
        # beat matches. Never fit measurements from an unedited release.
        times = np.asarray(cache.get('times', []), float)
        if not np.array_equal(times, t):
            return None
        data = np.array([cache['beat'], cache['down']], float)
        if data.shape != (2, len(t)) or not np.isfinite(data).all():
            return None
        return data[0], data[1], [point[0] for point in cache.get('offGrid', [])]
    n = cache['frames']
    if not n or cache.get('version') != VERSION or abs(n/MODEL_FPS-seconds) > .10:
        return None
    raw = np.frombuffer(base64.b64decode(cache['scores'], validate=True), dtype='<i2')
    value = raw.reshape(2, n).astype(np.float32)/100
    center = np.rint(t*MODEL_FPS).astype(int)
    local = value[:, (center[:, None]+np.arange(-3,4)).clip(0,n-1)].max(axis=2)
    # Detect strong downbeat hypotheses anywhere, including between grid points.
    d = value[1]
    peak = np.flatnonzero((d >= 0) & (d > np.r_[-np.inf, d[:-1]]) & (d >= np.r_[d[1:], -np.inf]))
    peak = peak[(d[peak,None] >= d[(peak[:,None]+np.arange(-6,7)).clip(0,n-1)]).all(axis=1)]
    seconds = peak/MODEL_FPS
    bounds = np.r_[-np.inf, t, np.inf]
    j = np.searchsorted(bounds, seconds)
    outside = np.minimum(abs(seconds-bounds[j]), abs(seconds-bounds[j-1])) > .09
    return local[0], local[1], seconds[outside].tolist()


def _runs(mask, gap=1):
    ids = np.flatnonzero(mask)
    return [r for r in np.split(ids, np.flatnonzero(np.diff(ids)>gap)+1) if len(r)]


def _measure(mono):
    """Bounded-memory spectral flux, bass attack and energy, 5 ms per frame."""
    n = 1 + len(mono)//40
    bands = np.zeros((4,n), np.float32)
    low = np.empty(n, np.float32)
    rms = np.empty(n, np.float32)
    pos = 0
    prev = None
    for mag in _spectrum(np.pad(mono,160), 320, 40):
        end = pos + len(mag)
        low[pos:end] = np.linalg.norm(mag[:,1:7],axis=1)
        rms[pos:end] = np.linalg.norm(mag,axis=1)
        x = np.log1p(6*mag)
        if prev is not None:
            x = np.vstack((prev, x))
        prev = x[-2:].copy()
        delta = np.maximum(x[2:]-x[:-2],0)
        for k, (a,b) in enumerate(((1,7),(7,24),(24,66),(66,160))):
            bands[k,end-1-len(delta):end-1] = delta[:,a:b].mean(axis=1)
        pos = end
    def scaled(v):
        return np.clip(v/(np.percentile(v,98)+1e-6),0,1.6)
    rise = np.zeros_like(low)
    rise[9:] = np.maximum(0,low[9:]-low[:-9])
    bass = _gaussian(scaled(rise), 2)
    onset = .2*bass
    for x, weight in zip(bands,(.18,.21,.28,.33)):
        v = np.maximum(0,x-.78*_mean(x,27))
        v /= .45*v.std()+np.sqrt(_mean(v*v,1001).clip(0))+1e-7
        onset += .80*weight*_gaussian(v.clip(0,5),1.9)
    return onset, bass, scaled(rms)


def _at(x, t, left, right):
    ix = np.rint(t*FPS).astype(int)[:,None]+np.arange(left,right+1)
    return x[ix.clip(0,len(x)-1)]


def _periods(o,t,b):
    """Local onset autocorrelation at every beat. No wraparound at song ends."""
    z = o-o.mean()
    centers = np.rint(t*FPS).astype(int)
    radius = round(8*b*FPS)
    # Scan the competing half/double periods as well as the central band.
    # A harmonic is only an alternative observation, never a tempo command.
    lag = np.unique(np.concatenate([np.arange(round(FPS*b*a),round(FPS*b*z)+1)
                                   for a,z in ((.45,.56),(.68,1.39),(1.81,2.19))]))
    correl = np.zeros((len(lag),len(t)))
    for j, h in enumerate(lag):
        length = len(z)-h
        if length < 2:
            continue
        # Prefix sums give all overlapping windows in one pass per lag.
        partial = np.empty(length+1)
        partial[0] = 0
        np.cumsum(z[:-h]*z[h:], out=partial[1:])
        lo = (centers-radius-h//2).clip(0,length)
        hi = (centers+radius-h//2).clip(0,length)
        correl[j] = (partial[hi]-partial[lo])/np.maximum(1,hi-lo)
    correl = np.apply_along_axis(_gaussian,0,correl,1.6)
    peak = correl.max(axis=0)
    expected = correl[abs(lag/FPS/b-1)<.045].max(axis=0)
    return lag[correl.argmax(axis=0)]/FPS, (peak-expected)/(z.var()+1e-5)


def _offset(o,t,b,m):
    # Compare local phase against zero on every rolling group of four bars.
    side = round(b*FPS*.5)
    lags = np.arange(-side,side+1)
    profile = _at(_gaussian(o,3),t,-side,side)
    smooth = _mean(profile,4*m+1)
    strongest = smooth.max(axis=1)
    center = smooth[:,abs(lags)<=6].max(axis=1)
    peak = lags[smooth.argmax(axis=1)]
    return ((abs(peak)>=13) & (strongest>1.5*center) &
            (strongest>1.95*smooth.mean(axis=1)) & (strongest>.25))


def _recurrence(x,t,p,cf,m,b,sections=None):
    """Compare each five-beat musical figure with distant phrases in this file.

    Tile the similarity matrix to avoid retaining a quadratic array in memory.
    """
    n = len(t)
    features = np.empty((n,11*257), np.float32)
    taper = np.hanning(512).astype('f')
    offset = np.linspace(.03,b-.022,11)
    for j in range(0,n,96):
        times = t[j:j+96,None] + offset
        ix = np.rint(times*RATE).astype(int)[:,:,None]+np.arange(-256,256)
        mag = np.abs(np.fft.rfft(x[ix.clip(0,len(x)-1)]*taper,axis=-1))
        features[j:j+96] = np.log1p(4*mag).reshape(len(times),-1)
    features -= features.mean(axis=0)
    features /= np.linalg.norm(features,axis=1,keepdims=True)+1e-6
    ids = np.arange(n)
    votes = np.full((n,m), -1.,dtype='f')
    reference = np.zeros(n,int)
    similarity_at = np.zeros(n)
    for a in range(0,n,512):
        row = ids[a:a+512]
        left, right = max(0,a-2), min(n,a+514)
        similarity = features[left:right] @ features.T
        context = np.zeros((len(row),n),dtype='f')
        for shift in range(-2,3):
            i = (row+shift).clip(0,n-1)-left
            j = (ids+shift).clip(0,n-1)
            context += similarity[i[:,None],j[None,:]]/5
        context[np.abs(t[row,None]-t[None,:]) < max(6,m*b*2.2)] = -1
        for phase in range(1,m+1):
            valid = (p==phase) & (cf>=.65)
            if valid.any():
                votes[row,phase-1] = context[:,valid].max(axis=1)
        if sections is not None:
            # For two equally plausible readings, anchor a repeated phrase
            # to its earlier occurrence instead of rotating both copies.
            context[:,(p==0)|(cf<.3)] = -1
            context[ids[None,:]>=row[:,None]] = -1
            reference[row] = context.argmax(axis=1)
            similarity_at[row] = context[np.arange(len(row)),reference[row]]
    best = votes.argmax(axis=1)
    strength = votes[ids,best]
    matches = best+1, strength, strength-np.sort(votes,axis=1)[:,-2]
    if sections is None:
        return matches
    # Only use a consecutive musical figure. A single similar kick or chord
    # should not vote on the location of a bar. Do not join separate phrases.
    phase, strength, margin = matches
    target = phase.copy()
    weight = np.zeros(n)
    run = (strength>.4)&(margin>.08)
    for g in _runs(run):
        split = (phase[g[1:]]!=1+phase[g[:-1]]%m) | sections[g[1:]]
        for seq in np.split(g,np.flatnonzero(split)+1):
            if len(seq)>=m:
                weight[seq] = np.minimum(.12,margin[seq])
    continuous = ((np.diff(reference)==1) & ~sections[1:] & ~sections[reference[1:]]
                  & (p[reference[1:]]==1+p[reference[:-1]]%m))
    for g in _runs(continuous):
        seq = np.arange(g[0],g[-1]+2)
        if len(seq)>=3*m and np.mean(similarity_at[seq])>.63:
            target[seq] = p[reference[seq]]
            weight[seq] = .48*similarity_at[seq].clip(0,1)
    return matches, (target, weight)


def _phase(t,p,m,b,down,bass,repeats):
    """Repair an early bar reset only with three corroborating signals.

    The preceding meter must continue through several strong model peaks and
    independent bass attacks. Stop at a full repeated bar confirming the new
    phase. Never change pulse times through a non-integral splice.
    """
    match,strength,margin = repeats
    plan = p.copy()
    changes = []
    for i in np.flatnonzero((p[1:]!=1+p[:-1]%m)&(p[1:]!=0)&(p[:-1]!=0)):
        start = i+1
        if abs((t[start]-t[i])/b-1)>.12 or down[i]<4 or p[i]!=1:
            continue
        seq = np.arange(start,min(len(t),start+8*m))
        want = (p[i]-1+seq-i)%m+1
        same = (p[seq]==match[seq]) & (margin[seq]>.11) & (strength[seq]>.31)
        lock = next((run for run in _runs(same) if len(run)>=m), None)
        if lock is None:
            continue
        stop = int(lock[0])
        # A five-beat similarity window loses context on the very first
        # beat of a reprise. Keep the complete bar if that boundary was a
        # matching, slightly weaker onset. Never erase that first beat.
        lead = int(p[seq[stop]])-1
        if lead>0:
            if stop<lead:
                continue
            prefix = seq[stop-lead:stop]
            if not ((match[prefix]==p[prefix]) & (margin[prefix]>.075)
                    & (strength[prefix]>.25)).all():
                continue
            stop -= lead
        altered = seq[:stop]
        context = seq[:stop+m]
        if (stop<2*m or max(abs(np.diff(t[i:context[-1]+1])/b-1))>.12 or
                not (p[context]>0).all() or not np.all(np.diff(p[context])%m==1)):
            continue
        old = altered[p[altered]==1]
        new = altered[want[:stop]==1]
        if (len(old)<2 or len(new)<2 or min(down[new])<4.5 or max(down[old])>-3.5
                or bass[new].mean()<max(.2, 1.12*bass[old].mean())):
            continue
        # Preserve a second, strongly matching recorded passage if present.
        if np.any((p[altered]==match[altered]) & (margin[altered]>.16) & (strength[altered]>.48)):
            continue
        plan[altered] = want[:stop]
        changes.append(dict(start=float(t[start]),end=float(t[seq[stop]]),
                            old=t[old].tolist(),anchors=t[new].tolist(),count=stop))
    return plan, changes


def _isolated_phase(t,p,m,b,beat,down,bass,conf,repeats):
    """Rejoin a short excursion only when the two sides already agree.

    Demand clear bass and downbeat evidence on the continuing grid. Leave
    permanent resets, pickups, missing beats and conflicting reprises alone.
    """
    plan = p.copy()
    changes = []
    delta = np.diff(t)
    discontinuities = np.flatnonzero((p[1:]!=1+p[:-1]%m)&(p[1:]>0)&(p[:-1]>0))+1
    match,strength,margin = repeats
    for a,z in zip(discontinuities,discontinuities[1:]):
        lo,hi = int(a-2*m),int(z+2*m)
        if lo<0 or hi>len(t) or z-a>2*m or not (p[lo:hi]>0).all():
            continue
        orig = p[lo:hi]
        want = (p[lo]-1+np.arange(hi-lo))%m+1
        active = np.arange(a,z)
        if (not np.array_equal(orig[:2*m],want[:2*m]) or not np.array_equal(orig[-2*m:],want[-2*m:])
                or np.any(abs(delta[lo:hi-1]/b-1)>.075) or min(beat[lo:hi])<1
                or max(conf[active])>.70 or np.any(plan[lo:hi]!=orig)):
            continue
        where = np.flatnonzero(want==1)+lo
        expected = where[(where>=a)&(where<z)]
        rejected = active[p[active]==1]
        if (not len(expected) or not len(rejected) or down[where].min()<2.5
                or bass[where].min()<.25 or max(down[rejected])>=-1
                or min(bass[expected])<=1.35*max(bass[rejected])
                or np.any((match[active]==p[active])&(strength[active]>.40)&(margin[active]>.08))):
            continue
        plan[active] = want[active-lo]
        changes.append(dict(start=float(t[a]),end=float(t[z]),old=t[rejected].tolist(),
                            anchors=t[expected].tolist(),count=int((p[active]!=plan[active]).sum()),
                            reason='前后两小节拍距连续，底鼓与首拍模型共同支持衔接'))
    return plan,changes


def _repeat_bridge(t,p,m,b,beat,down,conf,repeats):
    """Restore a dropped count followed by a temporary shift.

    Both surrounding bars and an independently matched figure must agree
    on every position. Never propagate a guess across a cut or to the end.
    """
    plan = p.copy()
    match,strength,margin = repeats
    edits = []
    for gap in _runs(p==0):
        start = int(gap[0])
        after = int(gap[-1]+1)
        if start<m or after+m>=len(t) or len(gap)>3*m:
            continue
        left = start-m
        section = np.arange(left, min(len(t), start+10*m))
        want = (p[left]-1+section-left)%m+1
        if (not p[left] or not np.array_equal(p[left:start],want[:m])
                or conf[start-1]<.60 or not p[after] or p[after]==want[after-left]):
            continue
        # Rejoin the first complete bar on the original path. Require a
        # single consistent displacement in between, with no second gap.
        same = (p[section]==want) & (section>after)
        end = next((int(section[g[0]]) for g in _runs(same) if len(g)>=m),None)
        if end is None or end-after<m or end-start>8*m:
            continue
        span = np.arange(start,end)
        context = slice(left,end+m)
        target = want[m:end-left]
        if (not np.array_equal(plan[context],p[context]) or not p[after:end].all()
                or not np.all(np.diff(p[after:end])%m==1)
                or max(abs(np.diff(t[context])/b-1))>.075 or min(beat[context])<2
                or max(conf[span])>.80 or np.any(match[span]!=target)
                or min(strength[span])<.52 or min(margin[span])<.15):
            continue
        first = span[target==1]
        old = span[p[span]==1]
        if not len(first) or min(down[first])<=0:
            continue
        plan[span] = target
        edits.append(dict(start=float(t[start]),end=float(t[end-1]),old=t[old].tolist(),
                          anchors=t[first].tolist(),count=len(span),
                          reason='前后小节拍距稳定，同曲重复乐句逐拍支持补齐空号并接回拍序'))
    return plan,edits


def _half_bar_match(t,b,o,low,energy):
    """Locate an ambiguous four-beat phrase for playback, never for edits.

    The usual reference lookup ignores low-confidence bar labels. When an
    entire passage has two downbeat candidates, compare raw attack envelopes
    directly. Bound the lag for long mixes and keep just one useful example.
    """
    if len(t)<32 or max(abs(np.diff(t)/b-1))>.12:
        return None
    grid = np.rint(FPS*(t[:,None]+b*np.arange(24)/24)).astype(int)
    features = []
    for signal in (o,low,energy):
        y = _gaussian(signal,4)[grid.clip(0,len(signal)-1)]
        features.append((y-y.mean(0))/(y.std(0)+.08))
    f = np.hstack(features)
    f /= np.linalg.norm(f,axis=1,keepdims=True)+1e-6
    best = None
    for lag in range(14,min(len(t)-15,512),4):
        pairs = np.einsum('ij,ij->i',f[:-lag],f[lag:])
        score = np.convolve(pairs,np.ones(8)/8,'valid')
        for group in _runs(score>.55):
            if len(group)<8 or score[group].mean()<.70:
                continue
            candidate = (len(group),float(score[group].mean()),int(group[0]),lag)
            if best is None or candidate>best:
                best = candidate
    if best:
        n,_,a,lag = best
        return t[a],t[a+lag],t[a+lag+n+6]


def _uncertain_counts(t,p,m,b,beat,down,cf,o,low,energy,note):
    """Call attention to bounded ambiguities without changing the recording."""
    d = np.diff(t)/b
    for i in np.flatnonzero((d[:m]>2.25)&(d[:m]<3.8)):
        part = o[round((t[i]+.25*b)*FPS):round((t[i+1]-.25*b)*FPS)]
        if (i+1+m<=len(d) and max(abs(d[i+1:i+1+m]-1))<.09
                and len(part) and part.max()>.35):
            note('missingPulse',t[i],t[i+1],'开头空档中有起音，拍距不够稳定，未自动补拍。')
    for i in np.flatnonzero((d[:-1]>1.16)&(d[1:]<.76)):
        if i>m and i+m<len(d) and p[i:i+3].all():
            note('phaseAmbiguity',t[i],t[i+2],'连续拍距先长后短，可能是过门或局部伸缩，保留原拍点。')
    for g in _runs(p==0):
        if (g[0]>0 and g[-1]+1<len(t) and len(g)<m and min(beat[g])>3
                and cf[g[-1]+1]>.65):
            note('phaseAmbiguity',t[g[0]],t[g[-1]+1],'起音明确，小节拍号与后段不易衔接，保留未编号拍。')
    # Multiple downbeat proposals are common in half-time music. Ask for
    # review only if the ambiguity persists over at least six complete bars.
    if m==4:
        bars = _bars(p,m)
        weak = (down[bars]>2)&(down[bars+2]>2)&(cf[bars]<.63)
        for g in _runs(weak):
            starts = bars[g]
            if len(g)>=6 and np.all(np.diff(starts)==m):
                section = t[starts[0]:starts[-1]+m]
                pair = _half_bar_match(section,b,o,low,energy)
                if pair:
                    before,a,z = pair
                    note('phaseAmbiguity',a,z,'此处与 %02d:%05.2f 附近的节奏相似，拍位相差两拍。'
                         '第 1、3 拍都有首拍信号，保持原计数。'%divmod(before,60))
                else:
                    note('phaseAmbiguity',section[0],section[-1],
                         '连续 %d 小节的第 1、3 拍都有首拍信号，拍位可能相差两拍，保持原计数。'%len(g))


def _bars(p,m):
    if len(p)<m:
        return np.empty(0,int)
    window = np.lib.stride_tricks.sliding_window_view(p,m)
    return np.flatnonzero((window==np.arange(1,m+1)).all(axis=1))


def _evidence_by_bar(t,p,m,down,note):
    starts = _bars(p,m)
    ix = starts[:,None]+np.arange(m)
    scores = down[ix]
    strong = scores>0
    profile = dict(exclusiveFirst=int((strong[:,0] & (strong.sum(axis=1)==1)).sum()),
                   multiple=int((strong[:,0] & (strong.sum(axis=1)>1)).sum()),
                   noPeak=int((~strong.any(axis=1)).sum()),
                   otherOnly=int((~strong[:,0] & strong.any(axis=1)).sum()))
    for part in np.split(np.arange(len(starts)),np.flatnonzero(np.diff(starts)!=m)+1):
        if not len(part):
            continue
        local = scores[part]
        first = local[:,0]
        high = local.max(axis=1)
        rival = local.argmax(axis=1)
        label = np.where((rival>0)&(first<0)&(high>0)&(high-first>=2.5), rival+1,0)
        for run in np.split(np.arange(len(part)),np.flatnonzero(np.diff(label))+1):
            if (label[run[0]] and len(run)>=3 and np.median(high[run])>=1.5
                    and np.median((high-first)[run])>=4):
                note('barConflict',t[starts[part[run[0]]]],t[starts[part[run[-1]]]+m-1],
                     '原拍序连续 %d 个小节的第 %d 拍有更强的首拍信号。'%(len(run),label[run[0]]))
        for run in _runs((local>0).sum(axis=1)>1):
            if len(run)>=3:
                note('multiple',t[starts[part[run[0]]]],t[starts[part[run[-1]]]+m-1],
                     '连续 %d 个小节有多个重拍候选。'%len(run))
    return profile


def _check_sections(t,o,energy,b,m,duration,note):
    # Check the complete timeline, including regions without any decoded
    # pulses. Only report potential omissions. Never count through a rest.
    boundaries = np.r_[0., t, duration]
    for j in np.flatnonzero(np.diff(boundaries) >= max(3.,1.5*m*b)):
        lo,hi = boundaries[j:j+2]
        a = round((lo+.12)*FPS)
        z = round((hi-.12)*FPS)
        strong = (o[a:z]>.58) & (energy[a:z]>.11)
        if not strong.any():
            continue
        idx = np.flatnonzero(strong)
        if np.count_nonzero(np.diff(idx)>.16*FPS) >= m-1:
            note('untracked',lo,hi,'连续起音区缺少可靠拍点，未在空档自动补拍。')


def decode(path, duration):
    sound = miniaudio.decode(Path(path).read_bytes(),output_format=miniaudio.SampleFormat.FLOAT32,
                             nchannels=1,sample_rate=RATE)
    x = np.frombuffer(sound.samples,dtype=np.float32)
    if not len(x) or not np.isfinite(x).all() or abs(len(x)/RATE-duration)>.10:
        raise ValueError('节拍核查音频时长不一致')
    return x


def verify(a,path,dance):
    """Return a new analysis dictionary. Run once after the gap repair.

    The input audio cache and original time grid are never modified. Count
    completeness for decoded audio separately from confidence in the labels.
    """
    result = dict(a)
    t = np.asarray(a['beats'],float)
    p = np.asarray(a['beatPositions'],int)
    cf = np.asarray(a['beatConfidence'],float)
    m = int(a['meter'])
    bpm = float(a['bpm'])
    duration = float(a['duration'])
    n = len(t)
    levels = np.asarray(a['beatLevels'],dtype='U8')
    accents = np.asarray(a['accents'],float)
    kicks = np.asarray(a['kickStrength'],float)
    if (m not in (3,4) or not np.isfinite(duration) or duration<=0 or
            any(v.shape!=(n,) for v in (t,p,cf,levels,accents,kicks)) or
            not all(np.isfinite(v).all() for v in (t,cf,accents,kicks)) or
            not np.isin(levels,('strong','normal','light')).all() or
            np.any(np.diff(t)<=0) or np.any((p<0)|(p>m)) or
            (n and (t[0]<0 or t[-1]>=duration or not 20<=bpm<=360))):
        raise ValueError('节拍时间或拍位数据异常')
    x = decode(path,duration)
    o,low,energy = _measure(x)
    issues = []
    def note(kind,start,end,detail):
        issues.append(dict(kind=kind,start=round(float(start),3),end=round(float(end),3),detail=detail))
    try:
        model = _model(a.get('pulseEvidence'), t, duration)
    except (ValueError, TypeError, KeyError):
        model = None
    from subdivision import prune, review_grid
    from pulse_path import select, links
    # The local count selector compares both halves of a candidate region
    # against the recording. Defer provisional subdivision flags until then.
    pending = []
    before, repairs = review_grid(a, o, low, energy, model, FPS, lambda *row: pending.append(row))
    if repairs:
        a = before
        model = _model(a['pulseEvidence'], np.asarray(a['beats'],float), duration)
    a, drops = prune(a, o, low, energy, model, FPS)
    drops = repairs + drops
    if drops:
        result = dict(a)
        t = np.asarray(a['beats'], float)
        p = np.asarray(a['beatPositions'], int)
        cf = np.asarray(a['beatConfidence'], float)
        n = len(t)
        model = _model(a['pulseEvidence'], t, duration)
        for row in drops:
            note('corrected', row['start'], row['end'], row['detail'])
    selected = select(a, model, o, energy, note)
    if selected is not a:
        a = selected
        t = np.asarray(a['beats'],float)
        p = np.asarray(a['beatPositions'],int)
        cf = np.asarray(a['beatConfidence'],float)
        n = len(t)
        model = _model(a['pulseEvidence'],t,duration)
        result = dict(a)
    layers = a.get('countLayers', [])
    for flag in pending:
        if not any(row['start'] <= flag[1] and flag[2] <= row['end'] for row in layers):
            note(*flag)
    repair = a.get('beatRepair') or {}
    # The timing pass above uses its original acoustic features to decide
    # whether a pulse exists. Grade the surviving pulses independently, once
    # the grid is final. There is no promotion based on a beat's position,
    # recurrence, or the model's confidence that the beat exists.
    from beat_strength import analyze
    strength_data = analyze(x,t)
    result.update(strength_data)
    levels = np.asarray(strength_data['beatLevels'],dtype='U8')
    review = dict(version=VERSION,complete=True,seconds=round(duration,4),frames=len(o),hopMs=5,
                  beats=n,intervals=max(0,n-1),bars=len(_bars(p,m)),meter=m,model=model is not None,
                  unnumbered=int((p==0).sum()),changed=0,changes=[],issues=issues,
                  inserted=repair.get('added',0),removed=repair.get('removed',0),
                  levels={k:int((levels==k).sum()) for k in ('strong','normal','light')})
    result['fullRhythm'] = review
    review['countSections'] = len(layers)
    result['beatLinks'] = links(t, energy, 60/bpm if bpm else .6).tolist()
    result['beatMeters'] = [m]*n
    if model is None and (a.get('beatEngine')=='beat-this' or a.get('beatWarning')):
        review['complete'] = False
        note('modelUnavailable',0,duration,'已核查整曲频谱，缺少模型原始证据，未自动调整重拍。')
    if not n:
        review['barsAfter'] = 0
        note('noPulse',0,duration,'已检查整段音频，未找到可靠的连续节拍。')
        return result

    b = 60/bpm
    dt = np.diff(t)/b
    bass = _at(low,t,-6,15).max(axis=1)
    best,extra = _periods(o,t,b)
    offset = _offset(o,t,b,m)
    plan = p.copy()
    meters = np.full(n,m)
    section = np.r_[True,~np.asarray(result['beatLinks'][:-1],bool)]
    repeated, phrase = _recurrence(x,t,p,cf,m,b,section)
    confidence = cf.copy()
    if model is not None:
        beat,down,off = model
        changes = []
        if a.get('beatEngine')=='beat-this' and not a.get('beatWarning') and (a.get('pulseEvidence') or {}).get('frames'):
            from meter_path import decode as decode_bars
            local = decode_bars(t,beat,down,_at(o,t,-8,8).max(axis=1),bass,m,p,cf,section,dance,phrase)
            plan = np.asarray(local['beatPositions'],int)
            meters = np.asarray(local['beatMeters'],int)
            confidence = np.asarray(local['beatConfidence'],float)
            result['beatMeters'] = meters.tolist()
            for group in _runs((plan!=p)|(meters!=m)):
                changes.append(dict(start=float(t[group[0]]),end=float(t[group[-1]]),
                    count=len(group),reason='依据局部首拍、起音及相邻小节重新确定拍位'))
        else:
            pre,isolated = _isolated_phase(t,p,m,b,beat,down,bass,cf,repeated)
            plan,edits = _phase(t,pre,m,b,down,bass,repeated)
            changes = isolated + edits
            confidence[plan!=p] = np.clip(confidence[plan!=p],.50,.78)
        profile = {}
        bars = 0
        starts = np.flatnonzero(section | np.r_[False,meters[1:]!=meters[:-1]])
        for first,last in zip(starts,np.r_[starts[1:],n]):
            sl = slice(first,last)
            size = int(meters[first])
            bars += len(_bars(plan[sl],size))
            if last-first>=2*size and a.get('beatEngine')=='beat-this':
                _uncertain_counts(t[sl],plan[sl],size,float(np.median(np.diff(t[sl]))),
                                  beat[sl],down[sl],confidence[sl],o,low,energy,note)
            for k,v in _evidence_by_bar(t[sl],plan[sl],size,down[sl],note).items():
                profile[k] = profile.get(k,0)+v
        review['barEvidence'] = profile
        review['barsAfter'] = bars
        review['changes'] = changes
        review['changed'] = int(np.sum((plan!=p)|(meters!=m)))
        review['weakPulse'] = int(np.count_nonzero((beat<0)&(down<0)))
        review['offGrid'] = len(off)
        for r in changes:
            note('corrected',r['start'],r['end'],
                 r.get('reason','重复乐段、低频和重拍检测支持重新衔接拍序')+'，调整 %d 拍，保留每拍时间。'%r['count'])
        for g in _runs((down>=2)&(plan>1),m*2):
            note('alternative',t[g[0]],t[g[-1]],'另有 %d 个重拍候选，暂时保留原拍序。'%len(g))
        for g in np.split(np.arange(len(off)),np.flatnonzero(np.diff(off)>m*b*2)+1):
            if len(g):
                note('offGrid',off[g[0]],off[g[-1]],'拍点之间还有 %d 个重拍候选，未自动加拍。'%len(g))

    for j in np.flatnonzero(meters[1:]!=meters[:-1]):
        note('meter',t[j+1],t[j+1],'此处由每组 %d 拍转为每组 %d 拍。'%(meters[j],meters[j+1]))
    for j in np.flatnonzero((plan[1:]!=1+plan[:-1]%meters[:-1])&(plan[1:]>0)&(plan[:-1]>0)):
        if not section[j+1]:
            note('splice',t[j],t[j+1],'拍序由 %d 转至 %d，保留两侧落拍。'%(plan[j],plan[j+1]))
            if (p[j]==p[j+1] and j+3<n and .39<dt[j]<.61 and .84<dt[j+1]<1.16
                    and .39<dt[j+2]<.61):
                note('phaseAmbiguity',t[j],t[j+3],'短间隔双拍夹着一拍，无法仅删一处，原声不足以确定中点。')
    for g in _runs(abs(dt-1)>.19,2):
        lo,hi = g[0],g[-1]+1
        detail = '相邻拍距偏离常见的 %.3f 秒，未强行等分。'%b
        for j in g:
            if dt[j]>1.74:
                middle = o[round((t[j]+.11)*FPS):round((t[j+1]-.11)*FPS)]
                if len(middle) and np.max(middle)<.54:
                    detail += '间隔中起音较弱。'
                    break
        note('spacing',t[lo],t[hi],detail)
    for g in _runs(plan==0):
        note('unknown',t[g[0]],t[g[-1]],'%d 拍的小节位置未定，只提示节奏。'%len(g))
    for g in _runs((cf<.5)&(plan>0)&(plan==p)):
        if len(g)>=m:
            note('lowConfidence',t[g[0]],t[g[-1]],'连续 %d 拍的拍序证据较弱。'%len(g))
    for g in _runs(extra>.06):
        if len(g)>=m*2:
            note('tempo',t[g[0]],t[g[-1]],'局部起音周期约 %.3f 秒，原拍距 %.3f 秒，可能有节奏交织。'%(np.median(best[g]),b))
    for g in _runs(offset):
        if len(g)>=m*2:
            note('offset',t[g[0]],t[g[-1]],'连续多拍有更强的拍间起音，未全局平移。')
    match,strength,margin = repeated
    for g in _runs((match!=plan)&(strength>=.38)&(margin>=.08)&(plan>0)):
        if len(g)>=2:
            note('repeat',t[g[0]],t[g[-1]],'与同曲相似乐句的拍位不同，共 %d 拍。'%len(g))
    _check_sections(t,o,energy,b,m,duration,note)
    if review['changed'] or layers:
        first = np.flatnonzero(plan==1)
        main = first[meters[first]==m]
        phase = int(np.bincount(main%m,weights=confidence[main],minlength=m).argmax())
        result.update(beatPositions=plan.tolist(),downbeats=t[first].tolist(),downbeat=phase,
                      beatConfidence=confidence.round(3).tolist())
    review.setdefault('barsAfter',len(_bars(plan,m)))
    review['unnumbered'] = int((plan==0).sum())
    issues.sort(key=lambda v:v['start'])
    return result

