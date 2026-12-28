"""Apply a selected update to an existing linked player."""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import time
from zipfile import ZipFile

from assembly import ASSETS, HOME, compact, hashdict, sha, text
import single

PLAYER = '舞会投屏.exe'
BASE = '播放文件/'
JS = 'player-resources/web_ui/display.js'
CSS = 'player-resources/css/display_stage.css'
BUILD = 'licenses/player-build.json'
RELEASE = 'player-release.json'
CONTEXT = 'player-context.json'
JS_MARK = '/* Dance projection */'
CSS_MARK = '/* Dance projection styles */'
UNSUPPORTED = '未识别出兼容的投屏模板。原播放器已保留，请确认所选目录或选择完整处理。'
INVALID = '播放器文件或校验信息不完整。未更新，请检查所选目录。'
KNOWN = set()

def require(ok, reason=INVALID):
    if not ok:
        raise ValueError(reason)


def template(name):
    return text(ASSETS / name)


def split_extension(data, marker):
    # Anchor to a complete line. Embedded JSON stays opaque, even if a song
    # happens to contain text such as "const db=" or a template placeholder.
    boundary = '\n' + marker
    require(data.count(boundary) == 1, UNSUPPORTED)
    pos = data.index(boundary) + 1
    return data[:pos], data[pos:]


def projection(source, style, edit=None, *, refresh_display=False):
    prefix, old = split_extension(source.decode('utf8'), JS_MARK)
    current, css = template('projection.js'), template('projection.css')
    head, rest = current.split('__YH_CATALOG__')
    middle, tail = rest.split('__YH_INDEX__')
    require(prefix.rstrip().endswith(';') and old.rstrip().endswith('})()'), UNSUPPORTED)
    start = re.search(r'(?m)^[ \t]*const db=', old)
    require(start and start.end() < 1024, UNSUPPORTED)
    decoder = json.JSONDecoder()
    data_at = start.end()
    songs, end = decoder.raw_decode(old, data_at)
    require(old.startswith(', networkIndex=', end), UNSUPPORTED)
    index_at = end + len(', networkIndex=')
    index, last = decoder.raw_decode(old, index_at)
    require(isinstance(songs, list) and len(songs) > 1 and songs[0] is None
            and isinstance(index, dict) and old[last:].startswith(('\r\n', '\n')), UNSUPPORTED)
    # Validate both assets before starting any expensive edit. No code in
    # a selected player runs, and the search index always stays byte-exact.
    base, old_css = split_extension(style.decode('utf8'), CSS_MARK)
    prior = old[:data_at] + '__YH_CATALOG__' + old[end:index_at] + '__YH_INDEX__' + old[last:]
    require((prior, old_css) == (current, css) or (sha(prior.encode()), sha(old_css.encode())) in KNOWN,
            UNSUPPORTED)
    rows, catalogue = songs[1:], old[data_at:end]
    if edit is not None:
        rows = edit(rows)
        catalogue = compact([None, *rows])
    if edit is not None and not refresh_display:
        # Regrading a finished beat grid never changes the display template.
        script = prefix + old[:data_at] + catalogue + old[end:]
        return rows, {JS: script.encode()}
    # A fresh beat grid needs a renderer that can follow meter changes.
    # A display-only upgrade leaves the original catalogue literal untouched.
    script = prefix + head + catalogue + middle + old[index_at:last] + tail
    return rows, {JS: script.encode(), CSS: (base + css).encode()}


def metadata(archive, cancel):
    def read(name):
        return archive.read(BASE + name)
    build, release, context = (json.loads(read(k)) for k in (BUILD, RELEASE, CONTEXT))
    files = release['files']
    resources = build['resources']
    require(context['release'] == release['version']
            and release['version'].endswith('.' + hashdict(files)[:16])
            and resources['source']['worktree_sha256'] == hashdict(resources['files']))
    names = {BASE + name for name in files} | {BASE + k for k in (CONTEXT, RELEASE, 'manifest.json')}
    names.update(('dance-package', 'songs.tsv', '歌词核对.html'))
    require(len(names) == len(archive.namelist()) and names == set(archive.namelist()))
    for key, record in files.items():
        cancel()
        data = read(key)
        require(record == dict(size=len(data), sha256=sha(data)))
    require(set(files)=={JS,CSS,BUILD})
    for name, digest in resources['files'].items():
        require(files[name]['sha256'] == digest)
    return build, release, context


def changes(archive, cancel, edit=None, *, refresh_display=False):
    build, release, context = metadata(archive, cancel)
    songs, patch = projection(archive.read(BASE + JS), archive.read(BASE + CSS), edit,
                              refresh_display=refresh_display)
    if all(archive.read(BASE + k) == data for k, data in patch.items()):
        return songs, {}
    def encode(record):
        return (json.dumps(record, ensure_ascii=False, indent=2) + '\n').replace('\n', '\r\n').encode()
    resources = build['resources']
    for name, data in patch.items():
        resources['files'][name] = sha(data)
    resources['source']['worktree_sha256'] = hashdict(resources['files'])
    patch[BUILD] = encode(build)
    for name, data in patch.items():
        release['files'][name] = dict(size=len(data), sha256=sha(data))
    version = release['version'].rsplit('.', 1)[0] + '.' + hashdict(release['files'])[:16]
    context['release'] = release['version'] = version
    patch[RELEASE], patch[CONTEXT] = encode(release), encode(context)
    return songs, {BASE + name: data for name, data in patch.items()}


def check_recordings(folder, archive, songs, cancel, selected=None):
    # Check identity only. An edited recording must not inherit another clock.
    manifest = json.loads(archive.read(BASE + 'manifest.json'))
    entries = {item['path']: item for item in manifest['files']}
    used = {}
    for row in archive.read('songs.tsv').decode('utf-8-sig').splitlines():
        cancel()
        fields = row.split('\t')
        require(len(fields) == 3)
        source, dest, expected = fields
        require(source and not any(x in source for x in (':', '\\', '\0'))
                and all(s not in ('', '.', '..') for s in source.split('/')))
        path = folder / source
        require(entries[dest]['sha256'] == expected and path.suffix.lower() in ('.mp3','.wav','.flac','.ogg'))
        if selected is None or Path(dest).name==selected:
            require(path.is_file() and not single.indirect(path)
                    and path.resolve().is_relative_to(folder.resolve()), '找不到原曲文件，请检查舞会目录中的音乐。')
            require(path.stat().st_size == entries[dest]['size'] and single.digest(path) == expected,
                    '录音已更换，无法沿用原时间轴。请选完整处理。')
        require(dest not in used)
        used[dest] = path
    require(used.keys() == entries.keys())
    by_id = {record['id']: record for record in manifest['files']}
    project = manifest['project']
    rows = [row for part in project['list'] for row in part.get('music', [])]
    rows.extend(row for row in project.get('reserve') or [] if isinstance(row, dict) and 'audio' in row)
    require(len(rows) == len(songs))
    for n, (row, song) in enumerate(zip(rows, songs), 1):
        entry = by_id[row['audio']]
        require(song['id'] == n and song['key'] == entry['sha256'][:20]
                and song['name'] == Path(entry['path']).name
                and 'beats' in song and 'lrc' in song, UNSUPPORTED)
    return [used[by_id[row['audio']]['path']] for row in rows]


def check_player(player):
    require(player.is_file() and not single.indirect(player) and single.check_exe(player, 'linked', False),
            '请选用舞会助手已处理的舞会文件夹。保留原文件，未启动歌曲分析。')
    stub = (HOME / '播放器外壳.exe').read_bytes()
    with player.open('rb') as src:
        head = src.read(len(stub))
        stamp = hashlib.file_digest(src, 'sha256').hexdigest().encode('utf-16le')
    require(head.replace(stamp, single.STAMP.encode('utf-16le')) == stub, UNSUPPORTED)
    return stub


def rewrite(stub, archive, patch, output, cancel):
    # Use the original file order and verify every unmodified entry. Rebuild
    # from the assistant's embedded launcher, never execute the input EXE.
    with output.open('xb+') as dest:
        dest.write(stub)
        with ZipFile(dest, 'w') as new:
            new.comment = archive.comment
            for entry in archive.infolist():
                cancel()
                data = patch.get(entry.filename)
                if data is None:
                    data = archive.read(entry)
                new.writestr(copy.copy(entry), data, compresslevel=3)
        dest.flush()
        dest.seek(len(stub))
        stamp = hashlib.file_digest(dest, 'sha256').hexdigest().encode('utf-16le')
        dest.seek(0)
        dest.write(stub.replace(single.STAMP.encode('utf-16le'), stamp))
    check_player(output)
    with ZipFile(output) as new:
        require(archive.namelist() == new.namelist())
        for name in new.namelist():
            cancel()
            require(new.read(name) == (patch[name] if name in patch else archive.read(name)))
        _, further = changes(new, cancel)
        if BASE + CSS in patch:
            require(not further)


def update(folder, workspace, notify, cancel, mode='display-only', *, plan=None, offline=True):
    started = time.monotonic()
    extra={}
    require(folder.is_dir() and folder.parent != folder and not single.indirect(folder),
            '请选择实际的舞会文件夹。')
    player = folder / PLAYER
    notify('检查已有播放器。', 5, stage='检查播放器')
    cancel()
    with workspace(folder.parent.resolve(), cancel) as scratch:
        scratch = Path(scratch)
        temp = scratch / '更新播放器.exe'
        try:
            stub = check_player(player)
            original = single.digest(player)
            with ZipFile(player) as archive:
                require(sum(f.file_size for f in archive.infolist()) <= 512 * 1024**2, UNSUPPORTED)
                if mode == 'display-only':
                    songs, patch = changes(archive, cancel)
                    notify('核对 {} 首原曲，沿用现有歌词和节拍。'.format(len(songs)), 30, stage='核对原曲')
                    check_recordings(folder, archive, songs, cancel)
                elif mode=='refine-only':
                    from third_pass import prepare
                    songs, patch, extra = prepare(folder,archive,plan,offline,cancel,notify)
                else:
                    from rhythm_update import prepare
                    songs, patch = prepare(folder, archive, mode, notify, cancel)
                if patch:
                    notify('正在写入播放器。', 90, stage='写入播放器')
                    rewrite(stub, archive, patch, temp, cancel)
        except (KeyError, TypeError, AttributeError, IndexError, UnicodeError, json.JSONDecodeError,
                RuntimeError, RecursionError) as exc:
            raise ValueError(INVALID) from exc
        cancel()
        if patch:
            notify('已核对原始数据，正在保存。', 95, stage='保存播放器')
            cancel()
            if os.getenv('DANCE_WORK_DIR'):
                try:
                    with (scratch / 'publish.lock').open('xb'):
                        pass
                except FileExistsError:
                    cancel()
                    raise ValueError('已停止，未覆盖播放器。')
        require(not single.indirect(folder) and not single.indirect(player) and single.digest(player) == original,
                '播放器在处理期间发生变化，已停止更新。')
        if patch:
            spec=extra.pop('_database',None)
            try:
                if spec:
                    require(mode=='refine-only' and plan['action']=='review-publish',
                            '只有逐曲精核提交才能更新舞曲库。')
                    from dance_store import saving
                    from studio import verify_published
                    import shutil
                    # Short-lived recovery copy only while both writes are in progress.
                    rollback=scratch/'提交前播放器.tmp'
                    shutil.copyfile(player,rollback)
                    published=False
                    try:
                        with saving(spec):
                            require(single.digest(player)==original,'播放器已发生变化，请重新操作。')
                            os.replace(temp,player)
                            published=True
                            verify_published(player,songs,plan,spec[0])
                    except BaseException:
                        if published:os.replace(rollback,player)
                        raise
                    extra['database_saved']=True
                else:
                    os.replace(temp, player)
            except PermissionError as exc:
                raise ValueError('请先关闭播放器，并检查目录是否可写。原文件已保留。') from exc
    if mode == 'display-only':
        result = '已更新投屏界面。' if patch else '投屏界面已是最新版，未改写播放器。'
        result += '保留 {} 首的歌词、节拍和核对记录。'.format(len(songs))
    elif mode=='refine-only':
        result=extra.pop('summary')
    else:
        action = '听感分级' if mode == 'strength-only' else '节拍检测'
        result = f'{len(songs)} 首{action}完成。' + ('已更新播放器。' if patch else '结果相同，播放器保持不变。')
    notify(result, 100,
           output=str(player), launch=str(player), mode=mode, updated=bool(patch),
           tracks=len(songs), network_requests=extra.pop('network_requests',0),
           seconds=round(time.monotonic()-started, 2), **extra)
    return 0
