"""Acoustic accents on a finished beat grid. No tempo or bar inference.

Use onset-centred band energies (Essentia SingleBeatLoudness) and positive
spectral flux with a local frequency maximum (librosa onset_strength).
The windows, pooling, mix and three display grades are local design choices.
https://essentia.upf.edu/reference/std_SingleBeatLoudness.html
https://librosa.org/doc/latest/_modules/librosa/onset.html
"""
import numpy as np

VERSION = 'accent-v2'
RATE = 8000
_HOP = 32       # 4 ms
_SIZE = 384     # 48 ms, centred
_BANDS = (1, 8, 24, 80)  # ~21, 167, 500, 1667 Hz, ending at Nyquist


def _bands(mag):
    return np.sqrt(np.add.reduceat(mag*mag, _BANDS, axis=-1))


def _observations(mono, t):
    """Return transient, bass impact and nearby level per detected beat.

    Search a flat-topped neighbourhood. A small beat-time error may change
    which frame wins but should not change whether a drum hit is measured.
    A neighbour limits both the search and the contribution of offbeats.
    """
    x = np.pad(mono, _SIZE//2 + 40*_HOP)
    frames = np.lib.stride_tricks.sliding_window_view(x, _SIZE)
    win = np.hanning(_SIZE).astype('f')
    # Local maxima are evaluated every 4 ms. Use 60 ms of lead-in and
    # 28 ms after each candidate, with an extra frame for smoothing.
    hops = np.arange(-40, 33)
    distances = np.abs(np.arange(-24, 25)*_HOP/RATE)
    separation = np.minimum(np.diff(t, prepend=-1.), np.diff(t, append=t[-1]+1.))
    limit = np.clip(separation*.30, .012, .096)
    fade = np.clip((distances[None,:]/limit[:,None]-.42)/.58, 0., 1.)
    support = 1-fade*fade*(3-2*fade)
    observations = []
    for start in range(0,len(t),48):
        centres = np.rint(t[start:start+48]*RATE).astype(int).clip(0,len(mono))
        ix = centres[:,None]+(hops[None,:]+40)*_HOP
        mag = np.abs(np.fft.rfft(frames[ix]*win,axis=-1)).astype('f')
        mag[...,0] = 0.
        bands = _bands(mag)
        pre = (bands[:,:51]+bands[:,4:55]+bands[:,8:59])/3
        post = (bands[:,15:66]+bands[:,18:69]+bands[:,22:73])/3
        rise = np.maximum(0.,post-pre)
        prev = mag[:,9:60]
        # Suppress small pitch fluctuations, retaining low-band attacks.
        ref = prev.copy()
        ref[...,8:-1] = np.maximum(ref[...,8:-1],
                                   np.maximum(prev[...,7:-2],prev[...,9:]))
        flux = _bands(np.maximum(0.,mag[:,15:66]-ref))
        impact = .54*rise+.46*flux
        # One event can be carried by bass, snare body or upper transients.
        # Do not add independent maxima from unrelated events on this beat.
        transient = np.linalg.norm(impact*[1.13,1.,1.16,1.08],axis=-1)
        level = np.linalg.norm(post,axis=-1)
        features = np.stack([transient,impact[...,0],level],axis=-1)
        smoothed = .25*(features[:,:-2]+2*features[:,1:-1]+features[:,2:])
        weights = support[start:start+len(centres)]
        peaks = ((smoothed[...,0]+.08*smoothed[...,2])*weights).argmax(axis=1)
        ids = np.arange(len(centres))
        best = smoothed[ids,peaks]
        best[:,:2] *= weights[ids,peaks,None]
        observations.append(best)
    return np.concatenate(observations,axis=0)


def _score(features,t):
    hit,bass,level = features.T
    # Use track-relative scales with a level floor so a steady sound with
    # minute fluctuations cannot manufacture a series of strong attacks.
    # Avoid a zero reference in sparse recordings with a few isolated hits.
    reference = max(1e-6,np.percentile(level,94),.1*level.max())
    scale = max(.38*reference,np.percentile(hit,94))
    attack = np.clip(hit/scale,0.,1.25)
    volume = np.clip(level/reference,0.,1.25)
    contrast = np.clip(hit/(level+.12*reference),0.,1.)
    kick = np.clip(bass/max(.3*reference,np.percentile(bass,94)),0.,1.)
    # Loudness can reinforce an attack, but contributes nothing on its own.
    # Keep the amplitude scale. Discount hits buried in sustained sound.
    base = np.sqrt(attack*(.75*attack+.25*volume))*(.70+.30*contrast)
    # Compare with up to eight beats on either side, without prescribing
    # how many lights of each colour there should be in a passage.
    ix = np.arange(len(t))[:,None]+np.arange(-8,9)
    valid = (ix>=0)&(ix<len(t))
    ix = ix.clip(0,len(t)-1)
    valid &= abs(t[ix]-t[:,None])<=6.
    local = np.nanmedian(np.where(valid,base[ix],np.nan),axis=1)
    # Context can raise or lower a hit by at most a quarter. Equal attacks
    # retain their strength. No local reference can turn silence into a hit.
    relative = np.clip((base-local)/(.20+local),-1.,1.)
    score = base*(1.+.25*relative)
    gate = np.clip(volume/.16,0.,1.)
    return np.clip(score*gate,0.,1.),kick*gate


def grades(scores):
    """Nearest of full, half and quarter strength on a logarithmic scale.

    The geometric midpoints are display choices on our composite score.
    They are not measured dB SPL, or thresholds from the timing model.
    """
    values = np.asarray(scores,float)
    return np.where(values>=np.sqrt(1/2),'strong',
                    np.where(values<np.sqrt(1/8),'light','normal'))


def analyze(mono, beats):
    """Input is the 8 kHz mono buffer already used for the full-song audit."""
    t = np.asarray(beats,dtype=float)
    x = np.asarray(mono,dtype=np.float32)
    if t.ndim!=1 or not np.isfinite(t).all() or np.any(np.diff(t)<=0):
        raise ValueError('拍点顺序无效')
    if len(t)==0:
        return dict(strengthVersion=VERSION,accents=[],kickStrength=[],beatLevels=[])
    if (x.ndim!=1 or not len(x) or not np.isfinite(x).all() or t[0]<0
            or t[-1] > len(x)/RATE+.10):
        raise ValueError('听感分级与音频时长不符')
    values = _observations(x,t)
    scores,kicks = _score(values,t)
    scores = scores.round(3)
    return dict(strengthVersion=VERSION,accents=scores.tolist(),
                kickStrength=kicks.round(3).tolist(),beatLevels=grades(scores).tolist())
