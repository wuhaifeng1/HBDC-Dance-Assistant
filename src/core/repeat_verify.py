"""Conservative local audio check for a repeated, already identified short line."""


def verified_repeats(path, queries):
    """Check (missing start, missing end, known start) in seconds, in input order.

    The caller must separately establish matching text and surrounding cues.
    Accept only a strong, unambiguous waveform repeat at one common time shift.
    """
    import math
    from pathlib import Path

    flags = [False] * len(queries)
    jobs = []
    for index, query in enumerate(queries):
        try:
            start, end, known = map(float, query)
        except (TypeError, ValueError, OverflowError):
            continue
        if not all(math.isfinite(t) for t in (start, end, known)):
            continue
        if min(start, known) < 0 or not .9 <= end - start <= 6:
            continue
        if abs(known - start) < end - start + .375:
            continue
        jobs.append((index, start, end, known))
        if len(jobs) == 24:
            break
    if not jobs:
        return flags

    try:
        import numpy as np
        import transcribe as speech
        rate = speech.RATE
        audio = speech.read_audio(Path(path))
    except Exception:
        # An unreadable file supplies no evidence. Keep the gap empty.
        return flags

    pad = round(rate * .375)
    for index, start, end, known in jobs:
        if max(end, known + (end - start)) > len(audio) / rate:
            continue
        a, b, k = (round(t * rate) for t in (start, end, known))
        x = audio[a:b].astype(np.float64)
        y = audio[max(0, k - pad):k + len(x) + pad].astype(np.float64)
        if not np.isfinite(x).all() or not np.isfinite(y).all() or x.std() < .003:
            continue
        n = len(x)
        size = 1 << (n + len(y) - 2).bit_length()
        # Normalize every candidate lag by its own signal energy.
        cross = np.fft.irfft(np.fft.rfft(x[::-1], size) * np.fft.rfft(y, size), size)
        power = np.r_[0., np.cumsum(y * y)]
        scale = np.sqrt((x @ x) * np.maximum(power[n:] - power[:-n], 1e-12))
        scores = cross[n - 1:len(y)] / scale
        peak = int(scores.argmax())
        if scores[peak] < .68:
            continue
        # A sustained tone or periodic beat gives many interchangeable peaks.
        side = np.abs(np.arange(len(scores)) - peak) > round(.02 * rate)
        if not side.any() or scores[peak] - scores[side].max() < .16:
            continue
        # A single loud hit cannot validate the whole phrase.
        matched = y[peak:peak + n]
        for u, v in zip(np.array_split(x, 3), np.array_split(matched, 3)):
            if min(u.std(), v.std()) < .003 or u @ v < .43 * np.linalg.norm(u) * np.linalg.norm(v):
                break
        else:
            flags[index] = True
    return flags
