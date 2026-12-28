"""Bounded overlap of independent acoustic windows, scoped to one event."""
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


_thread = threading.local()


def _threads(name, default, maximum):
    try:
        return max(1, min(maximum, int(os.getenv(name, default))))
    except ValueError:
        return default


def _widths():
    # Each reader runs either the beat model or ASR.
    reader = max(_threads('DANCE_ASR_THREADS', 2, 6), _threads('DANCE_BEAT_THREADS', 2, 4))
    return reader, _threads('DANCE_REVIEW_THREADS', 2, 3)


def reader_limit(readers, cpus, running):
    # A previously full review queue may have paused reading. On resumption
    # the reviews already in flight still need their CPU time.
    reader, width = _widths()
    room = ((cpus or 1) - 2 - running * width) // reader
    return min(readers, max(0 if running else 1, room))


def _cpu_slots(cpus, reading=0):
    # Reserve two threads for the desktop and short ASR work during matching.
    reader, width = _widths()
    return max(1, ((cpus or 1) - 2 - reading * reader) // width)


def review_ceiling(size, cpus):
    return min(size, _threads('DANCE_MAX_REVIEWS', 5, 5), _cpu_slots(cpus))


def spare_threads(reviewers, cpus, free_mb):
    # The first pass may still have one local recognizer running in search.
    # Allow at most one extra inference per active reviewer, two per event.
    if free_mb is None or free_mb < 2400:
        return 0
    return max(0, min(reviewers, 2 if free_mb >= 3400 else 1,
                      _cpu_slots(cpus) - reviewers, (free_mb - 1250) // 450 - reviewers))


class ReviewWorkers:
    def __init__(self, cancel, free_mb):
        self.cancel = cancel
        self.reuse = free_mb is not None and free_mb >= 2800
        self.pool = None
        self._lock = threading.Lock()
        self._extra = self._busy = self._limit = 0

    def adjust(self, reviewers, cpus, free_mb, reading, running, readers_done):
        """Only the dispatcher changes admission. Running calls always finish."""
        # Reviewers share one model. Admit a second track sooner than a
        # second reader process. Extra tracks retain the larger reserve.
        ram = free_mb or 0
        rise = (ram - 1250) // 500
        hold = (ram - 1250 + 300) // 500
        pair = 2 if ram >= (1100 if self._limit >= 2 else 1450) else 1
        budget = max(pair, rise, min(self._limit, hold))
        # A full match queue can pause the readers even with songs left.
        # Keep space for one to resume before enabling the fifth review.
        if not readers_done:
            reviewers = min(reviewers, 4)
            reading = max(1, reading)
        cpu = _cpu_slots(cpus, reading)
        self._limit = min(reviewers, cpu, budget)
        extra = spare_threads(max(self._limit, running), cpus, free_mb) if readers_done else 0
        self.reuse = ram >= 2800
        with self._lock:
            if extra and not self.pool:
                self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='evidence')
            self._extra = extra
            # An already borrowed window can outlive a change in the limit.
            return min(self._limit, max(1, cpu - self._busy)), extra

    def readers_done(self, reviewers, cpus, free_mb):
        return self.adjust(reviewers, cpus, free_mb, 0, 0, True)

    def _borrow(self):
        with self._lock:
            if self._busy >= self._extra:
                return False
            self._busy += 1
            return True

    def _release(self):
        with self._lock:
            self._busy -= 1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.pool:
            self.pool.shutdown(cancel_futures=True)

    def run(self, check, *args):
        self.cancel()
        _thread.work = self
        try:
            answer = check(*args)
            self.cancel()
            return answer
        finally:
            # Threads are reused, audio and model outputs must not be.
            _thread.__dict__.clear()


def ordered(fn, items):
    """Do not queue work behind other tracks. Always merge in input order."""
    work = getattr(_thread, 'work', None)
    items = iter(items)
    for first in items:
        if work:
            work.cancel()
        if not work or not work._borrow():
            yield fn(first)
            continue
        try:
            try:
                second = next(items)
            except StopIteration:
                yield fn(first)
                return
            future = work.pool.submit(fn, second)
            try:
                left = fn(first)
                work.cancel()
                right = future.result()
                work.cancel()
            finally:
                if not future.cancel():
                    # On an error, join this window before its input may change.
                    future.exception()
        finally:
            work._release()
        yield left
        yield right


def probes(local, row, settings):
    """Only for fixed sets of independent measurements on the same phrase."""
    return list(ordered(lambda pair: local(row, *pair), settings))


def samples(path, rate=16000, stereo=False):
    """Reuse the baseline mono decode in the same recording's full scan."""
    from ctc_clock import samples as decode
    work = getattr(_thread, 'work', None)
    if not work or not work.reuse or stereo or rate != 16000:
        return decode(path, rate, stereo)
    stat = Path(path).stat()
    key = (path, stat.st_size, stat.st_mtime_ns, stat.st_ino)
    if getattr(_thread, 'source', None) == key:
        return _thread.pcm
    pcm = decode(path, rate, stereo)
    if pcm.nbytes <= 24 * 1024**2:
        pcm.flags.writeable = False
        _thread.source, _thread.pcm = key, pcm
    return pcm


def infer(clock, pcm, language, compute):
    # Alternative lyrics over identical samples need different alignments,
    # but identical acoustic logits. Compare exact PCM bytes, never times alone.
    work = getattr(_thread, 'work', None)
    if not work or not work.reuse or pcm.nbytes > 768 * 1024:
        return compute(pcm, language)
    key = (clock, language, pcm.dtype, pcm.shape, pcm.tobytes())
    if getattr(_thread, 'key', None) == key:
        return _thread.logits
    raw = compute(pcm, language)
    if raw.nbytes <= 10 * 1024**2:
        raw.flags.writeable = False
        _thread.key, _thread.logits = key, raw
    return raw
