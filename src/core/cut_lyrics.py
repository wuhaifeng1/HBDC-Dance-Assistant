"""Transfer a reviewed clock through a verified, forward-only edit.

The clock contains hashes and millisecond timings, never the words. The words
must be present in the input tag. A complete original tag and an already
retimed tag are distinct cases: never subtract a cut twice.
"""
from hashlib import sha256
from pathlib import Path
from statistics import median
import re

from ctc_clock import cues
from full_gaps import _key, _parse, _words
from second_pass import validate


def _tag(raw, profile):
    rows = _parse(raw, profile['title'])
    if rows and rows[0]['start'] < 1:
        label = re.sub(r'\s*[(（][^()（）]{1,32}[)）]\s*$', '', rows[0]['text'])
        name, who = profile['title'], profile['singer']
        if _key(label) in (_key(name+who), _key(who+name)):
            rows = rows[1:]
    return rows


def _signature(row):
    return sha256('\0'.join(_words(row)).encode('utf8')).hexdigest()


def clock(profile, a, pick):
    """Only index a full, independently verified embedded track. A cut,
    a user override or a changed transcription can never seed another cut."""
    review = pick.get('fullLyrics') or {}
    if (profile.get('mode') != 'direct' or pick.get('mode') != 'local'
            or not (pick.get('recovery') or {}).get('verifiedEmbedded')
            or not review.get('complete') or pick.get('reviewWarnings')
            or pick.get('backing') or pick.get('noteOverlap') or not a.get('embedded')):
        return
    from recording_match import _library
    refs = [x for _, item, x in _library() if item['fp'] == a.get('fp')]
    if len(refs) != 1:
        return
    source = _tag(a['embedded'], profile)
    validate(pick['lrc'], a['duration'])
    lines = cues(pick['lrc'])
    result = []
    j = 0
    for row in source:
        stamps, tokens = [], []
        while len(tokens) < len(row['words']) and j < len(lines):
            line = lines[j]
            tokens.extend(_words(line))
            stamps.append([round(w['start']*1000) for w in line['words']]
                          + [round(line['end']*1000)])
            j += 1
        if tokens != _words(row) or not tokens:
            return
        result.append([round(row['start']*1000), _signature(row), stamps])
    if len(result) >= 12 and j == len(lines):
        return sha256(refs[0].tobytes()).hexdigest(), result


def remember(cache, results):
    from full_review import _save
    for t, a, pick in results:
        if t.get('sidecar') or not t.get('digest') or t['digest'] != a.get('digest'):
            continue
        try:
            entry = clock(t.get('editionProfile') or {}, a, pick)
            if entry:
                key, timings = entry
                _save(Path(cache)/'原版逐字时间'/(key+'.json'), key, timings)
        except (OSError, ValueError, KeyError, IndexError, TypeError, OverflowError):
            continue


def project(source, timings, segments, duration):
    """Keep whole phrases only. Never bridge deleted audio or guess a word
    cut in half. Ambiguous or incomplete inputs return to normal matching."""
    from full_lyrics import _encoded
    if not source or not timings or not segments:
        return
    kept = []
    for i, (stamp, signature, lines) in enumerate(timings):
        lo, hi = lines[0][0], lines[-1][-1]
        spans = [(j,s) for j,s in enumerate(segments)
                 if s['src']*1000 < hi and lo < s['end']*1000]
        if not spans:
            continue
        j, s = spans[0]
        if (len(spans) != 1 or s['scale'] != 1 or lo < s['src']*1000
                or hi > s['end']*1000 or not s['src']*1000 <= stamp < s['end']*1000):
            return
        kept.append((i, j))
    if not kept:
        return
    def fits(row, i, shift):
        stamp, sig, _ = timings[i]
        return (_signature(row) == sig and
                abs(round(row['start']*1000)-stamp-shift) <= 45)
    offsets = [round(s['offset']*1000) for s in segments]
    if len(source) == len(kept) and all(fits(row, i, offsets[j])
                                       for row,(i,j) in zip(source,kept)):
        # Sub-frame correction from the already shifted tag, checked against
        # the fingerprint independently for every retained line.
        for j in {j for _,j in kept}:
            offsets[j] = round(median(round(r['start']*1000)-timings[i][0]
                                      for r,(i,k) in zip(source,kept) if j == k))
    elif len(source) == len(timings) and all(fits(r,i,0) for i,r in enumerate(source)):
        source = [source[i] for i,_ in kept]
    else:
        return
    out = []
    for row, (i,j) in zip(source,kept):
        words = iter(row['words'])
        for stamps in timings[i][2]:
            times = [(ms+offsets[j])/1000 for ms in stamps]
            if not segments[j]['dst'] <= times[0] < times[-1] <= segments[j]['stop']:
                return
            tokens = [dict(text=next(words)['text'],start=t) for t in times[:-1]]
            out.append(dict(start=times[0],end=times[-1],words=tokens))
        if next(words, None) is not None:
            return
    return _encoded(out, duration)


def apply(t, a, profile, clocks, cache=None):
    if (t.get('sidecar') or not a.get('embedded') or not t.get('digest')
            or t['digest'] != a.get('digest') or profile.get('mode') != 'cut'):
        return
    key = profile.get('referenceKey', '')
    if not re.fullmatch('[0-9a-f]{64}', key):
        return
    try:
        timings = clocks.get(key)
        if not timings and cache:
            from full_review import _read
            timings = _read(Path(cache)/'原版逐字时间'/(key+'.json'), key)
        if not timings:
            return
        text = project(_tag(a['embedded'], profile), timings,
                       profile['segments'], a['duration'])
        if text:
            t.update(sidecar=text, chartName='内嵌歌词 · 按原版保留片段校时')
            profile['reason'] += ' 已逐句核对内嵌歌词，按保留片段换算原版逐字时间。'
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, StopIteration):
        return
