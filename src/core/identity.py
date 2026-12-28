"""Build a search identity without changing the titles or order in the source playlist."""
import re,unicodedata,difflib
from pathlib import Path
from mutagen import File
import online as lr
def field(t):
    return lr._safe(t)[:140]
def usable(s):
    s=field(s)
    if not s or lr._META.search(s) or re.search(r'曲库|舞协|俱乐部|推荐|制作|剪辑者|^HBDC\b|^未知|音乐合集|群星|Various Artists|未命名|^track \d+$',s,re.I):return ''
    return s
def norm(t):return lr._norm(str(t or ''))
def version(title):
    t=field(title).casefold()
    return {k for k,r in [
        ('现场',r'\blive\b|现场|演唱会'),('翻唱',r'\bcover\b|翻唱'),('混音',r'(?<![a-z])(?:re)?mix(?![a-z])|混音|dj(?:版|\b)'),
        ('伴奏',r'伴奏|instrumental|off vocal|纯音乐|karaoke'),
        ('粤语',r'粤[语語]|cantonese'),('国语',r'[国國][语語]|普通话|mandarin'),
        ('英文',r'英[文语語]版|english ver'),('不插电',r'acoustic|不插电'),
        ('日文',r'日[文语語]版|日本語(?:版|ver)|\b(?:japan(?:ese)?|jpn|jp) ver'),
        ('韩文',r'[韩韓][文语語]版|한국어(?:판| 버전)|\b(?:korean|kor|kr) ver')
    ] if re.search(r,t)}
def metadata(t):
    tag={}
    try:tag=File(t['path'],easy=True) or {}
    except Exception:pass
    def get(k):
        v=tag.get(k,[])
        return field(v[0]) if v else ''
    # Only explicit credits are search terms. Club notes and stage directions
    # remain local. Version terms are used to rank candidate recordings.
    remarks=str(t.get('remarks') or '')
    def credit(names):
        hint=re.search(r'(?:^|[\s；;,，])(?:'+names+r')\s*[:：=]\s*([^；;，,\n]+)',remarks,re.I)
        return usable(hint[1].strip(' 《》')) if hint else ''
    artist=usable(t.get('singer')) or usable(get('artist')) or usable(get('albumartist')) or credit('演唱者?|歌手|艺人|artist')
    album=usable(t.get('album')) or usable(get('album'))
    original=field(t['title'])
    song,people=lr._clean(original,artist)
    if not song or re.fullmatch(r"(?:\d{1,2}[:分'′]\d{1,2}['′秒″]*|\d+分钟?)(?:版)?|(?:track|未命名|音轨)[ -]?\d+",song,re.I):
        dance=usable(t['dance'])
        song=dance if dance and not re.fullmatch(lr._DANCE+'|舞曲',dance) else ''
    choices=[]
    for v in [song,credit('原曲名?|曲名|歌名|title'),get('title'),Path(t['filename']).stem]:
        v=field(v)
        if not v:continue
        if v!=song:
            # Imported dance packages sometimes prepend a second playlist index.
            v=re.sub(r"^(?:\d{1,4}[._、 -]+){1,2}(?=\D)",'',v)
            for prefix in [t['dance'],artist]:
                if prefix:v=re.sub('^'+re.escape(prefix)+r'\s*[-—_ ]+','',v,flags=re.I)
            if artist:v=re.sub(r'[-—_ ]+'+re.escape(artist)+r'-?$','',v,flags=re.I)
            v=lr._clean(v,artist)[0]
        if not v or lr._META.search(v) or not norm(v) or re.search(r'推荐|曲库|^舞曲$|^\d+[\x27′:分]\d+',v):continue
        if norm(v) not in {norm(x) for x in choices}:choices.append(v)
    return dict(title=(choices or [''])[0],singer=artist,album=album,dance=field(t['dance']),
                tags=version(original)|version(remarks)|version(get('title')),alternates=choices[1:3],
                cutTag=bool(re.search(r'剪辑|剪切|裁剪|混剪|拼接|短版|\bradio edit\b',
                                      ' '.join((original,get('artist'),get('title'),get('albumartist'),remarks)),re.I)),
                edited=bool(re.search(r'剪辑|剪切|裁剪|混剪|拼接|短版|分钟|秒版|减速|加速|变速|[0-9]倍速|\bedit(?:ed)?\b|bpm|(?:^|[\s_（(-])剪(?:版)?(?=$|[\s_）)-])',
                                      original+' '+Path(t.get('filename') or '').stem+' '+remarks,re.I)))
def similar(a,b):
    a,b=norm(a),norm(b)
    return 0 if not a or not b else difflib.SequenceMatcher(None,a,b,autojunk=False).ratio()
def artist_score(singer,other):
    lhs=lr._clean('',singer)[1]
    rhs=lr._clean('',other)[1]
    if not lhs or not rhs:return None
    def variants(name):return set(map(norm,lr._variants([name])))
    if norm(singer)==norm(other):return 1.
    # Some digital credits concatenate native and romanized aliases, with no separator.
    def bilingual(one,two):
        if len(one)!=1 or len(two)!=1:return False
        a=variants(one[0]);v=norm(two[0])
        return any(x!=y and x+y==v for x in a for y in a)
    if bilingual(lhs,rhs) or bilingual(rhs,lhs):return 1.
    rnames=set().union(*(variants(x) for x in rhs))
    found=sum(bool(variants(x)&rnames) for x in lhs)
    if found:return found/max(len(lhs),len(rhs))*.28+found/len(lhs)*.72
    return max(similar(x,y) for x in lhs for y in rhs)*.7
def score(info,candidate,seconds):
    c=candidate
    title=lr._clean(c['trackName'],c['artistName'])[0]
    tags=version(c['trackName'])|version(c.get('albumName') or '')
    ts=1. if lr.title_matches(info['title'],title) else max(similar(info['title'],title),similar(info['title'],c['trackName']))
    who=artist_score(info['singer'],c['artistName'])
    if who==1. and tags==info['tags'] and lr.title_form_match(info['title'],title):
        # An attested grammatical variant is a strong lead, never as strong
        # as the exact title. Do not alias covers, remixes or unknown singers.
        ts=max(ts,.96)
    album=usable(c.get('albumName'))
    record_album=similar(info['album'],album) if info['album'] and album else None
    # Two metadata estimates; a club compilation tag or missing album cannot veto a recording.
    if who is not None:
        base=.5*ts+.5*who
        if record_album is not None:base=max(base,.50*ts+.35*who+.15*record_album)
    else:base=(.7*ts+.3*record_album if record_album is not None else .83*ts)
    flags=[]
    if who is not None and who<.72:flags.append('演唱者不同或别名未确认')
    if not info['singer']:flags.append('原歌单缺演唱者')
    if ts<.75:flags.append('曲名有差异')
    if info['tags']!=tags:
        flags.append('演唱或编曲版本需核对')
        base-=.12
    if '伴奏' in tags and '伴奏' not in info['tags']:base-=.35
    # Source is often longer than the dance edit. Duration contributes a small bonus only.
    delta=(c.get('duration') or 0)-seconds
    bonus=0.
    if c.get('duration'):
        if abs(delta)<=5:bonus=.06
        elif delta>0:bonus=.035 if info['edited'] else .014
        elif delta < -12:flags.append('候选录音较短')
    if abs(delta)>8 and c.get('duration'):flags.append('时长有差异')
    if info.get('pulse') and ts>=.75 and (who is None or who>=.72):
        # Compare explicit tempo/meter annotations, including bars per minute.
        bpm,meter=info['pulse']
        text=c['trackName']+' '+album
        tempo=re.search(r'\b(\d{2,3})\s*(bpm|mpm)\b',text,re.I)
        if tempo:
            ref=int(tempo[1])*(meter if tempo[2].lower()=='mpm' else 1)
            if abs(ref-bpm)<=2:bonus+=.045
            elif abs(ref-bpm)>8:bonus-=.055
        if re.search(r'\bwaltz\b|华尔兹|圆舞曲',text,re.I):
            bonus+=.035 if meter==3 else -.04
        if '混音' in version(album) and '混音' not in info['tags'] and info.get('album')!=album:
            bonus-=.06
    return dict(c,versionMatch=info['tags']==tags,metaScore=round(max(0,min(1,base*.94+bonus)),4),artistMatch=who is not None and who>=.72,
                titleMatch=ts>=.75,artistConflict=who is not None and who<.72,note='，'.join(flags))
def rank(info,rows,seconds):
    items=[]
    for x in rows:
        if not x.get('trackName') or not (x.get('plainLyrics') or x.get('syncedLyrics')):continue
        items.append(score(info,x,seconds))
    items.sort(key=lambda c:-(c['metaScore']+.018*int(bool(c.get('synced')))+.07*lr.script_score(c,info.get('script'))))
    out=[];seen=set()
    for c in items:
        text=c.get('syncedLyrics') or c.get('plainLyrics')
        # Keep genuinely different texts even for identical metadata, collapse reissues.
        sig=re.sub(r'\[[^\]\n]{1,24}\]|<[^>\n]{1,24}>|\s+','',text).casefold()
        # Same text can have materially different line times for different
        # recordings. Retain the distinct timelines for the timing check.
        timeline=tuple(re.findall(r'\[\d+:\d+(?:[.:]\d+)?\]',text)) if c.get('synced') else ()
        k=(sig,norm(c['artistName']),bool(c.get('synced')),timeline)
        if k in seen:continue
        seen.add(k);out.append(c)
    return out[:10]
