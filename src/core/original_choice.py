"""Choose one intact lyric sheet among independently matched releases.

Recording evidence establishes eligibility and clocks. Only published text
votes on wording. Different catalogue IDs at the same provider get one vote.
"""
from collections import Counter
from difflib import SequenceMatcher
import re
import unicodedata

from identity import rank
from lookup_candidates import _same_recording
from matching import release_id, source_digest
from online import _han


def _words(row):
    body = row.get('syncedLyrics') or row.get('plainLyrics') or ''
    if not isinstance(body, str) or len(body) > 130000:
        return ()
    # Normalisation is never written to the projection.
    from full_gaps import _ATTRIBUTION, _parse
    if re.search(r'\[\d+:\d+[^\]]*\]\s*\[\d+:\d+', body):
        # A chorus with several line stamps contributes each performance.
        parsed = _parse(body, row.get('trackName',''), complete=True)
        if parsed:
            body = '\n'.join(r['text'] for r in parsed)
    clean = re.sub(r'\[[^\]\n]{1,90}\]|<\d+:[\d.:]+>', '', body)
    clean = ' '.join(line for line in clean.splitlines()
                     if not _ATTRIBUTION.match(line) and '://' not in line)
    clean = _han(unicodedata.normalize('NFKC', clean).casefold()).replace('’', "'")
    return tuple(re.findall(r"[a-zÀ-ÿ0-9]+(?:'[a-zÀ-ÿ]+)*|[^\W_]", clean))


def _similarity(left, right):
    if not left or not right:
        return 0.
    if left == right:
        return 1.
    if min(len(left), len(right)) < 10:
        return 0.
    def grams(seq):
        return Counter(zip(seq, seq[1:], seq[2:]))
    # Repeated phrases count once per occurrence. A hook shared by two
    # versions has little weight when the surrounding verses differ.
    score = 2 * sum((grams(left) & grams(right)).values()) / (len(left)+len(right)-4)
    if score >= .8 and max(len(left), len(right)) <= 1500:
        # A single changed word disturbs three trigrams. Compare these close
        # candidates in order as well, counting repetitions in their places.
        a, b = sorted((left, right))
        return SequenceMatcher(None, a, b, autojunk=False).ratio()
    return score


def _extends(short, long):
    """True only for a small, ordered omission, never a substitution."""
    if not 0 < len(long)-len(short) <= max(2, .06*len(long)):
        return False
    stream = iter(long)
    return all(token in stream for token in short)


def _compare(selected, rows, words):
    provider, number = release_id(selected)
    main = words(selected)
    best = {provider: (1., selected)}
    for other in rows:
        if (not release_id(other) or other['provider'] == provider
                or not all(r.get('artistName') and r.get('trackName') for r in (selected,other))
                or not _same_recording(selected, other)):
            continue
        sim = _similarity(main, words(other))
        current = best.get(other['provider'])
        if not current or sim > current[0] or (sim == current[0] and words(other) == main):
            best[other['provider']] = sim, other
    refs = [dict(provider=name, id=str(r['id']), url=r.get('url') or '',
                 words=len(words(r)), similarity=round(score,4), subset=_extends(words(r),main))
            for name, (score,r) in best.items()]
    exact = [k for k,(s,r) in best.items() if s==1. and words(r)==main]
    agree = [k for k,(s,r) in best.items() if s>=.90]
    status = ('单一来源' if len(best)==1 else '多源一致' if len(exact)==len(best)
              else '多源互证' if len(agree)==len(best) else '版本有差异')
    return dict(selected=provider, id=number, digest=source_digest(selected),
                providers=list(best), count=len(best), status=status,
                agree=agree, exact=exact, references=refs)


def describe(selected, rows):
    return _compare(selected, rows, _words)


def for_review(t, a, rows, pick):
    """Save a metadata-matched sheet for locating later, without projecting it."""
    from identity import artist_score
    from online import _clean, title_matches, title_form_match
    info = t['identity']
    if (pick.get('mode') != 'beats' or not info.get('singer') or not rows
            or pick.get('manualEmpty') or pick.get('instrumental') or t.get('sidecar')
            or a.get('embedded') or t.get('localEdit') or '伴奏' in info.get('tags', ())):
        return pick
    candidates = []
    for row in rank(info, rows, a['duration']):
        if (not release_id(row) or not row.get('versionMatch')
                or artist_score(info['singer'], row.get('artistName')) != 1.):
            continue
        title = _clean(row['trackName'],row['artistName'])[0]
        if not (title_matches(info['title'], title) or title_form_match(info['title'], title)):
            continue
        summary = describe(row, rows)
        if len(summary['agree']) >= 2:
            candidates.append((_quality(summary, row), row, summary))
    if not candidates:
        return pick
    _, row, summary = max(candidates, key=lambda item:item[0])
    return dict(pick, sourceComparison=dict(summary, pending=True),
                sourceLyrics={k:row.get(k) or '' for k in ('syncedLyrics', 'plainLyrics')})


def _quality(summary, row):
    # One independent vote per provider. If similar publications disagree,
    # prefer the one best supported across the other complete publications.
    refs = summary['references']
    return (len(summary['exact']), len(summary['agree']),
            sum(r['subset'] for r in refs if r['provider'] in summary['agree']),
            sum(r['similarity'] for r in refs if r['provider'] != summary['selected']),
            int(bool(row.get('synced'))), row.get('metaScore', 0))


def _located(pick, row, t, a):
    """For an uncredited recording compare placements, never individual words."""
    from reference_first import _timed, bind, cues, paired
    if not row.get('syncedLyrics') or not pick.get('lrc'):
        return 0
    probe = dict(pick, fullReference=row['syncedLyrics'], plainReference=row.get('plainLyrics'))
    try:
        aligned = bind(probe, a, t)
        if aligned:
            expected = aligned['_referencePlan']['expected']
            return len(paired(_timed(expected), _timed(cues(a['lrc'])), 1.2))
    except (TypeError, ValueError, KeyError, IndexError, ArithmeticError):
        pass
    return 0


def _confirm_sparse(pick, row, comparison, t, a):
    """A few correctly placed lines can locate an entire unedited recording."""
    stats = pick.get('stats') or {}
    if (not stats.get('partial') or not stats.get('pass')
            or not pick.get('positionClock') or not row.get('versionMatch')
            or len(comparison['agree']) < 2 or not row.get('syncedLyrics')
            or (t.get('editionProfile') or {}).get('segments')):
        return pick
    from reference_first import _matched_direct
    if not _matched_direct(dict(pick, fullReference=row['syncedLyrics']), a, t):
        return pick
    return dict(pick, stats=dict(stats, partial=False, locatedFromSparse=True),
                record=dict(pick['record'], note='多站同版原词与录音多处唱句时间一致'))


def choose(t, a, rows, matcher):
    """Use voice to locate the recording, and publications to select its text."""
    info = t['identity']
    records = rank(info, rows, a['duration'])
    pick = matcher.pick(t, a, records)
    if (not records or pick.get('mode') != 'online' or t.get('sidecar')
            or a.get('embedded') or t.get('localEdit') or pick.get('fromDatabase')):
        return pick
    pos = pick['which']
    initial = records[pos]
    if not release_id(initial):
        return pick
    words = {}
    def tokens(row):
        if id(row) not in words:
            words[id(row)] = _words(row)
        return words[id(row)]
    def compare(row):
        return _compare(row, rows, tokens)
    baseline = compare(initial)
    pick = _confirm_sparse(pick, initial, baseline, t, a)
    pick['sourceComparison'] = baseline
    if not initial.get('titleMatch') or initial.get('artistConflict'):
        return pick
    # A missing artist can leave several different performances with the
    # same title. Look for a mapped timeline across the actual recording.
    candidates = [m['i'] for m in pick.get('metrics', ())
                  if m.get('pass') and m['i'] != pos
                  and records[m['i']].get('titleMatch') and records[m['i']].get('versionMatch')
                  and not records[m['i']].get('artistConflict') and release_id(records[m['i']])]
    probed = {pos: pick}
    def match(i):
        if i not in probed:
            probe = matcher.pick(t, a, [records[i]])
            if probe.get('mode') == 'online' and probe.get('stats', {}).get('partial'):
                probe = _confirm_sparse(probe, records[i], compare(records[i]), t, a)
            probed[i] = (probe if probe.get('mode') == 'online' and
                         not probe.get('stats', {}).get('partial') else None)
        return probed[i]
    anchor = pos
    if not info.get('singer') and candidates and a.get('source') == 'asr':
        located = {}
        for i in [pos, *candidates]:
            row = records[i]
            if row.get('versionMatch') and row.get('syncedLyrics') and match(i):
                hits = _located(match(i), row, t, a)
                if hits:
                    located[i] = hits
        if located:
            anchor = max(located, key=located.get)
            candidates = [i for i,n in located.items() if n >= .9*located[anchor]]
    # First require the same release. A different singer or arrangement
    # cannot win by having more lyrics sites. Ties retain the better clock
    # when the words are identical, otherwise use a stable publication order.
    chosen = anchor
    summary = baseline if anchor == pos else compare(records[anchor])
    best = _quality(summary, records[anchor])
    for i in candidates:
        row = records[i]
        if (i == anchor or not _same_recording(records[anchor], row)
                or len(tokens(row)) < 12):
            continue
        other = compare(row)
        if other['count'] < 2:
            continue
        score = _quality(other, row)
        if (score > best or (score == best and tokens(row) != tokens(records[chosen])
                             and i < chosen)) and match(i):
            best, chosen, summary = score, i, other
    if chosen == pos or not match(chosen):
        return pick
    revised = match(chosen)
    revised['sourceComparison'] = summary
    revised['candidates'] = len(records)
    revised['reports'] = [(record, metrics, metrics.get('i') == chosen)
                          for record, metrics, _ in pick.get('reports', ())]
    revised['which'] = chosen
    revised['metrics'] = pick.get('metrics', [])
    return revised
