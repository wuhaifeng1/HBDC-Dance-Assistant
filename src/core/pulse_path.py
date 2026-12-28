"""Select a count for dancing using local timing, acoustic and model evidence.

The neural pulse and the preferred count can coexist. Keep the original
intervals of every alternate reading so it is possible to audit either one.
All decisions use the recording and neighbouring bars, never track identity.
"""
import base64
import numpy as np

FPS = 200


def _sample(x, times, radius=9):
    centers = np.rint(np.asarray(times)*FPS).astype(int)
    return x[(centers[:,None]+np.arange(-radius,radius+1)).clip(0,len(x)-1)]


def _regular(d, period, tolerance=.12):
    return len(d) and np.all(np.abs(d/period-1) < tolerance)


def _regions(t, m):
    """Find a change of level bounded by agreeing local tempo estimates.

    A single short interval or a gradual accelerando doesn't start a region.
    Use the surrounding bars instead of a whole-track BPM or duration cap.
    """
    d = np.diff(t)
    k = max(m, 4)
    if len(d) < 4*k:
        return
    steps = np.lib.stride_tricks.sliding_window_view(d,k)
    base = np.median(steps,axis=1)
    valid = (np.abs(steps/base[:,None]-1)<.12).all(axis=1)
    ratio = base[k:]/base[:-k]
    candidates = np.flatnonzero(valid[k:] & valid[:-k] &
                                 ((abs(ratio-.5)<.055)|(abs(ratio-2)<.20))) + k
    last = -1
    for a in candidates:
        if a < last:
            continue
        local = float(base[a])
        b = a+k
        while b < len(d) and abs(d[b]/local-1)<.135:
            b += 1
        if b-a < 2*m or b+k>len(d) or not valid[b]:
            continue
        ref = (base[a-k]+base[b])/2
        if abs(base[a-k]/base[b]-1)>.075:
            continue
        # Check both entry and exit. A genuine new tempo continuing to
        # the end has no bracket and is deliberately kept as performed.
        factor = 2 if local>ref else .5
        if abs((t[b]-t[a])/((b-a)*ref*factor)-1)>.065:
            continue
        yield int(a),int(b),factor
        last = b+1


def _period_score(onset, lo, hi, period):
    """Local normalized onset correlation, permitting small timing jitter."""
    y=onset[round(lo*FPS):round(hi*FPS)]
    y=y-y.mean()
    if len(y)<8 or y.std()<1e-5:
        return 0.
    best=0.
    for lag in range(max(2,round(period*FPS)-3),round(period*FPS)+4):
        if len(y)<lag*2:
            continue
        u,v=y[lag:],y[:-lag]
        best=max(best,float(np.dot(u,v)/np.sqrt((np.dot(u,u)+1e-9)*(np.dot(v,v)+1e-9))))
    return best


def _alternative(t, p, cf, m, lo, hi, factor, onset, energy, beat, down):
    """Compare the as-played grid with the count implied by adjacent bars.

    Count subdivisions only where each new pulse has a real attack.
    When counting every other beat compare both parities. Never discard a
    strong downbeat or a supported phase in favour of merely smoother motion.
    """
    x=t[lo:hi+1]
    n=(hi-lo)*factor
    if n!=int(n) or not p[lo] or not p[hi] or min(cf[lo],cf[hi])<.38:
        return
    if (p[lo]-1+int(n))%m+1 != p[hi]:
        return
    for sl in (slice(lo-m,lo+1),slice(hi,hi+m+1)):
        if not p[sl].all() or not np.all(p[sl][1:]==1+p[sl][:-1]%m):
            return
    raw=(x[-1]-x[0])/(len(x)-1)
    chosen=raw/factor
    # Distinguish an actual supported alternative from a coincidental
    # integer duration. Local autocorrelation alone accepts many harmonics.
    regularity=_period_score(onset,x[0],x[-1],chosen)
    primary=_period_score(onset,x[0],x[-1],raw)
    if regularity<.16 or regularity<primary*.55:
        return
    if factor==2:
        mid=(x[:-1]+x[1:])/2
        band=_sample(onset,mid,min(10,round(chosen*FPS*.14)))
        strength=band.max(axis=1)
        support=np.median(_sample(energy,mid),axis=1)
        original=_sample(onset,x).max(axis=1)
        shifts=(band.argmax(axis=1)-band.shape[1]//2)/FPS
        if (strength.min()<.32 or np.median(strength)<.45*np.median(original)
                or support.min()<.075 or regularity<.38
                or np.mean(abs(shifts)<.035)<.8):
            return
        # Prefer precise measured times only with a distinct attack. Limit
        # displacement so an off-beat accent cannot capture this count.
        mid=mid+np.where((abs(shifts)<=.030)&(np.ptp(band,axis=1)>.13),shifts,0.)
        grid=np.sort(np.r_[x,mid.round(3)])
        potential_first=down[lo:hi+1] > 1.0
        slots=(p[lo]-1+2*np.arange(len(x)))%m+1
        if np.any(potential_first & (slots!=1)):
            return
    else:
        even=beat[lo:hi+1:2]
        odd=beat[lo+1:hi:2]
        main=down[lo:hi+1:2]
        rival=down[lo+1:hi:2]
        # If odd pulses win, the faster segment is out of phase with
        # both neighbours. Keep it rather than cutting across its accents.
        if (np.mean(even>0)<.85 or np.mean(even)-np.mean(odd)<1.
                or np.any(rival>1) or np.mean(main>0)<.18
                or np.median(_sample(onset,x[::2]).max(1))<.36):
            return
        grid=x[::2]
    if not _regular(np.diff(grid),chosen,.17):
        return
    # Preserve the musical interpretation if it already joins both bars
    # continuously. This is significant for real exact 2:1 tempo changes.
    orig=p[lo:hi+1]
    if orig.all() and np.all(orig[1:]==orig[:-1]%m+1):
        return
    return grid,round(regularity,3)


def _bar_candidates(a, t, p, cf, m, down, onset, energy):
    """Recover an irregular, undercounted bar between two measured heads.

    Look back into all 50 Hz frames: the initial peak suppression may
    have kept a louder syncopation in place of a low-scoring regular beat.
    A real shorter bar with regular inner spacing must never be stretched.
    """
    heads=np.flatnonzero((p==1)&(down>1.8)&(cf>.42))
    scores=None
    for first,last in zip(heads,heads[1:]):
        if last-first!=m-1 or not (p[first+1:last]==0).any():
            continue
        ref=(t[last]-t[first])/m
        if not .23<ref<1.3:
            continue
        pre=np.diff(t[max(0,first-m):first+1])
        post=np.diff(t[last:last+m+1])
        if not any(len(d)==m and _regular(d,ref,.11) for d in (pre,post)):
            continue
        old=np.diff(t[first:last+1])
        if np.ptp(old)<.23*ref or np.max(old)>1.74*ref:
            continue
        if scores is None:
            scores=np.frombuffer(base64.b64decode(a['pulseEvidence']['scores']),
                                 dtype='<i2').reshape(2,-1)/100.
        grid=np.linspace(t[first],t[last],m+1)
        interior=grid[1:-1]
        cells=(np.rint(interior*50).astype(int)[:,None]+np.arange(-2,3)).clip(0,scores.shape[1]-1)
        values=scores[0,cells]
        peaks=values.max(1)
        attacks=_sample(onset,interior,7).max(1)
        if (peaks.min() < -3.4 or (peaks>.25).sum()<m-2
                or np.any(scores[1,cells].max(1)>.6)
                or np.median(attacks)<.5 or attacks.min()<.33
                or np.median(_sample(energy,interior,7),axis=1).min()<.065
                or np.any((cf[first+1:last]>.75)&(p[first+1:last]>0))):
            continue
        # Keep existing times within the capture radius. For an additional
        # beat, choose the local maximum supported by the original recording.
        existing=t[first+1:last]
        for k,v in enumerate(interior):
            nearest=existing[np.argmin(abs(existing-v))]
            if abs(nearest-v)<min(.045,.12*ref):
                interior[k]=nearest
            else:
                frames=cells[k]/50
                merit=values[k] + _sample(onset,frames,5).max(1) - abs(frames-v)/.022
                interior[k]=frames[merit.argmax()]
        if _regular(np.diff(grid),ref,.16):
            yield int(first),int(last),grid.round(3),round(float(np.median(attacks)),3)


def _interleaved(t, p, m, onset, energy, beat, down):
    """Resolve brief subdivisions and decelerating endings against nearby beats.

    Judge the two interleaved pulse trains separately. Timing alone also
    matches genuine accelerations, so require distinct acoustic evidence.
    """
    dt = np.diff(t)
    for i in np.flatnonzero((dt[1:] < .63*dt[:-1]) & (dt[1:] > .38*dt[:-1]))+1:
        if i<m or not p[i]:
            continue
        previous = dt[i-m:i]
        base = np.median(previous)
        if not _regular(previous,base,.15):
            continue
        j = i
        period = base
        while j+1<len(dt):
            pair = dt[j:j+2]
            if (abs(pair.sum()/period-1)>.13 or abs(pair[0]/pair.sum()-.5)>.065):
                break
            period = pair.sum()
            j += 2
        if j-i<4:
            continue
        tail = len(dt)-j < m
        if tail:
            if j-i < 2*m or (j<len(dt) and dt[j] < .8*period):
                continue
        elif j-i>=2*m or not _regular(dt[j:j+m],base,.15):
            continue
        main = np.arange(i,j+1,2)
        extra = np.arange(i+1,j,2)
        if (np.min(beat[main])<0 or np.max(down[extra])>-.5
                or np.max(down[main])<1.5 or np.any(_sample(energy,t[main]).max(1)<.08)):
            continue
        attack = _sample(onset,t[i:j+1]).max(1)
        ratio = np.median(attack[1::2])/(np.median(attack[::2])+1e-6)
        if tail:
            if (ratio>.72 or np.mean(beat[main])-np.mean(beat[extra])<1.5
                    or np.count_nonzero(down[main]>1.)<2):
                continue
        else:
            # A short fill should land on the main pulse on both sides.
            # A continuous, supported fast count is an actual tempo change.
            if (ratio>.77 or min(down[i-1],down[j+1])<.8
                    or np.max(down[extra])>-2. or not (p[i:j+1]==0).any()):
                continue
        yield int(i),int(j),t[main],round(float(1-ratio),3)


def select(a, model, onset, energy, note):
    """Resolve local pulse level independently of short-gap correction."""
    if (model is None or a.get('beatEngine')!='beat-this' or a.get('beatWarning')
            or not (a.get('pulseEvidence') or {}).get('frames')):
        return a
    beat,down,_=model
    t=np.asarray(a['beats'],float)
    p=np.asarray(a['beatPositions'],int)
    cf=np.asarray(a['beatConfidence'],float)
    m=int(a['meter'])
    choices=[]
    ambiguous=[]
    for lo,hi,factor in _regions(t,m):
        candidate=_alternative(t,p,cf,m,lo,hi,factor,onset,energy,beat,down)
        if candidate is None:
            ambiguous.append((lo,hi))
            continue
        grid,score=candidate
        choices.append((lo,hi,grid,score,factor))
    for lo,hi,grid,score in _bar_candidates(a,t,p,cf,m,down,onset,energy):
        if not any(lo<end and hi>start for start,end,*_ in choices):
            choices.append((lo,hi,grid,score,1))
    for lo,hi,grid,score in _interleaved(t,p,m,onset,energy,beat,down):
        if not any(lo<end and hi>start for start,end,*_ in choices):
            choices.append((lo,hi,grid,score,.5))
    for lo,hi in ambiguous:
        if not any(lo<=end and hi>=start for start,end,*_ in choices):
            note('phaseAmbiguity',t[lo],t[hi],'局部计数有两种速度，前后拍位或起音证据不足，保留原拍点。')
    rows=[]
    layers=[]
    start=0
    for lo,hi,grid,score,factor in sorted(choices,key=lambda row:row[0]):
        if lo<start-1:
            continue
        rows.extend(zip(t[start:lo],p[start:lo],cf[start:lo]))
        slots=(p[lo]-1+np.arange(len(grid)))%m+1
        skip=int(lo<start)
        # Confidence in a pulse rate is not confidence in a bar position.
        # Keep support from matching observed labels only. New positions
        # receive their evidence from the subsequent bar decoder.
        source=np.searchsorted(t,grid).clip(lo,hi)
        agree=(abs(t[source]-grid)<.001)&(slots==p[source])
        support=np.where(agree,cf[source],0.)
        rows.extend(zip(grid[skip:],slots[skip:],support[skip:]))
        start=hi+1
        layers.append(dict(start=float(t[lo]),end=float(t[hi]),factor=factor,
                           kind='bar' if factor==1 else 'tempo',
                           original=t[lo:hi+1].tolist(),positions=p[lo:hi+1].tolist(),
                           support=score,intervals=len(grid)-1))
        text={.5:'按每两拍数一次',2:'按原声中间起音加密计数',1:'按两侧首拍和原声起音重新衔接过渡小节'}[factor]
        note('corrected',t[lo],t[hi],f'{text}，保留原始节奏记录。')
    if not layers:
        return a
    rows.extend(zip(t[start:],p[start:],cf[start:]))
    times,positions,certainty=map(np.asarray,zip(*rows))
    if not np.all(np.diff(times)>0):
        raise ValueError('局部节拍时间顺序异常')
    return dict(a,beats=times.round(3).tolist(),beatPositions=positions.astype(int).tolist(),
                beatConfidence=certainty.tolist(),countLayers=layers)


def links(t, energy, fallback):
    """Only span continuous musical time. A real rest must stay dark.

    Reference both sides independently to handle gradual and abrupt tempo
    changes. The UI receives one decision per interval and no synthetic time.
    """
    n=len(t)
    if n<2:
        return np.zeros(n,bool)
    d=np.diff(t)
    width=4
    windows=np.lib.stride_tricks.sliding_window_view(
        np.pad(d,width,constant_values=np.nan),2*width+1)
    # Include a fallback only when one side is empty at a track boundary.
    left=windows[:,:width].copy()
    right=windows[:,width+1:].copy()
    left[0,-1]=right[-1,0]=fallback
    before=np.nanmedian(left,axis=1)
    after=np.nanmedian(right,axis=1)
    short=np.minimum(before,after)
    long=np.maximum(before,after)
    connected=(d<=1.53*short) | ((d<=1.24*long)&(d>=.78*long))
    # Allow expressive timing around a transition if a clear attack
    # remains throughout. Never coast through an isolated doubled gap.
    for j in np.flatnonzero(d>1.32*np.minimum(short,fallback)):
        center=energy[round((t[j]+.17*d[j])*FPS):round((t[j+1]-.17*d[j])*FPS)]
        if not len(center) or np.mean(center<.026)>.66:
            connected[j]=False
        elif d[j]<1.68*short[j] and np.median(center)>.12:
            connected[j]=True
    connected[d>2.0]=False
    return np.r_[connected,False]
