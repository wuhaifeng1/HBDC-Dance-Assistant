"""Read-only comparison of a complete vocal reference and the projected lead."""
import argparse
from dataclasses import dataclass
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import sys
import unicodedata


TIME = r'\d+:\d{1,2}(?:\.\d+)?'
LINE = re.compile(r'\[(' + TIME + r')\]\s*')
WORD = re.compile(r'<(' + TIME + r')>')
META = re.compile(r'^\[[a-zA-Z]+:.*\]$')


@dataclass(frozen=True)
class Char:
    text: str
    line: int
    column: int
    start: float | None
    end: float | None


def seconds(stamp):
    m, s = stamp.split(':')
    return round(int(m) * 60 + float(s), 3)


def chars(raw, *, lead=False):
    """Keep file positions and lead word boundaries even when line wraps differ."""
    rows = []
    for line, row in enumerate(raw.splitlines(), 1):
        row = row.strip()
        if not row or META.fullmatch(row):
            continue
        times = []
        while match := LINE.match(row):
            times.append(seconds(match[1]))
            row = row[match.end():]
        if lead and len(times) != 1:
            raise ValueError(f'请检查主唱.lrc 第 {line} 行行首时间。')
        for t in times or [None]:
            rows.append((t, line, row))
    # Multi-stamp LRC encodes several performances on one physical line.
    if not lead and all(t is not None for t, _, _ in rows):
        rows.sort(key=lambda r: r[0])
    result = []
    for t, line, row in rows:
        parts = WORD.split(row)
        column = 0
        for i in range(0, len(parts), 2):
            start = seconds(parts[i-1]) if i and lead else t
            end = seconds(parts[i+1]) if lead and i+1 < len(parts) else start
            for ch in unicodedata.normalize('NFKC', parts[i]).casefold():
                if unicodedata.category(ch)[0] in 'LMN':
                    column += 1
                    result.append(Char(ch, line, column, start, end))
    return result


def gap(shown, i, j, duration):
    """Bound a difference by the preceding release and next attack, in seconds."""
    left = shown[i-1].end if i else 0.0
    right = shown[j].start if j < len(shown) else duration
    if left >= right:  # Contiguous words or several letters in the same word.
        left = shown[i-1].start if i else 0.0
        right = shown[j].end if j < len(shown) else duration
    return [left, right]


def locate_missing(ref, shown, i, end, j, before, after, duration):
    """A repeated syllable can belong on either side. Prefer the audible gap."""
    lo = hi = 0
    while lo > -before and ref[i+lo-1].text == ref[end+lo-1].text:
        lo -= 1
    while hi < after and ref[i+hi].text == ref[end+hi].text:
        hi += 1

    def score(offset):
        k = j + offset
        left = shown[k-1].end if k else 0.0
        right = shown[k].start if k < len(shown) else duration
        time = ref[i+offset].start
        inside = time is not None and left <= time < right
        new_line = ref[i+offset].column == 1 and (k == len(shown) or shown[k].column == 1)
        return inside, new_line, round(right-left, 3), -abs(offset)

    return max(range(lo, hi+1), key=score)


def span(seq, i, end):
    if i == end:
        return None
    return dict(line=seq[i].line, column=seq[i].column, lastLine=seq[end-1].line,
                chars=end-i, time=seq[i].start)


def compare(reference, projection, duration):
    ref = chars(reference)
    if not ref:
        raise ValueError('请提供含演唱正文的同版原词 TXT 或 LRC。')
    shown = chars(projection, lead=True)
    a, b = (''.join(c.text for c in seq) for seq in (ref, shown))
    changes = []
    ops = SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    previous_end = 0
    for n, (op, i, end, j, stop) in enumerate(ops):
        if op == 'equal':
            continue
        if op == 'delete':
            after = ops[n+1][2]-end if n+1 < len(ops) and ops[n+1][0] == 'equal' else 0
            offset = locate_missing(ref, shown, i, end, j, j-previous_end, after, duration)
            i, end, j, stop = i+offset, end+offset, j+offset, stop+offset
        previous_end = stop
        changes.append(dict(kind={'delete': '主唱缺字', 'insert': '主唱多字', 'replace': '文字不同'}[op],
                            reference=span(ref, i, end), lead=span(shown, j, stop),
                            seconds=gap(shown, j, stop, duration)))
    return dict(referenceChars=len(ref), leadChars=len(shown), differences=changes)


def main():
    parser = argparse.ArgumentParser(description='逐字比对本曲主唱与同版原词，输出差异位置和回听区间。')
    parser.add_argument('control', type=Path, help='本曲修订.json')
    parser.add_argument('reference', type=Path, help='含完整演唱正文的 UTF-8 TXT 或 LRC')
    args = parser.parse_args()
    lead = args.control.parent / '主唱.lrc'
    if args.reference.samefile(lead):
        raise ValueError('请选用独立的同版原词作对照。')
    meta = json.loads(args.control.read_text('utf-8-sig'))
    result = compare(args.reference.read_text('utf-8-sig'), lead.read_text('utf-8-sig'),
                     float(meta['identity']['duration']))
    print(json.dumps(dict(track=meta['identity']['track'], **result), ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except (OSError, KeyError, ValueError, TypeError) as exc:
        sys.exit('原词比对未完成。' + str(exc))
