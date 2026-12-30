/* Signatures of a letter or of council minutes.
   Signatures.titles(value, changed): the positions of one person, as many as needed.
   Signatures.drag(root, saved): lets every signature on the rendered pages be moved by mouse, finger or arrow keys.
   The server marks the lines of each signature with bookmarks named _sig_<name>_<line>. */
const Signatures = (() => {
  const MAX_TITLES = 6;
  const PT = 0.75; // one CSS pixel in points
  const SNAP = 6;
  let focusAfter = null;

  function make(tag, className, attributes = {}) {
    const node = document.createElement(tag);
    node.className = className;
    Object.entries(attributes).forEach(([k, v]) => node.setAttribute(k, v));
    return node;
  }

  function titles(value, changed, { least = 1, add = 'منصب آخر', hint = 'الصفة، مثال: عميد كلية الهندسة' } = {}) {
    const box = make('div', 'sg-titles');
    const rows = make('div', 'sg-title-rows');
    const more = make('button', 'btn btn-sm btn-link sg-more', { type: 'button' });
    more.innerHTML = '<i class="bi bi-plus-lg"></i> ';
    more.append(add);

    const read = () =>
      [...rows.querySelectorAll('input')]
        .map((i) => i.value.trim())
        .filter(Boolean)
        .join('\n');
    function limits() {
      more.hidden = rows.children.length >= MAX_TITLES;
    }
    function row(text) {
      const line = make('div', 'sg-title-row');
      const input = make('input', 'form-control form-control-sm sg-title', {
        placeholder: hint,
        'aria-label': 'صفة الموقّع',
        maxlength: 200,
      });
      input.value = text;
      input.addEventListener('input', () => changed(read()));
      line.append(input);
      if (rows.children.length >= least) {
        const remove = make('button', 'btn btn-sm btn-light border bi bi-dash-lg', {
          type: 'button',
          'aria-label': 'حذف المنصب',
        });
        remove.addEventListener('click', () => {
          line.remove();
          limits();
          changed(read());
        });
        line.append(remove);
      }
      rows.append(line);
      limits();
      return input;
    }
    const lines = (value || '').split('\n').filter(Boolean);
    while (lines.length < least) lines.push('');
    lines.forEach(row);
    more.addEventListener('click', () => row('').focus());
    box.append(rows, more);
    return box;
  }

  // ── Moving a signature on the page ──
  function union(rects) {
    const shown = rects.filter((r) => r && r.width);
    if (!shown.length) return null;
    const left = Math.min(...shown.map((r) => r.left));
    const right = Math.max(...shown.map((r) => r.right));
    return { left, right, width: right - left };
  }

  // The words and pictures themselves: the elements around them can be as wide as the whole cell
  function inkOf(line) {
    const rects = [...line.querySelectorAll('img')].map((i) => i.getBoundingClientRect());
    const texts = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
    while (texts.nextNode()) {
      if (!texts.currentNode.data.trim()) continue;
      const range = document.createRange();
      range.selectNodeContents(texts.currentNode);
      rects.push(...range.getClientRects());
    }
    return union(rects);
  }

  function findBlocks(root) {
    const found = new Map();
    root.querySelectorAll('[id^="_sig_"]').forEach((mark) => {
      const [, name] = /^_sig_(\w+)_\d+$/.exec(mark.id) || [];
      const line = mark.closest('p');
      if (!name || !line) return;
      if (!found.has(name)) found.set(name, []);
      if (!found.get(name).includes(line)) found.get(name).push(line);
    });
    return [...found].map(([name, lines]) => ({ name, lines }));
  }

  // ── The QR code: anywhere on its page, and any size that can still be scanned ──
  const QR = { least: 45, most: 200 };

  function dragQr(root, saved) {
    const pages = [...root.querySelectorAll('section.docx')];
    let img = root.querySelector('img.qr-free');
    let caption = null;
    if (!img) {
      const lines = [...root.querySelectorAll('[id^="_sig_qr_"]')].map((m) => m.closest('p')).filter(Boolean);
      img = lines.map((l) => l.querySelector('img')).find(Boolean);
      caption = lines.find((l) => !l.querySelector('img'));
    }
    const page = img?.closest('section.docx');
    if (!page) return;
    const scale = page.getBoundingClientRect().width / page.offsetWidth || 1;
    const around = page.getBoundingClientRect();
    const ink = img.getBoundingClientRect();
    const full = { w: around.width / scale, h: around.height / scale }; // in unzoomed pixels, like everything below
    const start = {
      x: (ink.left - around.left) / scale,
      y: (ink.top - around.top) / scale,
      size: ink.width / scale,
    };
    const now = { ...start };
    const handle = make('div', 'sig-handle qr-handle', {
      tabindex: 0,
      role: 'button',
      'aria-label': 'رمز QR: اسحبه أو حرّكه بالأسهم، وغيّر حجمه بعلامتي + و −',
      title: 'اسحب الرمز إلى أي مكان في الصفحة',
    });
    const corner = make('span', 'qr-corner', { title: 'اسحب لتغيير الحجم' });
    const label = make('span', 'qr-size');
    handle.append(corner, label);
    page.append(handle);
    const inside = (n, low, high) => Math.min(Math.max(n, low), Math.max(low, high));

    function show() {
      now.size = inside(now.size, QR.least / PT, Math.min(QR.most / PT, full.w));
      now.x = inside(now.x, 0, full.w - now.size);
      now.y = inside(now.y, 0, full.h - now.size);
      handle.style.left = `${now.x}px`;
      handle.style.top = `${now.y}px`;
      handle.style.width = handle.style.height = `${now.size}px`;
      label.textContent = `${((now.size * PT) / 28.35).toFixed(1)} سم`;
      const moved = now.x !== start.x || now.y !== start.y || now.size !== start.size;
      if (!moved) return;
      img.style.transformOrigin = '0 0';
      img.style.zIndex = 3;
      img.style.position ||= 'relative';
      img.style.transform = `translate(${now.x - start.x}px, ${now.y - start.y}px) scale(${now.size / start.size})`;
      if (caption) caption.style.visibility = 'hidden'; // its line stays with the signatures, the code does not
    }
    show();
    const commit = () => {
      const at = pages.indexOf(page);
      const values = [now.x, now.y, now.size].map((v) => Math.round(v * PT * 10) / 10);
      saved({ qr_box: [at > 0 && at === pages.length - 1 ? 'last' : 'first', ...values] });
    };

    handle.addEventListener('pointerdown', (e) => {
      if (e.button) return;
      e.preventDefault();
      handle.focus({ preventScroll: true });
      handle.setPointerCapture(e.pointerId);
      const resizing = e.target === corner;
      const from = { ...now, px: e.clientX, py: e.clientY };
      handle.classList.add('is-moving');
      const move = (ev) => {
        const dx = (ev.clientX - from.px) / scale;
        const dy = (ev.clientY - from.py) / scale;
        if (resizing) now.size = Math.min(from.size + Math.max(dx, dy), full.w - from.x, full.h - from.y);
        else Object.assign(now, { x: from.x + dx, y: from.y + dy });
        show();
      };
      const stop = () => {
        handle.removeEventListener('pointermove', move);
        handle.classList.remove('is-moving');
        if (Math.hypot(now.x - from.x, now.y - from.y) > 1 || Math.abs(now.size - from.size) > 1) commit();
      };
      handle.addEventListener('pointermove', move);
      handle.addEventListener('lostpointercapture', stop, { once: true });
    });
    let waiting;
    handle.addEventListener('keydown', (e) => {
      const by = e.shiftKey ? 24 : 4;
      const step = { ArrowLeft: [-by, 0], ArrowRight: [by, 0], ArrowUp: [0, -by], ArrowDown: [0, by] }[e.key];
      const grow = { '+': 4, '=': 4, '-': -4, '−': -4 }[e.key];
      if (!step && !grow) return;
      e.preventDefault();
      if (step) Object.assign(now, { x: now.x + step[0], y: now.y + step[1] });
      else now.size += grow;
      show();
      clearTimeout(waiting);
      waiting = setTimeout(() => {
        focusAfter = 'qr';
        commit();
      }, 600);
    });
    if (focusAfter === 'qr') {
      handle.focus({ preventScroll: true });
      focusAfter = null;
    }
  }

  function drag(root, saved) {
    dragQr(root, saved);
    const all = findBlocks(root);
    const blocks = all.filter((b) => b.name !== 'qr');
    if (!blocks.length) return;
    const page = blocks[0].lines[0].closest('section.docx');
    const scale = page.getBoundingClientRect().width / page.offsetWidth || 1;
    const area = page.querySelector(':scope > article').getBoundingClientRect();

    // Everything is measured from the top of the signatures' table, where the text ends
    const measured = all;
    const tables = [...new Set(measured.map((b) => b.lines[0].closest('table')).filter(Boolean))];
    const starts = new Map();
    let total = 0;
    tables.forEach((t) => {
      starts.set(t, total);
      total += t.getBoundingClientRect().height;
    });
    const first = tables[0] || blocks[0].lines[0];

    measured.forEach((b) => {
      const table = b.lines[0].closest('table');
      const ink = union(b.lines.map(inkOf)) || b.lines[0].getBoundingClientRect();
      const top = b.lines[0].getBoundingClientRect().top;
      const height = b.lines[b.lines.length - 1].getBoundingClientRect().bottom - top;
      const from = table || first;
      Object.assign(b, {
        section: b.lines[0].closest('section.docx'),
        x: (ink.left + ink.right) / 2 - area.left,
        y: top - from.getBoundingClientRect().top + (starts.get(table) || 0),
        width: ink.width,
        height,
        pageTop: top,
      });
    });

    const inside = (n, low, high) => Math.min(Math.max(n, low), Math.max(low, high));
    const place = (b) => [b.x, b.y, b.width].map((v) => Math.round((v / scale) * PT * 10) / 10);
    // A QR code still standing among the signatures keeps its place beside them when they move
    const commit = () => saved(Object.fromEntries(measured.map((b) => [b.name, place(b)])));

    blocks.forEach((b) => {
      const around = b.section.getBoundingClientRect();
      const handle = make('div', 'sig-handle', {
        tabindex: 0,
        role: 'button',
        'aria-label': 'توقيع: اسحبه أو حرّكه بالأسهم',
        title: 'اسحب لتغيير المكان',
      });
      const left = b.x + area.left - b.width / 2 - around.left;
      const top = b.pageTop - around.top;
      const pad = 6;
      handle.dataset.name = b.name;
      handle.style.left = `${left / scale - pad}px`;
      handle.style.top = `${top / scale - pad}px`;
      handle.style.width = `${b.width / scale + 2 * pad}px`;
      handle.style.height = `${b.height / scale + 2 * pad}px`;
      b.section.append(handle);

      const start = { x: b.x, y: b.y };
      const footer = b.section.querySelector(':scope > footer');
      const footerWords = footer
        ? [...footer.querySelectorAll('span')]
            .filter((s) => s.textContent.trim())
            .map((s) => s.getBoundingClientRect().top)
        : [];
      const floor =
        Math.min(around.bottom - parseFloat(getComputedStyle(b.section).paddingBottom) * scale, ...footerWords) -
        12 * scale;
      const lowest = b.y + (floor - b.pageTop - b.height);
      const guides = ['x', 'y'].map((axis) => {
        const g = make('div', `sig-guide sig-guide-${axis}`);
        g.hidden = true;
        b.section.append(g);
        return g;
      });

      function moveTo(x, y, snap) {
        const width = area.width;
        const others = blocks.filter((o) => o !== b && o.section === b.section);
        guides.forEach((g) => (g.hidden = true));
        if (snap) {
          const near = [width / 4, width / 2, (width * 3) / 4, ...others.map((o) => o.x)].find(
            (c) => Math.abs(c - x) < SNAP * scale,
          );
          const level = others.map((o) => o.y).find((v) => Math.abs(v - y) < SNAP * scale);
          if (near !== undefined) {
            x = near;
            guides[0].hidden = false;
            guides[0].style.left = `${(near + area.left - around.left) / scale}px`;
          }
          if (level !== undefined) {
            y = level;
            guides[1].hidden = false;
            guides[1].style.top = `${(b.pageTop - around.top + level - start.y) / scale}px`;
          }
        }
        b.x = inside(x, b.width / 2, width - b.width / 2);
        b.y = inside(y, 0, lowest);
        const shift = `translate(${(b.x - start.x) / scale}px, ${(b.y - start.y) / scale}px)`;
        [handle, ...b.lines].forEach((n) => (n.style.transform = shift));
      }

      handle.addEventListener('pointerdown', (e) => {
        if (e.button) return;
        e.preventDefault();
        handle.focus({ preventScroll: true });
        handle.setPointerCapture(e.pointerId);
        const from = { x: b.x, y: b.y, px: e.clientX, py: e.clientY };
        handle.classList.add('is-moving');
        const move = (ev) => moveTo(from.x + ev.clientX - from.px, from.y + ev.clientY - from.py, !ev.altKey);
        const stop = () => {
          handle.removeEventListener('pointermove', move);
          handle.classList.remove('is-moving');
          guides.forEach((g) => (g.hidden = true));
          if (Math.hypot(b.x - from.x, b.y - from.y) > 1) commit();
        };
        handle.addEventListener('pointermove', move);
        handle.addEventListener('lostpointercapture', stop, { once: true });
      });

      let waiting;
      handle.addEventListener('keydown', (e) => {
        const step = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
        if (!step) return;
        e.preventDefault();
        const by = (e.shiftKey ? 24 : 5) * scale;
        moveTo(b.x + step[0] * by, b.y + step[1] * by, false);
        clearTimeout(waiting);
        waiting = setTimeout(() => {
          focusAfter = b.name;
          commit();
        }, 600);
      });
      if (focusAfter === b.name) handle.focus({ preventScroll: true });
    });
    focusAfter = null;
  }

  return { titles, drag };
})();
