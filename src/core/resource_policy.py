"""Memory in MiB. Keep machine-wide commit separate from available physical pages."""
import os
import sys


def memory():
    if sys.platform == 'win32':
        import ctypes
        status = (ctypes.c_ulonglong * 8)()
        status[0] = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status[2] >> 20, status[4] >> 20
    return None, None


def gpu_mask(ram, commit, allowed, previous=0):
    """Bit 1 = beat, bit 2 = voice. A resident session costs less than a new one."""
    if ram is None or commit is None:
        return 0
    beat = (520, 400) if previous & 1 else (800, 720)
    voice = (950, 800) if previous & 2 else (1650, 1650)
    mask = int(ram >= beat[0] and commit >= beat[1])
    if mask and ram >= voice[0] and commit >= voice[1]:
        mask |= 2
    return mask & allowed


def tune_threads(cpus, initial_readers):
    # One isolated reader can use more CPU without duplicating either model.
    # Explicit overrides still take precedence. Leave room for matching and UI.
    width = max(1, min(4, (cpus - 2) // (initial_readers + 1)))
    os.environ.setdefault('DANCE_ASR_THREADS', str(width))
    os.environ.setdefault('DANCE_BEAT_THREADS', str(width))
    os.environ.setdefault('DANCE_REVIEW_THREADS', '3' if cpus >= 10 and initial_readers == 1 else '2')


def reader_budget(maximum, ram, previous=1):
    # Reader processes keep their own acoustic models. Lower admission under
    # pressure, but do not interrupt a song or tear down a working model.
    if ram is None:
        return 1
    rise = 1 + max(0, ram - 1100) // 950
    hold = 1 + max(0, ram - 700) // 950
    return min(maximum, max(rise, min(previous, hold)))


def headroom(available, commit):
    if available is None or commit is None:
        return available
    return min(available, commit)

def cpu_sample():
    if sys.platform == 'win32':
        import ctypes
        idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
        if ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return idle.value, kernel.value + user.value


class Monitor:
    def __init__(self):
        self.last = cpu_sample()
        self.next = 0

    def report(self, notify, progress, ram, reading, reviewing):
        import time
        from gpu_dispatch import counters
        now = time.monotonic()
        if now < self.next:
            return
        self.next = now + 3
        current = cpu_sample()
        cpu = '系统 CPU —'
        if current and self.last and current[1] > self.last[1]:
            load = 1 - (current[0]-self.last[0])/(current[1]-self.last[1])
            cpu = f'系统 CPU {max(0,min(1,load)):.0%}'
        self.last = current
        mask, beats, voice = counters()
        gpu = ('CPU 模式','GPU 加速 · 节拍','GPU 加速 · 人声','GPU 加速 · 节拍与人声')[mask]
        mem = '可用内存 —' if ram is None else f'可用内存 {ram/1024:.1f} GB'
        detail = [f'{cpu}　{mem}', gpu]
        if beats or voice:
            detail.append(f'GPU 累计处理音频片段　节拍 {beats} 段，人声 {voice} 段')
        if reading or reviewing:
            detail.append(f'当前并行任务　读曲 {reading} 个，核查 {reviewing} 个')
        notify('', progress, resource_status='\n'.join(detail), gpu_counts=[beats, voice],
               cpu_label=cpu, memory_label=mem, device_label=gpu)
