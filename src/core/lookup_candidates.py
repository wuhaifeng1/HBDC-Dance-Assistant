"""In-memory provider records, before limiting expensive audio comparisons."""
from collections import defaultdict
import hashlib

import online
from identity import artist_score, score
from lyric_sources import _same_release
from matching import release_id, source_digest


def _same_recording(a,b):
    return _same_release(a,b,strict_artist=True)


def pool(info, rows, seconds):
    """Keep distinct publications even with identical words and timestamps.

    Matching releases can corroborate text. They are not extra votes for an
    arbitrary line clock. All payload fields stay intact for binding the exact
    version the matcher used, including revisions of the same catalogue id.
    """
    seen=set()
    groups=defaultdict(list)
    records=[]
    for row in rows:
        release=release_id(row)
        if not release or not row.get('trackName') or row.get('instrumental'):
            continue
        body=row.get('syncedLyrics') or row.get('plainLyrics')
        if not isinstance(body,str) or not body.strip():
            continue
        key=(*release,source_digest(row))
        if key in seen:continue
        seen.add(key)
        text=online._norm(online._STAMP.sub('',body))
        if not text:continue
        candidate=score(info,row,seconds)
        title=online._clean(candidate['trackName'],candidate['artistName'])[0]
        if (candidate['versionMatch'] and artist_score(info['singer'],candidate['artistName'])==1.
                and online.title_form_match(info['title'],title)):
            aliases=info.setdefault('alternates',[])
            if not any(online.title_matches(x,title) for x in aliases):
                aliases.append(title)
        group=hashlib.sha256(text.encode('utf8')).hexdigest()
        candidate['textGroup']=group
        groups[group].append(candidate)
        records.append(candidate)
    for record in records:
        providers={record['provider']}
        for other in groups[record['textGroup']]:
            if other['provider'] not in providers and _same_recording(record,other):
                providers.add(other['provider'])
        record['textProviders']=sorted(providers)
    return records
