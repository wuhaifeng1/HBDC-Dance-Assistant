"""Infer local bars on an already selected, possibly edited beat grid.

Timing is deliberately immutable here. Meter changes are permitted only at
supported bar boundaries. A short bar or splice can restart the count without
changing meter. No information is propagated across a supplied break.
"""
import numpy as np


def _other_meter(down, beat, m):
    """Require sustained, selective first-beat evidence for another meter.

    In particular a dense sequence of positive activations (e.g. equally
    plausible half-time accents) must not automatically imply a meter switch.
    """
    n = len(down)
    valid = np.zeros(n, bool)
    if n < 3*m+1:
        return valid
    frames = np.lib.stride_tricks.sliding_window_view(down, 3*m+1)
    heads = frames[:, ::m]
    others = frames[:, :-1].reshape(-1, 3, m)[:, :, 1:]
    firsts = (heads > .75)
    distinct = heads[:, :3] - others.max(axis=2)
    # Four consecutive bar starts, at least two distinctly isolated.
    starts = (firsts.all(axis=1) & ((distinct > 1.5).sum(axis=1) >= 2)
              & ((others > .75).sum(axis=(1, 2)) <= 1)
              & (np.lib.stride_tricks.sliding_window_view(beat, 3*m+1)
                 [:, ::m].min(axis=1) > -2.))
    for k in np.flatnonzero(starts):
        lo = 0 if k < m else k
        valid[lo:k+4*m] = True
    return valid


def _local_delta(a):
    window = np.lib.stride_tricks.sliding_window_view(np.pad(a, 2, mode='edge'), 5)
    return np.clip(a - np.median(window, axis=1), -1., 1.)


def _segment(t, beat, down, onset, bass, m, prior, confidence, repeats):
    """Seven-state beat-synchronous DP with a pickup at either end."""
    n = len(t)
    other = 7-m
    alt = _other_meter(down, beat, other)
    if n < m or not (down > 0).any():
        return prior.copy(), confidence.copy(), np.full(n, m)

    # A pulse with ambiguous bar position still counts as a beat. Only the
    # first state of each bar consumes downbeat evidence, not its loudness.
    meters = np.array([3]*3 + [4]*4)
    slots = np.array([1, 2, 3, 1, 2, 3, 4])
    heads = slots == 1
    support = np.clip((beat+5)/6., .15, 1.)
    score = (1.75*np.tanh((down+.3)/3.5)*support
             + .14*_local_delta(onset) + .18*_local_delta(bass))
    matches = (prior[:, None] == slots) & (meters == m)
    # Adjacent first-pass labels all come from the same path. Give them a
    # limited vote, never a veto over a longer series of measured downbeats.
    obs = score[:, None]*heads + matches*(.14*confidence[:, None])
    if repeats is not None:
        phase, weight = repeats
        obs += ((slots == phase[:,None]) & (meters == m))*weight[:,None]
    obs[:, meters != m] -= .055
    obs[(~alt[:, None]) & (meters != m)] = -np.inf

    same = meters[:, None] == meters
    regular = same & ((slots % meters + 1)[:, None] == slots)
    end = slots[:, None] == meters[:, None]
    # Departures from an ordinary bar must be earned by sustained evidence.
    # A cadence change is cheaper at a complete bar than an interrupted one.
    edge = np.full((n, 7, 7), -np.inf)
    edge[:, regular] = 0.
    rivals = np.maximum(np.r_[-np.inf, down[:-1]], np.r_[down[1:], -np.inf])
    strong = (down > .8) & (beat > -2.) & (down > rivals + .5)
    for size in (3, 4):
        future = np.zeros(n, bool)
        future[:-size] = strong[size:]
        # Some recordings stress the start of each *pair* of bars. Waiting
        # for the next bar alone can misalign an entire side of an edit.
        next_pair = np.zeros(n, bool)
        next_pair[:-2*size] = strong[2*size:]
        consecutive = strong & (future | next_pair)
        target = heads & (meters == size)
        # At a meter change a pickup can be adjacent to the new first beat.
        change = (down > .6) & future
        edge[change[:, None, None] & (~same & end & target)] = -2.4
        restart = same & ~end & target
        edge[consecutive[:, None, None] & restart] = -4.8
    path_score = obs.copy()
    pred = np.zeros((n, 7), dtype=np.int8)
    idx = np.arange(7)
    for i in range(1, n):
        scores = path_score[i-1, :, None] + edge[i]
        pred[i] = scores.argmax(axis=0)
        path_score[i] += scores[pred[i], idx]
    path = np.empty(n, int)
    path[-1] = path_score[-1].argmax()
    for i in range(n-1, 0, -1):
        path[i-1] = pred[i, path[i]]
    pos = slots[path]
    sizes = meters[path]

    # Margin against any competing state at the same pulse, considering
    # both past AND future bars. It is relative evidence, not a probability.
    tail = np.zeros(7)
    for i in range(n-1, 0, -1):
        tail = (edge[i] + obs[i] + tail).max(axis=1)
        path_score[i-1] += tail
    path_score.sort(axis=1)
    margin = path_score[:, -1] - path_score[:, -2]
    cf = np.clip(1.-np.exp(-.45*margin), 0., .89)
    unchanged = (pos == prior) & (sizes == m)
    cf[unchanged] = np.maximum(confidence[unchanged],cf[unchanged])

    # Follow a regular pulse through pickups and weak bars. A real break
    # already has its own segment. Check local time on both sides of a beat.
    anchors = (pos == 1) & strong
    if np.count_nonzero(anchors) < 2:
        return prior.copy(), confidence.copy(), np.full(n, m)
    ids = np.arange(n)
    left = np.maximum.accumulate(np.where(anchors, ids, -n-20))
    right = np.minimum.accumulate(np.where(anchors, ids, 2*n+20)[::-1])[::-1]
    close = (ids-left <= 3*sizes) & (right-ids <= 3*sizes)
    nearby = np.minimum(ids-left, right-ids) <= sizes
    steps = np.diff(t)
    typical = np.median(np.lib.stride_tricks.sliding_window_view(
        np.pad(steps, m, mode='reflect'), 2*m+1), axis=1)
    normal = np.abs(steps/typical-1.) < .20
    regular_time = np.r_[True, normal] & np.r_[normal, True]
    # The last beat before a stretched transition belongs to the preceding
    # figure if the following downbeat is independently established.
    regular_time[:-1] |= (anchors[1:] & (beat[:-1]>1.) & np.r_[False,normal[:-1]]
                          & (pos[:-1]>1) & (steps>typical))
    grid = (sizes == m) & (prior == pos) & (confidence >= .5)
    prev = np.maximum.accumulate(np.where(grid, ids, -n-20))
    nxt = np.minimum.accumulate(np.where(grid, ids, 2*n+20)[::-1])[::-1]
    bridged = (nxt-prev <= 3*m) & (prev>=0) & (nxt<n)
    # A weak downbeat can still be a well measured beat. In particular,
    # beats 1 and 3 can compete while the intervening pulses are unambiguous.
    supported = bridged | (close & (beat > -1.)) | (nearby & (cf >= .55))
    supported |= (right-ids <= 3*sizes) & (cf>.45) & (beat>-1.)
    retain = (prior == 0) & ~(supported & regular_time)
    pos[retain] = 0
    cf[retain] = np.minimum(confidence[retain], .20)
    return pos, cf, sizes


def decode(t, beat, down, onset, bass, meter, oldpos, oldconf, breaks, dance='', repeats=None):
    """Decode three- and four-beat bars. breaks[i] means restart before i.

    beat and down are per-pulse model logits. The prior meter already carries
    the dance hint. Do not interpret a dance name as a mandatory count.
    """
    t, beat, down, onset, bass, prior, confidence, breaks = (
        np.asarray(x, dtype=dtype) for x, dtype in zip(
            (t, beat, down, onset, bass, oldpos, oldconf, breaks),
            (float, float, float, float, float, int, float, bool)))
    n = len(t)
    if (meter not in (3, 4) or np.any(np.diff(t) <= 0)
            or any(a.shape != (n,) or not np.isfinite(a).all()
                   for a in (t, beat, down, onset, bass, prior, confidence, breaks))
            or np.any((prior < 0) | (prior > meter))):
        raise ValueError('Invalid beat grid for local bar decoding')
    pos = prior.copy()
    cf = confidence.copy()
    meters = np.full(n, int(meter))
    boundaries = np.r_[0, np.flatnonzero(breaks[1:])+1, n]
    for lo, hi in zip(boundaries, boundaries[1:]):
        key = slice(lo, hi)
        pos[key], cf[key], meters[key] = _segment(
            t[key], beat[key], down[key], onset[key], bass[key],
            int(meter), prior[key], confidence[key],
            None if repeats is None else tuple(v[key] for v in repeats))
    return dict(beatPositions=pos.tolist(), beatConfidence=cf.round(3).tolist(),
                beatMeters=meters.tolist())
