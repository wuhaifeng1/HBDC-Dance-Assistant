"""Public video metadata hints for ambiguous dance edits.

Only submit sanitized title/artist/dance as public keywords. Never open
result URLs, evaluate page scripts or fetch audio. A hint is not proof
of a recording or language. Callers must independently verify the lyrics.
"""
import collections
import html
import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

_LOCK = threading.RLock()
_REPORT = dict(requests=0, message="", hints=0)
_BLOCKED = {}
_NEXT = {}
_CACHE = collections.OrderedDict()
_BILI = "https://search.bilibili.com/all?keyword="
_SO = "https://www.so.com/s?q="
_quote = urllib.parse.quote


def status():
    with _LOCK:
        return dict(_REPORT)


def _safe(text, limit=85):
    if not isinstance(text, str):
        return ""
    text = unicodedata.normalize("NFKC", text).strip()
    if (len(text) > limit or re.search(
            r'[\x00-\x1f\\<>@]|https?[:/]|www\.|\.com\b|[a-zA-Z]:/|^\W*/|'
            r'\d{9,}|[a-fA-F0-9]{28,}|site:|\.mp3\b|请关注|订阅|微信|私信', text, re.I)):
        return ""
    return " ".join(text.split())


def _query(title, singer, dance):
    title, singer, dance = _safe(title), _safe(singer, 64), _safe(dance, 24)
    if re.search(r'剪辑|推荐|舞协|俱乐部|制作|曲库|HBDC|未知歌手', singer, re.I):
        singer = ""
    if not title or not any(c.isalnum() for c in title):
        return "", "", ""
    return title, singer, dance if dance not in ("舞曲","整场") else ""


def links(title, singer="", dance=""):
    title, singer, dance = _query(title, singer, dance)
    if not title:
        return {}
    full = " ".join(dict.fromkeys(i for i in (title, singer, dance) if i))
    base = " ".join(i for i in (title, singer) if i)
    return {
        "B站": _BILI + _quote(full),
        "抖音": "https://www.douyin.com/search/" + _quote(full+" BGM", safe=""),
        "汽水音乐": _SO + _quote(base+" 歌曲 site:douyin.com/qishui/song", safe=""),
        "网页": "https://cn.bing.com/search?q=" + _quote(full+" 舞曲 原曲", safe=""),
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect())


def _fetch(provider, url):
    if provider in _BLOCKED:
        return ""
    delay = _NEXT.get(provider, 0) - time.monotonic()
    if delay > 0:
        time.sleep(min(delay, 1.5))
    _NEXT[provider] = time.monotonic() + 1.5
    _REPORT["requests"] += 1
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "YunhuoDance/2.0 (local lyric matcher)",
            "Accept": "text/html", "Accept-Encoding": "identity"})
        with _OPENER.open(req, timeout=3.2) as r:
            if r.status != 200 or r.headers.get_content_type() != "text/html":
                raise ValueError()
            body = r.read(1500001)
            if len(body) > 1500000:
                raise ValueError()
            data = body.decode("utf-8", "replace")
            if re.search(r'<title[^>]*>[^<]{0,60}(?:验证|拦截|登录|Captcha)', data, re.I):
                raise ValueError()
            return data
    except urllib.error.HTTPError as e:
        _BLOCKED[provider] = "HTTP %d" % e.code
        e.close()
    except Exception:
        _BLOCKED[provider] = "请求不可用"
    return ""


def _clean(s):
    return html.unescape(re.sub("<[^>]{1,200}>", "", s)).strip()


def _norm(s):
    return "".join(c for c in unicodedata.normalize("NFKD", s).lower() if c.isalnum())


_CREDIT = re.compile(r'(?:歌手|演唱|原唱|翻唱|singer|artist)\s*[:：]\s*([^\n\r|，。;；#【]{1,55})', re.I)
_MUSIC = re.compile(r'(?:歌曲名?|音乐|BGM|原曲|配乐|曲名|正在播放|song|music)\s*[:：]\s*[《“]?([^》”\r\n,，。;；#【]{1,70})', re.I)
_LITERAL = r'"(?:[^"\\]|\\.){0,4800}"'
_BILI_DESC = re.compile(r'bvid:"(BV[A-Za-z0-9]{10})",title:('+_LITERAL+r'),description:('+_LITERAL+r')')
_BILI_CARD = re.compile(r'<a [^>]{0,550}?href="(?:https:)?//www\.bilibili\.com/video/(BV[A-Za-z0-9]{10})/?"[^>]*>\s*<h3[^>]*>(.{1,450}?)</h3>')
_DOUYIN = re.compile(r'(?:data-mdurl|href)="https://(?:www\.|m\.)?douyin\.com/((?:qishui/song|music|video|note)/\d{8,23})/?(?:\?[^"]{0,280})?"[^>]{0,900}>(.{1,480}?)</a>\s*</h3>')


def _credits(caption, description, wanted):
    text = description[:660] + "\n" + caption
    key = _norm(wanted)
    if len(key)<2 or key not in _norm(text):
        return
    artist, song = _CREDIT.search(text), _MUSIC.search(text)
    if artist or song:
        name = song[1].strip() if song else wanted
        name = re.split(r'\s*(?:歌手|演唱|原唱|编舞|舞者|曲名|剪辑)[:：]',name)[0]
        who = re.split(r'\s*(?:音乐|编舞|拍摄|舞者|剪辑|后期|导师|曲名)[:：]',artist[1])[0] if artist else ""
        if not who and " - " in name:
            a,b = name.split(" - ",1)
            if key == _norm(b):
                name,who=b,a
            elif key == _norm(a):
                name,who=a,b
        # Only let a different title through with an explicit music credit
        # for a matching dance, not a list of unrelated song names.
        if (name and (key == _norm(name) or
                (song and key in _norm(caption) and len(_MUSIC.findall(text)) == 1))):
            yield name,who
    short = re.sub(r"^(?:【[^】]+】\s*)+", "", caption)
    field = re.match(r'^([\w·. &、-]{1,30})\s*《([^》]{1,65})》', short)
    if field and _norm(field[2]) == key:
        yield field[2],field[1]


def _bili(data, title):
    seen = set()
    candidates = []
    for match in _BILI_DESC.finditer(data):
        bv, heading, desc = match.groups()
        try:
            heading, desc = _clean(json.loads(heading)), _clean(json.loads(desc))
        except (ValueError,UnicodeError):
            continue
        seen.add(bv)
        priority = (0 if _CREDIT.search(desc) and _MUSIC.search(desc) else
                    1 if _CREDIT.search(desc) else 2)
        if re.search(r"翻唱|AI改编|AI翻|指弹|翻弹|二创|伴奏",heading+" "+desc):
            priority += 3
        for t,a in _credits(heading,desc,title):
            candidates.append((priority + (2 if not a else 0), t,a,bv))
    for _,t,a,bv in sorted(candidates,key=lambda row:row[0]):
        yield t,a,"B站","https://www.bilibili.com/video/"+bv+"/"
    for bv, heading in _BILI_CARD.findall(data):
        if bv not in seen:
            for t,a in _credits(_clean(heading),"",title):
                yield t,a,"B站","https://www.bilibili.com/video/"+bv+"/"


def _douyin(data,title):
    for path, label in _DOUYIN.findall(data):
        caption = _clean(label)
        key = _norm(title)
        if len(key)<2 or key not in _norm(caption):
            continue
        url = "https://www.douyin.com/"+path
        if path.startswith("qishui/"):
            m = re.match(r'^(.{1,80}?)_歌词_(.{1,48}?)的歌曲_',caption)
            if m and key in _norm(m[1]):
                yield m[1],m[2],"汽水音乐",url
        elif path.startswith("music/"):
            m = re.match(r'^(.{1,80}?)-([^-]{1,48})-.*?在线试听',caption)
            if m and key in _norm(m[1]):
                yield m[1],m[2],"抖音",url
        else:
            for t,a in _credits(re.sub(r'\s*-\s*抖音$', '',caption),"",title):
                yield t,a,"抖音",url


def lookup(title,singer="",dance=""):
    title,singer,dance = _query(title,singer,dance)
    if not title:
        return []
    key = title,singer,dance
    with _LOCK:
        if key in _CACHE:
            return [r.copy() for r in _CACHE[key]]
        found = []
        seen = set()
        base = " ".join(i for i in (title,singer) if i)
        pairs = [
            ("B站", _BILI + _quote(" ".join(dict.fromkeys(x for x in (title,singer or dance) if x))), _bili),
            ("抖音公开索引", _SO + _quote(base + " 歌曲 site:douyin.com"), _douyin)]
        for provider, url, parse in pairs:
            data = _fetch(provider,url)
            if not data:
                continue
            count = 0
            for t,a,origin,link in parse(data,title):
                t, a = _safe(t), _safe(a,42)
                if not _norm(t) or (not _norm(a) and _norm(t)==_norm(title)):
                    continue
                if re.search(r'舞蹈|音乐|推荐|首|原声|舞曲|编舞|剪辑|完整版|纯享|伴奏|现场|^\d+$|'
                             r'歌曲|演唱|翻唱|经典|演绎|深情|独唱|搬运|劲爆|直播|跳舞|指弹|翻弹|舞者|教学|'
                             r'口琴|歌词|翻跳|好听|老师|全网|抖音|视频|实录|金曲|演奏|[，。!?！？]|[\u3400-\u9fff]{8,}',a):
                    continue
                try:
                    (a+t).encode("utf-8")
                except UnicodeError:
                    continue
                identity = _norm(t),_norm(a)
                if identity in seen:
                    continue
                seen.add(identity)
                found.append(dict(trackName=t,artistName=a,provider=origin,url=link))
                count+=1
                if count>=3:
                    break
        _CACHE[key]=found
        if len(_CACHE)>80:
            _CACHE.popitem(last=False)
        _REPORT["hints"]+=len(found)
        _REPORT["message"]="、".join(k+" "+v for k,v in _BLOCKED.items()) or "仅使用公开音乐署名作线索"
        return [r.copy() for r in found]
