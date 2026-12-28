"""One isolated DirectML worker shared by readers and review threads.

One request owns the shared buffer from write through copy-out. We never run
the same DML session concurrently. No user data is written to this channel
except numeric model inputs. CPU sessions remain available on every caller.
"""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import multiprocessing as mp
import os
import sys


BEAT, VOICE = 1, 2
FRAMES = 448
LABELS = 25055
_link = None


def _static_mask(path):
    """Give DirectML a static *mask width*, preserving real input lengths.

    This SenseVoice export creates Range(0,max(x_length + 4)). For fixed
    buffers Range must cover the padded width. Less(position,x_length+4)
    still masks padding per input. The added four positions are model prompts.
    Both NodeProtos have the same encoded size. Never patch another model or
    write a modified ONNX file. The original stays intact for CPU inference.
    """
    data=path.read_bytes()
    if hashlib.sha256(data).hexdigest()!='c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51':
        raise ValueError('不支持此语音模型')
    old=(b'\n\r/Add_output_0\x12\x1b/encoder/ReduceMax_output_0\x1a\x12/encoder/ReduceMax'
         b'"\tReduceMax*\x0f\n\x08keepdims\x18\x00\xa0\x01\x02')
    new=(b'\x12\x1b/encoder/ReduceMax_output_0\x1a\x1dfixed________________________'
         b'"\x08Constant*\x14\n\x05value*\x08\x10\x06*\x02\xc4\x03B\x00\xa0\x01\x04')
    if FRAMES!=448 or len(old)!=len(new) or not data.startswith(old,380612):
        raise ValueError('语音模型长度标记不匹配')
    return data.replace(old,new,1)


def _session(ort,home,index,kind):
    opt=ort.SessionOptions()
    opt.enable_mem_pattern=False
    opt.enable_cpu_mem_arena=False
    opt.intra_op_num_threads=1
    opt.inter_op_num_threads=1
    opt.execution_mode=ort.ExecutionMode.ORT_SEQUENTIAL
    opt.add_session_config_entry('session.intra_op.allow_spinning','0')
    opt.log_severity_level=3
    if kind==BEAT:
        opt.add_free_dimension_override_by_name('frames',1500)
        model=str(home/'节拍模型/final0.onnx')
    else:
        opt.add_free_dimension_override_by_name('N',1)
        opt.add_free_dimension_override_by_name('T',FRAMES)
        model=_static_mask(home/'离线听写/model.int8.onnx')
    net=ort.InferenceSession(model,sess_options=opt,providers=[
        ('DmlExecutionProvider',{'device_id':str(index)}),'CPUExecutionProvider'])
    if 'DmlExecutionProvider' not in net.get_providers():raise RuntimeError('DirectML 未启用')
    net.disable_fallback()
    return net


def _worker(conn,shared,home,runtime,index):
    import numpy as np
    sys.path.insert(0,str(runtime))
    try:
        import onnxruntime as ort
        if ort.__version__!='1.24.4' or 'DmlExecutionProvider' not in ort.get_available_providers():
            return
    except Exception:
        return
    buf=np.frombuffer(shared,dtype=np.float32)
    models={}
    while True:
        try:request=conn.recv()
        except (EOFError,OSError):return
        if request is None:return
        kind,n,language,itn=request
        try:
            if kind not in models:models[kind]=_session(ort,home,index,kind)
            session=models[kind]
            if kind==BEAT:
                y=session.run(['beat_logits','downbeat_logits'],{'mel':buf[:1500*128].reshape(1,1500,128)})
                out=np.vstack(y)
                if out.shape!=(2,1500):raise ValueError('节拍输出长度错误')
            else:
                x=buf[:FRAMES*560].reshape(1,FRAMES,560)
                x[:,n:]=0
                args={'x':x,'x_length':np.array([n],'i'),'language':np.array([language],'i'),
                      'text_norm':np.array([itn],'i')}
                raw=session.run(['logits'],args)[0]
                if raw.shape!=(1,FRAMES+4,LABELS):raise ValueError('语音输出长度错误')
                out=raw[0,4:n+4]
            if not np.isfinite(out).all():raise ValueError('模型结果无效')
            buf[:out.size]=out.reshape(-1)
            del out
            if kind==VOICE:del raw
            conn.send(True)
        except Exception:
            models.pop(kind,None)
            conn.send(False)


def attach(link):
    global _link
    _link=link


def reader_init():
    return dict(initializer=attach,initargs=(_link,)) if _link else {}


def _enabled(state):
    # Only the parent changes admission. Only the IPC lock owner records
    # model failures. Recovery of RAM must never clear a failed model.
    return (state[3] if len(state)>3 else BEAT|VOICE) & ~state[0]


def voice_device():
    return _link[-1] if _link and _enabled(_link[3])&VOICE else 'cpu'


def voice_epoch():
    return _link[3][4] if _link and len(_link[3])>4 else 0


def counters():
    if not _link:return 0,0,0
    state=_link[3]
    return _enabled(state),state[BEAT],state[VOICE]


def _request(kind,features,shape,language=0,itn=0):
    if not _link or not _enabled(_link[3])&kind:return
    import numpy as np
    conn,shared,lock,state,_=_link
    # Driver errors are confined to the child. If the device stops responding,
    # abandon the channel rather than consuming a later job's stale reply.
    if not lock.acquire(timeout=60):
        state[0]=BEAT|VOICE
        return
    try:
        if not _enabled(state)&kind:return
        buf=np.frombuffer(shared,dtype=np.float32)
        buf[:features.size]=features.reshape(-1)
        conn.send((kind,len(features),language,itn))
        if not conn.poll(45):raise TimeoutError()
        if not conn.recv():
            state[0]|=kind
            return
        state[kind]+=1
        return buf[:shape[0]*shape[1]].reshape(shape).copy()
    except (EOFError,OSError,ValueError,TimeoutError):
        state[0]=BEAT|VOICE
    finally:
        lock.release()


def beat(mel):
    if mel.shape==(1500,128):return _request(BEAT,mel,(2,1500))


def speech(features,language,itn):
    if 196<=len(features)<=FRAMES and features.shape[1]==560:
        return _request(VOICE,features,(len(features),LABELS),language,itn)


@contextmanager
def running(home,available,notify,runtime=None):
    """Pass a stable channel to spawned readers, even during deferred startup."""
    from resource_policy import memory,gpu_mask
    import time
    home=Path(home)
    runtime=Path(runtime) if runtime else home/'gpu_runtime'
    mode=os.environ.get('DANCE_GPU','auto').lower()
    if (mode in ('0','off','cpu') or sys.platform!='win32' or available is None or
            not (runtime/'onnxruntime/capi/DirectML.dll').is_file()):
        notify('使用 CPU 处理，独显加速已关闭或不可用。',gpu=False)
        yield None
        return
    from dance_adapter import choose
    adapter=choose()
    if not adapter:
        notify('未检测到可用独显，使用 CPU。',gpu=False)
        yield None
        return
    index,name,capacity,free=adapter
    allowed=BEAT if mode=='beat' or capacity<2800 else BEAT|VOICE
    task=conn=remote=None
    try:
        try:
            conn,remote=mp.Pipe()
            # Separate failure mask, successful request counters, admission,
            # and a revision for protecting the lyric cache during transitions.
            state=mp.RawArray('i',5)
            shared=mp.RawArray('f',1500*128 if allowed==BEAT else FRAMES*LABELS)
            lock=mp.Lock()
            attach((conn,shared,lock,state,'dml448:'+name))
        except Exception:
            notify('未能分配独显通信缓冲区，使用 CPU。',gpu=False)
            yield None
            return
        last=None
        deadline=0
        busy=False
        def update(ram,commit,reviewing=0):
            nonlocal last,task,deadline,free,busy
            now=time.monotonic()
            boundary=busy and not reviewing
            busy=bool(reviewing)
            if now<deadline and not boundary:return
            deadline=now+2
            previous=state[3]
            if last is not None and now>=update.check:
                current=choose()
                free=current[3] if current and current[:2]==adapter[:2] else 0
                update.check=now+10
            mask=gpu_mask(ram,commit,allowed,previous)
            if free is not None:
                if free<650:mask=0
                elif free<1100:mask&=BEAT
            # Loading a GPU model can briefly lower system commit. Starting a
            # duplicate CPU session then would make memory pressure worse.
            # Require a second low sample before pausing a resident beat job.
            if previous&BEAT and not mask and (free is None or free>=650):
                if not update.dip and ram and ram>=450 and commit and commit>=200:
                    update.dip=True
                    mask|=BEAT
            else:
                update.dip=False
            # Re-evaluate voice placement between songs. Never deliberately
            # change the acoustic backend halfway through a lyric review.
            if reviewing:
                mask=(mask&BEAT)|(previous&VOICE)
            if mask and task is None and state[0]!=(BEAT|VOICE):
                try:
                    task=mp.Process(target=_worker,args=(remote,shared,home,runtime,index),daemon=True)
                    task.start()
                    remote.close()
                except Exception:
                    state[0]=BEAT|VOICE
            if task is not None and not task.is_alive():
                state[0]=BEAT|VOICE
            if (previous^mask)&VOICE:state[4]+=1
            state[3]=mask
            active=_enabled(state)
            if last==(active,state[0]):return
            last=active,state[0]
            target={0:'CPU 处理',1:'独显分析节拍，CPU 核查人声',2:'独显扫描人声，CPU 分析节拍',
                    3:'独显分析节拍和全曲人声，CPU 核查短片段'}[active]
            reason=('部分独显任务失败，已转 CPU' if state[0] else
                    '显存余量不足，稍后重试' if free is not None and free<650 else
                    '内存余量不足，稍后重试' if mask!=allowed and (free is None or free>=1100)
                    else '显存余量不足，暂缓人声加速' if mask!=allowed else '')
            msg=f'{name} · {target}'+(' · '+reason if reason else '')
            notify(msg,gpu=name if active else False,gpu_mask=active,available_mb=ram,
                   commit_free_mb=commit,vram_budget_mb=free)
        update.dip=False
        update.check=time.monotonic()+10
        update(available,memory()[1])
        yield update
        msg=f'独显处理了 {state[BEAT]} 个节拍片段、{state[VOICE]} 个全曲人声片段。'
        if state[0]:msg+='未能使用独显的片段已转交 CPU。'
        notify(msg,gpu_beats=state[BEAT],gpu_voice=state[VOICE],gpu_fallback=bool(state[0]))
    finally:
        attach(None)
        if remote is not None:remote.close()
        if conn is not None:
            try:conn.send(None)
            except (EOFError,OSError):pass
            conn.close()
        if task is not None and task.pid:
            task.join(timeout=3)
            if task.is_alive():
                task.terminate()
                task.join(timeout=3)
            task.close()
