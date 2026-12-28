"""Read a SongList or plain music folder. Never run or unpack a supplied executable."""
from pathlib import Path,PurePosixPath
import contextlib,datetime,hashlib,json,os,re,shutil,stat,unicodedata,zipfile
from mutagen import File as Metadata

AUDIO={'.mp3','.wav','.flac','.ogg'}
TEXT=['.lrc','.yrc','.qrc','.srt','.vtt','.txt']
CHOICES='player-resources/web_ui/dance_choices.js'
# Original SongList categories, used when only manifest.json or audio survives.
DEFAULT_GROUP=frozenset(('花火16步','青春16步','32步','64步','兔子舞','集体恰恰','蒙古舞','玛卡琳娜','阿拉伯之夜'))
OTHER_DANCES=frozenset(('快三','中三','慢三','快四','中四','慢四','并四','平四','吉特巴','伦巴','恰恰','探戈','华尔兹','桑巴','维也纳华尔兹','牛仔','狐步','快步','国标','拉丁','维也纳','国标伦巴','国标恰恰','斗牛'))
def dance_key(value):
    return unicodedata.normalize('NFKC',value).strip().casefold()
def group_dances(src,base):
    """Read only literal categories from the project's menu. Never run its script."""
    try:
        text=readtext(src.read(base+CHOICES,128_000))
        declaration=re.search(r'(?m)^[ \t]*(?:export\s+)?(?:const|let|var)\s+categories\s*=\s*',text)
        if declaration:
            # This menu uses JSON-like data with bare keys and single-quoted strings.
            # Reject expressions and non-literal values instead of evaluating JS.
            literal=text[declaration.end():].split(';',1)[0].strip()
            literal=re.sub(r'''"(?:\\.|[^"\\])*"|'[^'\\]*'|\b[A-Za-z_]\w*(?=\s*:)''',
                           lambda m:m[0] if m[0].startswith('"') else json.dumps(m[0].strip("'")),literal)
            categories=json.loads(literal)
            if isinstance(categories,list):
                for category in categories:
                    if isinstance(category,dict) and category.get('label')=='集体舞':
                        dances=category.get('shades')
                        if isinstance(dances,list) and all(isinstance(d,str) and 0<len(d.strip())<=80 for d in dances):
                            return frozenset(map(dance_key,dances))|{'集体舞'}
    except (ValueError,RuntimeError,OSError,zipfile.BadZipFile):
        pass
    return DEFAULT_GROUP|{'集体舞'}
def normalized(s):
    return unicodedata.normalize('NFC',str(s)).replace('\\','/').strip('/')
def clean(s,limit=70):
    name=re.sub(r'[\x00-\x1f<>:"/\\|?*]', '_',str(s)).strip(' .')[:limit].rstrip(' .')
    if re.fullmatch(r'(?i)(con|com[0-9]|lpt[0-9]|prn|nul|aux)(\..*)?',name):name='_'+name
    return name or '舞会'
def sortkey(name):return [int(x) if x.isdigit() else x.casefold() for x in re.split('([0-9]+)',name)]
def tag_text(x,default=''):return str(x or default).strip()
def readtext(b):
    encs=('utf-16',) if b.startswith((b'\xff\xfe',b'\xfe\xff')) else ('utf-8-sig','gb18030')
    for enc in encs:
        try:return b.decode(enc).strip()
        except UnicodeError:pass
    return ''
def linked(path):
    return path.is_symlink() or bool(getattr(path.lstat(),'st_file_attributes',0)&0x400)
class Library:
    def __init__(self,path):
        self.base=path
        self.entries={};self.z=None
    def __enter__(self):
        try:
            self.scan()
            return self
        except BaseException:
            self.__exit__();raise
    def __exit__(self,*args):
        if self.z:self.z.close()
    def scan(self):
        if self.base.is_dir():
            for dirpath,dirs,files in os.walk(self.base,followlinks=False):
                root=Path(dirpath)
                # Keep the player tree excluded except for the exact menu file.
                if 'player-resources' in dirs:
                    menu=root/CHOICES
                    if (not linked(menu.parent.parent) and menu.parent.is_dir() and not linked(menu.parent)
                        and menu.is_file() and not linked(menu)):
                        self.add(menu.relative_to(self.base).as_posix(),menu,menu.stat().st_size)
                dirs[:]=[d for d in dirs if d not in ('__MACOSX','.git','player-resources','licenses') and not re.fullmatch(r'Dance-[0-9a-f]{32}',d) and not linked(root/d)]
                for file in files:
                    p=root/file
                    if not linked(p):self.add(p.relative_to(self.base).as_posix(),p,p.stat().st_size)
        else:
            if self.base.suffix.lower()!='.zip':raise ValueError('请选择包含歌曲的 ZIP 或解压后的舞会文件夹。')
            self.z=zipfile.ZipFile(self.base)
            if len(self.z.infolist())>30000:raise ValueError('压缩包内文件过多，请选择单场舞会。')
            for info in self.z.infolist():
                if info.is_dir() or stat.S_ISLNK(info.external_attr>>16):continue
                name=info.filename
                if not info.flag_bits&0x800 and not name.isascii():
                    try:name=name.encode('cp437').decode('gb18030')
                    except UnicodeError:pass
                self.add(name,info,info.file_size)
        if sum(size for _,_,size in self.entries.values())>24*1024**3:raise ValueError('本场素材超过 24 GB，请分场整理。')
    def add(self,name,entry,size):
        name=name.replace('\\','/')
        if name.startswith(('/', '__MACOSX/')) or ':' in name or '..' in name.split('/'):return
        key=normalized(name); f=PurePosixPath(key)
        if f.name.startswith('._'):return
        if (f.suffix.lower() not in AUDIO|set(TEXT) and f.name.lower() not in ('manifest.json','player-context.json')
            and not ('/'+key.casefold()).endswith('/'+CHOICES)):return
        if key.casefold() in self.entries:raise ValueError('存在重名压缩条目，请先解压并消除重复文件。')
        self.entries[key.casefold()]=(key,entry,size)
    def lookup(self,key):return self.entries.get(normalized(key).casefold())
    def open(self,rec):return self.z.open(rec[1]) if self.z else rec[1].open('rb')
    def read(self,key,limit=2_000_000):
        rec=self.lookup(key)
        if rec is None or rec[2]>limit:return b''
        with self.open(rec) as f:return f.read(limit+1)
    def copy_audio(self,rec,dest):
        if not (0<rec[2]<=1024**3):raise ValueError('音频为空或单曲超过 1 GB。')
        dest.parent.mkdir(exist_ok=True,parents=True)
        h=hashlib.sha256();n=0
        with self.open(rec) as src,dest.open('xb') as sink:
            while True:
                b=src.read(1024*512)
                if not b:break
                h.update(b);n+=len(b);sink.write(b)
        if n!=rec[2]:raise ValueError('音频不完整，重新下载素材后重试。')
        return h.hexdigest()
    def lyrics(self,rec):
        for ext in TEXT:
            key=str(PurePosixPath(rec[0]).with_suffix(ext))
            if self.lookup(key):
                text=readtext(self.read(key))
                if text:return text
        return ''
    def manifest(self):
        matches=[r[0] for r in self.entries.values() if PurePosixPath(r[0]).name.casefold()=='manifest.json']
        projects=[]
        for key in matches:
            try:m=json.loads(self.read(key,32_000_000).decode('utf-8-sig'))
            except Exception:continue
            if isinstance(m,dict) and m.get('format')=='songlist-project':projects.append((m,key))
        if len(projects)>1:raise ValueError('找到多场舞会，请选择其中一场的目录或 ZIP。')
        if projects:return projects[0]
        if matches:raise ValueError('无法读取此工程的 manifest.json，请选择原始舞会包或单独的 MP3 文件夹。')
        return None,''
def tags_for(path,filename,groups=DEFAULT_GROUP):
    stem=PurePosixPath(filename).stem
    tag={}
    try:tag=Metadata(path,easy=True) or {}
    except Exception:pass
    def val(k):
        v=tag.get(k,[])
        return tag_text(v[0]) if v else ''
    singer=val('artist')
    if re.match('HBDC|华中科技大学|舞会见',singer,re.I):singer=''
    title=val('title')
    m=re.match(r'^\s*\d{1,4}[-－–—._、 ]+(.+)$',stem)
    parts=re.split(r'\s*[-－–—]\s*',m[1] if m else stem)
    dances=OTHER_DANCES|groups|{'集体舞'}
    # A prepared music-only folder can contain both new and original track numbers.
    if m and len(parts)>2 and parts[0].isdigit() and dance_key(parts[1]) in dances:
        parts=parts[1:]
    genre=val('genre')
    dance=genre if dance_key(genre) in dances else ''
    # Only a dance slot or a genre can supply a dance. Ordinary title-artist
    # filenames and song titles that happen to name a dance are not evidence.
    prefix=dance_key(parts[0])
    title_first=prefix==dance_key(title) or (len(parts)==2 and singer and dance_key(parts[1])==dance_key(singer))
    ambiguous=(not m and len(parts)==2 and prefix in groups and not dance and dance_key(parts[1])!=dance_key(title))
    if len(parts)>1 and not title_first and not ambiguous and (prefix in dances or (m and len(parts)>2)):
        dance=parts[0]; title=parts[1] or title
        if len(parts)>2:singer='-'.join(parts[2:]) or singer
    elif not title or re.match(r'^\d+[-_]',title):
        if len(parts)==2 and not m:
            if singer and singer.casefold()==parts[1].casefold():title=parts[0]
            else:singer=singer or parts[0];title=parts[1]
        else:title=m[1] if m else stem
    return (title or stem)[:150],singer[:120],dance or '舞曲'
def project_of(src,dest,notify,cancel):
    manifest,mpath=src.manifest()
    plain=manifest is None
    base=(mpath.rpartition('/')[0]+'/') if '/' in mpath else ''
    if plain:
        items=sorted([r for r in src.entries.values() if PurePosixPath(r[0]).suffix.lower() in AUDIO],key=lambda r:sortkey(r[0]))
        if not items:raise ValueError('没有找到 MP3、WAV、FLAC 或 OGG 音频。')
        title=src.base.stem if src.z else src.base.name
        date=datetime.date.today().isoformat()
        m=re.search(r'(?<!\d)(20\d{2})[年._-](\d{1,2})[月._-](\d{1,2})(?!\d)',title)
        if m:
            try:date=datetime.date(*map(int,m.groups())).isoformat()
            except ValueError:pass
        project=dict(title=title[:80],name='',club='',place='',date=date,start_time='19:30',list=[dict(part_title='整场',music=[])],reserve=[])
        manifest=dict(format='songlist-project',version=1,project=project,files=[])
        used=[]
        for idx,r in enumerate(items,1):
            fid=hashlib.sha256(('songlist-file-'+str(idx)+r[0]).encode('utf8')).hexdigest()
            item=dict(title='',singer='',dance='',choose=False,audio=fid,arrange_required=False,arrange_locked=False)
            project['list'][0]['music'].append(item)
            manifest['files'].append({'id':fid,'path':r[0]})
        notify('没有工程歌单，按文件名顺序和音频标签建立新歌单。')
    else:
        if manifest.get('version')!=1:raise ValueError('暂不支持此版本的舞会工程，请选择仅含音频的目录。')
        project=manifest['project']
        if not isinstance(project.get('list'),list):raise ValueError('歌单缺少分场。')
    menu_base=base
    if plain:
        # A ZIP of a music-only folder may have one enclosing directory.
        for parent in PurePosixPath(items[0][0]).parents:
            root=parent.as_posix()+'/' if parent.parts else ''
            if src.lookup(root+CHOICES) and all(r[0].startswith(root) for r in items):
                menu_base=root
                break
    groups=group_dances(src,menu_base)
    entries=[]
    for part in project['list']:
        for song in part.get('music',[]):entries.append((song,part.get('part_title') or '整场'))
    for song in project.get('reserve',[]) or []:
        if isinstance(song,dict) and 'audio' in song:entries.append((song,'备选曲'))
    if not entries:raise ValueError('歌单是空的。')
    if len(entries)>1200:raise ValueError('单场歌曲超过 1200 首，请分场处理。')
    files={f['id']:f for f in manifest['files']}
    results={};jobs=[];changed=0
    if len(files)!=len(manifest['files']):raise ValueError('原始清单中存在重复的音频编号。')
    for ix,(song,part) in enumerate(entries,1):
        cancel()
        fid=song.get('audio')
        if fid not in files:raise ValueError('有曲目缺少对应音频，序号 '+str(ix))
        f=files[fid]
        if fid not in results:
            key=normalized(f['path'])
            if '..' in key.split('/') or ':' in key:raise ValueError('工程中含无效的音频路径。')
            rec=src.lookup(base+key)
            if not rec:raise ValueError('缺少音频文件 '+PurePosixPath(key).name+'，请核对素材。')
            suffix=PurePosixPath(key).suffix.lower()
            if suffix not in AUDIO:raise ValueError('暂不支持音频格式 '+suffix+'，请先转为 MP3。')
            name=f'{ix:03d}-'+clean(PurePosixPath(key).stem,48)+suffix
            out=dest/'舞会音乐'/name
            digest=src.copy_audio(rec,out)
            if f.get('sha256') and digest!=f['sha256']:
                changed+=1
                f.pop('loudness',None)
            f.update(path=out.relative_to(dest).as_posix(),sha256=digest,size=rec[2])
            results[fid]=(out,rec[0],src.lyrics(rec))
        out,orig,lrc=results[fid]
        if plain:
            title,singer,dance=tags_for(out,orig,groups)
            song.update(title=title,singer=singer,dance=dance)
        dance=tag_text(song.get('dance'))
        jobs.append(dict(id=ix,filename=PurePosixPath(orig).name,original=orig,name=out.name,digest=f['sha256'],part=part,path=str(out),title=tag_text(song.get('title'),out.stem),singer=tag_text(song.get('singer')),dance=dance,groupDance=dance_key(dance) in groups,sidecar=lrc,album=tag_text(song.get('album'))))
        jobs[-1]['remarks']=song_remarks(song)
    manifest['files']=[f for f in manifest['files'] if f['id'] in results]
    if changed:notify('检测到 '+str(changed)+' 首音频和原清单不一致，按实际文件重新分析。')
    styles={}
    if not plain:
        try:
            style=json.loads(src.read(base+'player-context.json').decode('utf-8-sig')).get('styles',{})
            if isinstance(style.get('display_theme'),str) and isinstance(style.get('motion'),bool):styles={'display_theme':style['display_theme'],'motion':style['motion']}
        except (ValueError,AttributeError):pass
    return manifest,jobs,styles


def song_remarks(song):
    fields=('other','remark','remarks','note','notes','comment','description','version','备注')
    return '；'.join(dict.fromkeys(song[k].strip() for k in fields
                       if isinstance(song.get(k),str) and song[k].strip()))[:500]

