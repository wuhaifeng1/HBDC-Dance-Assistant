using System;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

// The skill travels with the EXE. Export never starts Codex or installs a global skill.
internal static class EmbeddedSkill
{
    const string Name="dance-track-review";
    internal const string Prefix="skills/"+Name+"/";
    static readonly string[] Parts={@"SKILL.md",@"agents\openai.yaml",@"scripts\review.py",@"scripts\listen.py",@"scripts\compare.py"};

    static string Export(string directory) {
        string parent=Path.GetFullPath(directory);
        Directory.CreateDirectory(parent);
        string target=Path.Combine(parent,Name);
        using(var pack=DanceBundle.OpenSelf(()=>false,delegate{},skillOnly:true)) {
            string source=Path.Combine(pack.Folder,"skills",Name);
            bool exists=Directory.Exists(target);
            foreach(string part in Parts) {
                string original=Path.Combine(source,part);
                if(!File.Exists(original))throw new InvalidDataException("内置 Skill 文件不完整。");
                if(exists) {
                    string copy=Path.Combine(target,part);
                    if(!File.Exists(copy) || new FileInfo(copy).Length!=new FileInfo(original).Length ||
                       !System.Linq.Enumerable.SequenceEqual(File.ReadAllBytes(copy),File.ReadAllBytes(original)))
                        throw new IOException("此处已有不同内容的 "+Name+" 文件夹，请另选位置。");
                }
            }
            if(!exists) {
                // Stage on the destination volume. Never merge into or replace an existing directory.
                using(var tmp=new TaskFolder(parent,true,delegate{})) {
                    string staged=Directory.CreateDirectory(Path.Combine(tmp.Folder,Name)).FullName;
                    foreach(string part in Parts) {
                        string file=Path.Combine(staged,part);
                        Directory.CreateDirectory(Path.GetDirectoryName(file));
                        File.Copy(Path.Combine(source,part),file);
                    }
                    Directory.Move(staged,target);
                }
            }
        }
        return Path.Combine(target,"SKILL.md");
    }
    internal static int Command(string[] args) {
        if(args.Length!=2 || String.IsNullOrWhiteSpace(args[1]))return 2;
        try {
            byte[] line=System.Text.Encoding.UTF8.GetBytes(Export(args[1])+Environment.NewLine);
            Console.OpenStandardOutput().Write(line,0,line.Length);
            return 0;
        }
        catch(Exception e) { Console.Error.WriteLine(e.Message);return 1; }
    }
    internal static void ExportDialog(IWin32Window owner,string input) {
        using(var picker=new FolderBrowserDialog()) {
            picker.Description="选择保存位置。将创建 dance-track-review 文件夹，供 Codex 读取。";
            if(picker.ShowDialog(owner)!=DialogResult.OK)return;
            string skill=Export(picker.SelectedPath);
            string app=Assembly.GetExecutingAssembly().Location;
            string folder=Assistant.CanRefresh(input)?Assistant.RefreshFolder(input):null;
            string request="请读取并执行「"+skill+"」中的逐曲精核流程，配套助手是「"+app+"」。"+
                (String.IsNullOrEmpty(folder)?"舞会目录为「填写舞会目录」。":"舞会目录为「"+folder+"」。")+
                "请处理第【填写曲号】首，核对整曲后更新播放器与舞曲库，缺词标明原因交我判断。";
            string message="已导出逐曲精核 Skill\r\n"+skill+
                "\r\n\r\n要复制给 Codex 的任务说明吗？粘贴后请填写曲号和舞会目录。导出本身不会运行任务或写库。";
            if(MessageBox.Show(owner,message,"舞会助手",MessageBoxButtons.YesNo,MessageBoxIcon.Information)==DialogResult.Yes) {
                try { Clipboard.SetText(request); }
                catch(System.Runtime.InteropServices.ExternalException) {
                    MessageBox.Show(owner,"剪贴板正忙。Skill 已保存在\r\n"+skill,"舞会助手");
                }
            }
        }
    }
}
