using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

[assembly: AssemblyTitle("舞会助手")]
[assembly: AssemblyDescription("为原舞会文件夹更新歌词播放器")]
[assembly: AssemblyProduct("舞会助手")]
[assembly: AssemblyInformationalVersion("舞会助手")]

internal static class Modes
{
    internal const string Full="", Display="--display-only", Strength="--strength-only", Rhythm="--rhythm-only", Refine="--refine-only";
    internal static bool IsPartial(string mode) {
        return mode==Display || mode==Strength || mode==Rhythm || mode==Refine;
    }
}

internal static class Assistant
{
    static readonly Encoding Utf8 = new UTF8Encoding(false);
    internal static string Quote(string arg) {
        if (arg.IndexOf('"') >= 0) throw new ArgumentException("输入路径不能包含英文双引号。");
        int i=arg.Length;
        while(i>0 && arg[i-1]=='\\') i--;
        return "\"" + arg + new String('\\',arg.Length-i) + "\"";
    }
    internal static string NewMarker() {
        return Path.Combine(Path.GetTempPath(), "DanceTask-" + Guid.NewGuid().ToString("N") + ".cancel");
    }
    internal static void ClearMarker(string path) {
        try { if (File.Exists(path)) File.Delete(path); } catch (IOException) {} catch (UnauthorizedAccessException) {}
    }
    internal static bool ValidFile(string path) {
        return !String.IsNullOrWhiteSpace(path) && (Directory.Exists(path) ||
            (File.Exists(path) && Path.GetExtension(path).Equals(".zip", StringComparison.OrdinalIgnoreCase)));
    }
    internal static string RefreshFolder(string input) {
        if (Directory.Exists(input)) return input;
        if (!ValidFile(input)) return null;
        string stem=Path.GetFileNameWithoutExtension(input);
        if (String.IsNullOrWhiteSpace(stem) || stem=="." || stem=="..") return null;
        return Path.Combine(Path.GetDirectoryName(Path.GetFullPath(input)),stem);
    }
    internal static bool CanRefresh(string input) {
        try {
            string folder=RefreshFolder(input);
            if(!Directory.Exists(folder)||(File.GetAttributes(folder)&FileAttributes.ReparsePoint)!=0)return false;
            string file=Path.Combine(folder,"舞会投屏.exe");
            if(!File.Exists(file)||(File.GetAttributes(file)&FileAttributes.ReparsePoint)!=0)return false;
            using(var src=new FileStream(file,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete))
            using(var z=new ZipArchive(src,ZipArchiveMode.Read,false,Utf8)){
                return z.GetEntry("dance-package")!=null && z.GetEntry("songs.tsv")!=null &&
                    z.GetEntry("播放文件/player-resources/web_ui/display.js")!=null;
            }
        } catch(IOException){return false;} catch(InvalidDataException){return false;} catch(UnauthorizedAccessException){return false;}
    }
    internal static int Run(string input, bool net, string marker, Action<string> report, Func<bool> cancelled=null, string mode=Modes.Full, string plan=null)
    {
        Func<bool> stopping=()=> (cancelled!=null && cancelled()) || File.Exists(marker);
        try { return RunTask(input,net,marker,report,stopping,mode,plan); }
        catch(OperationCanceledException) { return 130; }
    }
    static int RunTask(string input, bool net, string marker, Action<string> report, Func<bool> stopping, string mode, string plan)
    {
        input = Path.GetFullPath(input);
        if (!ValidFile(input)) throw new FileNotFoundException("请选择有效的舞会 ZIP 或文件夹。");
        if(mode!=Modes.Full){
            if(!Modes.IsPartial(mode))throw new ArgumentException("未识别的处理方式。");
            if(!CanRefresh(input))throw new InvalidDataException("请选择已生成舞会投屏的舞会文件夹或对应的 ZIP。未执行完整处理。");
            input=RefreshFolder(input);
        }
        if(mode==Modes.Refine && String.IsNullOrWhiteSpace(plan))throw new ArgumentException("请选择需要优化的曲目。");
        string parent=TaskFolder.Beside(input);
        if(stopping())return 130;
        Action<string> warn=message=>report(new JavaScriptSerializer().Serialize(new {message=message,level="warning"}));
        report(new JavaScriptSerializer().Serialize(new {
            message=mode==Modes.Display?"正在准备投屏界面，保留原歌词和节拍。":
                mode==Modes.Strength?"正在准备听感分级，保留歌词和已有拍点。":
                mode==Modes.Refine?"正在准备单曲优化。":
                mode==Modes.Rhythm?"正在准备节拍模型，保留歌词。":"正在临时解压内置组件，处理结束后会清理。",progress=0
        }));
        // A phase, rate or text correction does not require either neural model.
        bool light=mode==Modes.Strength, detect=mode==Modes.Rhythm;
        if(mode==Modes.Refine) {
            var spec=new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(plan);
            object raw;
            if(spec==null || !spec.TryGetValue("action",out raw))throw new ArgumentException("请选择单曲操作。");
            string action=raw as string;
            light=action=="phase" || action=="slower" || action=="faster" || action=="shift" ||
                  action=="replace" || action=="insert" || action=="remove" ||
                  action=="review-prepare" || action=="review-publish";
            detect=action=="rhythm";
        }
        using(var packed = DanceBundle.OpenSelf(stopping,warn,mode==Modes.Display,light,detect)) {
            if (stopping()) return 130;
            string Components = packed.Folder;
            string runtime = Path.Combine(Components, @"离线听写\runtime\python.exe");
            string script = Path.Combine(Components, "flow.py");
            if (!File.Exists(runtime) || !File.Exists(script))
                throw new FileNotFoundException("舞会助手内置组件不完整，请重新获取完整的舞会助手.exe。");
            string options = mode==Modes.Full ? "" : " "+mode;
            if(mode==Modes.Refine) {
                string request=Path.Combine(Components,"refine-job.json");
                File.WriteAllText(request,plan,Utf8);
                options+=" --plan "+Quote(request);
            }
            if(!net || (mode!=Modes.Full && mode!=Modes.Refine))options+=" --offline";
            string arguments = "-B -X utf8 -I " + Quote(script) + " " + Quote(input)
                + options + " --cancel-file " + Quote(marker);
            using (var work = new TaskFolder(parent,false,warn))
            using (Process p = new Process())
            using (var job = new AnalysisJob()) {
                p.StartInfo = new ProcessStartInfo(runtime, arguments) {
                    UseShellExecute = false, WorkingDirectory = Components, CreateNoWindow = true,
                    WindowStyle = ProcessWindowStyle.Hidden, RedirectStandardOutput = true, RedirectStandardError = true,
                    StandardOutputEncoding = Utf8, StandardErrorEncoding = Utf8
                };
                p.StartInfo.EnvironmentVariables["DANCE_WORK_DIR"]=work.Folder;
                p.StartInfo.EnvironmentVariables["DANCE_ASSISTANT_FOLDER"]=Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
                object gate = new object();
                p.OutputDataReceived += (sender, e) => {
                    if (!String.IsNullOrWhiteSpace(e.Data)) lock (gate) report(e.Data);
                };
                p.ErrorDataReceived += (sender, e) => {
                    if (!String.IsNullOrWhiteSpace(e.Data)) lock (gate)
                        report(new JavaScriptSerializer().Serialize(new {message = e.Data, stream = "stderr"}));
                };
                if(stopping())return 130;
                if (!p.Start()) throw new InvalidOperationException("未能启动处理程序。");
                job.Attach(p);
                p.BeginOutputReadLine();
                p.BeginErrorReadLine();
                using(File.Open(Path.Combine(work.Folder,"ready"),FileMode.CreateNew,FileAccess.Write,FileShare.Read)) {}
                bool aborted=false;
                while(!p.WaitForExit(60)){
                    if(!stopping())continue;
                    aborted=job.StopBeforePublish(work.Folder);
                    break;
                }
                p.WaitForExit();
                return aborted ? 130 : p.ExitCode;
            }
        }
    }
    // Only accept the paired output path returned by this job.
    internal static bool IsGeneratedPlayer(string source, string file, string launcher) {
        try {
            if (String.IsNullOrWhiteSpace(source) || String.IsNullOrWhiteSpace(file) ||
                !String.Equals(file,launcher,StringComparison.OrdinalIgnoreCase) ||
                !Path.IsPathRooted(file) || !String.Equals(Path.GetFullPath(file),file,StringComparison.OrdinalIgnoreCase) ||
                !String.Equals(Path.GetFileName(file),"舞会投屏.exe",StringComparison.OrdinalIgnoreCase) ||
                !File.Exists(file) || (File.GetAttributes(file)&FileAttributes.ReparsePoint)!=0)
                return false;
            string location=Path.GetDirectoryName(file).TrimEnd('\\','/');
            string root=Path.GetFullPath(source).TrimEnd('\\','/');
            if (Directory.Exists(source))
                return String.Equals(location,root,StringComparison.OrdinalIgnoreCase);
            string beside=Path.GetDirectoryName(root);
            if (String.Equals(beside.TrimEnd('\\','/'),location,StringComparison.OrdinalIgnoreCase))return true;
            string extracted=Path.Combine(beside,Path.GetFileNameWithoutExtension(root));
            return String.Equals(extracted,location,StringComparison.OrdinalIgnoreCase) &&
                (File.GetAttributes(extracted)&FileAttributes.ReparsePoint)==0;
        } catch { return false; }
    }
    private static int RunBatch(string[] args)
    {
        if (args.Length < 2) return 2;
        bool net=true,online=false;
        string log=null,marker=NewMarker(),mode=Modes.Full,plan=null;
        for (int i=2; i<args.Length; i++) {
            if (args[i]=="--offline") net=false;
            else if (args[i]=="--online") online=true;
            else if (args[i]=="--plan" && plan==null && i+1<args.Length) plan=args[++i];
            else if (Modes.IsPartial(args[i]) && mode==Modes.Full) mode=args[i];
            else if (args[i]=="--log" && i+1<args.Length) log=args[++i];
            else return 2;
        }
        if ((plan!=null)!=(mode==Modes.Refine) || (online && ((mode!=Modes.Refine && mode!=Modes.Full) || !net))) return 2;
        net=online;
        StreamWriter writer = null;
        bool outputFailed=false;
        try {
            if (log!=null) {
                log=Path.GetFullPath(log);
                if (String.Equals(log,Path.GetFullPath(args[1]),StringComparison.OrdinalIgnoreCase)) return 2;
                Directory.CreateDirectory(Path.GetDirectoryName(log));
                writer=mode!=Modes.Full ? new StreamWriter(new FileStream(log,FileMode.CreateNew,FileAccess.Write,FileShare.Read),Utf8)
                                   : new StreamWriter(log,true,Utf8);
                writer.AutoFlush=true;
            }
            Action<string> emit = line => {
                try {
                    if (writer!=null) writer.WriteLine(line);
                    else Console.Out.WriteLine(line);
                } catch (IOException) {outputFailed=true;}
            };
            try {
                int code=Run(args[1],net,marker,emit,null,mode,plan==null?null:File.ReadAllText(plan,Utf8));
                return outputFailed && code==0 ? 3 : code;
            } catch (Exception e) {
                emit(new JavaScriptSerializer().Serialize(new {message=e.Message, level="error"})); return 1;
            }
        } catch { return 2; }
        finally {
            if (writer!=null) {try {writer.Dispose();} catch {}}
            ClearMarker(marker);
        }
    }
    [STAThread]
    static int Main(string[] args)
    {
        if (args.Length>0 && args[0]=="--export-skill") return EmbeddedSkill.Command(args);
        if (args.Length>0 && args[0]=="--batch") return RunBatch(args);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        try { Application.Run(new AssistantForm(args)); return 0; }
        catch(Exception e) {MessageBox.Show(e.Message,"舞会助手",MessageBoxButtons.OK,MessageBoxIcon.Error);return 1;}
    }
}

internal sealed class Card : Panel
{
    internal Color Border;
    internal Color Fill;
    internal bool Dashed;
    internal int Radius=12;
    public Card() {
        DoubleBuffered=true;
        ResizeRedraw=true;
    }
    internal static GraphicsPath Rounded(Rectangle r, int radius)
    {
        int d=Math.Max(2,Math.Min(2*radius,Math.Min(r.Width,r.Height)));
        GraphicsPath p=new GraphicsPath();
        p.AddArc(r.X,r.Y,d,d,180,90);
        p.AddArc(r.Right-d,r.Y,d,d,270,90);
        p.AddArc(r.Right-d,r.Bottom-d,d,d,0,90);
        p.AddArc(r.X,r.Bottom-d,d,d,90,90);
        p.CloseFigure();
        return p;
    }
    protected override void OnPaint(PaintEventArgs e) {
        Graphics g=e.Graphics;
        g.SmoothingMode=SmoothingMode.AntiAlias;
        if (Width<4 || Height<4) return;
        using (GraphicsPath round=Rounded(new Rectangle(1,1,Width-3,Height-3),Radius))
        using (var fill=new SolidBrush(Fill))
        using (var pen=new Pen(Border, Math.Max(1f,Radius/10f))) {
            if (Dashed) {pen.DashPattern=new float[]{5,4};}
            g.FillPath(fill,round);
            g.DrawPath(pen,round);
        }
        base.OnPaint(e);
    }
}
internal sealed class ProgressStrip : Control
{
    public int Value;
    public Color Rail, Accent;
    public ProgressStrip(){DoubleBuffered=true;ResizeRedraw=true;}
    protected override void OnPaint(PaintEventArgs e) {
        if (Width<3 || Height<3) return;
        Graphics g=e.Graphics;g.SmoothingMode=SmoothingMode.AntiAlias;
        using(var p=Card.Rounded(new Rectangle(0,0,Width-1,Height-1),Height/2))
        using(var bg=new SolidBrush(Rail))using(var fg=new SolidBrush(Accent)){
            g.FillPath(bg,p);
            if (Value>0) {
                g.SetClip(new Rectangle(0,0, Math.Max(2,(Width*Value)/100),Height));
                g.FillPath(fg,p);g.ResetClip();
            }
        }
    }
}
internal sealed class AssistantForm : Form
{
    static Color C(int rgb){return Color.FromArgb(255,(rgb>>16)&255,(rgb>>8)&255,rgb&255);}
    static readonly Color Ink=C(0x172F44), Soft=C(0x50687C), Muted=C(0x677C8E), Teal=C(0x046F66), Dark=C(0x03564E);
    static readonly Color Paper=C(0xF4F7FA), Line=C(0xD4E0E7), GreenWash=C(0xE1F5EF), DropWash=C(0xF4FCFA), Red=C(0xAC3428);
    readonly Label brand=new Label(),subtitle=new Label(),state=new Label(),item=new Label(),hint=new Label(),
        stage=new Label(),percent=new Label(),notice=new Label(),footnote=new Label();
    readonly Button browse=new Button(),chooseFolder=new Button(),start=new Button(),cancel=new Button(),
        review=new Button(),directory=new Button(),play=new Button(),exportSkill=new Button();
    readonly TextBox history=new TextBox();
    readonly ProgressStrip progress=new ProgressStrip();
    readonly Card drop=new Card(),report=new Card();
    readonly CheckBox net=new CheckBox();
    readonly RadioButton full=new RadioButton(),displayOnly=new RadioButton(),
        strengthOnly=new RadioButton(),rhythmOnly=new RadioButton(),refineOnly=new RadioButton();
    readonly RadioButton[] modes;
    readonly ToolTip details=new ToolTip();
    readonly Panel mark=new Panel(),resources=new Panel();
    readonly Label cpu=new Label(),memory=new Label(),device=new Label();
    readonly JavaScriptSerializer json=new JavaScriptSerializer();
    string input="",output="",launcher="",marker="",resultSummary="";
    bool running,closeAfterStop,dragOver;
    volatile bool cancelled;
    float scale;
    int P(int n){return (int)Math.Round(n*scale);}
    Font F(float size, bool bold=false){return new Font("Microsoft YaHei UI",size*scale,bold?FontStyle.Bold:FontStyle.Regular,GraphicsUnit.Pixel);}
    void Place(Control x,int left,int top,int w,int h){
        x.SetBounds(P(left),P(top),P(Math.Max(1,w)),P(Math.Max(1,h)));
    }
    void LabelStyle(Label l,string text,float pixels,bool bold,Color color,ContentAlignment where=ContentAlignment.MiddleLeft){
        l.Text=text;l.Font=F(pixels,bold);l.ForeColor=color;l.TextAlign=where;l.BackColor=Color.Transparent;
        l.UseMnemonic=false;l.AutoEllipsis=true;l.AutoSize=false;l.Margin=Padding.Empty;
    }
    void StyleButton(Button b,string text,bool primary=false){
        b.Text=text;b.FlatStyle=FlatStyle.Flat;b.Cursor=Cursors.Hand;
        b.Font=F(14,true);b.AutoSize=false;b.Margin=Padding.Empty;b.Padding=Padding.Empty;
        b.UseVisualStyleBackColor=false;
        b.BackColor=primary?Teal:Color.White;b.ForeColor=primary?Color.White:Ink;
        b.FlatAppearance.BorderSize=primary?0:1;b.FlatAppearance.BorderColor=C(0xB6CBD2);
        b.FlatAppearance.MouseOverBackColor=primary?Dark:C(0xE8F3F3);
        b.FlatAppearance.MouseDownBackColor=primary?C(0x02443E):C(0xD1E8E4);
    }
    void Status(string text, Color ink, Color bg){state.Text=text;state.ForeColor=ink;state.BackColor=bg;}
    void LayoutAll(){
        if (scale<=0) return;
        int w=(int)Math.Round(ClientSize.Width/scale),h=(int)Math.Round(ClientSize.Height/scale);
        int body=w-56;
        int cardHeight=h-353;
        if (cardHeight<100) return;
        Place(mark,28,25,46,46);
        Place(brand,87,17,w-382,36);
        Place(subtitle,87,53,w-382,23);
        Place(exportSkill,w-280,30,142,33);
        Place(state,w-123,30,95,33);
        Place(drop,28,92,body,105);
        Place(item,18,19,body-280,34);
        Place(hint,18,54,body-280,28);
        Place(browse,body-250,32,106,41);
        Place(chooseFolder,body-133,32,114,41);
        for(int i=0;i<modes.Length;i++){
            int left=(body+6)*i/modes.Length,right=(body+6)*(i+1)/modes.Length;
            Place(modes[i],28+left,206,right-left-6,35);
        }
        Place(net,w-159,244,131,28);
        Place(notice,29,244,body-(running&&full.Checked?442:full.Checked?142:2),28);
        Place(resources,w-458,244,430,28);
        Place(cpu,0,0,110,28);
        Place(memory,111,0,144,28);
        Place(device,256,0,174,28);
        Place(report,28,277,body,cardHeight);
        Place(stage,18,10,body-114,31);
        Place(percent,body-94,10,76,31);
        Place(progress,20,50,body-40,8);
        Place(history,20,72,body-40,cardHeight-88);
        Place(footnote,28,h-61,body-355,44);
        Place(start,w-166,h-61,138,43);
        Place(cancel,w-156,h-61,128,43);
        Place(review,w-450,h-61,132,43);
        Place(directory,w-308,h-61,132,43);
        Place(play,w-166,h-61,138,43);
        if (play.Visible) {
            Place(start,28,h-61,125,43);footnote.Visible=false;
        }else footnote.Visible=true;
    }

    public AssistantForm(string[] args)
    {
        modes=new[]{full,displayOnly,strengthOnly,rhythmOnly,refineOnly};
        Text="舞会助手";BackColor=Paper;ForeColor=Ink;
        StartPosition=FormStartPosition.CenterScreen;DoubleBuffered=true;
        AutoScaleMode=AutoScaleMode.None;
        Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        Rectangle screen=Screen.FromPoint(Cursor.Position).WorkingArea;
        using (var g=Graphics.FromHwnd(IntPtr.Zero)) {
            scale=Math.Max(.7f,Math.Min(g.DpiX/96f,Math.Min((screen.Width-42)/706f,(screen.Height-78)/522f)));
        }
        Font=F(14);
        MinimumSize=SizeFromClientSize(new Size(P(698),P(505)));
        ClientSize=new Size(Math.Min(P(796),screen.Width-52),Math.Min(P(617),screen.Height-78));
        SuspendLayout();
        mark.BackColor=Paper;mark.Paint+=DrawMark;
        LabelStyle(brand,"舞会助手",26,true,Ink);
        LabelStyle(subtitle,"独立 HTML 投屏 · 本地舞曲库",14,false,Soft);
        LabelStyle(state,"等待选择",13,true,Teal,ContentAlignment.MiddleCenter);
        Status("等待选择",Teal,GreenWash);
        StyleButton(exportSkill,"导出精核 Skill");
        exportSkill.Font=F(13,true);exportSkill.ForeColor=Teal;
        details.SetToolTip(exportSkill,"导出内置的 Codex 逐曲精核 Skill，无需先选择舞会。");
        drop.Fill=DropWash;drop.Border=C(0x65AA9F);drop.Dashed=true;drop.Radius=P(12);
        LabelStyle(item,"将舞会 ZIP 或文件夹拖到这里",18,true,Ink);
        LabelStyle(hint,"也可以用右侧按钮选择舞会素材。",13,false,Soft);
        StyleButton(browse,"选 ZIP 文件"); StyleButton(chooseFolder,"选文件夹");
        drop.Controls.AddRange(new Control[]{item,hint,browse,chooseFolder});
        full.Text="完整处理";displayOnly.Text="更新投屏";
        strengthOnly.Text="听感分级";rhythmOnly.Text="检测节拍";refineOnly.Text="单曲优化";
        foreach(var option in modes){
            option.AutoSize=false;option.Font=F(14,true);option.Cursor=Cursors.Hand;
            option.Appearance=Appearance.Button;option.FlatStyle=FlatStyle.Flat;
            option.TextAlign=ContentAlignment.MiddleCenter;option.UseVisualStyleBackColor=false;
            option.BackColor=Color.White;option.FlatAppearance.CheckedBackColor=Teal;
            option.FlatAppearance.MouseOverBackColor=GreenWash;
            option.FlatAppearance.BorderColor=C(0xB6CBD2);
            option.CheckedChanged+=delegate{
                option.ForeColor=option.Checked?Color.White:Ink;
                option.FlatAppearance.BorderColor=option.Checked?Teal:C(0xB6CBD2);
                option.FlatAppearance.MouseOverBackColor=option.Checked?Teal:GreenWash;
                option.FlatAppearance.MouseDownBackColor=option.Checked?Dark:C(0xD1E8E4);
            };
        }
        full.Checked=true;EnableUpdates(false);
        net.Text="联网匹配歌词";net.Checked=false;net.AutoSize=false;
        net.Font=F(14,true);net.Cursor=Cursors.Hand;
        LabelStyle(notice,"",13,false,Muted);Info();
        resources.Visible=false;
        resources.Controls.AddRange(new Control[]{cpu,memory,device});
        foreach(Label label in resources.Controls)
            LabelStyle(label,"",13,false,Soft,ContentAlignment.MiddleCenter);
        resources.Paint+=delegate(object sender,PaintEventArgs e){
            using(var pen=new Pen(C(0xC2D2DA))){
                e.Graphics.DrawLine(pen,P(110),P(7),P(110),P(21));
                e.Graphics.DrawLine(pen,P(255),P(7),P(255),P(21));
            }
        };
        report.Fill=Color.White;report.Border=Line;report.Radius=P(12);
        LabelStyle(stage,"处理进度",16,true,Ink);
        LabelStyle(percent,"0%",14,true,Teal,ContentAlignment.MiddleRight);
        progress.Rail=C(0xE6EEF1);progress.Accent=Teal;
        history.Multiline=true;history.WordWrap=true;history.ReadOnly=true;history.BorderStyle=BorderStyle.None;
        history.BackColor=Color.White;history.ForeColor=Soft;history.ScrollBars=ScrollBars.Vertical;
        history.Font=F(14);history.TabStop=false;history.ShortcutsEnabled=true;history.AccessibleName="处理日志";
        history.Text="完整处理会先查舞曲库。已有播放器时，可用「单曲优化」修正个别曲目。需要 Codex 协助逐曲精核时，点击右上方「导出精核 Skill」。";
        report.Controls.AddRange(new Control[]{stage,percent,progress,history});
        LabelStyle(footnote,"只更新播放器，保留一份音乐。",13,false,Soft);
        StyleButton(start,"开始处理",true);StyleButton(cancel,"取消处理");
        StyleButton(review,"核对词与拍");StyleButton(directory,"定位文件");StyleButton(play,"启动播放器",true);
        start.Enabled=false;start.BackColor=Line;cancel.Visible=review.Visible=directory.Visible=play.Visible=false;
        Controls.AddRange(new Control[]{mark,brand,subtitle,exportSkill,state,drop,full,displayOnly,strengthOnly,rhythmOnly,refineOnly,net,notice,resources,report,footnote,start,cancel,review,directory,play});
        AcceptButton=start;
        SetDrop(this);
        net.CheckedChanged+=delegate{Info();};
        foreach(var option in modes)option.CheckedChanged+=delegate{
            if(option.Checked){Info();LayoutAll();AcceptButton=start;}
        };
        browse.Click+=delegate{BrowseZip();};
        chooseFolder.Click+=delegate{BrowseFolder();};
        exportSkill.Click+=delegate{
            if(running)return;
            try{EmbeddedSkill.ExportDialog(this, input);}
            catch(Exception err){Invalid("无法导出精核 Skill。"+err.Message);}
        };
        start.Click+=delegate{BeginJob();};
        cancel.Click+=delegate{CancelJob();};
        review.Click+=delegate{OpenOutput("review");};
        directory.Click+=delegate{OpenOutput("locate");};
        play.Click+=delegate{OpenOutput("play");};
        Resize+=delegate{LayoutAll();};
        FormClosing+=delegate(object s,FormClosingEventArgs e){
            if(running && e.CloseReason==CloseReason.UserClosing) {
                e.Cancel=true;
                if (!cancelled && MessageBox.Show(this,"立即停止本次处理，清理临时文件并退出？\r\n原始素材和已完成的分析缓存会保留。","舞会助手",MessageBoxButtons.YesNo,MessageBoxIcon.Question)!=DialogResult.Yes)
                    return;
                // The task can complete while the confirmation dialog pumps messages.
                if(!running){e.Cancel=false;return;}
                closeAfterStop=true;
                CancelJob();
                Hide();
            }
        };
        LayoutAll();ResumeLayout(true);
        if(args.Length>0)Shown+=delegate{
            if(args.Length!=1) {Invalid("请一次拖入一个 ZIP 或一个歌单目录。");return;}
            if(SelectInput(args[0])&&!displayOnly.Enabled) BeginInvoke((Action)BeginJob);
        };
    }
    string Mode {
        get {return displayOnly.Checked?Modes.Display:strengthOnly.Checked?Modes.Strength:
            rhythmOnly.Checked?Modes.Rhythm:refineOnly.Checked?Modes.Refine:Modes.Full;}
    }
    void EnableUpdates(bool enabled){
        displayOnly.Enabled=strengthOnly.Enabled=rhythmOnly.Enabled=refineOnly.Enabled=enabled;
        if(!enabled&&!running)full.Checked=true;
    }
    void LockSelection(){
        browse.Enabled=chooseFolder.Enabled=false;
        // A checked radio cannot deselect itself. Keep its white text legible.
        foreach(var option in modes){
            option.Enabled=option.Checked;
            option.Cursor=Cursors.Default;
        }
        Info();
    }
    void Info(){
        exportSkill.Enabled=!running;
        net.Visible=net.Enabled=!running&&full.Checked;
        resources.Visible=false;
        notice.ForeColor=running&&full.Checked?Teal:Muted;
        string action;
        switch(Mode){
            case Modes.Refine:
                notice.Text="选择一首歌，按核对提示或具体时段调整歌词和节拍。";
                action="选择曲目…";break;
            case Modes.Display:
                notice.Text="只更新投屏界面，保留歌词、节拍和听感分级。";
                action="更新投屏";break;
            case Modes.Strength:
                notice.Text="按同一首歌里每拍听起来的轻重，更新红、黄、蓝三档。保留拍点和歌词。";
                action="更新分级";break;
            case Modes.Rhythm:
                notice.Text="重新检测拍点和拍位，更新听感分级与投屏，保留歌词。";
                action="检测节拍";break;
            default:
                notice.Text=running?(net.Checked?"联网匹配歌词":"离线匹配歌词"):
                    "先查舞曲库，未命中再匹配词与拍。缺词时标注待判断。";
                action=play.Visible?"重新处理":"开始处理";break;
        }
        if(!running)start.Text=action;
        footnote.Text=full.Checked?"保留一份音乐，直接复用库中的词与拍。":refineOnly.Checked?"仅更新本场播放器中的所选歌曲。":"全程离线，只更新已有播放器。";
    }
    void DrawMark(object sender,PaintEventArgs e){
        var g=e.Graphics;g.SmoothingMode=SmoothingMode.AntiAlias;
        using(var tint=new SolidBrush(Teal))using(var edge=new Pen(Color.White,3.2f*scale))
        using(var frame=Card.Rounded(new Rectangle(0,0,mark.Width-1,mark.Height-1),P(13))){
            g.FillPath(tint,frame);edge.StartCap=edge.EndCap=LineCap.Round;
            int[] h={7,15,24,12,6};for(int i=0;i<h.Length;i++){
                float x=(11+i*6)*scale;g.DrawLine(edge,x,(23-h[i]/2f)*scale,x,(23+h[i]/2f)*scale);
            }
        }
    }
    void SetDrop(Control x){
        x.AllowDrop=true;
        x.DragEnter+=delegate(object s,DragEventArgs e){
            bool ok=!running && e.Data.GetDataPresent(DataFormats.FileDrop);
            e.Effect=ok?DragDropEffects.Copy:DragDropEffects.None;Hover(ok);
        };
        x.DragLeave+=delegate{Hover(false);};
        x.DragDrop+=delegate(object s,DragEventArgs e){
            Hover(false);
            if(running || !e.Data.GetDataPresent(DataFormats.FileDrop))return;
            var paths=e.Data.GetData(DataFormats.FileDrop) as string[];
            if(paths==null||paths.Length!=1) { Invalid("请一次选择一个 ZIP 或一个舞会文件夹。");return;}
            SelectInput(paths[0]);
        };
        foreach(Control child in x.Controls)SetDrop(child);
    }
    void Hover(bool hot) {
        if (dragOver==hot) return;
        dragOver=hot;
        drop.Fill=hot?GreenWash:DropWash;
        drop.Border=hot?Teal:C(0x65AA9F);
        drop.Invalidate(true);
    }
    void BrowseZip() {
        using(var d=new OpenFileDialog()){
            d.Filter="舞会 ZIP 文件 (*.zip)|*.zip";d.Title="选择舞会 ZIP 文件";d.RestoreDirectory=true;
            if(d.ShowDialog(this)==DialogResult.OK)SelectInput(d.FileName);
        }
    }
    void BrowseFolder(){
        using(var d=new FolderBrowserDialog()){
            d.Description="请选择解压后的舞会文件夹";d.ShowNewFolderButton=false;
            if(d.ShowDialog(this)==DialogResult.OK)SelectInput(d.SelectedPath);
        }
    }
    void Invalid(string message){
        MessageBox.Show(this,message,Text,MessageBoxButtons.OK,MessageBoxIcon.Information);
    }
    bool SelectInput(string value){
        try{
            value=Path.GetFullPath(value);
            if(!Assistant.ValidFile(value)){Invalid("仅支持 ZIP 文件或已解压的舞会目录。");return false;}
            input=value;output=launcher="";
            item.Text=Path.GetFileName(value.TrimEnd('\\','/'));hint.Text=value;
            details.SetToolTip(item,value);details.SetToolTip(hint,value);
            start.Enabled=true;StyleButton(start,"开始处理",true);AcceptButton=start;
            cancel.Visible=review.Visible=directory.Visible=play.Visible=false;
            Status("准备就绪",Teal,GreenWash);stage.Text="等待开始";ShowProgress(0);
            bool existing=Assistant.CanRefresh(input);
            full.Checked=true;EnableUpdates(existing);Info();
            history.Text="已选择 "+input+"\r\n"+(existing?
                (Directory.Exists(input)?"已找到播放器。":"已找到同名文件夹中的播放器。")+"选择「单曲优化」可直接调整指定曲目。":
                "首次制作请使用完整处理。原始素材会保留在原位置。");
            LayoutAll();
            return true;
        }catch(Exception){Invalid("找不到这个文件或文件夹，请重新选择。");return false;}
    }
    void ShowProgress(int p){
        progress.Value=Math.Max(0,Math.Min(100,p));percent.Text=progress.Value+"%";progress.Invalidate();
    }
    void AddMessage(string message){
        if(String.IsNullOrWhiteSpace(message))return;
        if(history.TextLength>65000)history.Text=history.Text.Substring(25000);
        history.AppendText(DateTime.Now.ToString("HH:mm:ss")+"    "+message.Trim()+"\r\n");
        history.SelectionStart=history.TextLength;history.ScrollToCaret();
    }
    void Receive(string line){
        try{
            var rec=json.Deserialize<Dictionary<string,object>>(line);
            if(rec==null) return;
            object field;
            if(rec.TryGetValue("progress",out field)&&field!=null)ShowProgress(Convert.ToInt32(field));
            if(!cancelled&&rec.TryGetValue("stage",out field)&&field is string)stage.Text=(string)field;
            if(running&&!cancelled&&rec.TryGetValue("resource_status",out field)){
                string tip=field as string;
                if(String.IsNullOrEmpty(tip))resources.Visible=false;
                else{
                    cpu.Text=(string)rec["cpu_label"];
                    memory.Text=(string)rec["memory_label"];
                    device.Text=(string)rec["device_label"];
                    foreach(Label label in resources.Controls)details.SetToolTip(label,tip);
                    resources.Visible=true;
                }
            }
            if(rec.TryGetValue("result_summary",out field))resultSummary=field as string;
            if(rec.TryGetValue("message",out field) && !String.IsNullOrEmpty(field as string))AddMessage(field as string);
            if(rec.TryGetValue("output",out field)&&field is string){
                output=(string)field;
                object path;
                launcher=rec.TryGetValue("launch",out path) ? path as string : null;
            }
        }catch{AddMessage(line);}
    }
    void BeginJob(){
        if(running||!Assistant.ValidFile(input))return;
        string selected=input;
        string mode=Mode,plan=null;
        bool online=net.Checked&&mode==Modes.Full;
        if(mode==Modes.Refine){
            try{
                using(var pick=new RefineDialog(Assistant.RefreshFolder(selected),scale)){
                    if(pick.ShowDialog(this)!=DialogResult.OK)return;
                    plan=pick.Plan;
                    online=pick.Online;
                }
            }catch(Exception err){Invalid("未能打开曲目列表。"+err.Message);return;}
        }
        marker=Assistant.NewMarker();running=true;cancelled=closeAfterStop=false;output=launcher=resultSummary="";
        Status("处理中",Teal,GreenWash);stage.Text=mode==Modes.Full?"正在制作播放器":
            mode==Modes.Refine?"单曲优化":"正在"+start.Text;
        LockSelection();
        start.Visible=review.Visible=directory.Visible=play.Visible=false;
        cancel.Visible=cancel.Enabled=true;cancel.Text="取消处理";LayoutAll();
        history.Clear();ShowProgress(0);
        AddMessage("准备读取 "+Path.GetFileName(selected));
        ThreadPool.QueueUserWorkItem(delegate{
            int code=1;
            try{
                code=Assistant.Run(selected,online,marker,
                    line=>BeginInvoke((Action)(()=>Receive(line))),()=>cancelled,mode,plan);
            }catch(Exception err){
                string message=err.Message;
                BeginInvoke((Action)(()=>AddMessage(message)));
            }finally{
                BeginInvoke((Action)(()=>EndJob(code)));
            }
        });
    }
    void CancelJob(){
        if(!running||cancelled)return;
        cancelled=true;cancel.Enabled=false;cancel.Text="正在停止";resources.Visible=false;
        Status("正在停止",Soft,Line);stage.Text="停止任务并清理临时文件";
        AddMessage("正在停止本次处理，保留原始素材和已完成的分析缓存。");
    }
    void EndJob(int code){
        Assistant.ClearMarker(marker);running=false;
        if(closeAfterStop){ Close();return; }
        start.Visible=browse.Enabled=chooseFolder.Enabled=full.Enabled=true;
        foreach(var option in modes)option.Cursor=Cursors.Hand;
        EnableUpdates(Assistant.CanRefresh(input));
        cancel.Visible=false;
        bool success=code==0&&Assistant.IsGeneratedPlayer(input,output,launcher);
        review.Visible=directory.Visible=play.Visible=success;
        play.Enabled=success;
        if(success){
            Status(full.Checked?"制作完成":"更新完成",Teal,GreenWash);
            stage.Text=displayOnly.Checked?"投屏界面已是最新版":strengthOnly.Checked?"听感分级已更新":
                              rhythmOnly.Checked?"节拍、听感分级和投屏已更新":refineOnly.Checked?"单曲优化完成":"播放器已就绪";
            if(!String.IsNullOrEmpty(resultSummary))stage.Text=resultSummary;
            ShowProgress(100);
            AddMessage("保存位置  "+output);
            start.Text="重新处理";start.BackColor=Color.White;start.ForeColor=Ink;start.FlatAppearance.BorderSize=1;
            start.FlatAppearance.MouseOverBackColor=GreenWash;
            AcceptButton=play;
        }else{
            bool wasCancelled=cancelled||code==130;
            Status(wasCancelled?"已取消":"未完成",wasCancelled?Soft:Red,wasCancelled?Line:C(0xFAE7E3));
            stage.Text=wasCancelled?"任务已取消":"请查看下方提示";
            if(code==0&&!wasCancelled) AddMessage("未能确认本次生成的播放 EXE，请检查保存位置。");
            else if(!wasCancelled)AddMessage("任务结束，退出码 "+code+"。");
            StyleButton(start,"再次处理",true);AcceptButton=start;
        }
        Info();LayoutAll();
    }
    void OpenOutput(string action){
        if(running)return;
        if(!Assistant.IsGeneratedPlayer(input,output,launcher)){
            Invalid("找不到本次生成的播放 EXE，文件可能已被移动或改名。");
            return;
        }
        try {
            if(action=="locate"){
                string explorer=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows),"explorer.exe");
                Process.Start(new ProcessStartInfo(explorer,"/select,"+Assistant.Quote(output)){UseShellExecute=false});
            } else if(action=="play"||action=="review"){
                Process.Start(new ProcessStartInfo(output,action=="review"?"--review":""){
                    UseShellExecute=false,WorkingDirectory=Path.GetDirectoryName(output)
                });
            }
        }catch(Exception e){Invalid(e.Message);}
    }
}
