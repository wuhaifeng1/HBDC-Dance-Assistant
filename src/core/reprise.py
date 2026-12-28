"""Recover omitted repeats only when the selected lyric and this audio agree."""
from bisect import bisect_left
from collections import defaultdict
import re
from statistics import median

import numpy as np

from full_gaps import _key, _parse, _supported, _valid, _words, auto_embedded


def _source(pick, a, t):
    st = pick.get('stats') or {}
    rec = pick.get('record') or {}
    if (t.get('sidecar') or pick.get('noteOverlap') or not st.get('pass')
            or st.get('parts', 0) < 3 or st.get('score', 0) < .74
            or st.get('coverage', 0) < .70):
        return []
    if auto_embedded(pick, a, t):
        raw = a['embedded']
    elif (pick.get('mode') == 'online' and rec.get('titleMatch') and not rec.get('artistConflict')
          and (not st.get('partial') or st['score'] >= .82 and rec.get('artistMatch'))
          and abs((rec.get('duration') or a['duration'])-a['duration']) < 4.):
        raw = pick.get('fullReference')
    else:
        return []
    return _parse(raw, (t.get('title') or '')+(t.get('singer') or ''))


def _plan(src, rows, duration):
    # A global string match is ambiguous when whole choruses are missing.
    # Require many *distinct* local anchors before using the source windows.
    # A source time is only a search hint, never a displayed timestamp.
    keys = [tuple(_words(r)) for r in src]
    editions = defaultdict(list)
    for i, key in enumerate(keys):
        editions[key].append(i)
    live = [tuple(_words(r)) for r in rows]
    starts = [r['start'] for r in rows]
    good, missing, prefixes, offsets = {}, {}, {}, []
    for i, (r, key) in enumerate(zip(src, keys)):
        if not 3 <= len(key) <= 24 or not all(key):
            continue
        s, e = r['start'], r['end']
        lo, hi = bisect_left(starts, s-1.3), bisect_left(starts, s+1.3)
        for j in sorted(range(lo, hi), key=lambda k: abs(starts[k]-s)):
            line, words = (), []
            for k in range(j, min(j+4, len(rows))):
                line += live[k]
                words.extend(w['start'] for w in rows[k]['words'])
                if line == key:
                    good[i] = words
                    offsets.append(starts[j]-s)
                    break
                if key[:len(line)] != line:
                    break
            if i in good:
                break
        if (i in good or not .8 <= e-s <= 12 or s < 1 or s > duration-1
                or not re.fullmatch('[a-z]+|[가-힣]+', ''.join(key))):
            continue
        siblings = [k for k in editions[key] if abs(src[k]['start']-s) > 3]
        if not siblings:
            continue
        j = bisect_left(starts, s-.52)
        if j and rows[j-1]['end'] > s+.50:
            continue
        if j < len(rows) and starts[j] < min(e-.58, s+1.5):
            if (abs(starts[j]-s) > .50 or not 3 <= len(live[j]) <= len(key)-3
                    or key[:len(live[j])] != live[j]
                    or j+1 < len(rows) and starts[j+1] < e-.48):
                continue
            prefixes[i] = j
        missing[i] = siblings
    if (not 1 <= len(missing) <= 48 or len(good) < 9
            or len({keys[i] for i in good}) < 6
            or src[max(good)]['start']-src[min(good)]['start'] < duration*.50
            or abs(median(offsets)) > .40 or sum(abs(z) < .72 for z in offsets) < .75*len(offsets)
            or src[-1]['start'] > duration+1.):
        return {}, {}, {}
    return missing, good, prefixes


def _blocks(src, indices):
    # Keep adjacent omissions together. A bilingual refrain often needs a
    # different acoustic language from the surrounding verses.
    block, words, script = [], 0, None
    for i in indices:
        r = src[i]
        n = len(r['words'])
        lang = bool(re.search('[가-힣]', r['text']))
        if block and (block[-1]+1 != i or words+n > 36 or script != lang
                      or r['end']-src[block[0]]['start'] > 17):
            yield block
            block, words = [], 0
        block.append(i)
        words += n
        script = lang
    if block:
        yield block


def _hear(src, missing, local):
    views = {}
    for ids in _blocks(src, missing):
        test = dict(start=src[ids[0]]['start'], end=src[ids[-1]]['end'],
                    words=[w for i in ids for w in src[i]['words']])
        n = len(test['words'])
        left = local(test, 1., 1.3)
        if len(left) != n:
            continue
        right = local(test, .946, 1.7)
        if len(right) != n:
            continue
        k = 0
        for i in ids:
            m = len(src[i]['words'])
            pair = left[k:k+m], right[k:k+m]
            if all(_valid(v, m) for v in pair):
                views[i] = list(zip(*pair))
            k += m
    return views


def _repeat(x, s, t, d):
    """Find a unique, sustained waveform match between two performances."""
    rate = 8000
    u, v = round(s*rate), max(0, round((t-1.45)*rate))
    n = round(d*rate)
    a, b = x[u:u+n], x[v:round((t+1.45)*rate)+n]
    if len(a) != n or len(b) < n or np.dot(a, a) < n*1e-6:
        return
    size = 1 << (n+len(b)-2).bit_length()
    z = np.fft.irfft(np.fft.rfft(a[::-1], size)*np.fft.rfft(b, size), size)[n-1:len(b)]
    c = np.r_[0., np.cumsum(b*b)]
    z /= np.sqrt(np.maximum(1e-14, (c[n:]-c[:-n])*np.dot(a, a)))
    at = int(z.argmax())
    score = float(z[at])
    if score < .46:
        return
    z[max(0, at-480):at+481] = 0
    if z.max() > score-.10:
        return
    for f, g in zip(np.array_split(a, 3), np.array_split(b[at:at+n], 3)):
        if np.dot(f, g) < max(1e-10, .23*np.sqrt(np.dot(f, f)*np.dot(g, g))):
            return
    return score, (at+v-u)/rate


def _matches(src, missing, good, local):
    result, seen = defaultdict(list), set()
    x = local.x[::2].astype('f8')
    for i, siblings in missing.items():
        local.cancel()
        for j in sorted(siblings, key=lambda k: (k not in good, abs(k-i)))[:14]:
            if abs(src[j]['start']-src[i]['start']) < 7:
                continue
            pair = min(i, j), max(i, j)
            if pair in seen or j not in missing and j not in good:
                continue
            seen.add(pair)
            s = src[i]['start']
            match = _repeat(x, s, src[j]['start'], min(3., max(1.5, src[i]['end']-s)))
            if match:
                score, shift = match
                result[i].append((score, j, shift))
                result[j].append((score, i, -shift))
    return result


def _credible(r, times, transcript):
    return (abs(times[0]-r['start']) <= 1.20 and times[-1] < r['end']+.49
            and all(.075 <= y-x <= 1.95 for x, y in zip(times, times[1:]))
            and _supported(r, times, transcript)[0])


def _direct(r, votes, matches, transcript):
    n = len(votes)
    fair = sum(any(z[1] >= -9 and z[2] <= 8 for z in pair) for pair in votes)
    strong = sum(any(z[1] >= -7 and z[2] <= 4 for z in pair) for pair in votes)
    agreement = sum(abs(a[0]-b[0]) <= .16 for a, b in votes)
    if fair < n*.50 or strong < 2 or agreement < n*.75:
        return
    # When two views agree on the words but disagree on a particular
    # onset, prefer the better supported view, never average a timing jump.
    times = [(a[0]+b[0])/2 if abs(a[0]-b[0]) <= .16 else
             max((a, b), key=lambda z: z[1])[0] for a, b in votes]
    if agreement == n and strong >= n*.75:
        # A few low-confidence guesses by the unprompted pass need not
        # veto a nearly unanimous two-view alignment.
        transcript = [v for v in transcript if v[2] >= .60]
    if not _credible(r, times, transcript):
        return
    if (strong >= .65*n and fair >= .8*n and abs(times[0]-r['start']) <= .55
            or matches and (agreement == n or max(matches)[0] >= .60)):
        return times


def _copy(r, votes, matches, templates, all_matches, i, transcript):
    # A repeated backing track alone is unsafe. Require word evidence in
    # this occurrence as well, and sub-frame lag agreement across nearby
    # phrases for a less exact match. Never chain copied timelines.
    for score, j, shift in sorted(matches, reverse=True):
        if j not in templates:
            continue
        times = [s-shift for s in templates[j]]
        hits = sum(any(abs(z[0]-u) <= .18 and z[1] >= -9 and z[2] <= 16 for z in pair)
                   for u, pair in zip(times, votes))
        coherent = sum(any(abs(delta-shift) < .016 for _, _, delta in all_matches.get(k, ()))
                       for k in range(i-2, i+3) if k != i)
        if score >= .5 and coherent >= 2 and hits == 1:
            head = _words(r)[0]
            # Another independent observation (including a pickup just
            # before the beat) can rescue a heavily masked phrase.
            onset = next((u for u, word, prob in transcript if prob >= .42
                          and _key(word) == head and abs(u-times[0]) <= .32
                          and any(abs(u-z[0]) < .12 for z in votes[0])), None)
            if onset is not None:
                times[0] = onset
                hits += 1
            elif score >= .55 and any(
                    k != j and k in templates and q >= .55 and
                    sum(abs(v-d-u) < .13 for v, u in zip(templates[k], times)) >= len(times)*.75
                    for q, k, d in matches):
                hits += 1
        if (score >= .75 and hits >= 1 or score >= .50 and coherent and hits >= 2):
            if _credible(r, times, transcript):
                return times


def _check_onsets(src, direct, matches, transcript):
    # Two alignments can make the same mistake at an internal pause.
    # Correct an isolated jump only when the dominant phrasing is also
    # observed in a waveform-matched occurrence of this exact line.
    by_text = defaultdict(list)
    for i, times in direct.items():
        by_text[tuple(_words(src[i]))].append(times)
    result = dict(direct)
    for i, times in direct.items():
        group = by_text[tuple(_words(src[i]))]
        if len(group) < 4:
            continue
        for at in range(1, len(times)-1):
            offsets = [v[at]-v[0] for v in group]
            typical = median(offsets)
            if (abs(times[at]-times[0]-typical) < .60 or
                    sum(abs(z-typical) < .17 for z in offsets) < .65*len(group)):
                continue
            measured = [direct[j][at]-d for _, j, d in matches[i] if j in direct
                        and abs(direct[j][0]-d-times[0]) < .14
                        and abs(direct[j][at]-d-times[0]-typical) < .18]
            if not measured:
                continue
            trial = list(times)
            trial[at] = median(measured)
            if _credible(src[i], trial, transcript):
                result[i] = trial
            break
    return result


def _tails(src, good, missing, found, prefixes, local, transcript):
    # Providers sometimes put a repeated backing voice and the lead on
    # one timestamp. Isolate only a lead phrase that already has at least
    # two full measured occurrences elsewhere. Do not infer the backing.
    known = defaultdict(list)
    for i, times in good.items():
        known[tuple(_words(src[i]))].append(times)
    candidates = {}
    for i in missing:
        if i in found or i in prefixes:
            continue
        key = tuple(_words(src[i]))
        for cut in range(2, len(key)-3):
            head, tail = key[:cut], key[cut:]
            if len(known.get(tail, ())) >= 2 and head[:cut//2] == head[cut//2:]:
                candidates[i] = tail
                break
    for ids in _blocks(src, candidates):
        if len(ids) < 2 or len({candidates[i] for i in ids}) != 1:
            continue
        tail = candidates[ids[0]]
        n = len(tail)
        tests = list(src)
        for i in ids:
            tests[i] = dict(src[i], words=src[i]['words'][-n:])
        passed = {}
        for i, votes in _hear(tests, ids, local).items():
            if (any(abs(a[0]-b[0]) > .18 for a, b in votes)
                    or sum(all(z[1] >= -6 and z[2] <= 4 for z in pair)
                           for pair in votes) < n*.50):
                continue
            times = [(a[0]+b[0])/2 for a, b in votes]
            if not _credible(tests[i], times, transcript):
                continue
            if any(max(abs((u-times[0])-(v-template[0])) for u, v in zip(times, template))
                   <= .19 for template in known[tail]):
                passed[i] = times
        if len(passed) >= 2:
            for i, times in passed.items():
                src[i] = tests[i]
                found[i] = times


def _insert(src, rows, found, prefixes, duration):
    out, changes = list(rows), []
    starts = [r['start'] for r in rows]
    for i in sorted(found, reverse=True):
        times = [round(t, 3) for t in found[i]]
        words = [dict(start=t, text=w['text']) for w, t in zip(src[i]['words'], times)]
        if i in prefixes:
            live = rows[prefixes[i]]
            keep = len(live['words'])
            if (any(abs(w['start']-t) > .18 for w, t in zip(live['words'], times))
                    or times[keep] < live['words'][-1]['start']+.08):
                continue
            j = bisect_left(starts, live['start'])
            words[:keep] = [dict(w) for w in live['words']]
            if (re.search('[a-zA-Z]$', words[keep-1]['text']) and
                    re.match('[a-zA-Z]', words[keep]['text'])):
                words[keep-1]['text'] += ' '
        else:
            keep = 0
            j = bisect_left(starts, times[0])
            if j and out[j-1]['end'] > times[0]:
                continue
        pos = j+int(bool(keep))
        limit = starts[pos] if pos < len(out) else duration
        if times[-1]+.15 > limit:
            continue
        row = dict(start=words[0]['start'], end=round(min(limit, times[-1]+.85), 3), words=words)
        starts[j:pos] = [row['start']]
        out[j:pos] = [row]
        changes.append(dict(kind='原词补行', detail='重复唱段复核', start=times[keep],
                            end=row['end'], words=len(words)-keep, addedRows=int(not keep)))
    return out, changes[::-1]


def _audible(x, times):
    for t in times:
        at = round(t*16000)
        v = x[max(0, at-480):at+2880]
        if not len(v) or not np.dot(v, v) > 1e-7*len(v):
            return False
    return True


def restore(pick, a, t, rows, local, transcript):
    src = _source(pick, a, t)
    if not src or not rows:
        return rows, [], []
    missing, good, prefixes = _plan(src, rows, a['duration'])
    if not missing:
        return rows, [], []
    views = _hear(src, missing, local)
    matches = _matches(src, missing, good, local)
    direct = {}
    for i, votes in views.items():
        times = _direct(src[i], votes, matches[i], transcript)
        if times and _audible(local.x, times):
            direct[i] = times
    direct = _check_onsets(src, direct, matches, transcript)
    templates = dict(good)
    templates.update(direct)
    found = dict(direct)
    retries = 0
    for i, votes in views.items():
        if i in direct:
            continue
        times = _copy(src[i], votes, matches[i], templates, matches, i, transcript)
        # A lead-in or overlap may have drawn the joint alignment onto
        # the next line. Only retry individually when the waveform matches.
        if not times and retries < 8 and any(s >= .5 and j in templates for s, j, d in matches[i]):
            retries += 1
            solo = _hear(src, [i], local).get(i)
            if solo:
                times = (_direct(src[i], solo, matches[i], transcript) or
                         _copy(src[i], solo, matches[i], templates, matches, i, transcript))
        if times:
            found[i] = times
    _tails(src, good, missing, found, prefixes, local, transcript)
    found = {i: times for i, times in found.items() if _audible(local.x, times)}
    out, changes = _insert(src, rows, found, prefixes, a['duration'])
    issues = [dict(kind='重复唱段依据不足，请复听', start=src[i]['start'], end=src[i]['end'])
              for i in missing if i not in found and matches[i] and max(matches[i])[0] > .72
              and (i-1 in found or i+1 in found)]
    return out, changes, issues
