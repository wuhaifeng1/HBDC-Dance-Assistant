using System;
using System.IO;
using System.IO.Compression;
using System.Collections.Generic;
using System.Diagnostics;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Forms;
[assembly:AssemblyTitle("舞会投屏")]
internal class Stage {
    const string Stamp="DANCE_PAYLOAD_SHA256_f52ca071b9ab4e1199783bd0f11c27c7_0123456789";
    static string Read(ZipArchive a,string key){
        var item=a.GetEntry(key);
        if(item==null || item.Length>256*1024*1024) throw new InvalidDataException(key);
        using(var reader=new StreamReader(item.Open(),Encoding.UTF8))return reader.ReadToEnd();
    }
    static string Render(string exe,bool review){
        using(var f=File.OpenRead(exe))
        using(var z=new ZipArchive(f,ZipArchiveMode.Read,true,Encoding.UTF8)){
            var tag=Read(z,"dance-package").Trim().Split('\n');
            int offset;
            if(tag.Length!=3 || tag[0]!="Dance-Single-v1" || tag[2]!="linked" ||
                !int.TryParse(tag[1],out offset) || offset<8192 || offset>=f.Length)
                throw new InvalidDataException("投屏文件格式错误");
            f.Position=offset;
            using(var sha=SHA256.Create()){
                var digest=BitConverter.ToString(sha.ComputeHash(f)).Replace("-","").ToLowerInvariant();
                if(digest!=Stamp)throw new InvalidDataException("请用助手重新生成投屏。");
            }
            if(review)return Read(z,"歌词核对.html");
            var root=Path.GetDirectoryName(exe)+Path.DirectorySeparatorChar;
            var paths=new Dictionary<string,string>();
            foreach(string line in Read(z,"songs.tsv").Split(new[]{'\r','\n'},StringSplitOptions.RemoveEmptyEntries)){
                var pair=line.Split('\t');
                if(pair.Length!=3 || Path.IsPathRooted(pair[0]) || pair[0].Contains(":"))throw new InvalidDataException();
                string path=Path.GetFullPath(Path.Combine(root,pair[0]));
                if(!path.StartsWith(root,StringComparison.OrdinalIgnoreCase) ||
                   !new List<string>{".mp3",".ogg",".flac",".wav"}.Contains(Path.GetExtension(path).ToLowerInvariant()))
                    throw new InvalidDataException("原曲路径不正确。");
                paths[Path.GetFileName(pair[1])]=new Uri(path).AbsoluteUri;
            }
            var map=new JavaScriptSerializer{MaxJsonLength=16777216}.Serialize(paths).Replace("<","\\u003c");
            var js=Read(z,"播放文件/player-resources/web_ui/display.js");
            var css=Read(z,"播放文件/player-resources/css/display_stage.css");
            return "<!doctype html><html lang=zh-CN><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>舞会投屏</title><style>"+css+"</style><body><script>window.mediaPaths="+map+";<"+"/script><script>"+js+"</"+"script></body></html>";
        }
    }
    [STAThread] static int Main(string[] args){
        bool check=Array.IndexOf(args,"--check")>=0;
        try{
            var exe=Assembly.GetExecutingAssembly().Location;
            bool review=Array.IndexOf(args,"--review")>=0;
            var html=Render(exe,review);
            if(check)return 0;
            var cache=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"DanceAssistant","展示");
            Directory.CreateDirectory(cache);
            string key;
            using(var h=SHA256.Create()) key=BitConverter.ToString(h.ComputeHash(Encoding.UTF8.GetBytes(exe))).Replace("-","").Substring(0,20);
            var page=Path.Combine(cache,key+(review?"-review":"-stage")+".html");
            File.WriteAllText(page,html,new UTF8Encoding(false));
            Process.Start(new ProcessStartInfo(page){UseShellExecute=true});
            return 0;
        }catch(Exception e){
            if(check)Console.Error.WriteLine(e.ToString());
            else MessageBox.Show(e.Message,"舞会投屏");
            return 1;
        }
    }
}
