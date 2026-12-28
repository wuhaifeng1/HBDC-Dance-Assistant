/* 本地歌词读取。全部时间单位为秒，显示时应使用 textContent。 */
(() => {
  'use strict';

  function decodeLyricBytes(buffer) {
    const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
    const bom = 256 * bytes[0] + bytes[1];
    const encodings = bom === 0xfffe ? ['utf-16le'] : bom === 0xfeff ? ['utf-16be'] : ['utf-8', 'gb18030'];
    for (const encoding of encodings) {
      try { return new TextDecoder(encoding, {fatal: true}).decode(bytes); }
      catch { /* 旧版播放器有时以 GBK 导出 LRC。 */ }
    }
    return '';
  }

  const unit = /[\p{Script=Latin}\p{Script=Cyrillic}\p{Script=Greek}\p{N}][\p{Script=Latin}\p{Script=Cyrillic}\p{Script=Greek}\p{N}\p{M}]*(?:['’\-][\p{Script=Latin}\p{Script=Cyrillic}\p{Script=Greek}\p{N}\p{M}]+)*|[\p{L}\p{N}]\p{M}*|\p{Extended_Pictographic}(?:\uFE0F|\u200D\p{Extended_Pictographic})*/gu;
  function split(text) {
    const units = [...text.matchAll(unit)];
    if (!units.length) return text.trim() ? [text] : [];
    return units.map((item, i) => text.slice(i ? item.index : 0, units[i + 1]?.index));
  }

  // 保留英文词内的撇号和连字符，空格与标点随相邻音节显示。
  const clean = s => s.replace(/<\/?(?:i|b|u|font|c|ruby|rt|v)(?=[.\s>])[^>]*>|\{\\[^}]*\}/gi, '')
    .replace(/&(?:lt|gt|amp|quot|apos|nbsp);/g, t => ({
      '&lt;': '<', '&gt;': '>', '&amp;': '&', '&quot;': '"', '&apos;': "'", '&nbsp;': ' '
    })[t]);
  const label = /^\s*(?:\[(?:[a-z_\d-]+\s*[:：][^\]]*|(?:chorus|pre-chorus|outro|intro|verse|bridge|hook|副歌|间奏|主歌|前奏|尾奏|音乐)\s*\d*)\]|(?:作曲|作词|作詞|编曲|編曲|演唱|歌手|词|曲|歌词制作|Lyricist|Composer)\s*[:：].*|WEBVTT.*|\{.*"t"\s*:.*\})\s*$/i;
  const timePattern = '(?:\\d{1,2}:\\d{1,2}:\\d{1,2}[.,]\\d{1,3}|\\d{1,5}:\\d{1,2}(?:[.,:]\\d{1,3})?)';
  const leadTime = new RegExp('^\\[(' + timePattern + ')\\]\\s*');
  const inlineTime = new RegExp('[<\\[](' + timePattern + ')[>\\]]', 'g');
  const subtitle = /^(?:(\d+):)?(\d{1,2}):(\d{1,2})([,.]\d{1,3})?\s*-->\s*(?:(\d+):)?(\d{1,2}):(\d{1,2})([,.]\d{1,3})?(?:\s.*)?$/;
  function clock(h, m, s, frac) {
    if (+s >= 60 || (h != null && +m >= 60)) return NaN;
    return +(h || 0) * 3600 + +m * 60 + +s + Number((frac || '0').replace(/[:,]/, '.'));
  }
  function timestamp(tag) {
    const hms = /^(\d+):(\d+):(\d+)([.,]\d+)$/.exec(tag);
    if (hms) return clock(...hms.slice(1));
    const ms = /^(\d+):(\d+)([.,:]\d+)?$/.exec(tag);
    return ms ? clock(null, ...ms.slice(1)) : NaN;
  }

  // Enhanced LRC 的词标签位于词前，空的末标签可指定最后一个音节的终点。
  function enhanced(raw, start) {
    const chunks = [];
    let cursor = 0, at = start, end;
    for (const tag of raw.matchAll(inlineTime)) {
      const value = timestamp(tag[1]);
      const text = raw.slice(cursor, tag.index);
      if (text) chunks.push({text, start: at});
      if (Number.isFinite(value) && value >= at) at = value;
      cursor = tag.index + tag[0].length;
    }
    if (!cursor) return {text: raw};
    if (cursor < raw.length) chunks.push({text: raw.slice(cursor), start: at});
    else if (at > start) end = at;
    return {text: chunks.map(c => c.text).join(''), chunks, end};
  }

  // 明文 YRC、KRC 在词前标时；QRC 常见形式将毫秒时间写在词后。
  function millis(raw, start, duration) {
    const marks = [...raw.matchAll(/[(<](\d{1,10}),(\d{1,9})(?:,-?\d+)?[)>]/g)];
    if (!marks.length) return {text: raw, start, end: start + duration};
    const before = !raw.slice(0, marks[0].index).trim();
    const relative = marks[0][0][0] === '<' || +marks[0][1] / 1000 < start;
    const chunks = marks.map((mark, i) => {
      const low = before ? mark.index + mark[0].length : (i ? marks[i-1].index + marks[i-1][0].length : 0);
      const high = before ? marks[i+1]?.index : mark.index;
      const at = +mark[1] / 1000 + (relative ? start : 0);
      return {text: raw.slice(low, high), start: at, end: at + +mark[2] / 1000};
    });
    if (!before) chunks[chunks.length - 1].text += raw.slice(marks.at(-1).index + marks.at(-1)[0].length);
    return {text: chunks.map(c => c.text).join(''), start, end: start + duration, chunks};
  }

  function read(source) {
    const rows = source.split(/\r\n?|\n/), timed = [], plain = [];
    let advance = 0;
    for (let i = 0; i < rows.length; i++) {
      let raw = rows[i].trim();
      if (!raw) continue;
      const offset = /^\[offset\s*:\s*([+-]?\d+)\s*\]$/i.exec(raw);
      if (offset) { advance = +offset[1] / 1000; continue; }
      if (label.test(raw) && !/^\[\d/.test(raw)) continue;
      if (/^\d+$/.test(raw) && subtitle.test((rows[i + 1] || '').trim())) continue;
      const sub = subtitle.exec(raw);
      if (sub) {
        const start = clock(...sub.slice(1, 5)), end = clock(...sub.slice(5));
        const parts = [];
        while (i+1 < rows.length && rows[i+1].trim() && !subtitle.test(rows[i+1].trim())) {
          if (/^\d+$/.test(rows[i+1].trim()) && subtitle.test((rows[i+2] || '').trim())) break;
          parts.push(rows[++i].trim());
        }
        if (end > start) timed.push({start, end, text: clean(parts.join(' '))});
        continue;
      }
      if (raw.includes('-->')) continue;
      const ms = /^\[(\d{1,10}),(\d{1,9})\](.*)$/.exec(raw);
      if (ms) {
        if (+ms[2] > 0) timed.push(millis(clean(ms[3]), +ms[1] / 1000, +ms[2] / 1000));
        continue;
      }
      const starts = [];
      let tag;
      while ((tag = leadTime.exec(raw))) {
        const t = timestamp(tag[1]);
        if (Number.isFinite(t)) starts.push(t);
        raw = raw.slice(tag[0].length);
      }
      if (!starts.length && /^<\d/.test(raw)) {
        const first = new RegExp('^<(' + timePattern + ')>').exec(raw);
        if (first && Number.isFinite(timestamp(first[1]))) starts.push(timestamp(first[1]));
      }
      if (starts.length) {
        const {text, chunks, end} = enhanced(clean(raw), starts[0]);
        for (const start of starts) {
          const shift = start - starts[0];
          timed.push({start, text, end: end == null ? undefined : end + shift,
            chunks: chunks?.map(c => ({text: c.text, start: c.start + shift}))});
        }
      } else if (!/^\s*(?:[<\[]\s*-?\d|\[[^\]]*:|\[.*\]\s*$)/.test(rows[i]) && raw) {
        plain.push(clean(raw));
      }
    }
    return {timed, plain, advance};
  }

  // 在均分的时间附近寻找拍点或细分拍，不改变已给出的逐词时间。
  function nearBeat(t, interval, beats) {
    if (beats.length < 2 || t < beats[0] || t > beats.at(-1)) return t;
    let low = 0, high = beats.length-1;
    while (high > low + 1) {
      const mid = (high + low) >> 1;
      if (beats[mid] > t) high = mid; else low = mid;
    }
    const beat = beats[high] - beats[low];
    if (beat <= 0) return t;
    for (const divisions of [1, 2, 4]) {
      const step = beat / divisions;
      const snap = beats[low] + Math.round((t - beats[low]) / step) * step;
      if (Math.abs(snap - t) <= Math.min(interval * 0.24, 0.115)) return snap;
    }
    return t;
  }
  function spread(text, start, end, beats) {
    const tokens = split(text);
    const interval = (end - start) / tokens.length;
    let at = start;
    return tokens.map((token, i) => {
      const next = i+1 === tokens.length ? end : nearBeat(start + (i+1) * interval, interval, beats);
      const word = {text: token, start: at, end: next};
      at = next;
      return word;
    });
  }
  const rounded = value => Math.round(value * 1e6) / 1e6;
  function parseLyrics(text, duration, beats) {
    const empty = {kind: 'none', lines: []};
    if (typeof text !== 'string' || !text.trim() || /[\0\uFFFD]/.test(text)) return empty;
    const content = /\bLyricContent\s*=\s*"([^"]*)"/i.exec(text);
    if (content) text = content[1].replace(/&#(?:10|13|x0?[ad]);/gi, '\n');
    const {timed, plain, advance} = read(text.replace(/^\uFEFF/, ''));
    beats = beats && typeof beats[Symbol.iterator] === 'function'
      ? Array.from(beats).filter(v => Number.isFinite(v) && v >= 0).sort((a,b) => a-b) : [];
    const total = Number.isFinite(duration) && duration > 0 ? duration : Infinity;
    const lines = [];
    if (!timed.length) {
      const weights = plain.map(t => Math.max(2, split(t).length));
      const count = weights.reduce((a,b) => a+b, 0);
      const seconds = total === Infinity ? 0.45 : total / count;
      let start = 0, sum = 0;
      plain.forEach((t, i) => {
        sum += weights[i];
        const end = i === plain.length-1 ? sum * seconds : nearBeat(sum * seconds, seconds, beats);
        if (t.trim() && end > start) lines.push({start, end, text: t, words: spread(t, start, end, beats)});
        start = end;
      });
      return lines.length ? {kind: 'plain', lines} : empty;
    }

    // 同一时刻的双语行优先采用有字标的一行。空标签也可结束前一行。
    timed.sort((a,b) => a.start - b.start || Number(!!b.text.trim()) - Number(!!a.text.trim())
      || Number(!!b.chunks) - Number(!!a.chunks));
    const rows = timed.filter((row, i) => !i || row.start !== timed[i-1].start);
    let hasWordTimes = false;
    rows.forEach((row,i) => {
      if (!row.text.trim() || label.test(row.text)) return;
      const start = Math.max(0, row.start - advance);
      const until = Math.min(total, (rows[i+1]?.start ?? Infinity) - advance);
      if (start >= until) return;
      let end = Math.min(until, (row.end ?? Infinity) - advance);
      if (row.end == null && (end === Infinity || end - start > 12 || i === rows.length - 1)) {
        const natural = Math.max(2.4, Math.min(9, split(row.text).length * 0.48));
        const last = (row.chunks?.at(-1)?.start ?? row.start) - advance;
        end = Math.min(end, Math.max(row.start - advance + natural, last + 0.65));
      }
      if (end <= start) return;
      let words = [];
      if (row.chunks?.length) {
        const chunks = [];
        for (const cur of row.chunks) {
          const prev = chunks.at(-1);
          if (prev && (!cur.text.trim() || prev.start >= cur.start)) {
            prev.text += cur.text;
            if (cur.end) prev.end = cur.end;
          } else if (cur.text) chunks.push({...cur});
        }
        if (chunks.length > 1 || chunks[0]?.end != null) {
          chunks.forEach((chunk, j) => {
            const a = Math.max(start, chunk.start - advance);
            const b = Math.min(end, (chunks[j+1]?.start ?? Infinity) - advance, (chunk.end ?? Infinity) - advance);
            if (b > a) words.push(...spread(chunk.text, a, b, beats));
          });
          if (words.length && words.map(w => w.text).join('') === row.text) hasWordTimes = true;
          else words = [];
        }
      }
      if (!words.length) words = spread(row.text, start, end, beats);
      if (!words.length) return;
      for (const w of words) { w.start = rounded(w.start); w.end = rounded(w.end); }
      lines.push({start: rounded(start), end: rounded(end), text: row.text, words});
    });
    return lines.length ? {kind: hasWordTimes ? 'word' : 'line', lines} : empty;
  }
  window.decodeLyricBytes = decodeLyricBytes;
  window.parseLyrics = parseLyrics;
})();
