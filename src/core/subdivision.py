"""Remove only a weak, duplicated subdivision corroborated by the original
beat model AND the independent 5 ms spectral pass in full_rhythm.verify.
No decoding, model inference or persistence here. All clocks in seconds.
"""
import numpy as np
import base64
from audio_engine import _gaussian

_COLUMNS = ('beats','beatPositions','beatLevels','beatConfidence','kickStrength','accents')


def _assemble(a, rows, edits):
    """Update all pulse-indexed fields in one transaction; retain original measurements."""
    out = dict(a)
    for name, col in zip(_COLUMNS, zip(*rows)):
        out[name] = list(col)
    if len(out['beats']) != len(set(out['beats'])) or not (np.diff(out['beats']) > 0).all():
        return a, []
    starts = np.flatnonzero(np.asarray(out['beatPositions']) == 1)
    weights = np.asarray(out['beatConfidence'])[starts]
    out['downbeats'] = np.asarray(out['beats'])[starts].tolist()
    m = int(a['meter'])
    out['downbeat'] = int(np.bincount(starts % m, weights=weights, minlength=m).argmax())
    history = a.get('beatRepair') or {}
    out['beatRepair'] = dict(history, changes=list(history.get('changes', []))+edits,
                             removed=history.get('removed', 0)+sum(len(q['removed']) for q in edits),
                             added=history.get('added', 0)+sum(len(q['added']) for q in edits))
    return out, edits


def review_grid(a, o, low, energy, model, fps, note):
    """Restrict pulse edits to a locally stable grid bounded by independent evidence.
    Never derive a pulse solely from its expected position or extrapolate a silent ending.
    """
    if (model is None or fps != 200 or a.get('beatWarning') or a.get('beatEngine')!='beat-this'
            or not (a.get('pulseEvidence') or {}).get('frames') or not 40 <= a['bpm'] <= 220):
        return a, []
    t = np.asarray(a['beats'],float)
    p = np.asarray(a['beatPositions'],int)
    conf = np.asarray(a['beatConfidence'])
    m = int(a['meter'])
    n = len(t)
    b = 60/a['bpm']
    if n < 2*m+2 or m not in (3,4):
        return a, []
    beat, down, off = model
    d = np.diff(t)
    steady = (abs(d/b-1)<.105)&(p[:-1]>0)&(p[1:]==p[:-1]%m+1)
    halves = (d/b>.39)&(d/b<.615)
    doubles = abs(d/b-2)<.11
    if not (halves.any() or doubles.any()):
        return a, []
    moved = {}
    insert = {}
    skip = set()
    edits = []
    def support(x,u,lo=-9,hi=10):
        j = round(u*fps)
        return float(x[max(0,j+lo):min(len(x),j+hi+1)].max(initial=0))
    def stable(i):
        return (i>=2*m and steady[i-2*m:i].all() and abs(np.median(d[i-2*m:i])/b-1)<.024
                and abs(np.median(d[i-m:i])/b-1)<.032)
    def protected(i,j):
        return (any(t[i]-.25*b < u < t[j]+.25*b for u in off)
                or any(q['start']<=t[j] and q['end']>=t[i] for q in (a.get('beatRepair') or {}).get('changes',[])))
    raw = None
    for idx in np.flatnonzero(doubles):
        i = int(idx)
        j = i+1
        if not stable(i) or not p[j] or protected(i,j):
            continue
        expected = (t[i]+t[j])*.5
        if abs(d[i]/np.median(d[i-2*m:i])-2)>.085:
            continue
        # A gap in the middle needs matching numbering on both sides. For a
        # short fading tail, only weak labels before the next bar may change.
        tail = (n-j <= m-p[i]-1 and p[j]==p[i]+1 and steady[j:].all()
                and conf[j:].max()<.60 and down[j:].max()<.5 and beat[j:].min()>=.5
                and conf[i]>=.65 and down[i-p[i]+1]>=2)
        anchored = j+2*m<n and p[j]==(p[i]+1)%m+1 and steady[j:j+2*m].all()
        if not (tail or anchored):
            continue
        if raw is None:
            raw = np.frombuffer(base64.b64decode(a['pulseEvidence']['scores'],validate=True),
                                dtype='<i2').reshape(2,-1)
        center = round(expected*50)
        k = center-2+int(np.argmax(raw[0,center-2:center+3]))
        point = k/50
        k0 = round(point*fps)
        profile = o[k0-16:k0+17]
        if len(profile)!=33:
            continue
        attack = float(profile.max())
        prominence = attack-max(float(profile[:5].min()),float(profile[-5:].min()))
        slot = int(p[i]%m+1)
        down_score = int(raw[1,k-2:k+3].max())/100
        confirmed = (raw[0,k]>=150 and min(beat[i],beat[j])>=1 and abs(point-expected)<=min(.04,.08*b)
                     and abs(int(profile.argmax())-16)<=8 and attack>=.38 and prominence>=.19
                     and (down_score>=1 if slot==1 else down_score<-.5)
                     and min(support(o,t[i]),support(o,t[j]))>.27)
        if not confirmed:
            note('missingPulse',t[i],t[j],'间隔近两拍，中点 %.3f 秒的原声或节拍证据不足，保留停顿。'%expected)
            continue
        # Newly inferred levels are conservative. Do not recolour other lights.
        kick = round(min(1.,support(low,point,-6,14)),3)
        accent = round(min(.7,.38*attack+.30*kick),3)
        insert[i] = (point,slot,'normal' if accent>=.43 else 'light',.5,kick,accent)
        if tail:
            for h in range(j,n):
                moved[h] = int(p[h]+1)
        edits.append(dict(kind='singleGap',start=float(t[i]),end=float(t[-1] if tail else t[j]),
                          added=[point],removed=[],detail='间隔约两拍，模型与频谱独立确认 %.3f 秒的起音，补一拍。'%point))

    # A single complete extra bar of weak interleaved pulses. The left and
    # right labels must agree after decimation, including the final downbeat.
    starts = np.flatnonzero(halves & ~np.r_[False,halves[:-1]])
    for start in starts:
        i = int(start)
        j = i+1
        while j<n-1 and halves[j]:
            j += 1
        if j-i<2*m:
            continue
        def uncertain():
            note('fastRun',t[i],t[j],'连续 %d 个接近半拍的间隔，可能为细分或真实加速。'%(j-i))
        if (j-i!=2*m or not stable(i) or p[i]!=1 or p[j]!=1 or protected(i,j)
                or not (p[i:j+1]==np.arange(2*m+1)%m+1).all()
                or not (np.abs(np.diff(t[i:j+1:2])/b-1)<.135).all()
                or (j+1<n and (p[j+1]!=2 or not .82<d[j]/b<1.3))
                or (j+1<n and n-j>m and not steady[j:j+m].all())
                or any(i-1<=h<=j for h in insert)):
            uncertain()
            continue
        odd = np.arange(i+1,j,2)
        even = np.arange(i,j+1,2)
        odd_flux = np.array([support(o,t[h]) for h in odd])
        even_flux = np.array([support(o,t[h]) for h in even])
        odd_bass = np.array([support(low,t[h],-6,14) for h in odd])
        even_bass = np.array([support(low,t[h],-6,14) for h in even])
        if (any(a['beatLevels'][h]!='light' for h in odd) or beat[odd].max()>=1.3
                or np.median(beat[odd])>.5 or down[odd].max()>-2
                or down[i]<2 or down[even[1:-1]].max()>=1.5
                or odd_flux.max()>=.54 or odd_bass.max()>.35
                or (even_flux>.78).sum()<3 or (even_bass>.5).sum()<2
                or np.median(odd_flux)>.38*np.median(even_flux)
                or np.count_nonzero(beat[even]>=1)<3):
            uncertain()
            continue
        skip.update(map(int,odd))
        for k,h in enumerate(even[1:-1],2):
            moved[int(h)]=k
        edits.append(dict(kind='doubleCount',start=float(t[i]),end=float(t[j]),
                          added=[],removed=t[odd].tolist(),
                          detail='前后拍序吻合，原节奏位置有连续强音，间插的 %d 个轻灯缺少相应起音，恢复一小节计数。'%len(odd)))
    if not edits:
        return a, []
    rows = []
    for i,row in enumerate(zip(*(a[k] for k in _COLUMNS))):
        if i in skip:
            continue
        if i in moved:
            row = (row[0],moved[i],row[2],min(row[3],.62),*row[4:])
        rows.append(row)
        if i in insert:
            rows.append(insert[i])
    return _assemble(a,rows,edits)


def _attacks(t, onset, low, energy, fps):
    """Per-beat prominence, bass attack, energy rise and signed peak offset."""
    centers = np.rint(t * fps).astype(int)[:, None]

    def sample(values, lo, hi):
        return values[(centers + np.arange(lo, hi + 1)).clip(0, len(values)-1)]

    y = sample(onset, -12, 12)
    floor = np.maximum(y[:, :8].min(1), y[:, -8:].min(1))
    prominence = (y.max(1) - floor).clip(0)
    bass = sample(low, -10, 14).max(1)
    rise = np.zeros_like(energy)
    rise[8:-8] = (energy[16:] - energy[:-16]).clip(0)
    gain = sample(_gaussian(rise, 3.4), -8, 12).max(1)
    power = sum(w*x/(np.quantile(x, .93)+1e-6)
                for x, w in ((prominence, .50), (bass, .25), (gain, .25)))
    offset = (y.argmax(1) - 12 + centers[:, 0])/fps - t
    return power, prominence, offset


def prune(a, onset, low, energy, model, fps):
    """Return (analysis, explanations). Never edit an input in place.

    Called on validated arrays before bar-level corrections. A full frame
    source is mandatory so the caller can resample all model evidence on the
    final grid. A repeated downbeat can be a real bar reset. Leave it alone.
    """
    if (fps != 200 or model is None or a.get('beatEngine') != 'beat-this'
            or a.get('beatWarning') or not (a.get('pulseEvidence') or {}).get('frames')):
        return a, []
    m = int(a['meter'])
    t = np.asarray(a['beats'], float)
    p = np.asarray(a['beatPositions'], int)
    n = len(t)
    if m not in (3, 4) or n < 2*m+3 or not 40 <= a['bpm'] <= 220:
        return a, []
    candidates = np.flatnonzero((p[1:] > 1) & (p[1:] == p[:-1])) + 1
    if not len(candidates):
        return a, []
    beat, down, off_grid = model
    if (len(beat) != n or len(down) != n
            or not all(np.isfinite(x).all() for x in (onset, low, energy, beat, down))
            or len(onset) != len(low) or len(onset) != len(energy)
            or abs(len(onset)/fps - a['duration']) > .11):
        return a, []
    period = 60/a['bpm']
    intervals = np.diff(t)
    normal = (p[:-1] > 0) & (p[1:] == 1+p[:-1] % m) & (abs(intervals/period-1) < .105)
    acoustic = None
    removed = set()
    changes = []
    for idx in candidates:
        i = int(idx)
        left, right = i-1-2*m, i+1+2*m
        if (left < 0 or i+1 >= n or p[i+1] != 1+p[i-1] % m
                or not normal[left:i-1].all()):
            continue
        # The only exception to having two intact bars on both sides is a
        # final, independently supported downbeat after the last pulse.
        terminal = i+1 == n-1 and p[i+1] == 1 and down[i+1] > 1
        if not terminal and (right >= n or not normal[i+1:right].all()):
            continue
        pre = intervals[left:i-1]
        post = intervals[i+1:right]
        ref = float(np.median(np.r_[pre, post]))
        first, second = intervals[i-1:i+1] / ref
        # Reject accelerations, ritardandi and changes of subdivision.
        if (abs(ref/period-1) > .021 or abs(np.median(pre[-m:])/ref-1) > .025
                or (not terminal and abs(np.median(post[:m])/ref-1) > .025)
                or not (.41 <= first <= .59 and .41 <= second <= .59)
                or abs(first+second-1) >= .045):
            continue
        if (a['beatLevels'][i] != 'light' or a['beatConfidence'][i] >= .65
                or a['accents'][i] >= .40 or a['kickStrength'][i] >= .35
                or beat[i] >= 0 or down[i] >= -2 or min(beat[i-1], beat[i+1]) < 1
                or any(t[i-1]-period <= u <= t[i+1]+period for u in off_grid)):
            continue
        if acoustic is None:
            acoustic = _attacks(t, onset, low, energy, fps)
        power, prominence, offset = acoustic
        sides = [i-1, i+1]
        weak_side = min(power[sides])
        if (max(abs(offset[sides])) > .045 or min(prominence[sides]) < .49
                or weak_side <= .30 or power[i] >= min(.18, .45*weak_side)):
            continue
        removed.add(i)
        changes.append(dict(kind='subdivision', start=float(t[i-1]), end=float(t[i+1]),
                            added=[], removed=[float(t[i])],
                            detail='第 %d 拍重复，%.3f 秒处为弱细分。两侧起音及节拍模型一致，'
                                   '保留相邻两拍原时刻，合并后拍距 %.3f 秒。'
                                   % (p[i], t[i], t[i+1]-t[i-1])))
    if not removed:
        return a, []
    result = dict(a)
    for key in ('beats', 'beatPositions', 'beatLevels', 'beatConfidence', 'kickStrength', 'accents'):
        result[key] = [x for j, x in enumerate(a[key]) if j not in removed]
    starts = np.flatnonzero(np.asarray(result['beatPositions']) == 1)
    weights = np.asarray(result['beatConfidence'])[starts]
    result['downbeats'] = np.asarray(result['beats'])[starts].tolist()
    result['downbeat'] = int(np.bincount(starts % m, weights=weights, minlength=m).argmax())
    history = a.get('beatRepair') or {}
    result['beatRepair'] = dict(history, changes=list(history.get('changes', []))+changes,
                                removed=history.get('removed', 0)+len(changes),
                                added=history.get('added', 0))
    return result, changes
