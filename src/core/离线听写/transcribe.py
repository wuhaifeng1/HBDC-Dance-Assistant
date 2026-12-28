from pathlib import Path
import time, sys, os, re, math
import numpy as np
import miniaudio, sherpa_onnx

ROOT = Path(__file__).resolve().parent
DEST = ROOT.parent / "听写草稿"
RATE = 16000
def focus(samples):
    size=1024
    hop=256
    window=np.hanning(size).astype(np.float32)
    x=np.pad(samples,((size,size),(0,0)))
    out=np.zeros(len(x),dtype=np.float32)
    frames=np.lib.stride_tricks.sliding_window_view(x,size,axis=0)[::hop]
    hz=np.fft.rfftfreq(size,d=1/16000)
    eq=np.clip((hz-85)/80,0.1,1) * np.clip((8000-hz)/1800,0.2,1)
    for cursor in range(0,len(frames),300):
        ft=np.fft.rfft(frames[cursor:cursor+300]*window,axis=-1).astype(np.complex64)
        mid=(ft[:,0]+ft[:,1])*0.5
        side=np.abs((ft[:,0]-ft[:,1])*0.5)
        amp=np.abs(mid)+1e-7
        # discount panned instruments and sustained accompaniment
        background=amp.mean(axis=0,keepdims=True)
        strength=amp**2/(amp**2+4.0*side**2+0.75*background**2)
        filt=(0.045+0.955*strength)*eq
        recovered=np.fft.irfft(mid*filt,axis=-1)*window*0.67
        for j in range(size//hop):
            section=recovered[j::size//hop]
            t=(cursor+j)*hop
            out[t:t+section.size]+=section.ravel()
    out=out[size:size+len(samples)]
    return out/max(0.05,np.abs(out).max())


def recognizer(language="auto", threads=3):
    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(ROOT / "model.int8.onnx"), tokens=str(ROOT / "tokens.txt"),
        num_threads=threads, language=language, use_itn=False)

def read_audio(path):
    sound = miniaudio.decode(path.read_bytes(), output_format=miniaudio.SampleFormat.FLOAT32, nchannels=2, sample_rate=RATE)
    stereo = np.frombuffer(sound.samples, dtype=np.float32).reshape(-1, 2)
    return focus(stereo)

def transcribe(rec, audio):
    # Use overlapping windows to avoid mistaking words on an edit for silence.
    span, margin = 15 * RATE, int(1.2 * RATE)
    words = []
    for i in range(0, len(audio), span):
        begin = max(0, i - margin)
        window = audio[begin:i+span+margin]
        if len(window) < 0.5 * RATE or np.max(np.abs(window)) < 0.01:
            continue
        st = rec.create_stream()
        st.accept_waveform(RATE, window)
        rec.decode_stream(st)
        result = st.result
        if not result.tokens or len(result.timestamps) != len(result.tokens):
            continue
        section = []
        for at, raw in zip(result.timestamps, result.tokens):
            ts = int(round(100 * (at + begin / RATE)))
            raw = raw.replace('▁', ' ')
            token = re.sub(r'[\x00-\x1f\[\]<>]', '', raw.strip())
            if not token or token in ('unk','sil','noise','�') or not math.isfinite(ts):
                continue
            if section and (ts <= section[-1][0] or
                (not raw.startswith(' ') and re.fullmatch("[a-zA-Z0-9’'-]+", token)
                and re.search("[a-zA-Z0-9’'-]$", section[-1][1]) and ts-section[-1][0]<135)):
                section[-1][1] += token
            else:
                section.append([ts, token])
        for ts, token in section:
            if not (i * 100 <= ts * RATE < (i + span) * 100):
                continue
            if words and ts - words[-1][0] < 8 and words[-1][1] == token:
                continue
            if words and ts <= words[-1][0]:
                continue
            words.append((ts, token))
    return words

def clock(cs):
    return f"{cs//6000:02d}:{cs//100%60:02d}.{cs%100:02d}"

def lyrics(words, seconds):
    # Keep only short readable lines, leaving gaps when singing is absent.
    out = []
    row = []
    for idx, (at, token) in enumerate(words):
        row.append((at, token))
        following = words[idx+1][0] if idx+1<len(words) else int(seconds*100)
        total = sum(len(s) for _,s in row)
        if (idx+1 < len(words) and following-at < 104 and len(row) < 13
            and at - row[0][0] < 500 and total < 34
            and not (following-at >= 56 and len(row)>=6)):
            continue
        raw = ''.join(s for _,s in row).lower()
        if (total>=3 and not (len(row)==1 and total<7) and
            not re.search('欢迎收看|点赞关注|关注点赞|谢谢观看|感谢观看|感谢收看|字幕由|请订阅|谢谢大家|subscribetomy|subscribeand|thankyouforwatching|^thankyou$|^yeah+$|^uhh*$|^thethe',raw)
            and not (len(row)>4 and len({s for _,s in row})==1)):
            line = '['+clock(row[0][0])+']'
            for j,(ts,s) in enumerate(row):
                if j and re.search("[a-zA-Z0-9]$", row[j-1][1]) and re.match("[a-zA-Z0-9]",s):
                    line += ' '
                line += '<'+clock(ts)+'>'+s
            end = min(following, at+63)
            if end > at:
                out.append(line+'<'+clock(end)+'>')
        row = []
    return out

def save(path, lines):
    if not lines:
        return None
    DEST.mkdir(exist_ok=True)
    number=1
    while True:
        suffix = '' if number == 1 else ' ('+str(number)+')'
        output=DEST / (path.stem + suffix + '.lrc')
        try:
            with output.open('x', encoding='utf-8') as f:
                f.write('[by:离线听写草稿 · 歌词和时间可能有误，请试听校对]\n')
                f.write('\n'.join(lines)+'\n')
            return output
        except FileExistsError:
            number+=1

def run(rec, path):
    start=time.time()
    print('开始听写', path.name, flush=True)
    audio = read_audio(path)
    words = transcribe(rec, audio)
    lines = lyrics(words, len(audio)/RATE)
    output = save(path, lines)
    print(f'{path.name} · {time.time()-start:.1f} 秒 · {len(lines)} 行', output or '未识别出足够唱词，已跳过。', flush=True)
    return output

def main():
    if len(sys.argv)<2:
        print("将 MP3 或 WAV 拖到本命令文件上，逐字歌词将存入上一级的“听写草稿”。")
        return 0
    print('本地听写，仅供校对。伴奏、混唱和外语可能引起错字或漏句。')
    rec=recognizer()
    failures=0
    for item in sys.argv[1:]:
        path=Path(item)
        try:
            if not path.is_file() or path.suffix.lower() not in ('.mp3','.wav','.flac','.ogg'):
                raise ValueError('请选择 MP3、WAV、FLAC 或 OGG 音频。')
            if not run(rec,path): failures+=1
        except Exception as err:
            print('无法听写', path.name, str(err))
            failures+=1
    return int(failures>0)

if __name__=='__main__':
    sys.exit(main())
