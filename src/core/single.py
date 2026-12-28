"""The approved media, browser assets and player use one ZIP-backed Windows application."""
import os,hashlib,zipfile
from pathlib import Path
STAMP='DANCE_PAYLOAD_SHA256_f52ca071b9ab4e1199783bd0f11c27c7_0123456789'
MAGIC='Dance-Single-v1'
def check_exe(f,kind='player',verify=True):
    try:
        if f.is_symlink() or getattr(f.stat(),'st_file_attributes',0)&0x400:return False
        with f.open('rb') as stream:
            if stream.read(2)!=b'MZ':return False
            with zipfile.ZipFile(stream) as z:
                if z.getinfo('dance-package').file_size>2048:return False
                fields=z.read('dance-package').decode('ascii').splitlines()
                if len(fields)!=3 or fields[0]!=MAGIC or fields[2]!=kind:return False
                offset=int(fields[1])
                if not 8192<=offset<=2_000_000:return False
                if verify and z.testzip():return False
            stream.seek(0);header=stream.read(offset)
            checksum=hashlib.file_digest(stream,'sha256').hexdigest()
            return checksum.encode('utf-16le') in header
    except (zipfile.BadZipFile,KeyError,ValueError,OSError,RuntimeError):return False
def package(stub,dest,files,kind='player',cancel=lambda:None):
    data=stub.read_bytes()
    marker=STAMP.encode('utf-16le')
    assert data.count(marker) in (1,2)
    with dest.open('xb+') as out:
        out.write(data)
        with zipfile.ZipFile(out,'w',allowZip64=True,compression=zipfile.ZIP_DEFLATED,compresslevel=3) as z:
            z.writestr('dance-package',f'{MAGIC}\n{len(data)}\n{kind}\n',compress_type=zipfile.ZIP_STORED)
            for src,rel in files:
                cancel()
                mode=zipfile.ZIP_STORED if src.suffix.lower() in ('.zip','.mp3','.png','.flac','.ogg') else zipfile.ZIP_DEFLATED
                z.write(src,rel,compress_type=mode)
        out.flush();out.seek(len(data))
        checksum=hashlib.file_digest(out,'sha256').hexdigest()
        out.seek(0);out.write(data.replace(marker,checksum.encode('utf-16le')))
    if not check_exe(dest,kind):raise ValueError('单文件校验未通过。')

def digest(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def indirect(p):return p.is_symlink() or (p.exists() and getattr(p.stat(),'st_file_attributes',0)&0x400)
def ensure_target(f):
    if indirect(f.parent) or indirect(f):raise ValueError('请选择实际的素材文件夹。')
    if not f.exists():return
    if f.is_file() and check_exe(f,'linked',False):return
    raise ValueError('发现同名的其他程序，已保留原文件。请核对素材位置。')
def resolve_music(source,directory,jobs):
    if not directory.exists():return
    if not directory.is_dir():raise ValueError('同名位置不是素材文件夹。')
    seen={}
    for j in jobs:
        orig=j['original']
        if orig in seen:j['relative']=seen[orig];continue
        choices=[orig]
        if source.is_file():choices.extend(['舞会音乐/'+j['name'],orig.partition('/')[2]])
        for name in choices:
            if not name or not (directory/name).is_file():continue
            path=directory/name
            if indirect(path) or not path.resolve().is_relative_to(directory.resolve()):continue
            if digest(path)==j['digest']:
                seen[orig]=j['relative']=name
                break
        else:raise ValueError('已有同名目录和 ZIP 的歌曲不同。请直接选择该目录处理，未覆盖原文件。')
def player_files(root):
    for p in sorted((root/'播放文件').rglob('*')):
        if p.is_file() and p.suffix.lower() not in ('.mp3','.flac','.wav','.ogg'):
            yield p,p.relative_to(root).as_posix()
    for name in ('歌词核对.html','songs.tsv'):yield root/name,name
def _publish(tmp,dest):
    """Swap only a verified player. Leave the music and manifest in place."""
    import ctypes as ct,uuid
    from ctypes import wintypes as wt
    ensure_target(dest)
    if not dest.exists():
        tmp.rename(dest)
        return
    old=dest.with_name('舞会投屏（旧版-'+uuid.uuid4().hex[:10]+'）.exe')
    class Operation(ct.Structure):
        _fields_=[('hwnd',wt.HWND),('action',wt.UINT),('source',wt.LPCWSTR),
                  ('target',wt.LPCWSTR),('flags',wt.WORD),('aborted',wt.BOOL),
                  ('mappings',wt.LPVOID),('title',wt.LPCWSTR)]
    # ReplaceFile makes the rename and the rollback copy in one operation.
    swap=ct.windll.kernel32.ReplaceFileW
    swap.argtypes=(wt.LPCWSTR,wt.LPCWSTR,wt.LPCWSTR,wt.DWORD,wt.LPVOID,wt.LPVOID)
    swap.restype=wt.BOOL
    recycle=ct.windll.shell32.SHFileOperationW
    recycle.argtypes=(ct.POINTER(Operation),)
    recycle.restype=ct.c_int
    if not swap(str(dest),str(tmp),str(old),0,None,None):
        if not dest.exists() and old.is_file():old.rename(dest)
        raise PermissionError('播放器正在使用或目录不可写')
    # FO_DELETE, FOF_ALLOWUNDO. Only the just-replaced EXE is eligible.
    op=Operation(None,3,str(old.resolve())+'\0',None,0x40|0x10|0x04|0x400,False,None,None)
    if (recycle(ct.byref(op)) or op.aborted) and old.exists():
        if not swap(str(dest),str(old),None,0,None,None):
            raise ValueError('新版已生成，旧版未能移入回收站，保留在 '+str(old))
        raise ValueError('旧版无法移入回收站，已恢复原播放器。')

def finish(root,scratch,dest,jobs,cancel):
    import shutil
    new=not dest.parent.exists()
    folder=scratch/'舞会' if new else dest.parent
    if new:folder.mkdir()
    lines={}
    for j in jobs:
        cancel()
        media=Path(j['path'])
        rel=media.relative_to(root/'播放文件').as_posix()
        if rel in lines:continue
        src=rel if new else j['relative']
        if any(ch in src+rel for ch in '\r\n\t') or src.startswith('/') or ':' in src or '..' in src.split('/'):raise ValueError('不支持的音频路径。')
        if new:
            to=folder/rel
            to.parent.mkdir(exist_ok=True,parents=True)
            media.rename(to)
        if digest(folder/src)!=j['digest']:raise ValueError('处理过程中歌曲有变动，未发布。')
        lines[rel]='\t'.join([src,rel,j['digest']])
    if new:shutil.copyfile(root/'播放文件/manifest.json',folder/'manifest.json')
    (root/'songs.tsv').write_text('\n'.join(lines.values())+'\n','utf8')
    tmp=scratch/'新版.exe'
    package(Path(__file__).parent/'播放器外壳.exe',tmp,player_files(root),'linked',cancel)
    cancel()
    if os.getenv('DANCE_WORK_DIR'):
        # Either the launcher claims cancellation or Python claims the final
        # atomic publish. A cancel after this point may not interrupt ReplaceFile.
        try:
            with (scratch/'publish.lock').open('xb'):pass
        except FileExistsError:
            cancel()
            raise ValueError('任务已停止，未发布播放器。')
    if new:
        tmp.rename(folder/dest.name)
        folder.rename(dest.parent)
        return
    try:
        _publish(tmp,dest)
    except PermissionError:raise ValueError('请先退出当前舞会播放器，再重新生成。')
