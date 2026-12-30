/* Turns a PDF that contains text (not a scan) into a letter: fields + editor HTML, wording unchanged.
   PDFs store Arabic as letters at positions, often in the wrong order, so the text is rebuilt from the
   position of every letter instead of the file's own order. Everything runs in the browser; no AI.
   PdfReport.read(pdfDocument, pdfjsLib) → {fields, html, office, signer, removed, warnings, empty} */
window.PdfReport = (() => {
  const AR = /[\u0620-\u064A\u0660-\u06D3\u06D5-\u06FF]/,
    LA = /[A-Za-z\u00C0-\u024F]/,
    NUM = /[0-9]/,
    MARK = /^[\u064B-\u065F\u0670]+$/;
  const PAIRS = { '(': ')', ')': '(', '[': ']', ']': '[', '{': '}', '}': '{', '«': '»', '»': '«', '<': '>', '>': '<' };
  const OPEN = '([{«',
    CLOSE = ')]}»';
  const BULLET = /^[•●○◦▪▫■□‣⁃∙·\uF0B7\uF0A7\uF0D8]$/;
  const median = (a) => (a.length ? [...a].sort((x, y) => x - y)[a.length >> 1] : 0);
  const mul = (a, b) => [
    a[0] * b[0] + a[2] * b[1],
    a[1] * b[0] + a[3] * b[1],
    a[0] * b[2] + a[2] * b[3],
    a[1] * b[2] + a[3] * b[3],
    a[0] * b[4] + a[2] * b[5] + a[4],
    a[1] * b[4] + a[3] * b[5] + a[5],
  ];

  // Presentation forms and Persian look-alikes that PDF fonts use → ordinary Arabic letters
  const clean = (s) =>
    s
      .normalize('NFKC')
      .replace(/[\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF\u00AD\0]/g, '')
      .replace(/[\u06BE\u06C1\u06D5]/g, 'ه')
      .replace(/\u06CC/g, 'ي')
      .replace(/\u06A9/g, 'ك')
      .replace(/\u00A0/g, ' ');
  const glyphText = (u) => {
    if (/^[\uFE70-\uFE7F]$/.test(u)) return u.normalize('NFKC').replace(/[ \u0640]/g, ''); // a vowel mark on its own
    if (/^[\uFBFC\uFBFD]$/.test(u)) return 'ى'; // final dotless yeh
    return clean(u);
  };

  // ── letters with their positions ──
  async function pageGlyphs(page, lib) {
    const ops = await page.getOperatorList(),
      O = lib.OPS,
      view = page.getViewport({ scale: 1 });
    const glyphs = [],
      images = [],
      stack = [];
    let s = { ctm: view.transform, font: null, size: 0, cs: 0, ws: 0, hs: 1, lead: 0, rise: 0, mode: 0 },
      tm = [1, 0, 0, 1, 0, 0],
      x = 0,
      y = 0,
      lx = 0,
      ly = 0;
    const fonts = {};
    const font = (id) => {
      if (!(id in fonts)) {
        let f = null;
        try {
          f = (id.startsWith('g_') ? page.commonObjs : page.objs).get(id);
        } catch {
          /* not loaded */
        }
        const n = (f && f.name) || '';
        fonts[id] = {
          bold: /bold|black|heavy/i.test(n) || !!(f && (f.bold || f.black)),
          italic: /italic|oblique/i.test(n) || !!(f && f.italic),
          scale: (f && f.fontMatrix && f.fontMatrix[0]) || 0.001,
        };
      }
      return fonts[id];
    };
    const move = (dx, dy) => {
      x = lx += dx;
      y = ly += dy;
    };
    const show = (list) => {
      const f = font(s.font),
        size = Math.abs(s.size),
        sign = s.size < 0 ? -1 : 1,
        k = size * f.scale;
      const m = mul(s.ctm, tm),
        height = size * Math.hypot(m[2], m[3]);
      for (const g of list) {
        if (typeof g === 'number') {
          x -= ((sign * g * size) / 1000) * s.hs;
          continue;
        }
        if (!g) continue;
        const w = (g.width || 0) * k,
          adv = (w * sign + s.cs + (g.isSpace ? s.ws : 0)) * s.hs,
          at = (v) => [m[0] * v + m[2] * (y + s.rise) + m[4], m[1] * v + m[3] * (y + s.rise) + m[5]];
        const [ax, ay] = at(x),
          [bx, by] = at(x + w * sign * s.hs),
          t = glyphText(g.unicode || '');
        if (t && Math.abs(by - ay) <= Math.abs(bx - ax) + 0.01)
          glyphs.push({
            t,
            x0: Math.min(ax, bx),
            x1: Math.max(ax, bx),
            y: ay,
            h: height,
            b: f.bold,
            i: f.italic,
            hidden: s.mode === 3,
          });
        x += adv;
      }
    };
    for (let n = 0; n < ops.fnArray.length; n++) {
      const a = ops.argsArray[n];
      switch (ops.fnArray[n]) {
        case O.save:
          stack.push({ ...s });
          break;
        case O.restore:
          if (stack.length) s = stack.pop();
          break;
        case O.transform:
          s.ctm = mul(s.ctm, a);
          break;
        case O.paintFormXObjectBegin:
          stack.push({ ...s });
          if (a[0]) s.ctm = mul(s.ctm, a[0]);
          break;
        case O.paintFormXObjectEnd:
          if (stack.length) s = stack.pop();
          break;
        case O.beginText:
          tm = [1, 0, 0, 1, 0, 0];
          x = y = lx = ly = 0;
          break;
        case O.setFont:
          [s.font, s.size] = a;
          break;
        case O.setGState:
          (a[0] || []).forEach(([k, v]) => {
            if (k === 'Font') [s.font, s.size] = v;
          });
          break;
        case O.setCharSpacing:
          s.cs = a[0];
          break;
        case O.setWordSpacing:
          s.ws = a[0];
          break;
        case O.setHScale:
          s.hs = a[0] / 100;
          break;
        case O.setLeading:
          s.lead = -a[0];
          break;
        case O.setTextRise:
          s.rise = a[0];
          break;
        case O.setTextRenderingMode:
          s.mode = a[0];
          break;
        case O.setTextMatrix:
          tm = a.length === 1 ? a[0] : a;
          x = y = lx = ly = 0;
          break;
        case O.moveText:
          move(a[0], a[1]);
          break;
        case O.setLeadingMoveText:
          s.lead = a[1];
          move(a[0], a[1]);
          break;
        case O.nextLine:
          move(0, s.lead);
          break;
        case O.showText:
          if (s.font) show(a[0]);
          break;
        case O.paintImageXObject:
        case O.paintJpegXObject:
        case O.paintInlineImageXObject: {
          const c = s.ctm,
            xs = [c[4], c[4] + c[0] + c[2]],
            ys = [c[5], c[5] + c[1] + c[3]];
          images.push({ x0: Math.min(...xs), x1: Math.max(...xs), y0: Math.min(...ys), y1: Math.max(...ys) });
        }
      }
    }
    return { glyphs, images, w: view.width, h: view.height };
  }

  function linesOf(glyphs) {
    const lines = [];
    for (const g of glyphs.filter((g) => g.t.trim() && !MARK.test(g.t)).sort((a, b) => a.y - b.y)) {
      const l = lines.length && lines[lines.length - 1];
      if (l && g.y - l.y < 0.35 * Math.min(l.h, g.h)) {
        l.g.push(g);
        l.h = Math.max(l.h, g.h);
      } else lines.push({ y: g.y, h: g.h, g: [g] });
    }
    const near = (g) =>
      lines.reduce((m, l) => {
        const d = Math.abs(l.y - g.y);
        return d < l.h * 0.9 && (!m || d < Math.abs(m.y - g.y)) ? l : m;
      }, null);
    for (const g of glyphs)
      if (!g.t.trim()) {
        const l = near(g);
        if (l && Math.abs(l.y - g.y) < l.h * 0.35) l.g.push(g);
      }
    for (const g of glyphs)
      if (MARK.test(g.t)) {
        // a vowel mark belongs to the letter it is drawn on
        const l = near(g);
        if (!l) continue;
        const c = (g.x0 + g.x1) / 2,
          off = (o) => Math.max(o.x0 - c, c - o.x1, 0) + Math.abs(c - (o.x0 + o.x1) / 2) * 0.001;
        const host = l.g.filter((o) => AR.test(o.t)).sort((p, q) => off(p) - off(q))[0];
        if (host) host.m = (host.m || '') + g.t;
      }
    for (const l of lines) {
      l.g.sort((a, b) => a.x0 - b.x0 || a.x1 - b.x1);
      const ink = l.g.filter((g) => g.t.trim());
      l.x0 = Math.min(...ink.map((g) => g.x0));
      l.x1 = Math.max(...ink.map((g) => g.x1));
    }
    return lines;
  }

  // ── what is seen, left to right → reading order ──
  function order(line, rtl, shapes) {
    const v = [],
      wide = (line.g.some((g) => !g.t.trim()) ? 0.45 : 0.16) * line.h;
    line.g.forEach((g) => {
      // spaces that exist only as a gap
      const p = v[v.length - 1];
      if (p && g.t.trim() && p.t.trim() && !(rtl && /^[.،؛:]$/.test(p.t)) && g.x0 - p.x1 > wide)
        v.push({ ...g, t: ' ', m: '', x0: p.x1, x1: g.x0, b: p.b && g.b, i: p.i && g.i });
      v.push(g);
    });
    const kind = v.map((g) => (AR.test(g.t) ? 'R' : LA.test(g.t) ? 'L' : NUM.test(g.t) ? 'N' : 'O'));
    if (!rtl) {
      // English page: only Arabic stretches turn around
      const out = [];
      for (let i = 0; i < v.length;) {
        if (kind[i] !== 'R') {
          out.push(v[i++]);
          continue;
        }
        let j = i;
        for (let k = i; k < v.length && kind[k] !== 'L' && kind[k] !== 'N'; k++) if (kind[k] === 'R') j = k;
        out.push(...v.slice(i, j + 1).reverse());
        i = j + 1;
      }
      return out;
    }
    const runs = [];
    for (let i = 0; i < v.length;) {
      if (kind[i] !== 'L' && kind[i] !== 'N') {
        i++;
        continue;
      }
      let j = i,
        latin = kind[i] === 'L';
      for (let k = i + 1; k < v.length && kind[k] !== 'R'; k++) {
        if (kind[k] === 'O') continue;
        const gap = v
          .slice(j + 1, k)
          .map((g) => g.t)
          .join('');
        const glued = gap === '' || /^[.,:\/\-–%٫]$/.test(gap);
        let depth = 0,
          crossed = false;
        for (const c of gap) {
          if (OPEN.includes(c)) depth++;
          if (CLOSE.includes(c)) depth--;
        }
        crossed = depth !== 0;
        const isL = kind[k] === 'L';
        if (!glued && !latin && !isL) break; // "14 – 16": two numbers of an Arabic sentence
        if (crossed && !(latin && isL)) break; // "5 (Pitch Deck)"
        if (!glued && !latin && isL && crossed) break;
        j = k;
        latin = latin || isL;
      }
      let depth = 0,
        low = 0;
      for (let k = i; k <= j; k++) {
        if (OPEN.includes(v[k].t)) depth++;
        if (CLOSE.includes(v[k].t)) {
          depth--;
          low = Math.min(low, depth);
        }
      }
      if (depth - low > 0 && v[j + 1] && CLOSE.includes(v[j + 1].t)) j++;
      else if (low < 0 && i && OPEN.includes(v[i - 1].t)) i--;
      if (latin && v[j + 1] && v[j + 1].t === '.' && !v.slice(0, i).some((g) => g.t.trim())) j++; // "Dr." cut off by the end of the line
      while (!latin && v[j + 1] && v[j + 1].t === '%') j++;
      runs.push([i, j]);
      i = j + 1;
    }
    const out = [];
    let r = runs.length - 1;
    for (let k = v.length - 1; k >= 0;) {
      if (r >= 0 && k === runs[r][1]) {
        out.push(...v.slice(runs[r][0], k + 1));
        k = runs[r--][0] - 1;
        continue;
      }
      const g = v[k--];
      if (!shapes) {
        out.push(g);
        continue;
      }
      const flip = [...g.t]
        .reverse()
        .map((c) => PAIRS[c] || c)
        .join(''); // the font stores the drawn shape
      out.push([...g.t].some((c) => PAIRS[c]) && !AR.test(g.t) ? { ...g, t: flip } : g);
    }
    return out;
  }

  // Do brackets around Arabic carry the drawn shape "(" on the left, or the logical character?
  function bracketShapes(lines) {
    let vote = 0;
    for (const l of lines) {
      let first = null;
      for (const g of l.g) {
        if (g.t === '(' || g.t === ')') {
          if (first && first !== g.t) {
            vote += first === '(' ? 1 : -1;
            first = null;
          } else first = g.t;
        }
      }
    }
    return vote >= 0;
  }

  const chars = (line, rtl, shapes) => {
    const out = [];
    for (const g of order(line, rtl, shapes))
      for (const c of [...g.t, ...(g.m || '')]) {
        if (c === '\u0640') {
          if ((out.length && out[out.length - 1].c === 'ه') || (out.length && out[out.length - 1].c === 'ب'))
            out.push({ c, b: g.b, i: g.i });
          continue;
        }
        const sp = !c.trim();
        if (sp && (!out.length || out[out.length - 1].c === ' ')) continue;
        out.push({ c: sp ? ' ' : c, b: g.b, i: g.i });
      }
    // Stretched letters (justified lines) are not part of the text; "هـ" and "بـ" at the end of a word are
    const kept = out.filter(
      (o, k) => o.c !== '\u0640' || !out[k + 1] || (!AR.test(out[k + 1].c) && out[k + 1].c !== '\u0640'),
    );
    while (kept.length && kept[kept.length - 1].c === ' ') kept.pop();
    return kept;
  };
  const str = (cs) => cs.map((o) => o.c).join('');

  // ── letterhead, closing, signature ──
  const ORDINAL = '(?:أولا|اولا|ثانيا|ثالثا|رابعا|خامسا|سادسا|سابعا|ثامنا|تاسعا|عاشرا)';
  const bare = (t) => t.replace(/[\u064B-\u065F\u0640]/g, '');
  const FOOTER = /HUEED\w*\d|[اإ]صدار\s*\/\s*تعديل|تاريخ ال[اإ]صدار|@horus\.edu|^\W*\d{1,3}\W*$|^(page|صفحة)\s*\d+/i;
  const LABELS = [
    ['sender', /^الراسل\s*:?\s*/],
    ['recipient', /^المرسل\s*[إا]لي[هة]\s*:?\s*/],
    ['subject', /^الموضوع\s*:?\s*/],
  ];

  function letterParts(lines) {
    const fields = {},
      removed = [],
      drop = (l) => {
        l.gone = true;
        if (l.text.trim()) removed.push(l.text.trim());
      };
    let office = '',
      signer = '',
      number = '';
    const repeated = {};
    lines.forEach((l) => {
      const k = l.text.replace(/\d/g, '').trim();
      (repeated[k] = repeated[k] || new Set()).add(l.page);
    });
    lines.forEach((l) => {
      const edge = l.y < l.ph * 0.1 || l.y > l.ph * 0.86;
      if (edge && (FOOTER.test(l.text) || repeated[l.text.replace(/\d/g, '').trim()].size > 1)) drop(l);
    });
    const head = lines.filter((l) => l.page === 0 && !l.gone),
      at = (re) => head.findIndex((l) => re.test(bare(l.text)));
    const code = head.find(
      (l) => /\d+\s+(?:ENG\.CSED|ESSIC|HUEED|CSED|AIE)\s+\d{1,2}-/.test(l.text) && l.text.length < 45,
    );
    if (code) {
      number = code.text.trim();
      office = code.text.match(/ENG\.CSED|ESSIC|HUEED|CSED|AIE/)[0].replace('ENG.', '');
    }
    const greet = at(/^\W*و?\s*(تحية طيبة|السلام عليكم)/),
      care = at(/^\W*عناية/),
      labelled = head.some((l) => LABELS.some(([, re]) => re.test(bare(l.text))));
    if (labelled || (code && greet >= 0)) {
      let last = '';
      const end =
        greet >= 0
          ? greet
          : care >= 0
            ? care
            : head.reduce((m, l, k) => (LABELS.some(([, re]) => re.test(bare(l.text))) ? k : m), 0);
      // The value of a label can take several lines, with the label beside any of them
      const tags = head
        .slice(0, end + 1)
        .map((l, k) => ({ l, k, hit: LABELS.find(([, re]) => re.test(bare(l.text))) }))
        .filter((o) => o.hit);
      const values = {};
      head.slice(0, end + 1).forEach((l, k) => {
        if (!tags.length || l === code || k === greet || (care >= 0 && k >= care) || k < tags[0].k - 1) return;
        const own = tags.find((o) => o.k === k),
          t = own ? bare(l.text).replace(own.hit[1], '') : bare(l.text);
        const to =
          own ||
          tags.reduce((a, b) =>
            Math.abs(b.l.y - l.y) < Math.abs(a.l.y - l.y) - 0.5 ||
            (Math.abs(Math.abs(b.l.y - l.y) - Math.abs(a.l.y - l.y)) <= 0.5 &&
              !bare(b.l.text).replace(b.hit[1], '').trim())
              ? b
              : a,
          );
        if (k < tags[0].k && bare(tags[0].l.text).replace(tags[0].hit[1], '').trim()) return;
        (values[to.hit[0]] = values[to.hit[0]] || []).push(t.trim());
      });
      for (const f in values) fields[f] = values[f].filter(Boolean).join(' ');
      head.slice(0, end + 1).forEach((l, k) => {
        const t = bare(l.text),
          hit = LABELS.find(([, re]) => re.test(t));
        if (hit) last = '';
        else if (k === care) {
          last = 'position';
          fields.holder_name = t.replace(/^\W*عناية\s*(السيد[ةه]?(?=\s))?\s*\/?\s*/, '').trim();
        } else if (k !== greet && last && l !== code) fields[last] = `${fields[last] || ''} ${t}`.trim();
        drop(l);
      });
    } else if (code) drop(code);
    const rest = lines.filter((l) => !l.gone);
    let close = -1;
    rest.forEach((l, k) => {
      if (/^\W*(و?تفضلوا بقبول|مع خالص التحية|وتقبلوا)/.test(bare(l.text))) close = k;
    });
    if (close >= 0 && rest.length - close <= 10) {
      rest.slice(close).forEach(drop);
      const tail = rest.slice(close + 1).map((l) => bare(l.text).trim());
      signer =
        tail.find(
          (t) => /^(?:[أا]\.?\s*د|م|د|[أا])\s*[\/\.]/.test(t) || /^(المهندس|الدكتور|الأستاذ|الاستاذ)/.test(t),
        ) || '';
      fields.internal = tail.some((t) => /مقدمه?\s*لسيادتكم/.test(t)) && !!signer;
    }
    return { fields, removed, office, signer, number };
  }

  // ── lines → paragraphs and lists ──
  function blocksOf(lines, rtl) {
    const blocks = [],
      rows = lines.filter((l) => !l.gone);
    if (!rows.length) return blocks;
    const start = (l) => (rtl ? -l.x1 : l.x0),
      end = (l) => (rtl ? -l.x0 : l.x1);
    const size = median(rows.map((l) => l.h));
    const edge = [...rows.map(end)].sort((a, b) => b - a)[Math.min(2, rows.length - 1)];
    const gaps = rows
      .slice(1)
      .map((l, k) => (l.page === rows[k].page ? l.y - rows[k].y : 0))
      .filter((d) => d > 0 && d < size * 3);
    const pitch = [...gaps].sort((a, b) => a - b)[Math.floor(gaps.length * 0.3)] || size * 1.3;
    let prev = null,
      number = 0;
    for (const l of rows) {
      const cs = l.cs,
        text = str(cs);
      if (l.grid) {
        blocks.push({ type: 'table', grid: l.grid, cs, page: l.page, y: l.y, gap: 99 });
        prev = l.until;
        continue;
      }
      let mark = null,
        cut = 0;
      if (BULLET.test(cs[0].c)) {
        mark = 'ul';
        cut = 1;
      } else if (/^[-–]\s/.test(text)) {
        mark = 'ul';
        cut = 1;
      } else if (/^o\s/.test(text) && AR.test(text)) {
        mark = 'ul';
        cut = 1;
      } else {
        const m = text.match(/^([0-9٠-٩]{1,2})\s?[.)\-]\s*(?=\S)/),
          n = m && +m[1].replace(/[٠-٩]/g, (d) => d.charCodeAt(0) - 0x660);
        if (m && !/^\d+[.]\d/.test(text) && (n === 1 || n === number + 1)) {
          mark = 'ol';
          cut = m[0].length;
          number = n;
        }
      }
      while (mark && cs[cut] && cs[cut].c === ' ') cut++;
      const body = cs.slice(cut),
        last = blocks[blocks.length - 1];
      const gap = prev && prev.page === l.page ? l.y - prev.y : 0;
      let fresh = !last || !!mark || last.type === 'table';
      if (!fresh) {
        const ink = l.g,
          first = [];
        const seq = rtl ? [...ink].reverse() : ink;
        for (const g of seq) {
          if (!g.t.trim()) {
            if (first.length) break;
            continue;
          }
          first.push(g);
        }
        const width = first.length ? Math.max(...first.map((g) => g.x1)) - Math.min(...first.map((g) => g.x0)) : 0;
        fresh = edge - end(prev) > width + size * 0.6 || (gap > pitch * 1.45 + 1 && !last.type.endsWith('l'));
        // after a list, a line that starts back at the margin is an ordinary paragraph
        if (
          last.type !== 'p' &&
          start(l) < last.textStart - size * 0.8 &&
          start(l) <= last.markStart + 1 &&
          gap > pitch * 1.25
        )
          fresh = true;
      }
      if (fresh) {
        blocks.push({
          type: mark || 'p',
          n: number,
          cs: body,
          page: l.page,
          y: l.y,
          gap,
          markStart: start(l),
          textStart: start(l) + (mark ? size : 0),
          level: 1,
        });
      } else last.cs.push({ c: ' ', b: last.cs[last.cs.length - 1].b && body[0].b, i: false }, ...body);
      prev = l;
    }
    blocks.forEach((b) => {
      b.pitch = pitch;
    });
    return blocks;
  }

  // Two or more neighbouring lines split into the same columns → one table block
  function tablesOf(rows, rtl, shapes) {
    const cellsOf = (l) => {
      const cells = [];
      let right = null;
      l.g
        .filter((g) => g.t.trim())
        .forEach((g) => {
          if (right === null || g.x0 - right > l.h * 1.6) cells.push([]);
          cells[cells.length - 1].push(g);
          right = Math.max(right || 0, g.x1);
        });
      return cells.map((c) => {
        const x0 = Math.min(...c.map((g) => g.x0)),
          x1 = Math.max(...c.map((g) => g.x1));
        return {
          x0,
          x1,
          cs: chars({ h: l.h, g: l.g.filter((g) => g.x0 >= x0 - 0.1 && g.x1 <= x1 + 0.1) }, rtl, shapes),
        };
      });
    };
    const over = (a, b) => Math.min(a.x1, b.x1) - Math.max(a.x0, b.x0);
    let found = false;
    for (let i = 0; i < rows.length; i++) {
      if (BULLET.test(rows[i].cs[0].c) || /^[0-9٠-٩]{1,2}\s?[.)\-]\s/.test(rows[i].text)) continue;
      const head = cellsOf(rows[i]);
      if (head.length < 2) continue;
      const cols = head.map((c) => ({ x0: c.x0, x1: c.x1 })),
        grid = [head.map((c) => c.cs)];
      let j = i + 1,
        full = 1;
      for (; j < rows.length && rows[j].page === rows[i].page && rows[j].y - rows[j - 1].y < rows[j].h * 3.2; j++) {
        const cells = cellsOf(rows[j]),
          at =
            cells.length === cols.length
              ? cells.map((_, n) => n)
              : cells.map((c) => {
                  const hits = cols.map((k, n) => [over(c, k), n]).filter((h) => h[0] > 0);
                  return hits.length === 1 ? hits[0][1] : -1;
                });
        if (at.includes(-1) || new Set(at).size !== at.length) break;
        const h = rows[j].h; // fewer cells: the rest of the row above, or the text after the table
        if (
          cells.length < cols.length &&
          (rows[j].y - rows[j - 1].y > h * 1.5 ||
            cells.some((c, n) => c.x0 < cols[at[n]].x0 - h * 1.5 || c.x1 > cols[at[n]].x1 + h * 1.5))
        )
          break;
        cells.forEach((c, n) => {
          const k = cols[at[n]];
          k.x0 = Math.min(k.x0, c.x0);
          k.x1 = Math.max(k.x1, c.x1);
        });
        if (cells.length === cols.length) {
          grid.push(cols.map((_, n) => cells[at.indexOf(n)].cs));
          full++;
          continue;
        }
        const row = grid[grid.length - 1]; // a cell written on more than one line
        cells.forEach((c, n) => {
          row[at[n]] = [...row[at[n]], { c: ' ', b: false, i: false }, ...c.cs];
        });
      }
      if (full < 2) continue;
      if (rtl) grid.forEach((g) => g.reverse());
      rows[i].grid = grid;
      for (let k = i + 1; k < j; k++) rows[k].gone = true;
      rows[i].until = rows[j - 1];
      found = true;
      i = j - 1;
    }
    return found;
  }

  const inked = (b) => b.cs.filter((o) => /[\p{L}\p{N}]/u.test(o.c));
  const allBold = (b) => {
    const k = inked(b);
    return k.length > 0 && k.every((o) => o.b);
  };
  function label(b) {
    const k = b.cs.findIndex((o) => o.c === ':');
    return k > 0 && k < 40 && b.cs.slice(0, k).every((o) => o.b || o.c === ' ') ? str(b.cs.slice(0, k)) : '';
  }

  function arrange(blocks) {
    // "… رمزي.أولاً: وقائع": a bold numbered heading stuck to the end of the previous sentence
    const out = [];
    for (const b of blocks) {
      if (b.type === 'table') {
        out.push(b);
        continue;
      }
      let from = 0;
      const t = bare2(b.cs);
      const re = new RegExp(`[.:؛]\\s*(?=${ORDINAL}\\s*:)`, 'g');
      let m;
      while ((m = re.exec(t.text))) {
        const k = t.map[m.index + m[0].length],
          p = t.map[m.index];
        if (b.cs[k].b && !b.cs.slice(Math.max(from, p - 6), p).every((o) => o.b)) {
          out.push({ ...b, cs: b.cs.slice(from, k) });
          from = k;
          b.type = 'p';
          b.gap = 0;
        }
      }
      out.push(from ? { ...b, cs: b.cs.slice(from) } : b);
    }
    out.forEach((b) => {
      b.bold = b.type !== 'table' && allBold(b);
    });
    // "1. عنوان" in bold is a heading that keeps its number, unless the list goes on directly
    out.forEach((b, k) => {
      const next = out[k + 1],
        prev = out[k - 1];
      if (b.type === 'ol' && b.bold && !(next && next.type === 'ol') && !(prev && prev.type === 'ol')) {
        b.type = 'p';
        b.cs = [...`${b.n}. `].map((c) => ({ c, b: true, i: false })).concat(b.cs);
      }
    });
    for (let k = 0; k < out.length;) {
      // nesting inside each group of bullets
      if (!out[k].type.endsWith('l')) {
        k++;
        continue;
      }
      let e = k;
      while (e < out.length && out[e].type.endsWith('l')) e++;
      const list = out.slice(k, e),
        size = 6,
        marks = [];
      list.forEach((b) => {
        if (!marks.some((x) => Math.abs(x - b.markStart) < size)) marks.push(b.markStart);
      });
      marks.sort((a, b) => a - b);
      list.forEach((b) => {
        b.level = Math.min(3, 1 + marks.findIndex((x) => Math.abs(x - b.markStart) < size));
      });
      const bullets = list.filter((b) => b.type === 'ul');
      if (marks.length === 1 && bullets.length === list.length) {
        const heads = list.filter((b) => b.bold).length;
        if (heads && heads < list.length) {
          let under = false;
          list.forEach((b) => {
            if (b.bold) under = !/[.]$/.test(str(b.cs));
            else if (under) b.level = 2;
          });
        } else {
          // مشروع: … / تمثيل: … / مشروع: … / تمثيل: …
          const names = list.map(label),
            sub = names[1];
          if (sub && list.length >= 4 && list.length % 2 === 0 && names.every((n, i) => (n === sub) === (i % 2 === 1)))
            list.forEach((b, i) => {
              if (i % 2) b.level = 2;
            });
        }
      }
      k = e;
    }
    return out;
  }
  function bare2(cs) {
    let text = '';
    const map = [];
    cs.forEach((o, k) => {
      if (!/[\u064B-\u065F\u0640]/.test(o.c)) {
        text += o.c;
        map.push(k);
      }
    });
    map.push(cs.length);
    return { text, map };
  }

  // ── blocks → editor HTML ──
  const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  function inline(cs) {
    const parts = [];
    cs.forEach((o, k) => {
      let b = o.b,
        i = o.i;
      const p = parts[parts.length - 1];
      if (o.c === ' ' && p) {
        const n = cs[k + 1];
        b = p.b && !!(n && n.b);
        i = p.i && !!(n && n.i);
      }
      if (p && p.b === b && p.i === i) p.t += o.c;
      else parts.push({ b, i, t: o.c });
    });
    return parts
      .map((p) => {
        let t = esc(p.t);
        if (p.i) t = `<i>${t}</i>`;
        return p.b ? `<b>${t}</b>` : t;
      })
      .join('')
      .trim();
  }
  function toHtml(blocks) {
    const BLANK = '<p>&nbsp;</p>',
      isList = (b) => !!b && b.type.endsWith('l');
    const attr = (b) => {
      const t = str(b.cs),
        ltr = LA.test(t) && !AR.test(t);
      return `dir="${ltr ? 'ltr' : 'rtl'}" style="text-align: ${ltr ? 'left' : 'justify'}; line-height: 1.15"`;
    };
    let html = blocks.length ? BLANK : '',
      open = [];
    const closeTo = (n) => {
      while (open.length > n) {
        html += `</li></${open.pop()}>`;
      }
    };
    blocks.forEach((b, k) => {
      const p = blocks[k - 1];
      if (b.type === 'table') {
        closeTo(0);
        html +=
          (p ? BLANK : '') +
          `<table data-design="navy"><tbody>${b.grid.map((r) => `<tr>${r.map((c) => `<td>${inline(c) || '<br>'}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
        return;
      }
      if (!isList(b)) {
        closeTo(0);
        const section = b.bold || new RegExp(`^${ORDINAL}\\s*:`).test(bare(str(b.cs)));
        if (p && (isList(p) || p.type === 'table' || section || (!p.bold && b.gap > b.pitch * 1.3))) html += BLANK;
        html += `<p ${attr(b)}>${inline(b.cs)}</p>`;
        return;
      }
      if (p && !isList(p) && !p.bold) html += BLANK;
      const level = Math.min(b.level, open.length + 1);
      if (level <= open.length) {
        closeTo(level);
        if (open[level - 1] === b.type) html += '</li>';
        else closeTo(level - 1);
      }
      if (open.length < level) {
        html += b.type === 'ol' ? `<ol${b.n > 1 ? ` start="${b.n}"` : ''}>` : '<ul>';
        open.push(b.type);
      }
      html += `<li ${attr(b)}>${inline(b.cs)}`;
    });
    closeTo(0);
    return `<div style="color: #000000">${html}</div>`;
  }

  async function read(doc, lib, progress) {
    const pages = [];
    for (let n = 1; n <= doc.numPages; n++) {
      if (progress) progress(n, doc.numPages);
      pages.push(await pageGlyphs(await doc.getPage(n), lib));
    }
    const seen = pages.reduce((n, p) => n + p.glyphs.filter((g) => !g.hidden && g.t.trim()).length, 0);
    if (seen < 25) return { empty: true };
    let ar = 0,
      la = 0;
    const lines = [];
    pages.forEach((p, k) => {
      const ls = linesOf(p.glyphs.filter((g) => !g.hidden));
      ls.forEach((l) => {
        l.page = k;
        l.ph = p.h;
        l.pw = p.w;
        l.g.forEach((g) => {
          if (AR.test(g.t)) ar++;
          else if (LA.test(g.t)) la++;
        });
        lines.push(l);
      });
    });
    const rtl = ar >= la * 0.4,
      shapes = bracketShapes(lines);
    lines.forEach((l) => {
      l.cs = chars(l, rtl, shapes);
      l.text = str(l.cs);
    });
    const kept = lines.filter((l) => l.text.trim());
    const parts = letterParts(kept),
      rest = kept.filter((l) => !l.gone);
    const table = tablesOf(rest, rtl, shapes);
    const blocks = arrange(blocksOf(kept, rtl)).filter((b) => str(b.cs).trim());
    const warnings = [];
    if (table) warnings.push('table');
    const everywhere = (i) =>
      pages.length > 1 &&
      pages.filter((p) => p.images.some((j) => Math.abs(j.x0 - i.x0) < 3 && Math.abs(j.y0 - i.y0) < 3)).length > 1;
    const picture = pages.some((p, k) => {
      const ys = rest.filter((l) => l.page === k).map((l) => l.y);
      if (!ys.length) return false;
      return p.images.some(
        (i) =>
          i.y0 > Math.min(...ys) - 20 &&
          i.x1 - i.x0 < p.w * 0.9 &&
          i.x1 - i.x0 > 30 &&
          i.y1 - i.y0 > 30 &&
          i.y1 < p.h * 0.88 &&
          !everywhere(i),
      );
    });
    if (picture) warnings.push('picture');
    if (/[\uE000-\uF8FF\uFFFD]/.test(blocks.map((b) => str(b.cs)).join(''))) warnings.push('letters');
    return {
      ...parts,
      html: toHtml(blocks),
      text: blocks.map((b) => str(b.cs)).join('\n'),
      warnings,
      pages: doc.numPages,
    };
  }
  return { read };
})();
