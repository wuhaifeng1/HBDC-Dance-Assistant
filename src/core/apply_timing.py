"""Entry point for post-resolution word timing in the staged dance assistant."""
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from ctc_clock import cues,Clock
from replica import _stamp
from consensus import calibrate

@lru_cache(maxsize=1)
def session(home):
    return Clock(home)

def encode(raw,orig,rows,changes):
    indexed={m['line']:m for m in changes if m.get('tail')}
    output=[];last=0
    assert len(orig)==len(rows)==len(raw.splitlines())
    for j,(line,a,b) in enumerate(zip(raw.splitlines(),orig,rows)):
        assert [v['text'] for v in a['words']]==[v['text'] for v in b['words']]
        # The ordinary LRC remains readable in a single-voice player.
        # Only projection uses an earlier start during an actual overlap.
        w=a['words'] if j in indexed else b['words']
        stamp=[round(p['start']*1000) for p in w]+[round(b['end']*1000)]
        if any(t>=u for t,u in zip(stamp,stamp[1:])) or stamp[0]<last:
            raise ValueError('Timing conflict')
        last=stamp[-1]
        if b==a:output.append(line)
        else:
            output.append('['+_stamp(stamp[0])+']'+''.join(
                 '<'+_stamp(s)+'>'+word['text'] for s,word in zip(stamp,w))+'<'+_stamp(last)+'>')
    return '\n'.join(output)

def update(pick,result):
    orig,rows,diag,meta=result
    if not diag:return False
    text=encode(pick['lrc'],orig,rows,meta)
    details=deepcopy(pick.get('recovery') or {})
    details['wordTiming']={'version':7,'methods':diag,'checks':[
        {k:m[k] for k in ('line','estimated')} for m in meta if m['estimated']]}
    pick.update(lrc=text,noteOverlap=[m for m in meta if m.get('tail')],recovery=details)
    return True

def improve(pick,a,t,home):
    if (not pick.get('lrc') or pick.get('mode')!='online' or t.get('sidecar')
        or a.get('embedded') or (pick.get('recovery') or {}).get('wordTiming')):return False
    try:
        raw=pick['lrc']
        if len(raw.splitlines())!=len(cues(raw)):return False
        song=dict(lrc=raw,guide=pick.get('guide') or a.get('lrc') or '',duration=a['duration'])
        result=calibrate(song,t['path'],session(Path(home)))
        return update(pick,result)
    except (ValueError,RuntimeError,OSError,KeyError,ImportError,AssertionError,TypeError,IndexError) as exc:
        pick.setdefault('reviewWarnings',[]).append('逐字校时未应用，保留原时间。'+type(exc).__name__)
        return False
