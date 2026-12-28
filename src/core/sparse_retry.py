"""Conservative second opinions for a failed sung-text match.

Only public title/artist/album/duration metadata can reach a provider.
All comparisons with the transcript and the waveform stay on this machine.
"""
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path
import re
from statistics import median

import cn_music as music
import identity
import online
from ctc_clock import cues
from full_gaps import _anchors, _key, _parse

_HOME = Path(__file__).resolve().parent


def _distributed(points, duration, minimum):
    return all(sum(i <= x*3/duration < i+1 for x in points) >= minimum for i in range(3))


def _coherent(src, actual, duration, *, fixed, share=.85, embedded=False):
    # Require many distinct phrases in the same order. Do not infer an edit
    # from a single chorus or stretch an original recording to fit a cut.
    hits, _ = _anchors(src, actual)
    if len(hits) < 12:
        return False
    offset = 0 if fixed else median(y-x for _, x, y in hits)
    near = [(i, y) for i, x, y in hits if abs(y-x-offset) <= .9]
    if embedded and (len(near) < .95*len(src) or near[0][0] != 0 or near[-1][0] != len(src)-1):
        return False
    return (len(near) >= max(12, share*len(hits)) and
            len({_key(src[i]['text']) for i, _ in near}) >= 8 and
            _distributed([y for _, y in near], duration, 2))


def _direct(heard, result, duration):
    # Independently count original recognized words retained at their actual
    # times. A synthesized sequence of intervening words cannot vote for itself.
    observed = defaultdict(list)
    for line in cues(heard):
        for w in line['words']:
            observed[_key(w['text'])].append(w['start'])
    hits = set()
    for line in cues(result):
        for w in line['words']:
            key, at = _key(w['text']), w['start']
            times = observed.get(key)
            if key and times:
                i = bisect_left(times, at-.12)
                if i < len(times) and times[i] <= at+.12:
                    hits.add((key, times[i]))
    return (len(hits) >= 40 and len({k for k, _ in hits}) >= 16 and
            _distributed([at for _, at in hits], duration, 6))


def _strong(stats):
    return (stats.get('parts') == 3 and stats.get('score', 0) >= .64 and
            stats.get('coverage', 0) >= .57 and stats.get('span', 0) >= .43 and
            stats.get('matched', 0) >= 80 and stats.get('phrases', 0) >= 12 and
            not stats.get('partial'))


def _same_release(info, r, seconds):
    return (r.get('titleMatch') and r.get('syncedLyrics') and r.get('provider') and
            abs((r.get('duration') or 0)-seconds) <= 3 and
            identity.version(r['trackName']) == info.get('tags', set()) and
            online.script(r['syncedLyrics']) == info['script'])


def _alias(t, a, ranked, pick, matcher):
    info, rec, seconds = t['identity'], pick.get('record') or {}, a['duration']
    if (not rec.get('artistConflict') or not _strong(pick.get('stats') or {}) or
            info.get('edited') or info['script'] not in ('ko', 'ja', 'han')):
        return pick
    # Only different writing systems can be considered here. Two artists
    # whose names differ within a script stay subject to the original veto.
    native = r'[가-힣ぁ-ヺ\u3400-\u9fff]+'
    left, right = _key(info['singer']), _key(rec.get('artistName') or '')
    if not ((re.fullmatch(native, left) and re.fullmatch('[a-z]{2,}', right)) or
            (re.fullmatch(native, right) and re.fullmatch('[a-z]{2,}', left))):
        return pick
    group = [r for r in ranked if _same_release(info, r, seconds)
             and _key(r['artistName']) == right and r.get('artistConflict')]
    ref = next((r for r in group if r['provider'] == rec.get('provider')
                and r['id'] == rec.get('id')), None)
    if not ref or not online.title_matches(info['title'], ref['trackName']):
        return pick
    src = _parse(ref['syncedLyrics'], info['title'])
    if not any(r['provider'] != ref['provider'] and
               _coherent(src, _parse(r['syncedLyrics'], info['title']), seconds, fixed=True)
               for r in group):
        return pick
    # Probe the ordinary matcher without its extra artist penalty. Keep the
    # actual unresolved name conflict in the report and fingerprint policy.
    probe = matcher.pick(t, a, [dict(ref, artistConflict=False)])
    if (probe['mode'] != 'online' or not _strong(probe['stats']) or
            not _coherent(src, cues(probe['lrc']), seconds, fixed=True) or
            not _direct(a['lrc'], probe['lrc'], seconds)):
        return pick
    probe['record'] = dict(rec, note='艺名未确认，两处同版歌词与本地实唱时间吻合')
    return probe


def _embedded(t, a, ranked, pick, cancel):
    info, duration = t['identity'], a['duration']
    stats = next((s for s in pick.get('metrics', []) if s.get('i') == 0), {})
    if (info.get('edited') or stats.get('parts', 0) < 2 or stats.get('partial') or
            stats.get('matched', 0) < 40 or stats.get('phrases', 0) < 8 or
            stats.get('coverage', 0) < .56 or stats.get('score', 0) < .62):
        return pick
    src = _parse(a['embedded'], info['title'])
    if src and src[0]['start'] < 1:
        # Some tags append the singer's local-script alias in parentheses.
        credit = re.sub(r'\s*[(（][^()（）]{1,32}[)）]\s*$', '', src[0]['text'])
        if _key(credit) in (_key(info['title']+info['singer']), _key(info['singer']+info['title'])):
            src = src[1:]
    if (not 15 <= len(src) <= 220 or src[-1]['end'] > duration or
            any(not 1 <= len(r['words']) <= 30 or r['end']-r['start'] > 14 for r in src)):
        return pick
    # A nearby live, remix or cover is not a clock for an embedded lyric.
    for rec in ranked:
        if not (rec.get('artistMatch') and _same_release(info, rec, duration) and
                online.title_matches(info['title'], rec['trackName'])):
            continue
        ref = _parse(rec['syncedLyrics'], info['title'])
        if _coherent(src, ref, duration, fixed=True, embedded=True):
            break
    else:
        return pick
    from full_evidence import Local, samples, session
    from full_lyrics import _encoded, _wrap
    cancel()
    local = Local(session(_HOME), samples(t['path']), cancel)
    verified = set()
    for band in range(3):
        # Require two separately measured phrases per third, including
        # the ending, before authorizing the usual full-song alignment.
        choices = sorted((r for r in src if band <= r['start']*3/duration < band+1
                          and len(r['words']) >= 6), key=lambda r: -len(r['words']))
        times = []
        for row in choices[:5]:
            if any(abs(row['start']-v) < 5 for v in times):
                continue
            hits = local(row)
            if (hits and hits[0] and abs(hits[0][0]-row['start']) <= .65 and
                    sum(1 for h in hits if h and h[1] >= -8 and h[2] <= 8) >= .55*len(row['words']) and
                    sum(1 for h in hits if h and h[1] >= -5.6 and h[2] <= 2) >= 3):
                times.append(row['start'])
                verified.add(_key(row['text']))
                if len(times) == 2:
                    break
        if len(times) < 2:
            return pick
    if len(verified) < 4:
        return pick
    lines = _wrap(src)
    result = _encoded(lines, duration)
    new = dict(stats, lines=len(lines), **{'pass': True})
    return dict(pick, mode='local', which=0, reference=0, candidate='', choices=[],
                record={}, local_name='音频内嵌歌词', stats=new, lines=len(lines),
                metrics=[new if s.get('i') == 0 else s for s in pick['metrics']],
                lrc=result, recovery=dict(verifiedEmbedded=True))


def _subtitle_candidates(title, duration, cancel):
    # Missing singer: catalog duration sorting often hides the actual release.
    # Only try a parenthesized subtitle after the complete original title.
    tried = 0
    for record in music._rows('ne', title):
        m = re.fullmatch(r'(.+?)\s*[(（][^()（）]{1,32}[)）]', record['trackName'])
        if (not m or _key(m[1]) != _key(title) or identity.version(record['trackName']) or
                not duration-4 <= record['duration'] <= duration*1.4):
            continue
        cancel()
        text = music._lyrics('ne', record, None)
        if (isinstance(text, str) and 5 <= len(text) <= 50000 and
                len(music._TAG.findall(text)) >= 12 and online.script(text) == 'han'):
            yield dict(record, synced=True, syncedLyrics=text, plainLyrics=music._TAG.sub('', text))
        tried += 1
        if tried >= 2:
            break


def _catalog(t, a, rows, ranked, pick, matcher, cancel):
    info, duration = t['identity'], a['duration']
    title, singer = info['title'], info['singer']
    if (info['script'] != 'han' or not re.search(r'[\u3400-\u9fff]', title) or
            not 2 <= len(title) <= 75 or len(cues(a['lrc'])) < 12):
        return pick
    if singer:
        if (not any(r['artistMatch'] for r in ranked) or
                any(r['artistMatch'] and online.title_matches(title, r['trackName'])
                    and r.get('syncedLyrics') for r in ranked)):
            return pick
        extra = music.lookup(title, singer, info['album'], duration, providers=('kg',), wanted='han')
        extra = [r for r in extra if online.title_matches(title, r['trackName']) and
                 identity.artist_score(singer, r['artistName']) == 1 and r.get('syncedLyrics')
                 and identity.version(r['trackName']) == info.get('tags', set())]
    elif not ranked and not info.get('tags'):
        extra = list(_subtitle_candidates(title, duration, cancel))
    else:
        return pick
    if not extra:
        return pick
    cancel()
    from original_choice import choose
    candidate = choose(t, a, extra, matcher)
    stats = candidate.get('stats') or {}
    if (candidate['mode'] != 'online' or not _strong(stats) or stats['score'] < .72 or
            stats['coverage'] < .70 or not _direct(a['lrc'], candidate['lrc'], duration)):
        return pick
    ref = next((r for r in extra if r['id'] == candidate['reference']), None)
    if not ref or not _coherent(_parse(ref['syncedLyrics'], title), cues(candidate['lrc']),
                                duration, fixed=False, share=.70 if singer else .85):
        return pick
    if not singer:
        candidate['record'].update(titleMatch=True, note='歌单缺演唱者，副标题版本已核对实唱与时间差')
    rows.extend(extra)
    return candidate


def retry(t, a, rows, pick, matcher, cancel):
    """Called only on the online path, after the usual sparse-vocal retry."""
    info = t.get('identity') or {}
    if (pick.get('mode') != 'beats' or a.get('source') != 'asr' or not a.get('lrc') or
            t.get('sidecar') or not info.get('script') or not info.get('title') or
            '伴奏' in info.get('tags', set()) or not 45 <= a['duration'] <= 600):
        return pick
    cancel()
    ranked = identity.rank(info, rows, a['duration'])
    try:
        if a.get('embedded'):
            return _embedded(t, a, ranked, pick, cancel)
        alias = _alias(t, a, ranked, pick, matcher)
        if alias is not pick:
            return alias
        return _catalog(t, a, rows, ranked, pick, matcher, cancel)
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, RuntimeError):
        # Missing local model or malformed catalog data must not override
        # the previous safe decision. Propagate cancellation.
        cancel()
        return pick
