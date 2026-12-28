// Score reference lyrics against words heard on this particular audio file.
(function(){
const simple=new Map()
for(let n=0;n<chars.length;n+=2)simple.set(chars[n],chars[n+1])
const simp=text=>text.replace(/[\u4e00-\u9fff]/g,c=>simple.get(c)||c)
// Network results occasionally interleave translated and original lines with
// identical time tags. Keep the language heard on this particular recording.
function originalRows(raw,script){
 const alphabet={ko:/[가-힣]/g,ja:/[ぁ-ヺ]/g,han:/[\u3400-\u9fff]/g,latin:/[a-zA-Z]/g}[script]
 if(!alphabet || !raw)return raw
 const seen=new Map(),out=[]
 for(const line of raw.split(/\r?\n/)){
   const m=/^\s*\[(\d{1,3}):([0-5]\d)(?:[.:](\d{1,3}))?\]\s*(.*)$/.exec(line)
   if(!m||/^\[\d+:/.test(m[4])){out.push(line);continue}
   const t=(+m[1]*60 + +m[2])*1000 + +(m[3]||'').padEnd(3,'0')
   const body=m[4].replace(/<\d+:\d+(?:[.:]\d+)?>/g,'')
   const length=(body.match(/[\p{L}\p{N}]/gu)||[]).length
   const score=length?(body.match(alphabet)||[]).length/length:-1
   const prev=seen.get(t)
   if(!prev){seen.set(t,{score,index:out.length});out.push(line)}
   else if(score>prev.score){out[prev.index]=line;prev.score=score}
 }
 return out.join('\n')
}
// Normalization is for comparison only. Never rewrite the original Japanese
// kanji, Korean spelling, accents or traditional Chinese in the output.
function canonical(text,script){
 const t=text.normalize('NFKC').replace(/[\u00c0-\u024f\u1e00-\u1eff]/g,c=>c.normalize('NFD').replace(/\p{M}/gu,''))
 if(script==='ja')return t.replace(/[ァ-ヶ]/g,c=>String.fromCharCode(c.charCodeAt(0)-96))
 return script==='han'?simp(t):t
}
function compareForm(parsed,script){
 const original=new Map()
 for(const line of parsed.lines){
   let changed=false
   const words=line.words.map(w=>w.text)
   for(const w of line.words){
     const key=canonical(w.text,script)
     if(key!==w.text)changed=true
     w.text=key
   }
   if(changed){
     // Index by position within the source line. Identical readings can use
     // different writing systems, even within a single sung phrase.
     for(let i=0;i<line.words.length;i++){
       const key=line.words[i].text
       if(!original.has(key))original.set(key,[])
       original.get(key).push({i,words,normalized:line.words})
     }
   }
   line.text=canonical(line.text,script)
 }
 return original
}
function restore(lines,original){
 for(const l of lines){
   const options=original.get(l.words[0]?.text)||[]
   const source=options.find(({i,normalized})=>l.words.every((w,k)=>normalized[i+k]?.text===w.text))
   if(source)l.words.forEach((w,k)=>w.text=source.words[source.i+k])
   l.text=l.words.map(w=>w.text).join('')
 }
}
// Slow vocals, sustained notes and instrumental breaks can occupy little of
// the wall-clock time. For a shorter edit require both a consistent reference
// clock and direct local ASR hits. Alignment can interpolate a whole missing
// line, so its presence in 'lines' alone is insufficient evidence.
function sparseAnchors(lines,ref,seconds,asr,cut){
 const key=s=>s.toLowerCase().replace(/[^\p{L}\p{N}]/gu,'')
 const heard=new Map()
 if(cut)for(const row of asr.lines)for(const w of row.words){
   const text=key(w.text)
   if(text)heard.set(w.start,text)
 }
 const starts=new Map()
 for(const row of ref.lines){
   const text=key(row.text)
   if(text.length<3)continue
   if(!starts.has(text))starts.set(text,[])
   starts.get(text).push(row.start)
 }
 const matched=[]
 for(const l of lines){
   const text=key(l.text),possible=starts.get(text)||[]
   if(cut){
     // An observed token keeps its original start in alignText. Inferred
     // words and homophones do not count toward this independent check.
     const hits=l.words.filter(w=>heard.get(w.start)===key(w.text)).length
     if(hits<2||hits<.60*l.words.length)continue
   }
   let offset=Infinity
   for(const t of possible){
     const dt=l.start-t
     if(dt>=-cut-1.25&&dt<=1.25&&Math.abs(dt)<Math.abs(offset))offset=dt
   }
   if(Number.isFinite(offset))matched.push({l,text,offset})
 }
 if(matched.length<7)return []
 const center=matched.map(x=>x.offset).sort((a,b)=>a-b)[Math.floor(matched.length/2)]
 const safe=matched.filter(x=>Math.abs(x.offset-center)<=.65)
 if(safe.length<(cut?9:7)||safe.length<.68*lines.length||new Set(safe.map(x=>x.text)).size<(cut?7:6)||
    safe.at(-1).l.start-safe[0].l.start<(cut?.55:.42)*seconds)return []
 return safe.map(x=>x.l)
}
// Compare the reference clock against every matched line, including edits.
// This can break a text-score tie, but never turn a failed candidate into a pass.
function clockFit(rows,ref,sec){
 const key=s=>s.toLowerCase().replace(/[^\p{L}\p{N}]/gu,'')
 const keys=ref.lines.map(l=>key(l.text)),hits=[],phrases=new Set()
 for(let j=0;j<rows.length;j++){
   const row=rows[j],s=key(row.text)
   if(s.length<3)continue
   let diff=.68,k=-1
   for(let i=(hits.at(-1)?.i??-1)+1;i<keys.length;i++){
     if(ref.lines[i].start>row.start+.68)break
     const dt=Math.abs(row.start-ref.lines[i].start)
     if(s===keys[i]&&dt<diff){diff=dt;k=i}
   }
   if(k<0)continue
   hits.push({i:k,j,diff});phrases.add(s)
 }
 if(hits.length<8||phrases.size<6||hits.length<.64*rows.length||
    rows[hits.at(-1).j].start-rows[hits[0].j].start<.42*sec)return null
 const median=hits.map(h=>h.diff).sort((a,b)=>a-b)[Math.floor(hits.length/2)]
 if(median>.31)return null
 const missing=hits.at(-1).i-hits[0].i+1-hits.length
 return {hits,summary:{anchors:hits.length,median:+median.toFixed(3),missing}}
}
const fmt=n=>String(n).padStart(2,'0')
function clock(x){let m=Math.max(0,Math.round(x*1000));return fmt(Math.floor(m/60000))+':'+fmt(Math.floor(m/1000)%60)+'.'+String(m%1000).padStart(3,'0')}
function serialize(lines){
 return lines.map(l=>'['+clock(l.start)+']'+l.words.map(w=>'<'+clock(w.start)+'>'+w.text).join('')+'<'+clock(l.end)+'>').join('\n')
}
function trimLong(rows,seconds){
 const out=[]
 for(let r of rows){
  const ws=r.words
  if(!ws?.length||!r.text.trim()||r.start>=seconds||r.end<=r.start)continue
  const n=[...r.text].reduce((s,c)=>s+(c.codePointAt(0)>255?1:.46),0)
  const pieces=Math.min(ws.length,Math.max(1,Math.ceil(n/16)))
  let from=0
  for(let k=0;k<pieces;k++){
   let to=Math.round((k+1)*ws.length/pieces)
   // Prefer an existing phrase break over splitting a spaced Chinese word.
   if(k+1<pieces&&/[\u3400-\u9fff]/.test(r.text)){
     for(const step of [0,1,-1,2,-2,3,-3]){
       const j=to+step
       if(j-from>=4&&ws.length-j>=4&&/[\s，。！？、,!?]$/.test(ws[j-1].text)){
         to=j;break
       }
     }
   }
   let words=ws.slice(from,to)
   from=to
   let text=words.map(w=>w.text).join('')
   if(words.length && text.trim())out.push({start:words[0].start,end:words.at(-1).end,text,words})
  }
 }
 return out
}
const empty=()=>({kind:'none',lines:[]})
function prepare(raw,seconds,beats){
 if(!raw||raw.length>130000)return empty()
 const p=parseLyrics(raw,seconds,beats)
 if(p.lines.length>1200||p.lines.reduce((s,l)=>s+l.words.length,0)>5000)return empty()
 return p
}
// An implausibly early first syllable sometimes swallows an entire short cue.
// Propose an interior repeat only when both adjacent lines match. A separate
// waveform check must approve the exact occurrence before it can be inserted.
globalThis.refineClock=raw=>{
 const {lrc,text,seconds,script,confirmed=[]}=JSON.parse(raw)
 const found=prepare(lrc,seconds,[]).lines
 const ref=prepare(originalRows(text,script),seconds,[])
 const plan=[],result={plan}
 if(ref.kind==='plain'||ref.lines.length<14||found.length<14)return JSON.stringify(result)
 const key=s=>canonical(s,script).toLowerCase().replace(/[^\p{L}\p{N}]/gu,'')
 const labels=ref.lines.map(l=>key(l.text)),map=new Map(),good=new Set()
 let last=-1
 for(let j=0;j<found.length;j++){
   const song=found[j],s=key(song.text)
   let best=-1,delta=1.55
   for(let k=last+1;k<labels.length&&ref.lines[k].start<=song.start+1.55;k++){
     const d=Math.abs(ref.lines[k].start-song.start)
     if(s&&s===labels[k]&&d<delta){delta=d;best=k}
   }
   if(best<0)continue
   last=best;map.set(best,j)
   if(delta<=.43)good.add(best)
 }
 if(good.size<Math.max(found.length,ref.lines.length)*.8||map.size<.96*found.length)return JSON.stringify(result)
 const extras=new Map()
 let adjusted=0
 for(const [i,j] of map){
   if(!i||!j||i+1>=labels.length||!good.has(i+1)||map.get(i+1)!==j+1)continue
   const row=found[j],target=ref.lines[i].start,w=row.words
   const hole=good.has(i-2)&&map.get(i-2)===j-1&&!map.has(i-1)
   if(!hole&&(!good.has(i-1)||map.get(i-1)!==j-1))continue
   const prev=found[j-1]
   // Preserve reliable syllable times after the first few words.
   if(target-row.start>.48&&target-row.start<=1.5&&w.length>=3&&prev.end<=target&&
      w[1].start-row.start>.42&&row.end-target>.12*w.length){
     const cut=w.findIndex((u,n)=>n>0&&u.start-target>=.11*n)
     if(cut>0&&cut<=3&&(w[cut].start-target)/cut<.62){
       for(let n=0;n<cut;n++)w[n].start=target+(w[cut].start-target)*n/cut
       row.start=target;adjusted++
     }
   }
   if(!hole||Math.abs(row.start-target)>.27||labels[i-1].length<3)continue
   const miss=ref.lines[i-1],dur=miss.end-miss.start
   if(dur<.9||dur>5||prev.end>miss.start||row.start-miss.start<.88||plan.length>=10)continue
   const others=[...good].filter(k=>labels[k]===labels[i-1]&&Math.abs(ref.lines[k].start-miss.start)>5)
   others.sort((a,b)=>Number(labels[b+1]===labels[i])-Number(labels[a+1]===labels[i]))
   const from=plan.length
   for(const other of others.slice(0,4))plan.push([miss.start,Math.min(miss.end,row.start),ref.lines[other].start])
   if(confirmed.slice(from,plan.length).some(v=>v===true)){
     const end=Math.min(miss.end,row.start)
     const words=miss.words.map(w=>({...w,start:miss.start+(w.start-miss.start)*(end-miss.start)/dur}))
     extras.set(j,{...miss,words,end})
   }
 }
 if(adjusted||extras.size){
   const all=found.flatMap((r,j)=>extras.has(j)?[extras.get(j),r]:[r])
   result.lrc=serialize(all);result.adjusted=adjusted;result.repeats=extras.size
 }
 return JSON.stringify(result)
}
globalThis.runMatch=raw=>{
 const input=JSON.parse(raw),{seconds,script,records}=input,beats=[]
 const a=prepare(input.asr,seconds,beats)
 compareForm(a,script)
 let chosen=null,best=null,measures=[],located=null
 for(let i=0;i<records.length;i++){
   const rec=records[i]
   let local=rec.local
   const text=local?rec.text:originalRows(rec.syncedLyrics||rec.plainLyrics||'',script)
   const ref=prepare(text,local?Math.max(seconds,Number(rec.duration)||0)+120:rec.duration||undefined,[])
   if(!ref.lines.length)continue
   const exact=local&&ref.kind!=='plain'&&ref.lines.at(-1).start<seconds&&ref.lines.at(-1).end<seconds+6
   if(exact && (!a.lines.length||rec.sidecar)){
     const usable=prepare(text,seconds,beats)
     const finalRows=trimLong(usable.lines,seconds)
     if(finalRows.length)return JSON.stringify({which:i,mode:'local',lrc:serialize(finalRows),lines:finalRows.length,metrics:[],guide:input.asr||''})
   }
   if(!a.lines.length)continue
   const original=compareForm(ref,script)
   const m=alignText(ref,a,seconds,beats)
   const seg=m.segments||[],heard=m.heard||[],phrases=m.phrases||0
   const active=heard.map((v,i)=>i).filter(i=>heard[i]>0)
   const supported=active.filter(i=>seg[i]>=Math.min(2,heard[i])&&seg[i]>=.22*heard[i])
   const share=supported.length/Math.max(1,active.length)
   const reach=supported.length>1?(supported.at(-1)-supported[0]+1)*m.hop/seconds:0
   const strength=share>=.68&&reach>=.50&&supported.length>=3?3:
      share>=.36&&reach>=.25&&supported.length>=2?2:supported.length?1:0
   const parts=strength
   let rows=trimLong(m.lines,seconds)
   const occupancy=items=>items.reduce((s,l)=>s+Math.min(l.end-l.start,Math.max(1,l.words.length*.78)),0)/seconds
   let partial=false
   const delta=rec.duration-seconds
   const cut=delta>4&&delta<=.4*rec.duration&&m.score>=.81&&m.coverage>=.8&&
      m.matched>=55&&supported.length>=6&&share>=.75&&reach>=.55?delta:0
   if(!local && seconds>=45 && rec.synced && ref.kind!=='plain' && rec.artistMatch && rec.titleMatch &&
      rec.metaScore>=.9 && (Math.abs(delta)<=4||cut) && parts===3 &&
      phrases>=6 && m.matched>=30 && m.coverage>=.75 && m.score>=.78 && occupancy(rows)<.29){
     const safe=sparseAnchors(m.lines,ref,seconds,a,cut)
     if(safe.length){rows=trimLong(safe,seconds);partial=true}
   }
   restore(rows,original)
   const bins=new Set(rows.map(l=>Math.floor(6*l.start/seconds)))
   const span=occupancy(rows)
   let stats={segments:seg,heard,hop:m.hop,active:active.length,supported:supported.length,parts,phrases,score:+m.score.toFixed(3),coverage:+m.coverage.toFixed(3),matched:m.matched,lines:rows.length,span:+Math.min(1,span).toFixed(3),partial}
   // Consensus over multiple lines and time ranges. A lone hook must not authorize the full song.
   const verified=parts>=2&&phrases>=(seconds<25?2:4)
   const sure=verified&&(!rec.artistConflict||m.coverage>=.75&&m.score>=.72&&parts===3)&&m.matched>=Math.min(18,Math.max(7,Math.floor(seconds*.6)))&&m.score>=.56&&m.coverage>=.48&&(span>=.29||partial)&&bins.size>=Math.min(3,Math.max(2,Math.round(seconds/10)))&&rows.length>=(seconds<25?2:4)
   stats.pass=sure
   const timing=!local&&rec.synced&&rec.titleMatch&&
       ref.kind!=='plain'&&parts===3&&sure&&clockFit(rows,ref,seconds)
   if(timing)stats.clock=timing.summary
   measures.push({i,...stats})
   let rank=m.score+.18*Math.min(.8,span)+.13*(rec.metaScore||0)+.054*share+(rec.synced ? .012 : 0)+(local ? .14 : 0)
   if(timing)rank+=.028*timing.hits.length/rows.length
   if(!local&&rec.voiceClock&&sure)rank+=.032
   if(!best||rank>best.rank)best={which:i,rank,stats}
   if(sure&&(!chosen||rank>chosen.rank))chosen={which:i,mode:local?'local':'online',rank,lrc:serialize(rows),lines:rows.length,stats}
   // A long outro outside this file is irrelevant. Require both distributed
   // raw vocal positions and an independently passing text alignment.
   if(sure&&!partial&&parts===3&&rec.positionClock&&rec.syncedLyrics&&ref.kind!=='plain'){
     const c=rec.positionClock
     const evidence=c.share+.12*c.span-.22*c.error+.08*Number(!!timing)+.08*m.score
     if(!located||evidence>located.evidence)
       located={which:i,mode:'online',rank,evidence,lrc:serialize(rows),lines:rows.length,stats}
   }
 }
 if(located&&chosen?.mode==='online'&&located.stats.coverage>=chosen.stats.coverage-.13&&
    located.stats.score>=chosen.stats.score-.12)chosen=located
 return JSON.stringify({...chosen,mode:chosen?.mode||'beats',which:chosen?.which??best?.which??-1,stats:chosen?.stats||best?.stats||{},metrics:measures,guide:input.asr||''})
}
})()

