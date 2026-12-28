"""Selective audio evidence, cached for local experiments. No song-specific rules."""
from pathlib import Path
import time,json,re
from ctc_clock import Clock,cues
from review_workers import samples,ordered
import numpy as np

def suspect(row):
    w=row['words']
    if len(w)<3 or not 1.8<=row['end']-row['start']<=12:return ''
    if len({x['text'].strip().casefold() for x in w})<3:return ''
    if re.search('[가-힣ぁ-ヺ]', ''.join(x['text'] for x in w)):return ''
    dt=np.diff([x['start'] for x in w]+[row['end']])
    if np.ptp(dt)<.004:return 'even'
    if max(dt[:-1])>=1.42:return 'long'
    if max(dt[:-1])>1.0 and max(dt[:-1])>2.65*np.median(dt):return 'outlier'
    if any(x>=.71 and abs(x-y)<.004 and abs(y-z)<.004 for x,y,z in zip(dt,dt[1:],dt[2:])):return 'tail'
    return ''

def inspect(clock,audio,row,pad,scale):
    lo=max(0,int((row['start']-pad)*16000))
    hi=round((row['end']+(1.3 if scale==1 else .72))*16000)
    pcm=audio[lo:hi]
    if scale!=1:
        pcm=np.interp(np.arange(0,len(pcm),scale),np.arange(len(pcm)),pcm).astype('f')
    text=''.join(w['text'] for w in row['words'])
    lang='zh' if re.search(r'[\u3400-\u9fff]',text) else 'en'
    raw=clock.infer(pcm,lang)
    return clock.align(raw,lo/16000,row,scale)

def scan(clock,path,lines,skip=()):
    plans=[(i,why) for i,row in enumerate(lines) if i not in skip and (why:=suspect(row))]
    if not plans:return {}
    audio=samples(path)
    def measure(plan):
        i,why=plan
        row=lines[i]
        a=inspect(clock,audio,row,1.2,1.)
        item={'reason':why,'a':a}
        if (a and len(a)==len(row['words'])
                and max(abs(w['start']-t[0]) for w,t in zip(row['words'],a))>=.24
                and sum(rank<=10 for t,lp,rank in a)>=max(2,len(a)*.45)):
            item['b']=inspect(clock,audio,row,1.8,1.06)
        return str(i),item
    return dict(ordered(measure,plans))
