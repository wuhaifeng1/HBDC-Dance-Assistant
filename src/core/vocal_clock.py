"""A second view of the local recording for checking uncertain lyric edges.

Same 16 kHz sample clock as full_evidence. Each requested band owns its
half-open interval. Padding affects context only, never the output clock.
"""
import numpy as np
from ctc_clock import samples
from full_evidence import infer, language, RATE

BAND = 17


def enhance(stereo):
    """Downweight wide stereo accompaniment. Retain some of the dry centre
    everywhere, including mono recordings and off-centre or doubled vocals."""
    n, hop = 1024, 256
    window = np.sqrt(np.hanning(n)).astype('f')
    padded = np.pad(stereo, ((n, n), (0, 0)))
    signal = np.zeros(len(padded), 'f')
    frames = np.lib.stride_tricks.sliding_window_view(padded, n, axis=0)[::hop]
    eq = np.interp(np.fft.rfftfreq(n, 1 / RATE),
                   [0,78,140,330,1800,4200,8000], [.02,.07,.5,.94,1.18,1,.34])
    for i in range(0, len(frames), 210):
        freq = np.fft.rfft(frames[i:i+210]*window, axis=-1).astype('F')
        mid = (freq[:, 0]+freq[:, 1])*.5
        side = np.abs(freq[:, 0]-freq[:, 1])*.5
        amp = np.abs(mid)+1e-7
        mask = amp**2/(amp**2+2.8*side**2+.29*amp.mean(axis=0)**2)
        out = np.fft.irfft(mid*eq*(.17+.83*mask), axis=-1)*window*.5
        for j in range(4):
            start = (i+j)*hop
            part = out[j::4].ravel()
            signal[start:start+len(part)] += part
    return signal[n:n+len(stereo)]


def scan_vocals(path, rows, local, cancel, windows):
    if not windows:
        return []
    cancel()
    audio = samples(path, stereo=True)
    if abs(len(audio)-len(local.x)) > .075*RATE:
        raise ValueError('声道时长不一致')
    x = enhance(audio)
    del audio
    clock = local.clock
    events = []
    for band in sorted(set(windows)):
        cancel()
        start = band*BAND*RATE
        stop = min(len(x), start+BAND*RATE)
        if start < 0 or start >= stop:
            continue
        left = max(0, start-20160)
        right = min(len(x), stop+20160)
        nearby = [r for r in rows if r['end']*RATE > left and r['start']*RATE < right]
        pred = infer(clock, x[left:right], language(nearby or rows))
        labels = pred.argmax(axis=1)
        for frame in np.flatnonzero(labels):
            at = left+int(frame)*160*clock.stride
            if not start <= at < stop:
                continue
            token = int(labels[frame])
            score = float(1./np.exp(pred[frame]-pred[frame,token]).sum())
            events.append((round(at/RATE,3),clock.vocab.get(token,''),round(score,3)))
    return events
