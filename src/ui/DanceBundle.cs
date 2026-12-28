using System;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;

internal sealed class DanceBundle:IDisposable {
    private const string Fingerprint="DANCE_PAYLOAD_SHA256_f52ca071b9ab4e1199783bd0f11c27c7_0123456789";
    private readonly TaskFolder temp;
    internal string Folder {get{return temp.Folder;}}
    private DanceBundle(Action<string> warning){
        temp=new TaskFolder(Path.GetTempPath(),true,warning);
    }
    static void Copy(Stream src,Stream dest,byte[] buffer,Func<bool> stopping){
        int n;
        while((n=src.Read(buffer,0,buffer.Length))>0){
            if(stopping())throw new OperationCanceledException();
            dest.Write(buffer,0,n);
        }
    }
    // B4 stores the four byte positions of each word in separate planes.
    // No floating-point conversion. The final, short block is stored verbatim.
    const string BeatFile="节拍模型/final0.onnx";
    const int BeatBytes=83162700;
    static void CopyBeat(Stream src,Stream dest,Func<bool> stopping){
        const int Block=1<<20, Plane=Block/4;
        byte[] packed=new byte[Block], raw=new byte[Block];
        for(int left=BeatBytes;left>0;left-=Block){
            int n=Math.Min(left,Block), used=0;
            while(used<n){
                if(stopping())throw new OperationCanceledException();
                int got=src.Read(packed,used,n-used);
                if(got==0)throw new EndOfStreamException("节拍模型不完整。");
                used+=got;
            }
            if(n<Block){
                dest.Write(packed,0,n);
                break;
            }
            for(int i=0,j=0;i<Plane;i++,j+=4){
                raw[j]=packed[i];
                raw[j+1]=packed[i+Plane];
                raw[j+2]=packed[i+Plane*2];
                raw[j+3]=packed[i+Plane*3];
            }
            dest.Write(raw,0,Block);
        }
        if(src.ReadByte()!=-1)throw new InvalidDataException("节拍模型大小异常。");
    }
    static bool DisplayComponent(string name){
        // The screen updater needs only the standard library and signed-in-bundle assets.
        return name=="flow.py" || name=="assembly.py" || name=="single.py" || name=="display_update.py" || name=="resource_policy.py" ||
            name=="播放器外壳.exe" || name=="投屏/projection.js" || name=="投屏/projection.css" ||
            (name.StartsWith("离线听写/runtime/",StringComparison.Ordinal) &&
             !name.StartsWith("离线听写/runtime/packages/",StringComparison.Ordinal));
    }
    static bool RhythmComponent(string name, bool detect){
        // Both modes need the audio decoder and NumPy. Only detection uses Beat This!.
        return DisplayComponent(name) || (name.EndsWith(".py") && !name.Contains("/")) ||
            (name.StartsWith("离线听写/runtime/packages/") && !name.Contains("/sherpa_onnx")) ||
            (detect && (name.StartsWith("节拍模型/") || name.StartsWith("gpu_runtime/")));
    }
    internal static DanceBundle OpenSelf(Func<bool> stopping,Action<string> warning,bool displayOnly=false,
                                          bool strengthOnly=false,bool rhythmOnly=false,bool skillOnly=false){
        var me=new DanceBundle(warning);
        try{
            using(var fs=new FileStream(Assembly.GetExecutingAssembly().Location,FileMode.Open,FileAccess.Read,FileShare.Read|FileShare.Delete,262144))
            using(var archive=new ZipArchive(fs,ZipArchiveMode.Read,true,Encoding.UTF8)){
                var stamp=archive.GetEntry("dance-package");
                if(stamp==null || stamp.Length>2048 || archive.Entries.Count>20000) throw new InvalidDataException("文件缺失或损坏，请重新生成。");
                long offset;
                using(var sr=new StreamReader(stamp.Open(),Encoding.UTF8)){
                    if(sr.ReadLine()!="Dance-Single-v1" || !long.TryParse(sr.ReadLine(),out offset) || offset<8192 || offset>fs.Length)
                        throw new InvalidDataException("播放包格式异常。");
                }
                fs.Position=offset;
                byte[] buffer=new byte[262144];
                using(var hash=SHA256.Create())
                using(var dest=new CryptoStream(Stream.Null,hash,CryptoStreamMode.Write)){
                    Copy(fs,dest,buffer,stopping);
                    dest.FlushFinalBlock();
                    if(BitConverter.ToString(hash.Hash).Replace("-","").ToLowerInvariant()!=Fingerprint)
                        throw new InvalidDataException("文件内容校验失败，请重新生成。");
                }
                string root=me.Folder+Path.DirectorySeparatorChar;
                var beat=archive.GetEntry(BeatFile+".b4");
                if(beat==null || beat.Length!=BeatBytes || archive.GetEntry(BeatFile)!=null)
                    throw new InvalidDataException("节拍模型缺失或格式错误。");
                foreach(var item in archive.Entries){
                    string name=item==beat?BeatFile:item.FullName;
                    if(stopping())throw new OperationCanceledException();
                    if(name.StartsWith("skills/",StringComparison.Ordinal)!=skillOnly)continue;
                    if(skillOnly && (!name.StartsWith(EmbeddedSkill.Prefix,StringComparison.Ordinal) ||
                        item.Length>262144))throw new InvalidDataException("精核 Skill 内容异常。");
                    if(name=="dance-package" || (displayOnly && !DisplayComponent(name)))continue;
                    if((strengthOnly || rhythmOnly) && !RhythmComponent(name,rhythmOnly))continue;
                    if(name.IndexOf(':')>=0 || name.IndexOf('\\')>=0 || name.StartsWith("/") || name.Contains("../") || name.EndsWith("/") || name.Length>460)
                        throw new InvalidDataException("文件路径异常。");
                    string path=Path.GetFullPath(Path.Combine(me.Folder,name.Replace('/','\\')));
                    if(!path.StartsWith(root,StringComparison.OrdinalIgnoreCase))throw new InvalidDataException("文件范围异常。");
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    using(var src=item.Open())
                    using(var target=new FileStream(path,FileMode.CreateNew,FileAccess.Write,FileShare.None,131072)){
                        if(item==beat)CopyBeat(src,target,stopping);
                        else Copy(src,target,buffer,stopping);
                        if(target.Length!=item.Length) throw new InvalidDataException("文件生成不完整。");
                    }
                }
            }
            return me;
        }catch{me.Dispose();throw;}
    }
    public void Dispose(){temp.Dispose();}
}
