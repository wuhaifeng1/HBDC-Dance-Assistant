"""Transfer word onsets only between independently timed, acoustically
matching phrases in the *same* recording. No external text or beat grid.
"""
from collections import defaultdict
from statistics import median
import copy
import numpy as np


def _runs(rows):
    groups = defaultdict(list)
    for i, row in enumerate(rows):
        words = row['words']
        if not 5 <= len(words) <= 26 or row.get('echo'):
            continue
        key = tuple(''.join(c for c in w['text'].casefold() if c.isalnum()) for w in words)
        if not all(key) or len(set(key)) < 4:
            continue
        times = np.array([float(w['start']) for w in words])
        if (not np.all(np.isfinite(times)) or min(np.diff(times)) < .06
                or times[-1]-times[0] > 11 or times[-1] >= row['end']):
            continue
        groups[key].append((i, times))
    for group in groups.values():
        if not 2 <= len(group) <= 10:
            continue
        for i, src in group:
            for j, dst in group:
                # A wider first-to-last span is not a correction by itself.
                if i == j or abs(dst[0]-src[0]) < 5:
                    continue
                delta = dst-src
                stretch = delta[-1]-delta[0]
                if not .50 <= stretch <= 4.25:
                    continue
                for head in (True, False):
                    # Three or more undisturbed anchors at the opposite edge.
                    anchors = delta[-3:] if head else delta[:3]
                    lag = median(anchors)
                    weak_anchors = np.ptp(anchors) > .24
                    if weak_anchors and not (head and np.ptp(anchors[-2:]) <= .16
                                             and np.ptp(anchors) <= .65):
                        continue
                    if head:
                        if lag-delta[0] < .48 or max(np.diff(src[:4])) > .80:
                            continue
                    else:
                        # A delayed last syllable consumes its own sustained note.
                        hold = rows[i]['end']-src[-1]
                        if hold < .72 or rows[j]['end']-dst[-1] > .52:
                            continue
                        if abs(rows[j]['end']-rows[i]['end']-lag) > .4:
                            continue
                    yield i, j, src, dst, lag, head, weak_anchors


def _spectrum(x, start, n):
    # Short, centred stereo windows, 10 ms hop. Remove sustained backing.
    pos = round(start*16000)
    end = pos+(n-1)*160+1024
    if pos < 0 or end > len(x):
        return
    part = x[pos:end]
    if not np.isfinite(part).all() or part.std() < .003:
        return
    win = np.hanning(1024).astype('f')
    def energy(signal):
        frames = np.lib.stride_tricks.sliding_window_view(signal, 1024)[::160]
        return np.abs(np.fft.rfft(frames*win)[:,12:244]).astype('f')
    a = energy((part[:,0]+part[:,1])*.5)
    b = energy((part[:,0]-part[:,1])*.5)
    z = np.log1p(12*a*a/(a+2*b+.2))
    # Subtract the local average to downweight common pads and repeating tones.
    sums = np.pad(z, ((60,60),(0,0)), mode='edge').cumsum(axis=0,dtype='d')
    z -= (sums[120:]-sums[:-120])/120
    np.maximum(z, 0, out=z)
    z /= np.maximum(.1, np.sqrt((z*z).sum(axis=1,keepdims=True)))
    return z


def _align(x, src, lag):
    n = round((src[-1]-src[0]+.46)*100)
    if n < 135:
        return
    radius = 34
    a = _spectrum(x, src[0]-.13, n)
    b = _spectrum(x, src[0]-.13+lag-radius*.01, n+2*radius)
    if a is None or b is None:
        return
    # Check three independent parts, not just the loudest onset.
    offsets = np.lib.stride_tricks.sliding_window_view(b,n,axis=0)
    scores = np.einsum('tf,kft->kt', a, offsets, optimize=False)
    means = scores.mean(axis=1)
    k = int(means.argmax())
    contrast = means[k]-np.median(means)
    if (k < 3 or k > 2*radius-3 or means[k] < .48 or contrast < .125
            or means[k]-means[np.abs(np.arange(len(means))-k)>10].max() < .055):
        return
    for part in np.array_split(scores,3,axis=1):
        local = part.mean(axis=1)
        if (local[k] < .41 or local[k]-np.median(local) < .07
                or abs(int(local.argmax())-k) > 3):
            return
    return lag+(k-radius)*.01, float(means[k])


def _proposal(x, candidate):
    i,j,src,dst,lag,head,weak_anchors = candidate
    result = _align(x, src, lag)
    if result is None:
        return
    offset, confidence = result
    shift = src+offset-dst
    signed = shift if head else -shift[::-1]
    anchors = 2 if weak_anchors else 3
    if (not .46 <= signed[0] <= 4.25 or max(abs(signed[-anchors:])) > .22
            or min(signed) < -.25 or (weak_anchors and confidence < .72)):
        return
    # Stop at the first consistent word. Do not smooth intermediate pauses.
    count = next((k for k,d in enumerate(signed) if d < .17),len(signed))
    # If the display would flash for less than a syllable, include the
    # adjacent, slightly displaced onset in the same verified transfer.
    if count < len(src)-anchors and signed[count] > .065:
        count += 1
    if (count > len(src)-anchors or max(abs(signed[count:])) > .28
            or max(np.diff(signed[:count+1])) > (.30 if confidence >= .75 else .17)):
        return
    ids = list(range(count)) if head else list(range(len(src)-count,len(src)))
    revised = dst.copy()
    revised[ids] = np.round(src[ids]+offset,3)
    if min(np.diff(revised)) < .075 and count == len(src)-anchors and signed[count] > .06:
        k = count if head else len(src)-count-1
        ids = sorted([*ids,k])
        revised[k] = round(src[k]+offset,3)
    if min(np.diff(revised)) < .075:
        return
    return confidence, i, revised, ids


def repair(rows, audio_path, cancel=None):
    """Return (rows, timing records, changed word count). Never edit input."""
    if not rows or any(r.get('echo') for r in rows):
        return rows, [], 0
    if any(a['end'] > b['start']+.0001 for a,b in zip(rows,rows[1:])):
        return rows, [], 0
    jobs = list(_runs(rows))
    if not jobs:
        return rows, [], 0
    if cancel:
        cancel()
    from ctc_clock import samples
    try:
        audio = samples(audio_path, stereo=True)
    except (OSError, ValueError, RuntimeError):
        return rows, [], 0
    votes = defaultdict(list)
    for candidate in jobs[:48]:
        if cancel:
            cancel()
        p = _proposal(audio,candidate)
        if p:
            votes[candidate[1]].append(p)
    out, changes, count = list(rows), [], 0
    for j, options in sorted(votes.items()):
        options = [p for p in options if p[1] not in votes]
        if not options:
            continue
        quality, donor, times, ids = max(options,key=lambda p:p[0])
        # Conflicting templates are evidence for another take, not a vote.
        if any(max(abs(t-times)) > .19 for _,_,t,_ in options):
            continue
        row = copy.deepcopy(rows[j])
        old = [row['words'][k]['start'] for k in ids]
        if times[-1] > row['end']-.07 or times[0] < row['start']-.001:
            continue
        for k in ids:
            row['words'][k]['start'] = float(times[k])
        for k,w in enumerate(row['words']):
            if 'end' in w:
                w['end'] = float(times[k+1]) if k+1<len(times) else row['end']
        row['start'] = row['words'][0]['start']
        out[j] = row
        count += len(ids)
        changes.append(dict(kind='复唱声谱校时',start=min(old[0],float(times[ids[0]])),
                            end=max(old[-1],float(times[ids[-1]])),words=len(ids),
                            reference=rows[donor]['start'], similarity=round(quality,3)))
    return out, changes, count
