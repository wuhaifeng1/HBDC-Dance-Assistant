/* Dance projection */
;(()=>{
 const db=__YH_CATALOG__, networkIndex=__YH_INDEX__
 document.body.innerHTML='<header><b>舞会投屏</b><select aria-label="曲目"></select><button id="full">全屏</button></header><main><small></small><h1></h1><section></section><article><p></p><div></div><p></p></article><aside></aside></main><footer><button id="prev">上一首</button><audio controls></audio><button id="next">下一首</button></footer>'
 const $=s=>document.querySelector(s)
 const music=$('audio'),menu=$('select'),bar=$('section'),line=$('article div')
 let song,rows=[],active=-1,beat=-2
 db.slice(1).forEach((d,i)=>menu.add(new Option(String(i+1).padStart(2,'0')+'　'+d.title,i+1)))
 function load(id,play){
   if(id<1||id>=db.length)return
   menu.value=id
   song=db[id]
   $('h1').textContent=song.title
   $('small').textContent=[song.dance,song.singer,Math.round(song.bpm)+' BPM'].filter(Boolean).join('　 / 　')
   document.title=song.title+' · 舞会投屏'
   rows=parseLyrics(song.lrc||'',song.duration,song.beats).lines||[]
   $('aside').textContent=''
   music.src=window.mediaPaths[song.name]
   $('#prev').disabled=id===1
   $('#next').disabled=id===db.length-1
   active=-2;beat=-2;paint()
   if(play)music.play().catch(()=>{$('aside').textContent='请点击播放键。'})
 }
 function locate(list,t,key){
   let lo=0,hi=list.length
   while(lo<hi){
     const mid=(lo+hi)>>1
     if((key?list[mid][key]:list[mid])<=t)lo=mid+1
     else hi=mid
   }
   return lo-1
 }
 function paint(){
   const t=music.currentTime||0
   const i=locate(song.beats,t)
   if(beat!==i){
     beat=i
     const count=song.beatMeters?.[i]||song.meter||4
     const pos=song.beatPositions?.[i]||1+((i-(song.downbeat||0))%count+count)%count
     if(bar.children.length!==count){
       bar.replaceChildren()
       for(let n=1;n<=count;n++){
         const dot=document.createElement('b')
         dot.textContent=n;bar.append(dot)
       }
     }
     for(const dot of bar.children)dot.className=i>=0&&Number(dot.textContent)===pos?'on '+(song.beatLevels?.[i]||''):''
   }
   let j=Math.max(0,locate(rows,t,'start'))
   if(rows[j]&&rows[j].end<=t&&j+1<rows.length)j++
   if(active!==j){
     active=j
     $('p:first-child').textContent=rows[j-1]?.text||''
     $('p:last-child').textContent=rows[j+1]?.text||''
     line.replaceChildren()
     for(const w of rows[j]?.words||[]){
       const el=document.createElement('span')
       el.textContent=w.text;line.append(el)
     }
   }
   rows[j]?.words.forEach((w,n)=>{
     const pct=Math.round(100*Math.max(0,Math.min(1,(t-w.start)/Math.max(.02,w.end-w.start))))+'%'
     if(line.children[n].style.getPropertyValue('--fill')!==pct)line.children[n].style.setProperty('--fill',pct)
   })
 }
 music.onerror=()=>{$('aside').textContent='无法播放，请检查原曲位置和浏览器的音频格式支持。'}
 music.onended=()=>load(Number(menu.value)+1,true)
 menu.onchange=()=>load(Number(menu.value),!music.paused)
 $('#next').onclick=()=>load(Number(menu.value)+1,!music.paused)
 $('#prev').onclick=()=>load(Number(menu.value)-1,!music.paused)
 $('#full').onclick=()=>document.fullscreenElement?document.exitFullscreen():document.documentElement.requestFullscreen()
 document.onfullscreenchange=()=>{$('#full').textContent=document.fullscreenElement?'退出全屏':'全屏'}
 load(1,false)
 function tick(){if(!document.hidden)paint();requestAnimationFrame(tick)}
 requestAnimationFrame(tick)
})()
