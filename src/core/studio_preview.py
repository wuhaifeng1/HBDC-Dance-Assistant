"""Offline playback for one exported recording. No editor or database writes."""
import json
from pathlib import Path


_PULSE = {
    'unknown': '拍位未定', 'splice': '小节衔接', 'missingPulse': '疑似漏拍',
    'fastRun': '疑似多拍', 'phaseAmbiguity': '首拍或速度待辨', 'repeat': '重复段拍位不一致',
    'untracked': '节拍中断', 'noPulse': '未找到连续节拍', 'modelUnavailable': '节拍依据不全',
}


def _issues(song):
    import review
    data = song.get('reviewData') or {}
    notes = []
    meta = dict(data.get('meta') or {}, stats=data.get('flags') or {})
    for reason in review.version_reasons(meta):
        notes.append([0, 0, '版本', reason, ''])
    for group, label in [('lyrics', '主唱'), ('rhythm', '节拍')]:
        for item in data.get(group) or []:
            reason = (review._pending(item) if group == 'lyrics'
                      else _PULSE.get(item.get('kind')))
            if reason:
                at = item.get('start') or 0
                notes.append([at, item.get('end') or at, label, reason, item.get('detail') or ''])
    return sorted(notes, key=lambda row: row[0])


def render(song, audio_path, guide=None):
    """Return a self-contained page referencing the existing local audio by URI."""
    data = {k: song.get(k) for k in (
        'id', 'title', 'singer', 'dance', 'duration', 'bpm', 'lrc', 'beats',
        'beatPositions', 'beatMeters', 'meter', 'beatLevels', 'beatLinks')}
    data.update(audio=Path(audio_path).absolute().as_uri(), issues=_issues(song))
    # Keep JSON in an inert element. Neither a title nor a cue can terminate it.
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    payload = payload.replace('&', r'\u0026').replace('<', r'\u003c').replace('>', r'\u003e')
    return _PAGE.replace('__SONG__', payload)


_PAGE = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; media-src file: blob:; base-uri 'none'; form-action 'none'">
<title>舞会助手 · 单曲试听</title>
<style>
*{box-sizing:border-box}body{margin:0;color:#193634;background:#f6f5f0;font:15px/1.55 "Microsoft YaHei",sans-serif}
main{max-width:1120px;margin:auto;padding:32px 26px}header,.row{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header{justify-content:space-between}h1{font-size:clamp(24px,4vw,38px);line-height:1.3;margin:6px 0;overflow-wrap:anywhere}
h2{font-size:17px;margin:0 0 10px}small,#meta,#status{color:#536d69;font-size:13px}
strong{color:#116a5f;letter-spacing:.08em}section{background:white;border:1px solid #d8e2de;border-radius:14px;padding:20px;min-width:0}
#player{margin:20px 0 16px}audio{width:100%;height:43px;margin:10px 0}
button,.file,input[type=number]{font:inherit;font-size:14px;border:1px solid #bed0ca;border-radius:7px;padding:7px 11px;background:#fff;color:inherit;cursor:pointer}
button:hover,.file:hover,.active{background:#e6f4ed}button:focus-visible,.file:focus-within{outline:3px solid #d5954d}
.file{position:relative;overflow:hidden}.file input{position:absolute;opacity:0;inset:0;width:100%;cursor:pointer}
input[type=number]{width:98px;cursor:text;padding:7px}input[type=checkbox]{accent-color:#116a5f}
#clip{background:#116a5f;color:white;border-color:#116a5f}#status{margin:12px 0 0}
.grid{display:grid;grid-template-columns:1.5fr 1fr;gap:16px}.list{max-height:44vh;overflow:auto}
.list button{padding:10px 8px;text-align:left;display:grid;grid-template-columns:85px 1fr;gap:8px;width:100%;border:0;border-top:1px solid #e2e9e6;border-radius:0;overflow-wrap:anywhere}
.list small{display:block}time,#now{font:14px/1.7 Consolas,monospace;color:#116a5f}
#beat{display:flex;gap:7px;align-items:center}#beat b{background:#edf1ef;width:32px;height:32px;text-align:center;border-radius:50%;line-height:32px}
#beat .on{background:#16796b;color:white}#beat .strong{background:#ac581e}#beat .light{background:#99d3c4;color:#18423c}
#line{font-size:clamp(20px,3vw,28px);min-height:52px;margin:20px 0 4px;text-align:center;overflow-wrap:anywhere;color:#62716f}
#line .sung{color:#0a695a}#line .word{color:#aa4e14;border-bottom:3px solid #e3a86d}
#pulse{min-width:112px}footer{margin-top:16px;color:#536d69;font-size:13px}
@media(max-width:750px){main{padding:18px 12px}.grid{grid-template-columns:1fr}section{padding:14px}.row{gap:8px}}
</style></head><body><main>
<header><div><strong id="track"></strong><h1 id="title"></h1><div id="meta"></div></div>
<div class="row"><label class="file">选择音频<input type="file" id="audioFile" accept="audio/*"></label>
<label class="file">载入主唱.lrc<input type="file" id="lyricsFile" accept=".lrc,.txt"></label>
<label class="file">载入节拍 CSV<input type="file" id="beatsFile" accept=".csv"></label></div></header>
<section id="player"><div class="row"><b id="now"></b><div id="beat" aria-label="小节拍位"></div><span id="pulse"></span></div>
<div id="line"></div><audio id="audio" controls preload="metadata"></audio>
<div class="row"><label>起点（秒） <input id="start" type="number" min="0" step=".001" value="0"></label>
<label>终点（秒） <input id="end" type="number" min="0" step=".001"></label>
<button id="clip">播放片段</button><label><input id="loop" type="checkbox"> 循环片段</label>
<button id="whole">继续整曲</button></div><div id="status" role="status">点击主唱行或问题点，从前一秒开始试听。</div></section>
<div class="grid"><section><h2 id="linesTitle">主唱定位</h2><div id="lines" class="list"></div></section>
<section><h2 id="issuesTitle">待听片段</h2><div id="issues" class="list"></div></section></div>
<footer>提示来自导出时的自动核查。载入修改稿只更新本页试听，刷新页面恢复导出版本。这里不会写入数据库。</footer>
</main><script type="application/json" id="song">__SONG__</script>
<script>
'use strict'
const $=id=>document.getElementById(id), song=JSON.parse($('song').textContent)
const audio=$('audio'), duration=song.duration
const text=(id,t)=>{$(id).textContent=t}, statusNote=t=>text('status',t)
const stamp=t=>{const ms=Math.round(t*1000);return String(Math.floor(ms/60000)).padStart(2,'0')+':'+
  String(Math.floor(ms/1000)%60).padStart(2,'0')+'.'+String(ms%1000).padStart(3,'0')}
function parseLyrics(raw){
  const rows=[]
  for(const [i,line] of raw.replace(/^\uFEFF/,'').split(/\r?\n/).entries()){
    if(!line.trim())continue
    const head=/^\[(\d+):([0-5]?\d(?:\.\d+)?)\]/.exec(line)
    const parts=Array.from(line.matchAll(/<(\d+):([0-5]?\d(?:\.\d+)?)>([^<>]*)/g))
    const times=parts.map(p=>Number(p[1])*60+Number(p[2])),end=times[times.length-1]
    const words=parts.slice(0,-1).map(p=>p[3])
    if(!head||parts.length<2||head[0]+parts.map(p=>p[0]).join('')!==line||parts.at(-1)[3].trim()||
       !words.join('').trim()||Math.abs(Number(head[1])*60+Number(head[2])-times[0])>.002||
       times.some((t,j)=>!Number.isFinite(t)||j&&t<times[j-1])||times[0]>=end||end>duration+.01||
       rows.length&&times[0]<rows.at(-1).end-.002)throw Error('第 '+(i+1)+' 行逐字歌词或时间有误。')
    rows.push({t:times[0],end,words,times})
  }
  return rows
}
function parseBeats(raw){
  const lines=raw.trim().split(/\r?\n/)
  if(lines.shift()!=='t,position,meter,link,confidence,level,accent,kick')throw Error('请使用导出的节拍 CSV 表头。')
  const rows=[]
  for(const [i,line] of lines.entries()){
    if(!line.trim())continue
    const cols=line.split(',').map(v=>v.trim())
    const [t,p,m,link,confidence,,accent,kick]=cols.map(Number),level=cols[5]
    if(cols.length!==8||cols.some(v=>!v)||![t,p,m,link,confidence,accent,kick].every(Number.isFinite)||
       t<0||t>=duration||rows.length&&t<=rows.at(-1).t||![3,4].includes(m)||![0,1].includes(link)||
       !Number.isInteger(p)||p<0||p>m||!['light','normal','strong'].includes(level))throw Error('节拍 CSV 第 '+(i+2)+' 行有误。')
    rows.push({t,p,m,link,level})
  }
  return rows
}
function indexAt(rows,t){
  let lo=0,hi=rows.length
  while(lo<hi){const mid=(lo+hi)>>1;if(rows[mid].t<=t)lo=mid+1;else hi=mid}
  return lo-1
}
let lines=[],beats=(song.beats||[]).map((t,i)=>({t,p:song.beatPositions?.[i]||0,
  m:song.beatMeters?.[i]||song.meter||4,level:song.beatLevels?.[i]||'normal',link:song.beatLinks?.[i]??true}))
let current=-2,beat=-2,clip=null,objectURL='',frame
function draw(){
  const t=audio.currentTime
  text('now',stamp(t))
  let i=indexAt(lines,t)
  if(i>=0&&t>=lines[i].end)i=-1
  if(i!==current){
    $('lines').children[current]?.classList.remove('active')
    current=i
    text('line',i<0?'· · ·':'')
    if(i>=0){
      $('lines').children[i].classList.add('active')
      for(const word of lines[i].words){const span=document.createElement('span');span.textContent=word;$('line').append(span)}
    }
  }
  if(i>=0)Array.from($('line').children).forEach((el,j)=>{
    el.className=t<lines[i].times[j]?'':t<lines[i].times[j+1]?'word':'sung'
  })
  let b=indexAt(beats,t)
  if(b>=0&&(!beats[b].link||b+1===beats.length)&&t-beats[b].t>=60/(song.bpm||100))b=-1
  if(b!==beat){
    beat=b
    const item=beats[b],p=item?.p||0,m=item?.m||song.meter||4
    $('beat').replaceChildren()
    for(let j=1;j<=m;j++){
      const dot=document.createElement('b');dot.textContent=j
      if(j===p)dot.className='on '+item.level
      $('beat').append(dot)
    }
    text('pulse',!item?'等待拍点':(p?'第 '+p+' / '+m+' 拍':'拍位未定')+' · '+({strong:'强',normal:'中',light:'轻'}[item.level]||'—'))
  }
}
function play(){audio.play().catch(()=>statusNote('无法播放，请选择对应的本地音频。'))}
function startClip(){
  const from=$('start').valueAsNumber,to=$('end').valueAsNumber
  if(!(0<=from&&from<to&&to<=duration+.001)){statusNote('请选择曲目时长内的起点和终点。');return}
  clip={from,to}
  audio.currentTime=from;draw();play()
}
function tick(){
  if(clip&&(audio.currentTime>=clip.to||audio.ended)){
    if($('loop').checked){audio.currentTime=clip.from;if(audio.paused)play()}
    else{audio.pause();clip=null}
  }
  draw()
}
function animate(){tick();if(!audio.paused)frame=requestAnimationFrame(animate)}
audio.onplay=()=>{cancelAnimationFrame(frame);animate()}
audio.onseeked=audio.ontimeupdate=audio.onended=tick
audio.onerror=()=>statusNote('未能打开原音频，请点“选择音频”载入本曲。')
$('clip').onclick=startClip
$('whole').onclick=()=>{clip=null;$('loop').checked=false;play()}
function entry(parent,from,to,label,detail){
  const button=document.createElement('button'),time=document.createElement('time'),body=document.createElement('span')
  time.textContent=stamp(from);body.textContent=label
  if(detail){const small=document.createElement('small');small.textContent=detail;body.append(small)}
  button.append(time,body)
  button.onclick=()=>{
    $('start').value=Math.max(0,from-1).toFixed(3)
    $('end').value=Math.min(duration,Math.max(from+2,to+.7)).toFixed(3)
    startClip()
  }
  $(parent).append(button)
}
function showLines(rows){
  lines=rows;current=-2
  text('linesTitle','主唱定位 · '+lines.length+' 行')
  text('lines',lines.length?'':'暂无主唱行，可载入逐字 LRC。')
  for(const row of lines)entry('lines',row.t,row.end,row.words.join(''))
  draw()
}
function loadFile(id,apply){
  $(id).onchange=async e=>{
    const file=e.target.files[0];if(!file)return
    e.target.value=''
    try{await apply(file);statusNote('试听中使用 '+file.name+'，未保存到数据库。')}
    catch(err){statusNote(err.message)}
  }
}
loadFile('audioFile',file=>{
  if(objectURL)URL.revokeObjectURL(objectURL)
  clip=null;objectURL=URL.createObjectURL(file);audio.src=objectURL
})
loadFile('lyricsFile',async file=>showLines(parseLyrics(await file.text())))
loadFile('beatsFile',async file=>{beats=parseBeats(await file.text());beat=-2;draw()})
text('track','舞会助手　/　单曲试听　'+String(song.id).padStart(2,'0'))
text('title',song.title||'未命名曲目')
text('meta',[song.singer||'歌手待核',song.dance,stamp(duration),song.bpm?song.bpm+' BPM':''].filter(Boolean).join('　·　'))
text('issuesTitle','待听片段 · '+song.issues.length+' 处')
for(const [from,to,kind,reason,detail] of song.issues)entry('issues',from,to,kind+' · '+reason,detail)
if(!song.issues.length)text('issues','导出时没有标记需回听的片段。')
$('end').value=Math.min(duration,10).toFixed(3)
try{showLines(parseLyrics(song.lrc||''))}catch(err){showLines([]);statusNote(err.message)}
audio.src=song.audio
</script></body></html>"""
