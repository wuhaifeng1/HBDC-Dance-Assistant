using System;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using System.Windows.Forms;

// Read the same track numbers, review events and lyric onsets as the review page.
// No player process is started when selecting a track.
internal sealed class RefineTrack
{
    internal int Id;
    internal double Duration;
    internal string Title, Description, Status, Timeline;
    internal readonly List<Range> Hints=new List<Range>();
    internal sealed class Range
    {
        internal string Label, Start, End, Words;
        public override string ToString(){return Label;}
    }
    public override string ToString(){
        return Id.ToString("00")+"　"+Title+(Status.Length==0?"":"　·　"+Status);
    }
    internal static List<RefineTrack> Read(string folder) {
        string html;
        using(var f=new FileStream(Path.Combine(folder,"舞会投屏.exe"),FileMode.Open,FileAccess.Read,FileShare.Read|FileShare.Delete))
        using(var archive=new ZipArchive(f,ZipArchiveMode.Read,false,Encoding.UTF8)){
            var page=archive.GetEntry("歌词核对.html");
            if(page==null)throw new InvalidDataException("这份播放器没有核对页，请先使用完整处理。");
            using(var r=new StreamReader(page.Open(),Encoding.UTF8))html=r.ReadToEnd();
        }
        var rows=new List<RefineTrack>();
        var summary=new Regex(@"<details data-mode=""([^""]*)""[^>]* data-duration=""([\d.]+)""[^>]*><summary><i>(\d+)</i><div><b>([^<]*)</b><small>([^<]*)</small>");
        var points=new Regex(@"<div class=""event( alert)?""><button [^>]*data-time=""([\d.]+)""[^>]*><time>([^<]*)</time></button>([^<]*)");
        foreach(Match m in summary.Matches(html)){
            int pos=m.Index+m.Length,stop=html.IndexOf("</details>",pos,StringComparison.Ordinal);
            if(stop<0)throw new InvalidDataException("播放器的核对页不完整。");
            string contents=html.Substring(pos,stop-pos);
            var flags=new HashSet<string>(m.Groups[1].Value.Split(' '));
            var song=new RefineTrack{
                Id=Int32.Parse(m.Groups[3].Value,CultureInfo.InvariantCulture),
                Title=WebUtility.HtmlDecode(m.Groups[4].Value),
                Description=WebUtility.HtmlDecode(m.Groups[5].Value),
                Duration=Double.Parse(m.Groups[2].Value,CultureInfo.InvariantCulture),
                Timeline=Regex.Match(contents,@"<script type=""application/json"">([^<]*)</script>").Groups[1].Value,
                Status=flags.Contains("unmatched")?"未匹配歌词":flags.Contains("gaps")?"原词缺口":flags.Contains("pulse")?"节拍待辨":
                    flags.Contains("listen")?"待回听":flags.Contains("beats")?"仅节拍":""
            };
            foreach(Match point in points.Matches(contents)){
                string note=WebUtility.HtmlDecode(point.Groups[4].Value);
                if(!point.Groups[1].Success&&!note.Contains("拍的小节位置未定"))continue;
                string stamp=point.Groups[3].Value;
                string[] limits=stamp.Split('–');
                // Report ranges name the last beat inclusively. The editor's
                // end time is exclusive, including for single-point events.
                double last=RefineDialog.Seconds(limits[limits.Length-1]);
                string until=last+.01>=song.Duration?"":(last+.01).ToString("F2",CultureInfo.InvariantCulture);
                song.Hints.Add(new Range{
                    Label=stamp+"　"+note,
                    Start=point.Groups[2].Value,End=until
                });
            }
            rows.Add(song);
        }
        if(rows.Count==0)throw new InvalidDataException("未找到可优化的曲目，请先生成带核对页的播放器。");
        return rows;
    }
    internal IEnumerable<Range> Lines() {
        if(String.IsNullOrEmpty(Timeline))yield break;
        var rows=new JavaScriptSerializer().Deserialize<object[][]>(Timeline);
        foreach(object[] row in rows){
            var text=new StringBuilder();
            foreach(object[] word in (object[])row[2])text.Append((string)word[1]);
            string words=text.ToString();
            if(words.StartsWith("副行　",StringComparison.Ordinal))continue;
            int ms=Convert.ToInt32(row[0]);
            string clock=String.Format(CultureInfo.InvariantCulture,"{0:00}:{1:00.000}",ms/60000,(ms%60000)/1000.0);
            yield return new Range{Label=clock+"　"+words,Start=clock,End="",Words=words};
        }
    }
}

internal sealed class RefineDialog : Form
{
    static readonly string[] Keys={"auto","lyrics","version","rhythm","shift","replace","insert","remove","phase","slower","faster"};
    static readonly string[] Actions={"自动复核歌词与节拍","校准歌词时间","重新匹配歌词版本","重新检测节拍","整体或分段移词",
        "替换一行歌词","补一行缺词","删除一行多余歌词","指定起始拍位","节拍减半","节拍加倍"};
    static readonly string[] Guides={
        "复核已标记的问题。仍缺词时，可补一行或重新匹配版本。","按原声校准选中唱句的亮字时间，保留词文和节拍。",
        "按歌曲信息重新匹配整首歌词。","根据原曲重新检测节拍，保留歌词。",
        "正数延后，负数提前。默认整曲，也可填写起止时间。","选取对应的主唱歌词，输入这一行的完整新词。",
        "在原有歌词空档中填写起止时间和需要补入的一行歌词。","选择需要删除的一行主唱歌词，其余歌词保留原时间。",
        "将所选时段的第一个拍点指定为第几拍。","每隔一拍计数一次。","在相邻拍点之间增加一次计数。"
    };
    readonly Color ink=Color.FromArgb(23,47,68), soft=Color.FromArgb(80,104,124), teal=Color.FromArgb(4,111,102);
    readonly float scale;
    readonly ComboBox song=new ComboBox(), action=new ComboBox(), point=new ComboBox();
    readonly TextBox start=new TextBox(), end=new TextBox(), words=new TextBox();
    readonly NumericUpDown value=new NumericUpDown();
    readonly CheckBox net=new CheckBox();
    readonly Label meta,guide,pointLabel,valueLabel,startLabel,endLabel,clockLabel,error;
    readonly Button apply=new Button(), close=new Button();
    internal string Plan {get;private set;}
    internal bool Online {get;private set;}
    string Key {get{return Keys[action.SelectedIndex];}}
    RefineTrack Track {get{return (RefineTrack)song.SelectedItem;}}
    int P(int v){return (int)Math.Round(scale*v);}
    void Place(Control c,int x,int y,int width,int height){
        c.SetBounds(P(x),P(y),P(width),P(height));Controls.Add(c);
    }
    Label Caption(string text,int x,int y,int width,bool heading=false){
        var l=new Label{Text=text,AutoSize=false,TextAlign=ContentAlignment.MiddleLeft,
            ForeColor=heading?ink:soft,AutoEllipsis=true,UseMnemonic=false};
        if(heading)l.Font=new Font(Font,FontStyle.Bold);
        Place(l,x,y,width,23);
        return l;
    }
    void Picker(ComboBox c,string title,int y){
        c.DropDownStyle=ComboBoxStyle.DropDownList;c.AccessibleName=title;c.MaxDropDownItems=13;
        c.DropDownWidth=Math.Min(P(820),Screen.FromPoint(Cursor.Position).WorkingArea.Width-P(50));
        Place(c,24,y,552,29);
    }
    void ButtonStyle(Button button,string text,int x,bool primary){
        button.Text=text;button.FlatStyle=FlatStyle.Flat;button.Cursor=Cursors.Hand;
        button.BackColor=primary?teal:Color.White;button.ForeColor=primary?Color.White:ink;
        button.FlatAppearance.BorderColor=primary?teal:Color.FromArgb(182,203,210);
        button.Font=new Font(Font,FontStyle.Bold);
        Place(button,x,449,117,38);
    }
    internal RefineDialog(string folder,float parentScale){
        var tracks=RefineTrack.Read(folder);
        scale=parentScale;
        AutoScaleMode=AutoScaleMode.None;StartPosition=FormStartPosition.CenterParent;
        FormBorderStyle=FormBorderStyle.FixedDialog;MaximizeBox=MinimizeBox=ShowInTaskbar=false;
        Text="单曲优化";BackColor=Color.FromArgb(244,247,250);ForeColor=ink;
        Font=new Font("Microsoft YaHei UI",14*scale,FontStyle.Regular,GraphicsUnit.Pixel);
        ClientSize=new Size(P(600),P(507));
        SuspendLayout();
        Caption("选择曲目",24,15,112,true);
        Caption("共 "+tracks.Count+" 首",438,15,138).TextAlign=ContentAlignment.MiddleRight;
        Picker(song,"选择曲目",42);song.Items.AddRange(tracks.ToArray());
        meta=Caption("",24,72,552);
        Caption("优化内容",24,109,552,true);
        Picker(action,"优化内容",136);action.Items.AddRange(Actions);
        guide=Caption("",24,166,552);
        pointLabel=Caption("核对提示",24,203,552,true);
        Picker(point,"定位时段",230);
        startLabel=Caption("开始时间",24,273,140,true);
        endLabel=Caption("结束时间",188,273,140,true);
        start.AccessibleName="开始时间";end.AccessibleName="结束时间";
        Place(start,24,301,142,29);Place(end,188,301,142,29);
        clockLabel=Caption("填秒数或分:秒，结束留空至曲尾",345,301,231);
        valueLabel=Caption("",24,344,552,true);
        words.AccessibleName="完整新词";Place(words,24,372,552,29);
        Place(value,24,372,155,29);
        net.Text="联网匹配歌词";net.Cursor=Cursors.Hand;Place(net,24,223,200,36);
        error=Caption("",24,409,552);error.ForeColor=Color.FromArgb(172,52,40);
        ButtonStyle(close,"取消",330,false);close.DialogResult=DialogResult.Cancel;CancelButton=close;
        ButtonStyle(apply,"应用到本曲",459,true);apply.Click+=delegate{Submit();};AcceptButton=apply;
        int pending=tracks.FindIndex(t=>t.Status.Length>0 && t.Status!="仅节拍");
        song.SelectedIndex=Math.Max(0,pending);action.SelectedIndex=0;
        song.SelectedIndexChanged+=delegate{RefreshOptions(true);};
        action.SelectedIndexChanged+=delegate{RefreshOptions(false);};
        point.SelectedIndexChanged+=delegate{
            var r=point.SelectedItem as RefineTrack.Range;
            start.Text=r==null?(Key=="insert"?"":"0"):r.Start;
            end.Text=r==null?"":r.End;
            words.Text=r==null?"":r.Words;
            error.Text="";
        };
        RefreshOptions(true);
        ResumeLayout(true);
    }
    void RefreshOptions(bool songChanged){
        string key=Key;
        bool version=key=="version", insert=key=="insert", shift=key=="shift", phase=key=="phase";
        bool line=key=="replace"||key=="remove",edit=key=="replace"||insert;
        string old=point.Tag as string;
        meta.Text=Track.Description;
        guide.Text=Guides[action.SelectedIndex];
        pointLabel.Text=line?"选择原歌词":"核对提示或手动定位";
        point.AccessibleName=pointLabel.Text;
        net.Visible=version;
        pointLabel.Visible=point.Visible=startLabel.Visible=start.Visible=clockLabel.Visible=!version;
        endLabel.Visible=end.Visible=!version&&!line;
        clockLabel.Text=line?"只改选中的这一行":insert?"起止时间必填，支持秒数或分:秒":"填秒数或分:秒，结束留空至曲尾";
        words.Visible=edit;value.Visible=shift||phase;
        valueLabel.Visible=shift||phase||edit;
        value.AccessibleName=valueLabel.Text=shift?"偏移秒数":phase?"第一落拍的位置":"完整新词";
        if(phase||shift){
            value.Minimum=shift?-3600:1;value.Maximum=shift?3600:4;
            value.DecimalPlaces=shift?3:0;value.Increment=shift ? .1M : 1;value.Value=shift?0:1;
        }
        error.Text="";
        if(songChanged||line!=(old=="replace"||old=="remove")||insert!=(old=="insert")){
            point.BeginUpdate();point.Items.Clear();
            if(line){
                foreach(var row in Track.Lines())point.Items.Add(row);
                if(point.Items.Count==0)point.Items.Add("暂无逐行歌词，请先匹配版本");
            }else{
                point.Items.Add(insert?"手动填写空档的起止时间":Track.Hints.Count==0?"手动填写时间，默认整曲":"整曲或手动填写时间　·　"+Track.Hints.Count+" 处提示可选");
                point.Items.AddRange(Track.Hints.ToArray());
            }
            point.SelectedIndex=0;
            point.EndUpdate();
        }
        point.Tag=key;
        start.ReadOnly=line;
        apply.Enabled=!line||point.SelectedItem is RefineTrack.Range;
        apply.Text=key=="remove"?"删除所选行":"应用到本曲";
        int bottom=version?273:edit||shift||phase?409:339;
        error.Top=P(bottom);
        close.Top=apply.Top=P(bottom+35);
        ClientSize=new Size(P(600),P(bottom+93));
        if(Visible&&Bottom>Screen.FromControl(this).WorkingArea.Bottom)
            Top=Math.Max(Screen.FromControl(this).WorkingArea.Top,Screen.FromControl(this).WorkingArea.Bottom-Height);
    }
    internal static double Seconds(string text){
        string[] fields=text.Trim().Replace('：',':').Split(':');
        int min=0;
        double sec;
        if(fields.Length>2||(fields.Length==2&&!Int32.TryParse(fields[0],NumberStyles.None,CultureInfo.InvariantCulture,out min))
           || !Double.TryParse(fields[fields.Length-1],NumberStyles.AllowDecimalPoint,CultureInfo.InvariantCulture,out sec)
           || Double.IsNaN(sec) || Double.IsInfinity(sec) || sec<0 || (fields.Length==2&&sec>=60))
            throw new FormatException();
        return min*60.0+sec;
    }
    void Submit(){
        string op=Key;
        double from;
        double? to=null;
        if(op=="insert"&&(String.IsNullOrWhiteSpace(start.Text)||String.IsNullOrWhiteSpace(end.Text))){
            error.Text="请填写这一行的开始时间和结束时间。";return;
        }
        try{
            from=op=="version"||String.IsNullOrWhiteSpace(start.Text)?0:Seconds(start.Text);
            if(op!="version"&&op!="replace"&&op!="remove"&&!String.IsNullOrWhiteSpace(end.Text))to=Seconds(end.Text);
        }catch(FormatException){error.Text="请输入秒数或分:秒，例如 86.5 或 01:26.50。";return;}
        if(from>=Track.Duration||to<=from||to>Track.Duration+.005){
            error.Text="起止时间须在曲目内，结束时间应晚于开始时间。";return;
        }
        if(to>Track.Duration)to=Track.Duration;
        if(op=="shift"&&value.Value==0){error.Text="请填写提前或延后的秒数。";return;}
        bool edit=op=="replace"||op=="insert";
        string text=edit?words.Text.Trim():"";
        if(edit&&text.Length==0){error.Text="请输入这一行的完整歌词。";return;}
        if(op=="phase"&&value.Value!=Decimal.Truncate(value.Value)){error.Text="拍位须为整数。";return;}
        int? line=(op=="replace"||op=="remove") ? (int?)point.SelectedIndex : null;
        Plan=new JavaScriptSerializer().Serialize(new {track=Track.Id,action=op,start=from,end=to,line=line,
            value=(op=="phase"||op=="shift")?value.Value:0,text=text});
        Online=op=="version"&&net.Checked;
        DialogResult=DialogResult.OK;
    }
}
