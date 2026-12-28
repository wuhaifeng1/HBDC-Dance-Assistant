"""Repair bounded pulse omissions and short subdivision errors on the actual edit.

The two surrounding stretches must agree in tempo and in bar phase. Keep the
recorded attacks, including real changes of tempo and partial-bar splices.
"""
from pathlib import Path
import numpy as np


def _audio(path):
    import miniaudio
    from audio_engine import _onsets
    sound = miniaudio.decode(Path(path).read_bytes(), output_format=miniaudio.SampleFormat.FLOAT32,
                             nchannels=1, sample_rate=8000)
    mono = np.frombuffer(sound.samples, dtype=np.float32)
    return mono, _onsets(mono)


def _plans(t, pos, conf, m, pulse, duration):
    d = np.diff(t)
    ratio = d / pulse
    normal = abs(ratio - 1) <= .16
    holes = (ratio > 1.76) & (ratio <= 4.16) & (abs(ratio - np.rint(ratio)) < .23)
    fast = (abs(ratio - .5) < .055) | (abs(ratio - 2/3) < .105)
    suspect = np.flatnonzero(holes | fast)
    # A fractional gap is a boundary, never a missing pulse. Nearby short
    # switches of subdivision can be one region with trustworthy ends.
    split = [i for i in range(1, len(suspect)) if suspect[i] - suspect[i-1] > 2*m+1
             or not normal[suspect[i-1]+1:suspect[i]].all()]
    for run in np.split(suspect, split):
        if not len(run):
            continue
        a, b = int(run[0]), int(run[-1])+1
        if a < 3 or len(d)-b < 3 or not (normal[a-3:a].all() and normal[b:b+3].all()):
            continue
        if not pos[a] or not pos[b] or min(conf[a], conf[b]) < .35:
            continue
        left = np.median(d[max(0,a-6):a][normal[max(0,a-6):a]])
        right = np.median(d[b:b+6][normal[b:b+6]])
        if abs(left/right - 1) > .09:
            continue
        base = np.median([left, right, pulse])
        steps = (t[b] - t[a]) / base
        n = round(steps)
        if n < 2 or n > m*12 or abs(steps-n) > .23:
            continue
        if fast[run].any():
            # Reject a confident new pulse train or an extended tempo change.
            interior = slice(a+1,b)
            if fast[run].sum() < 3 or conf[interior].mean() > .63 or not (pos[interior] == 0).any():
                continue
            if ((b-a) > 2*m and normal[a:b].sum() < 2) or n > .20*len(t):
                continue
            if abs(steps/n-1) > .04 or n >= b-a:
                continue
            kind = 'subdivision'
        else:
            if len(run) > m or n-(b-a) > m:
                continue
            kind = 'gap'
        if (pos[a]-1+n) % m + 1 != pos[b]:
            # A short, uncertain fragment between a splice and a hole may
            # have inherited phase from the wrong side. Stop at the splice.
            start = a
            while start > 0 and normal[start-1] and a-start < 2*m:
                start -= 1
            if (not start or normal[start-1] or holes[start-1] or fast[start-1]
                    or conf[start:a+1].max() >= .5 or conf[b] < .7 or kind != 'gap'):
                continue
            n += a-start
            a = start
        if kind == 'gap':
            # Keep timings on both sides of each hole. Do not quantize
            # existing notes when the tempo has small expressive variations.
            count = np.rint(d[a:b]/base).astype(int)
            if count.sum() != n:
                continue
            grid = np.r_[np.concatenate([np.linspace(t[i],t[i+1],k,endpoint=False)
                                         for i,k in enumerate(count,a)]),t[b]]
        else:
            grid = np.linspace(t[a], t[b], n+1)
            for i, target in enumerate(grid):
                j = np.argmin(abs(t[a:b+1]-target)) + a
                if abs(t[j]-target) < min(.05, base*.10):
                    grid[i] = t[j]
        phase = (pos[b]-1+np.arange(-n,1)) % m + 1
        yield a,b,grid.round(3),phase,kind

    # A terminal rolling fill, with no further pulse for several beats,
    # can be tagged at triple speed. Keep only existing on-grid attacks.
    if (duration-t[-1]) < 3*pulse:
        return
    a = len(d)
    while a > 0 and abs(ratio[a-1] - 1/3) < .055:
        a -= 1
    if (3 <= len(d)-a <= 6 and a >= 2*m and normal[a-2*m:a].all() and pos[a]
            and abs((t[a+3]-t[a])/pulse-1) < .07):
        grid = t[a::3]
        phase = (pos[a]-1+np.arange(len(grid))) % m + 1
        yield a,len(t)-1,grid,phase,'ending'


def repair(analysis, path, dance):
    """Return a new analysis mapping. Pure phase changes never trigger repair."""
    import rhythm
    result = dict(analysis)
    if analysis.get('beatEngine','beat-this') != 'beat-this' or analysis.get('beatRepair'):
        return result
    t = np.asarray(analysis.get('beats',[]), float)
    pos = np.asarray(analysis.get('beatPositions',[]),int)
    conf = np.asarray(analysis.get('beatConfidence',[]),float)
    m, bpm = int(analysis.get('meter',0)), analysis.get('bpm',0)
    if (m not in (3,4) or not 40 <= bpm <= 250 or len(t)<12 or len(t)!=len(pos)
            or len(t)!=len(conf) or not np.all(np.diff(t)>0)):
        return result
    plans = list(_plans(t,pos,conf,m,60/bpm,float(analysis.get('duration',t[-1]))))
    if not plans:
        return result
    mono,onsets = _audio(path)
    if not len(mono) or np.max(abs(mono)) < 1e-5:
        return result
    rows = {float(s): (int(p),float(c)) for s,p,c in zip(t,pos,conf)}
    changes = []
    for a,b,grid,phase,kind in plans:
        old = t[a:b+1]
        added = np.setdiff1d(grid,old)
        removed = np.setdiff1d(old,grid)
        if not len(added) and not len(removed):
            continue
        # Independent evidence from the MP3. In faster runs, compare the
        # actual attacks at restored and discarded times. Avoid imposing a
        # slower pulse on a real faster passage simply because it fits.
        def attacks(times):
            ix = np.rint(times[:,None]*100).astype(int)+np.arange(-5,6)
            return onsets[:,ix.clip(0,onsets.shape[1]-1)].max(axis=2).mean(axis=0)
        if kind == 'subdivision':
            if (attacks(grid).mean() < .82*attacks(old).mean()
                    or (len(added) > 3 and attacks(added).mean() < .75*attacks(removed).mean())):
                continue
        if kind == 'gap' and len(added) >= 3 and attacks(added).mean() < .48*attacks(old).mean():
            continue
        # Short rests can still carry a count. Do not generate a sequence
        # through silence or label a predicted pulse as a measured drum hit.
        section = mono[int(t[a]*8000):int(t[b]*8000)]
        if not len(section) or np.max(abs(section)) < 1e-5:
            continue
        for s in removed:
            del rows[float(s)]
        for s,p in zip(grid,phase):
            prev,certainty = rows.get(float(s),(0,0.))
            if prev != p:
                certainty = min(.64, .8 * max(conf[a],conf[b])) if prev else .42
                if attacks(np.array([s]))[0] < .25:
                    certainty = .26
            rows[float(s)] = int(p),float(certainty)
        changes.append(dict(start=float(t[a]),end=float(t[b]),kind=kind,
                            added=added.tolist(),removed=removed.tolist()))
    if not changes:
        return result
    times = np.array(sorted(rows))
    positions = np.array([rows[s][0] for s in times])
    confidence = np.array([rows[s][1] for s in times])
    # Retain the deployed measurements for every unchanged attack. A new
    # normalization over the edited list should not recolor unrelated beats.
    accent,kick,*_ = rhythm.measurements(mono,onsets,times)
    levels = np.where(accent>=.72,'strong',np.where(accent<.43,'light','normal'))
    _,old_idx,new_idx = np.intersect1d(t,times,return_indices=True)
    for name,values in [('accents',accent),('kickStrength',kick),('beatLevels',levels)]:
        if len(analysis.get(name,[])) == len(t):
            values[new_idx] = np.asarray(analysis[name])[old_idx]
    first = np.flatnonzero(positions==1)
    phase = int(np.bincount(first%m,weights=confidence[first],minlength=m).argmax())
    result.update(beats=times.tolist(),beatPositions=positions.tolist(),
                  beatConfidence=confidence.round(3).tolist(),accents=accent.round(3).tolist(),
                  kickStrength=kick.round(3).tolist(),
                  beatLevels=levels.tolist(),
                  downbeat=phase,downbeats=times[first].tolist(),
                  beatRepair=dict(changes=changes,added=sum(len(c['added']) for c in changes),
                                  removed=sum(len(c['removed']) for c in changes)))
    return result
