"""LRCLIB lookup for local dance edits. Only the title, artist, album or public ID
leave this process. Lyrics and the bounded HTTP response cache stay in RAM.

API reference: https://lrclib.net/docs.txt
"""
from __future__ import annotations

import collections
import copy
import email.utils
import http.client
import json
import math
import os
import random
import re
import ssl
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

_BASE = "https://lrclib.net/api/"
_HEADERS = {"User-Agent": "YunhuoDance/2.0 (http://127.0.0.1/)",
            "Accept": "application/json", "Accept-Encoding": "identity"}
_MUTEX = threading.RLock()
_CACHE = collections.OrderedDict()
_OPENER = None
_NEXT = 0.0
_OPTIONS = {}
_STATE = {}
_FAILED = 0

def configure(enabled=True, timeout=5, cache_size=32, cache_ttl=3600, max_requests=4):
    """Reset transient connection state. Preserve any service Retry-After deadline."""
    global _FAILED
    with _MUTEX:
        _OPTIONS.update(timeout=max(.5, min(30., float(timeout))),
                        cache_size=max(0, min(128, int(cache_size))),
                        cache_ttl=max(0., float(cache_ttl)),
                        max_requests=max(1, min(6, int(max_requests))))
        _STATE.update(enabled=bool(enabled), offline=not enabled,
                      reason="" if enabled else "已关闭联网", requests=0, hits=0,
                      retryable=False, rechecks=0, reconnects=0)
        _FAILED = 0
        _CACHE.clear()

configure()

def status():
    return dict(_STATE)

class _PersistentHeader(http.client.HTTPSConnection):
    # urllib normally requests Connection: close. Some proxies then terminate
    # chunked responses prematurely. urllib still closes each socket after use.
    def putheader(self, header, *values):
        if header.lower() == "connection":
            values = ("keep-alive",)
        return super().putheader(header, *values)

class _TLS(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PersistentHeader, req, context=self._context)

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def _read(route):
    global _OPENER
    if _OPENER is None:
        _OPENER = urllib.request.build_opener(
            _TLS(context=ssl.create_default_context()), _NoRedirect())
    req = urllib.request.Request(_BASE + route, headers=_HEADERS)
    with _OPENER.open(req, timeout=_OPTIONS["timeout"]) as response:
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            raise ValueError("Unexpected response")
        raw = response.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("Response too large")
    data = json.loads(raw)
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError("Unexpected response")
    return [r for obj in data[:32] if (r := _record(obj))]

def _duration(value):
    try:
        n = float(value)
    except (ValueError, OverflowError, TypeError):
        return 0.
    return n if math.isfinite(n) and 0 < n <= 86400 else 0.

def _record(obj):
    if not isinstance(obj, dict) or obj.get("instrumental"):
        return None
    ident = obj.get("id")
    if type(ident) is not int or not 0 < ident < 10**12:
        return None
    item = {"id": ident, "duration": _duration(obj.get("duration")),
            "hasWordSync": bool(obj.get("hasWordSync")), "instrumental": False}
    for key in ("trackName", "artistName", "albumName", "syncedLyrics", "plainLyrics"):
        value = obj.get(key)
        if key.endswith("Lyrics"):
            item[key] = value if isinstance(value, str) and len(value) <= 50000 and value.strip() else None
        else:
            item[key] = " ".join(value.split())[:256] if isinstance(value, str) else ""
    item["synced"] = bool(item["syncedLyrics"])
    # Preserve the source's independent word times and overlapping lines.
    # It is data only. Parse the restricted format after the release is chosen.
    payload = obj.get("lyricsfile")
    if (isinstance(payload, str) and 0 < len(payload) <= 512 * 1024
            and (item["hasWordSync"] or "end_ms:" in payload)):
        item["lyricsfile"] = payload
    return item if item["trackName"] and (item["synced"] or item["plainLyrics"]) else None

def _retry_seconds(header):
    try:
        value = float(header)
        if math.isfinite(value) and value >= 0:
            return value
    except (TypeError, ValueError, OverflowError):
        if header:
            try:
                return max(0., email.utils.parsedate_to_datetime(header).timestamp() - time.time())
            except (TypeError, ValueError, OverflowError, OSError):
                pass
    return 8.

def _stop(reason, *, retryable=False):
    _STATE.update(offline=True, reason=reason, retryable=retryable and not _STATE["reconnects"])
    return []

def _request(route, *, recheck=False, cancel=None):
    global _NEXT, _FAILED
    # Serialize even when multiple analysis workers submit songs concurrently.
    with _MUTEX:
        if not _STATE["enabled"]:
            return []
        now = time.monotonic()
        hit = _CACHE.get(route)
        if hit and now - hit[0] < _OPTIONS["cache_ttl"]:
            _STATE["hits"] += 1
            _CACHE.move_to_end(route)
            return copy.deepcopy(hit[1])
        reconnect = _STATE["offline"]
        if reconnect and not (recheck and _STATE["retryable"]):
            return []
        # The normal lookup already tried twice. Allow a single half-open
        # request per batch after a transport outage, with the same clock,
        # cache and counters. A refusal, TLS failure or throttling never
        # authorizes a reconnect. Ordinary extra searches have a separate cap.
        if recheck and not reconnect and (_STATE["reason"] or _STATE["rechecks"] >= 4):
            return []
        for attempt in range(1 if recheck else 2):
            wait = _NEXT - time.monotonic()
            if wait > (1 if recheck else 6):
                return []
            if wait > 0:
                time.sleep(wait)
            if cancel:
                cancel()
            if recheck:
                _STATE["reconnects" if reconnect else "rechecks"] += 1
                _STATE["retryable"] = False
            start = time.monotonic()
            _STATE["requests"] += 1
            try:
                rows = _read(route)
            except urllib.error.HTTPError as e:
                e.close()
                if e.code in (429, 503):
                    delay = _retry_seconds(e.headers.get("Retry-After"))
                    _NEXT = time.monotonic() + delay + random.uniform(.12, .36)
                    _STATE["reason"] = "歌词服务繁忙，已按要求暂停查询"
                    _STATE["retryable"] = False
                    if delay > 6 or attempt:
                        return []
                    continue
                if e.code in (401, 403, 407):
                    return _stop("歌词服务或代理拒绝访问")
                if e.code in (400, 404):
                    rows = []
                elif e.code >= 500:
                    _FAILED += 1
                    if _FAILED >= 2:
                        return _stop("歌词服务不可用，本次使用本地结果",
                                     retryable=e.code in (500, 502, 504))
                    continue
                else:
                    return []
            except (OSError, http.client.HTTPException, ValueError, RecursionError) as e:
                reason = getattr(e, "reason", e)
                if isinstance(reason, ssl.SSLCertVerificationError):
                    return _stop("HTTPS 证书验证失败，已切换到本地结果")
                _FAILED += 1
                if _FAILED >= 2:
                    return _stop("连续连接失败，已切换到本地结果",
                                 retryable=isinstance(reason, (OSError, http.client.HTTPException))
                                 and not isinstance(reason, ssl.SSLError))
                continue
            finally:
                _NEXT = max(_NEXT, start + .78, time.monotonic() + random.uniform(.25, .48))
            _FAILED = 0
            _STATE.update(reason="", offline=False, retryable=False)
            if _OPTIONS["cache_size"]:
                _CACHE[route] = (time.monotonic(), copy.deepcopy(rows))
                _CACHE.move_to_end(route)
                while len(_CACHE) > _OPTIONS["cache_size"]:
                    _CACHE.popitem(last=False)
            return rows
    return []

# Chinese titles and artists are indexed in both simplified and traditional
# forms. LCMapStringW is built into the supported Windows runtime.
def _han(value, traditional=False):
    if os.name != "nt" or not re.search("[\u3400-\u9fff]", value):
        return value
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(3 * len(value) + 4)
        flag = 0x04000000 if traditional else 0x02000000
        if ctypes.windll.kernel32.LCMapStringW(0x804, flag, value, -1, buf, len(buf)):
            return buf.value
    except (AttributeError, OSError, ValueError):
        pass
    return value

def _norm(value):
    # NFKD with all combining marks stripped conflates か/が and ハ/パ. Keep
    # composed Hangul and kana, folding Latin accents for Western catalogues.
    value = unicodedata.normalize("NFKC", _han(value)).casefold()
    value = re.sub(r'[\u00c0-\u024f\u1e00-\u1eff]',
                   lambda m: unicodedata.normalize("NFD",m[0]), value)
    return "".join(c for c in value if c.isalnum())

_STAMP = re.compile(r'[\[<]\d+:\d+(?:[.,:]\d+)?[\]>]|\[[A-Za-z]+:[^\]\n]*\]')
_KOREAN = re.compile(r'[\uac00-\ud7a3]')
_KANA = re.compile(r'[\u3041-\u3096\u30a1-\u30fa]')
_HAN = re.compile(r'[\u3400-\u9fff]')
_LATIN = re.compile('[a-zA-Z]')

def script(text):
    """Dominant writing system, not a language prediction or a search term."""
    text = unicodedata.normalize('NFKC',_STAMP.sub('',(text or '')[:50000]))
    ko,ja,han,latin=(len(p.findall(text)) for p in (_KOREAN,_KANA,_HAN,_LATIN))
    if ko>=6 and ko>ja and ko>=han*.5 and ko>=latin*.15:return 'ko'
    if ja>=5 and ja>=ko and ja>=latin*.12:return 'ja'
    if han>=6 and han>=latin*.23:return 'han'
    if latin>=18:return 'latin'
    return ''

def script_score(rec, wanted):
    """Keep a same-script candidate in the shortlist even for common titles."""
    if not wanted:return 0
    text=rec.get('syncedLyrics') or rec.get('plainLyrics') or ''
    ref=script(text)
    if not ref:return 0
    if ref==wanted:return 1
    # Mixed-language performances and translations need local alignment.
    pattern={'ko':_KOREAN,'ja':_KANA,'han':_HAN,'latin':_LATIN}.get(wanted)
    if pattern and len(pattern.findall(_STAMP.sub('',text)))>=12:return 0
    return -1

def _safe(value):
    value = unicodedata.normalize("NFKC", str(value or "")).strip()
    if len(value) > 180 or re.search(
            r"[\x00-\x1f\\]|://|(?:^|\s)(?:[A-Za-z]:[/\\]|www\.|~[/\\])|^/|"
            r"\S+@\S+\.\w+|\b1[3-9][0-9]{9}\b|\b[0-9a-fA-F]{32,}\b", value):
        return ""
    return " ".join(value.split())

_SEP = re.compile(r"\s*(?:、|，|,|;|/|&|×|\||\s+_\s+|\s+(?:feat\.?|ft\.?|featuring|x)\s+)\s*", re.I)
_ART = (
 "周杰伦|Jay Chou", "张韶涵|Angela Chang", "林俊杰|JJ Lin", "孙燕姿|Stefanie Sun|Sun Yanzi",
 "陈奕迅|Eason Chan", "蔡依林|Jolin Tsai", "王心凌|Cyndi Wang", "王菲|Faye Wong",
 "梁静茹|Fish Leong", "莫文蔚|Karen Mok", "汪苏泷|Silence Wang", "鹿晗|Lu Han",
 "毛不易|Mao Buyi", "邓紫棋|G.E.M.", "万妮达|Vinida|Vinida Weng", "潘玮柏|Wilber Pan|Will Pan",
 "告五人|Accusefive", "郭采洁|Amber Kuo", "凤凰传奇|Phoenix Legend", "陈粒|Chen Li",
 "阿云嘎|Ayanga", "江海迦|AGA", "鞠婧祎|Ju Jingyi", "五月天|Mayday", "张学友|Jacky Cheung",
 "张惠妹|A-Mei", "刘德华|Andy Lau", "萧敬腾|Jam Hsiao", "徐佳莹|LaLa Hsu",
 "陶喆|David Tao", "田馥甄|Hebe Tien", "许美静|Mavis Hee", "林宥嘉|Yoga Lin",
 "张信哲|Jeff Chang", "孙耀威|Eric Suen", "刘若英|Rene Liu", "李荣浩|Ronghao Li",
 "아이유|IU|李知恩", "방탄소년단|BTS|防弹少年团", "블랙핑크|BLACKPINK",
 "트와이스|TWICE", "소녀시대|Girls' Generation|少女时代", "뉴진스|NewJeans",
 "米津玄師|Kenshi Yonezu", "宇多田ヒカル|Hikaru Utada|Utada Hikaru",
 "ヨアソビ|YOASOBI", "あいみょん|Aimyon", "藤井風|Fujii Kaze",
)
_ALIASES = {_norm(a): group.split("|") for group in _ART for a in group.split("|")}
_DANCE = r"(?:慢三|中三|快三|慢四|中四|快四|并四|平四|伦巴|探戈|华尔兹|维也纳华尔兹|吉特巴|牛仔舞?|桑巴|集体恰恰|恰恰|蒙古舞|迪斯科|水兵舞|交谊舞|国标舞|青春\d+步|\d+步|广场舞|狐步|快步|华尔滋|布鲁斯)"
_VERSION = re.compile(r"剪[辑切接短]|截取|节选|片段|舞会|舞曲|配乐|伴奏|重制|加速|减速|慢速|升调|降调|现场|短版|原版|翻唱|串烧|混音|[分秒]钟?版|"
                      r"版本|特[别製]版|精简版|电影版|舞蹈版|DJ版|纯享版|(?:\d{1,3}\s*)?bpm|"
                      r"\blive\b|\bremix\b|\bcover\b|\b(?:radio )?edit\b|\bversion\b|"
                      r"sped up|slowed|remaster|acoustic|\bfeat\.?\s|\bft\.?\s|"+_DANCE, re.I)
_META = re.compile(r"\.com\b|公众号|网盘|下载|音质提升|环绕|HBDC|歌单未标注|未知歌手|unknown artist|佚名|^unknown$|^群星$|^无$|^本地舞曲$|分享者|推荐人", re.I)

def _clean(title, singer):
    t, s = _safe(title), _safe(singer)
    t = re.sub(r"\.(mp3|flac|m4a|ogg|wav|aac)$", "", t, flags=re.I)
    t = re.sub(r"^\s*\d{1,3}\s*(?:[._、-]\s*|\s+(?="+_DANCE+r"))(?!hz\b)(?=\D)", "", t, flags=re.I)
    t = re.sub(r"^\s*[\[(]?"+_DANCE+r"[\])]?\s*(?:[-_—:·]+\s*|\s+)", "", t)
    t = re.sub(r"^[《](.*)[》]$", r"\1", t.strip())
    t = re.sub(r"[\[(]([^\[\]()]*)[\])]", lambda m: "" if _VERSION.search(_han(m[1])) else m[0], t)
    t = re.sub(r"\s*[-_— ]?(?:剪辑版|剪接版|删减版|加速版|降调版|舞会版|短版|\d{2,3}\s*bpm|remix|radio edit)\s*$", "", t, flags=re.I)
    if _META.search(s):
        s = ""
    t = t.strip("-_·— ")
    # Only consume a hyphenated field if it agrees with the supplied artist
    # or an artist alias. Otherwise keep the title (including hyphens) intact.
    fields = re.split(r"\s*[-_]\s*", t)
    if len(fields) >= 2:
        if s and _norm(fields[-1]) == _norm(s):
            t = "-".join(fields[:-1]).strip()
        elif s and _norm(fields[0]) == _norm(s):
            t = "-".join(fields[1:]).strip()
        elif not s and _norm(fields[0]) in _ALIASES:
            t, s = "-".join(fields[1:]).strip(), fields[0]
        elif not s and _norm(fields[-1]) in _ALIASES:
            t, s = "-".join(fields[:-1]).strip(), fields[-1]
    return t, [a.strip() for a in _SEP.split(s) if _norm(a) and not _META.search(a)]

def _variants(artists):
    return list(dict.fromkeys(a for artist in artists for spelling in _spellings(artist)
            for a in [spelling, *_ALIASES.get(_norm(spelling), [])] if a))

def _spellings(value):
    # Alternate native title in brackets, e.g. "Good Day (좋은 날)".
    # Do not promote arbitrary subtitles, version names or featured artists.
    value=unicodedata.normalize('NFKC',value).strip()
    match=re.fullmatch(r'([^()\[\]]+?)\s*[\[(]([^()\[\]]+)[\])]',value)
    if not match:return [value]
    left,right=(x.strip() for x in match.groups())
    if not left or not right or _VERSION.search(right):return [value]
    def east(x):return bool(_KOREAN.search(x) or _KANA.search(x) or _HAN.search(x))
    if east(left)==east(right) or not _LATIN.search(right if east(left) else left):return [value]
    return [value,left,right]

def title_matches(a,b):
    return bool(({_norm(x) for x in _spellings(a)} & {_norm(x) for x in _spellings(b)})-{''})

_VERB_TITLE = re.compile(
    r"([a-z]{3,22})(\s+(?:with|without|on|in|into|at|by|from|for|along|over|through|"
    r"around|under|beside|across|to|upon|like)\s+[a-z0-9].*)", re.I | re.ASCII)

def title_forms(title):
    """Bounded base/participle search leads for a multiword artist query.

    Do not relax title_matches. A spelling here alone is insufficient to
    identify a recording, particularly for one-word titles and covers.
    """
    m=_VERB_TITLE.fullmatch(_safe(title))
    if not m:return []
    word,tail=m[1].lower(),m[2]
    if word.endswith('ing') and len(word)>=5:
        stem=word[:-3]
        if stem.endswith(('nn','pp','tt','mm','gg','bb','dd')):
            variants=[stem[:-1],stem]
        elif stem.endswith(('c','v','k','s','z','t','g','d','r','m')):
            variants=[stem+'e',stem]
        else:
            variants=[stem,stem+'e']
    elif word.endswith('ie'):
        variants=[word[:-2]+'ying']
    elif word.endswith('e') and not word.endswith(('ee','ye','oe')):
        variants=[word[:-1]+'ing']
    elif re.fullmatch('[^aeiou][aeiou][bdfgmnprt]',word):
        variants=[word+word[-1]+'ing']
    else:variants=[word+'ing']
    return [(v.capitalize() if m[1][0].isupper() else v)+tail for v in variants]

def title_form_match(a,b):
    return any(_norm(other)==_norm(b) for other in title_forms(a))

def _queries(title, artists):
    names = _variants(artists)
    short = re.sub(r"\([^)]*\)|\[[^]]*\]", "", title).strip()
    if short == title:
        mixed = re.match(r"([\u3400-\u9fff]{2,})\s*[A-Za-z].*", title)
        if mixed:
            short = mixed[1]
    traditional, simplified = _han(title, True), _han(title)
    choices = [(title, names[0] if names else "")]
    choices.extend((x,names[0] if names else '') for x in _spellings(title)[1:])
    if names:
        choices.extend((x,names[0]) for x in title_forms(title))
    choices.append((title, ""))
    for other in [traditional, simplified, short]:
        if other != title and _norm(other):
            choices.append((other, ""))
    choices.extend((title, alt) for alt in names[1:3])
    return list(dict.fromkeys(choices))

def _rank(data, title, artists, duration, wanted=''):
    want = _norm(title)
    aliases = [_norm(a) for a in _variants(artists)]
    ranked = []
    for obj in data:
        got, who = _norm(obj["trackName"]), _norm(obj["artistName"])
        if not want or not got or _META.search(obj["artistName"]+" "+obj["albumName"]):
            continue
        credits = {_norm(a) for a in _variants(_clean('',obj["artistName"])[1])}
        artist = bool(artists and any(a == who or a in credits for a in aliases))
        exact = title_matches(title,obj["trackName"])
        close = (len(want)>=2 and got.startswith(want) and len(got)<=len(want)+14 or
                 len(got)>=2 and want.startswith(got) and len(want)<=len(got)+14)
        related=artist and title_form_match(title,_clean(obj["trackName"],obj["artistName"])[0])
        if not exact and not related and not (close and (artist or not artists or len(want)>=4)):
            continue
        length = obj["duration"]
        delta = abs(length-duration) if length and duration else 999
        variant = bool(_VERSION.search(obj["trackName"]+" "+obj["albumName"]))
        duet = len(artists)>1 and all(any(_norm(a) in who for a in _variants([person])) for person in artists)
        flags = []
        if not artist: flags.append("歌手信息需核对")
        if variant: flags.append("不同演唱或编曲版本")
        if delta > 5: flags.append("时长有差异")
        record = dict(obj, artistMatch=artist, uncertain=bool(flags),
                      variant=variant, note="；".join(flags))
        priority = (not artist, -script_score(obj,wanted), not obj["synced"], not exact, not duet, variant,
                    delta>5, length<duration-8, delta, -obj["id"])
        ranked.append((priority, record))
    return [r for _,r in sorted(ranked, key=lambda x:x[0])]

def lookup(title, singer, duration, hints=None, album="", wanted=""):
    """Get candidates for separate local alignment, never use time proximity alone.

    Hints identify prior records verified against this audio, so never infer them
    from the song's position in another event. Pass no hints to search by name.
    """
    if not _STATE["enabled"]:
        return []
    duration = _duration(duration)
    title, artists = _clean(title, singer)
    used = 0
    for hint in (hints or [])[:2]:
        value = hint.get("id") if isinstance(hint, dict) else hint
        if not re.fullmatch("[1-9][0-9]{0,11}", str(value)):
            continue
        used += 1
        rows = _request("get/"+str(value))
        if rows and rows[0]["id"] == int(value):
            rec = rows[0]
            ranked = _rank([rec], title, artists, duration, wanted)
            return ranked or [dict(rec, artistMatch=False, uncertain=True, note="参考版本，需核对实唱")]
        if used >= _OPTIONS["max_requests"]:
            return []
    if not _norm(title) or _META.search(title):
        return []
    candidates = {}
    queries=[(x,y,'') for x,y in _queries(title,artists)]
    album=_safe(album)
    if album and artists:
        queries.insert(0,(title,artists[0],album))
    for track,artist,al in queries:
        if used >= _OPTIONS["max_requests"] or _STATE["offline"] or _NEXT-time.monotonic()>6:
            break
        params = {"track_name": track}
        if artist:
            params["artist_name"] = artist
        if al:params["album_name"]=al
        route = "search?" + urllib.parse.urlencode(params)
        used += 1
        rows = _request(route)
        candidates.update((r["id"], r) for r in rows)
        ranked = _rank(candidates.values(), title, artists, duration, wanted)
        if any(r["synced"] and (r["artistMatch"] or not artists) and
               script_score(r,wanted)>=0 for r in ranked):
            break
    ranked = _rank(candidates.values(), title, artists, duration, wanted)
    result, lyrics_seen = [], set()
    for r in ranked:
        content = r["syncedLyrics"] or r["plainLyrics"]
        # Different clocks, missing words in the synced field, and separate
        # word-synchronised layouts of the same text all warrant comparison.
        content = (_norm(r["artistName"]),_norm(r["trackName"]),content,
                   r.get("plainLyrics"),r.get("lyricsfile"),r.get("duration"))
        if content in lyrics_seen:
            continue
        result.append(r)
        lyrics_seen.add(content)
        if len(result) == 6:
            break
    return result

def recheck(title, singer, duration, wanted, cancel):
    """One metadata-only lookup for a recording still without lyrics."""
    title, artists = _clean(title, singer)
    if not _norm(title) or _META.search(title) or not artists or not wanted:
        return []
    cancel()
    with _MUTEX:
        # Recover the primary query after an outage. Otherwise use the
        # combined search index, which was not queried by lookup().
        params = ({"track_name": title, "artist_name": artists[0]}
                  if _STATE["offline"] else {"q": title + " " + artists[0]})
        data = _request("search?" + urllib.parse.urlencode(params), recheck=True, cancel=cancel)
    ranked = _rank(data, title, artists, _duration(duration), wanted)
    return [r for r in ranked if r["artistMatch"] and r["synced"]
            and title_matches(title, r["trackName"]) and script_score(r, wanted) == 1][:4]

