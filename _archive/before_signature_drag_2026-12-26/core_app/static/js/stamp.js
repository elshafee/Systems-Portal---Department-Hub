/* Number scanned PDFs: show the page, let the user place the number, send the scan and the position.
   The number itself is printed by services/pdf_stamp.py; metrics() below mirrors box_metrics() there. */
(() => {
  const C = window.STAMP,
    $ = (id) => document.getElementById('stp' + id);
  pdfjsLib.GlobalWorkerOptions.workerSrc = C.worker;
  const KEY = 'stampStyle:' + C.office;
  const queue = [];
  let cur = null,
    number = null,
    zoom = 1,
    view = null,
    renderTask = null,
    drawing = 0,
    asking = 0,
    busy = false;

  // ── stamp settings: remembered for the next scan ──
  const st = Object.assign(
    { x: 0.05, y: 0.03, size: 14, color: '#000000', label: 'full', background: false, frame: false, all_pages: false },
    (() => {
      try {
        return JSON.parse(localStorage.getItem(KEY)) || {};
      } catch {
        return {};
      }
    })(),
    C.saved ? C.saved.stamp : {},
  );
  delete st.page;
  const remember = () => {
    if (!C.saved)
      try {
        localStorage.setItem(KEY, JSON.stringify(st));
      } catch {
        /* private mode */
      }
  };

  function message(text, kind = 'danger', links = []) {
    const m = $('Msg');
    m.hidden = !text;
    m.className = 'alert alert-' + kind;
    m.textContent = text || '';
    links.forEach(([label, href, blank]) => {
      const a = document.createElement('a');
      a.href = href;
      a.textContent = label;
      a.className = 'alert-link me-3';
      if (blank) {
        a.target = '_blank';
        a.rel = 'noopener';
      }
      m.append(' ', a);
    });
    if (text) m.scrollIntoView({ block: 'nearest' });
  }

  // ── files ──
  const openPdf = (bytes) => pdfjsLib.getDocument({ data: bytes.slice(), isEvalSupported: false }).promise;
  const toJpeg = (canvas, q) =>
    new Promise((ok, no) =>
      canvas.toBlob(
        async (b) => (b ? ok(new Uint8Array(await b.arrayBuffer())) : no(new Error('jpeg'))),
        'image/jpeg',
        q,
      ),
    );

  /* Minimal PDF with one JPEG per page. pages: [{jpeg, pw, ph (pixels), w, h (points)}] */
  function imagesToPdf(pages) {
    const enc = new TextEncoder(),
      parts = [],
      offs = [];
    let pos = 0;
    const add = (d) => {
      const b = typeof d === 'string' ? enc.encode(d) : d;
      parts.push(b);
      pos += b.length;
    };
    const obj = (n, ...body) => {
      offs[n] = pos;
      add(n + ' 0 obj\n');
      body.forEach(add);
      add('\nendobj\n');
    };
    add('%PDF-1.4\n');
    obj(1, '<</Type/Catalog/Pages 2 0 R>>');
    obj(2, `<</Type/Pages/Count ${pages.length}/Kids[${pages.map((_, i) => `${3 + i * 3} 0 R`).join(' ')}]>>`);
    pages.forEach((p, i) => {
      const n = 3 + i * 3,
        w = p.w.toFixed(2),
        h = p.h.toFixed(2),
        draw = `q ${w} 0 0 ${h} 0 0 cm /I Do Q`;
      obj(
        n,
        `<</Type/Page/Parent 2 0 R/MediaBox[0 0 ${w} ${h}]/Resources<</XObject<</I ${n + 2} 0 R>>>>/Contents ${n + 1} 0 R>>`,
      );
      obj(n + 1, `<</Length ${draw.length}>>stream\n${draw}\nendstream`);
      obj(
        n + 2,
        `<</Type/XObject/Subtype/Image/Width ${p.pw}/Height ${p.ph}/ColorSpace/DeviceRGB/BitsPerComponent 8/Filter/DCTDecode/Length ${p.jpeg.length}>>stream\n`,
        p.jpeg,
        '\nendstream',
      );
    });
    const xref = pos;
    add(
      `xref\n0 ${offs.length}\n0000000000 65535 f \n` +
        offs
          .slice(1)
          .map((o) => String(o).padStart(10, '0') + ' 00000 n \n')
          .join(''),
    );
    add(`trailer\n<</Size ${offs.length}/Root 1 0 R>>\nstartxref\n${xref}\n%%EOF`);
    const out = new Uint8Array(pos);
    let at = 0;
    parts.forEach((b) => {
      out.set(b, at);
      at += b.length;
    });
    return out;
  }

  async function imageFileToPdf(file) {
    const bmp = await createImageBitmap(file, { imageOrientation: 'from-image' });
    const k = Math.min(1, 3300 / Math.max(bmp.width, bmp.height)),
      c = document.createElement('canvas');
    c.width = Math.round(bmp.width * k);
    c.height = Math.round(bmp.height * k);
    const g = c.getContext('2d');
    g.fillStyle = '#fff';
    g.fillRect(0, 0, c.width, c.height);
    g.drawImage(bmp, 0, 0, c.width, c.height);
    const fit = Math.min(
      (c.width > c.height ? 841.89 : 595.28) / c.width,
      (c.width > c.height ? 595.28 : 841.89) / c.height,
    );
    return imagesToPdf([
      { jpeg: await toJpeg(c, 0.88), pw: c.width, ph: c.height, w: c.width * fit, h: c.height * fit },
    ]);
  }

  /* Redraw a scan that is too big to upload as lighter page images. */
  async function shrink(pdf) {
    for (const [dpi, q] of [
      [200, 0.7],
      [150, 0.65],
      [120, 0.55],
      [100, 0.45],
    ]) {
      const pages = [];
      let total = 0;
      for (let i = 1; i <= pdf.numPages && total < C.maxBytes; i++) {
        const page = await pdf.getPage(i),
          base = page.getViewport({ scale: 1 });
        const scale = Math.min(dpi / 72, (dpi * 11.7) / Math.max(base.width, base.height)),
          vp = page.getViewport({ scale });
        const c = document.createElement('canvas');
        c.width = Math.round(vp.width);
        c.height = Math.round(vp.height);
        await page.render({ canvasContext: c.getContext('2d'), viewport: vp }).promise;
        const jpeg = await toJpeg(c, q);
        total += jpeg.length + 600;
        pages.push({ jpeg, pw: c.width, ph: c.height, w: base.width, h: base.height });
        c.width = 0;
        page.cleanup();
      }
      if (total < C.maxBytes) return imagesToPdf(pages);
    }
    throw new Error('الملف كبير جداً. قسّمه إلى ملفات أصغر أو امسحه بدقة أقل (150‎ dpi).');
  }

  async function load(item) {
    if (item.pdf) return;
    const isPdf = /\.pdf$/i.test(item.file.name) || item.file.type === 'application/pdf';
    try {
      item.bytes = isPdf ? new Uint8Array(await item.file.arrayBuffer()) : await imageFileToPdf(item.file);
      item.pdf = await openPdf(item.bytes);
    } catch (e) {
      throw new Error(
        e.name === 'PasswordException'
          ? 'الملف محمي بكلمة مرور. احفظه بدون حماية ثم ارفعه مرة أخرى.'
          : 'تعذر فتح الملف. استخدم ملف PDF أو JPG أو PNG سليماً.',
      );
    }
    if (item.bytes.length > C.maxBytes) {
      message('حجم الملف كبير، جارٍ تصغيره…', 'info');
      item.bytes = await shrink(item.pdf);
      item.pdf = await openPdf(item.bytes);
      item.note = 'صُغّر حجم الملف ليناسب الرفع. راجع وضوح الصفحة قبل الحفظ.';
    }
  }

  function addFiles(files) {
    const fresh = [...files].map((file) => ({
      file,
      name: file.name,
      title: file.name.replace(/\.[^.]+$/, ''),
      page: 1,
    }));
    if (!fresh.length || busy) return;
    queue.push(...fresh);
    $('Start').hidden = true;
    if (!cur || cur.done) select(fresh[0]);
    else drawQueue();
  }

  function drawQueue() {
    const q = $('Queue');
    q.replaceChildren();
    q.hidden = !!C.saved;
    queue.forEach((item) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.title = item.name;
      b.className = item === cur ? 'on' : item.done ? 'done' : '';
      b.textContent = item.done ? '✓ ‎' + item.done.code : item.name;
      b.onclick = () => {
        if (busy) return;
        if (item.done) window.open(item.done.view, '_blank', 'noopener');
        else select(item);
      };
      q.append(b);
    });
    const more = document.createElement('label');
    more.textContent = '+ إضافة ملفات';
    more.htmlFor = 'stpFiles';
    q.append(more);
  }

  const FIELDS = { title: 'Title', subject: 'Subject', sender: 'Sender', recipient: 'Recipient', serial: 'Serial' };
  const keep = () => {
    if (cur && !cur.done) for (const k in FIELDS) cur[k] = $(FIELDS[k]).value;
  };

  async function select(item) {
    keep();
    cur = item;
    view = null;
    message('');
    drawQueue();
    $('Work').hidden = false;
    $('Save').disabled = true;
    for (const k in FIELDS) $(FIELDS[k]).value = item[k] || '';
    try {
      await load(item);
    } catch (e) {
      if (cur === item) {
        message(item.name + ': ' + e.message);
        queue.splice(queue.indexOf(item), 1);
        cur = null;
        next();
      }
      return;
    }
    if (cur !== item) return;
    message(item.note || '', 'warning');
    $('AllRow').hidden = item.pdf.numPages < 2;
    item.shown = Math.min(item.page, item.pdf.numPages);
    const left = queue.filter((i) => !i.done).length;
    $('Save').textContent = C.saved ? 'حفظ التعديل' : left > 1 ? 'حفظ والانتقال إلى التالي' : 'حفظ المستند المرقّم';
    await Promise.all([draw(), askNumber()]);
  }

  function next() {
    const item = queue.find((i) => !i.done);
    if (item) {
      const m = $('Msg'),
        old = m.hidden ? null : [...m.childNodes],
        cls = m.className;
      select(item).then(() => {
        if (old && m.hidden) {
          m.hidden = false;
          m.className = cls;
          m.replaceChildren(...old);
        }
      });
    } else {
      $('Work').hidden = !queue.length;
      $('Work').querySelector('.stp-grid').hidden = true;
      drawQueue();
      if (!queue.length) $('Start').hidden = false;
    }
    if (item) $('Work').querySelector('.stp-grid').hidden = false;
  }

  // ── page view ──
  async function draw() {
    const item = cur,
      turn = ++drawing;
    if (!item || !item.pdf) return;
    const page = await item.pdf.getPage(item.shown);
    if (turn !== drawing) return;
    const base = page.getViewport({ scale: 1 }),
      room = Math.max(260, $('View').clientWidth - 30);
    const css = (Math.min(room, 820) * zoom) / base.width,
      dpr = Math.min(window.devicePixelRatio || 1, 2);
    const vp = page.getViewport({ scale: css * dpr }),
      cv = $('Canvas');
    if (renderTask) {
      renderTask.cancel();
      try {
        await renderTask.promise;
      } catch {
        /* cancelled */
      }
      if (turn !== drawing) return;
    }
    cv.width = Math.round(vp.width);
    cv.height = Math.round(vp.height);
    $('Page').style.width = base.width * css + 'px';
    $('Page').style.height = base.height * css + 'px';
    view = { w: base.width, h: base.height, css };
    place();
    renderTask = page.render({ canvasContext: cv.getContext('2d'), viewport: vp });
    try {
      await renderTask.promise;
    } catch (e) {
      if (e.name !== 'RenderingCancelledException') message('تعذر عرض الصفحة.');
    }
    if (turn === drawing) renderTask = null;
  }

  const ruler = document.createElement('canvas').getContext('2d');
  function metrics(text) {
    let size = st.size;
    const short = Math.min(view.w, view.h);
    if (short < 250 || short > 900) size = (size * short) / 595.28;
    ruler.font = "700 100px 'Times New Roman',Times,serif";
    let pad = size * 0.3,
      w = (ruler.measureText(text).width / 100) * size + 2 * pad;
    if (w > view.w) {
      const k = view.w / w;
      size *= k;
      pad *= k;
      w = view.w;
    }
    return { size, pad, w, h: size * 1.2 + 2 * pad };
  }

  function place() {
    if (!view || !cur || !cur.pdf) return;
    const here = st.all_pages || cur.shown === cur.page,
      m = $('Mark'),
      n = cur.pdf.numPages;
    $('Pager').hidden = n < 2;
    $('PageNo').textContent = `صفحة ${cur.shown} من ${n}`;
    $('Prev').disabled = cur.shown < 2;
    $('Next').disabled = cur.shown >= n;
    $('Where').textContent = here ? '' : `الرقم في صفحة ${cur.page}. اضغط على الصفحة لنقله إلى هنا.`;
    m.hidden = !here || !number;
    if (m.hidden) return;
    const text = number.labels[st.label],
      b = metrics(text),
      k = view.css;
    m.textContent = text;
    Object.assign(m.style, {
      left: st.x * (view.w - b.w) * k + 'px',
      top: st.y * (view.h - b.h) * k + 'px',
      width: b.w * k + 'px',
      height: b.h * k + 'px',
      padding: b.pad * k + 'px',
      fontSize: b.size * k + 'px',
      color: st.color,
      background: st.background ? '#fff' : 'transparent',
      boxShadow: st.frame
        ? `0 0 0 ${b.size * 0.035 * k}px ${st.color}, inset 0 0 0 ${b.size * 0.035 * k}px ${st.color}`
        : 'none',
    });
  }

  /* Put the box's top-left corner at this point of the page (points) */
  function moveTo(left, top) {
    const b = metrics(number.labels[st.label]),
      part = (v, free) => (free > 0 ? Math.min(1, Math.max(0, v / free)) : 0);
    st.x = part(left, view.w - b.w);
    st.y = part(top, view.h - b.h);
    place();
    remember();
  }
  const corner = () => {
    const b = metrics(number.labels[st.label]);
    return { left: st.x * (view.w - b.w), top: st.y * (view.h - b.h), ...b };
  };

  let grab = null;
  $('Mark').addEventListener('pointerdown', (e) => {
    const c = corner();
    grab = { x: e.clientX, y: e.clientY, left: c.left, top: c.top };
    $('Mark').setPointerCapture(e.pointerId);
    e.preventDefault();
    $('Mark').focus({ preventScroll: true });
  });
  $('Mark').addEventListener('pointermove', (e) => {
    if (grab) moveTo(grab.left + (e.clientX - grab.x) / view.css, grab.top + (e.clientY - grab.y) / view.css);
  });
  ['pointerup', 'pointercancel'].forEach((t) =>
    $('Mark').addEventListener(t, () => {
      grab = null;
    }),
  );
  $('Mark').addEventListener('keydown', (e) => {
    const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (!d) return;
    e.preventDefault();
    const c = corner(),
      s = e.shiftKey ? 10 : 1;
    moveTo(c.left + d[0] * s, c.top + d[1] * s);
  });
  $('Canvas').addEventListener('click', (e) => {
    if (!view || !number) return;
    const r = $('Canvas').getBoundingClientRect(),
      b = metrics(number.labels[st.label]);
    cur.page = cur.shown;
    moveTo((e.clientX - r.left) / view.css - b.w / 2, (e.clientY - r.top) / view.css - b.h / 2);
  });
  $('Pos').addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (!b || !cur) return;
    cur.page = cur.shown;
    st.x = +b.dataset.x;
    st.y = +b.dataset.y;
    place();
    remember();
  });

  const turn = (d) => {
    if (cur && cur.pdf && cur.shown + d >= 1 && cur.shown + d <= cur.pdf.numPages) {
      cur.shown += d;
      draw();
    }
  };
  $('Prev').onclick = () => turn(-1);
  $('Next').onclick = () => turn(1);
  $('In').onclick = () => {
    zoom = Math.min(3, zoom * 1.25);
    draw();
  };
  $('Out').onclick = () => {
    zoom = Math.max(0.5, zoom / 1.25);
    draw();
  };
  let rs;
  window.addEventListener('resize', () => {
    clearTimeout(rs);
    rs = setTimeout(draw, 200);
  });

  // ── number ──
  const reply = async (r) => {
    try {
      return await r.json();
    } catch {
      return {
        error:
          r.status === 413
            ? 'الملف أكبر من المسموح.'
            : r.redirected
              ? 'انتهت الجلسة. سجّل الدخول مرة أخرى.'
              : 'حدث خطأ في الخادم. حاول مرة أخرى.',
      };
    }
  };
  async function askNumber() {
    const turn = ++asking,
      q = new URLSearchParams({ office: C.office, date: $('Date').value, serial: $('Serial').value });
    if (C.saved) q.set('doc_id', C.saved.id);
    $('Save').disabled = true;
    let d;
    try {
      d = await reply(await fetch(C.numberUrl + '?' + q));
    } catch {
      d = { error: 'تعذر الاتصال بالخادم.' };
    }
    if (turn !== asking) return;
    const box = $('Code'),
      bad = d.error || d.taken;
    box.classList.toggle('bad', !!bad);
    if (!d.error) {
      number = d;
      [...$('Label').options].forEach((o) => {
        o.textContent = d.labels[o.value];
      });
    }
    box.firstElementChild.textContent = d.error ? '—' : d.code;
    box.lastElementChild.textContent =
      d.error ||
      (d.taken
        ? 'هذا الرقم مستخدم بالفعل في هذا الشهر'
        : C.saved
          ? 'رقم المستند'
          : 'الرقم الذي سيُطبع، ويُحجز عند الحفظ');
    $('Save').disabled = !!bad || busy || !cur || !cur.pdf;
    place();
  }
  let at;
  const askSoon = () => {
    $('Save').disabled = true;
    asking++;
    clearTimeout(at);
    at = setTimeout(askNumber, 250);
  };
  $('Date').addEventListener('input', askSoon);
  $('Serial').addEventListener('input', askSoon);

  // ── style controls ──
  const controls = {
    Label: ['label', 'value'],
    Color: ['color', 'value'],
    Bg: ['background', 'checked'],
    Frame: ['frame', 'checked'],
    All: ['all_pages', 'checked'],
  };
  for (const id in controls) {
    const [k, p] = controls[id];
    $(id)[p] = st[k];
    $(id).addEventListener('input', () => {
      st[k] = $(id)[p];
      place();
      remember();
    });
  }
  $('Size').value = st.size;
  $('Size').addEventListener('input', () => {
    const v = +$('Size').value;
    if (v >= 8 && v <= 36) {
      st.size = v;
      place();
      remember();
    }
  });
  $('Size').addEventListener('change', () => {
    $('Size').value = st.size;
  });

  // ── save ──
  $('Form').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (busy || !cur || !cur.pdf || $('Save').disabled) return;
    keep();
    const item = cur,
      f = new FormData(),
      label = $('Save').textContent;
    for (const k of ['x', 'y', 'size', 'color', 'label']) f.set(k, st[k]);
    for (const k of ['background', 'frame', 'all_pages']) f.set(k, st[k] ? '1' : '0');
    for (const k in FIELDS) f.set(k, item[k] || '');
    f.set('page', item.page);
    f.set('date', $('Date').value);
    f.set('office', C.office);
    if (C.saved) f.set('doc_id', C.saved.id);
    else {
      f.set('pdf', new Blob([item.bytes], { type: 'application/pdf' }), 'scan.pdf');
      f.set('original_name', item.name);
    }
    busy = true;
    $('Save').disabled = true;
    $('Save').textContent = 'جارٍ الحفظ…';
    let d;
    try {
      d = await reply(await fetch(C.saveUrl, { method: 'POST', body: f }));
    } catch {
      d = { error: 'تعذر الاتصال بالخادم. راجع قائمة المستندات قبل إعادة المحاولة.' };
    }
    busy = false;
    $('Save').textContent = label;
    if (d.error) {
      message(d.error);
      $('Save').disabled = false;
      return;
    }
    if (!C.saved) {
      item.done = d;
      item.bytes = null;
      item.pdf.destroy();
      item.pdf = null;
    } else {
      C.saved.code = d.code;
      $('Save').disabled = false;
    }
    const text =
      `تم حفظ المستند برقم ‎${d.code}‎.` +
      (d.approved ? '' : ' بانتظار اعتماد المدير.') +
      (d.warning ? ' ' + d.warning : '');
    message(text, d.warning ? 'warning' : 'success', [
      ['عرض', d.view, true],
      ['تحميل', d.download],
      ['قائمة المستندات', C.documentsUrl],
    ]);
    item.saved = true;
    if (!C.saved) next();
  });
  window.addEventListener('beforeunload', (e) => {
    if (!C.saved && queue.some((i) => !i.done)) e.preventDefault();
  });

  // ── start ──
  $('Files').addEventListener('change', (e) => {
    addFiles(e.target.files);
    e.target.value = '';
  });
  if (!C.saved) {
    ['dragover', 'drop', 'dragleave'].forEach((t) =>
      document.addEventListener(t, (e) => {
        if (!e.dataTransfer || ![...e.dataTransfer.types].includes('Files')) return;
        e.preventDefault();
        $('Drop').classList.toggle('over', t === 'dragover');
        if (t === 'drop') addFiles(e.dataTransfer.files);
      }),
    );
  } else {
    const s = C.saved;
    $('Date').value = s.date;
    const item = {
      name: s.code,
      title: s.title,
      subject: s.subject,
      sender: s.sender,
      recipient: s.recipient,
      serial: String(s.serial),
      page: s.stamp.page || 1,
    };
    fetch(s.source)
      .then((r) => {
        if (!r.ok) throw 0;
        return r.arrayBuffer();
      })
      .then(async (b) => {
        item.bytes = new Uint8Array(b);
        item.pdf = await openPdf(item.bytes);
        queue.push(item);
        await select(item);
      })
      .catch(() => message('تعذر تحميل ملف المسح الأصلي.'));
  }
})();
