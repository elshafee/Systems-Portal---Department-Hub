// Adding older minutes: choose the paper, let the provider read it page by page, review, save.
(() => {
  const $ = (id) => document.getElementById(id);
  const form = $('form').elements;
  const wait = (ms) => new Promise((ok) => setTimeout(ok, ms));
  let file = null, // what is kept: a PDF or Word file
    pdf = null,
    found = [], // one answer for each page
    stopped = false,
    dirty = false;

  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const problem = (text) => {
    $('problem').textContent = text || '';
    if (text) $('problem').scrollIntoView({ block: 'nearest' });
  };

  async function send(path, body) {
    const json = !(body instanceof FormData);
    const r = await fetch('/api/council/archive' + path, {
      method: 'POST',
      body: json ? JSON.stringify(body) : body,
      headers: json ? { 'Content-Type': 'application/json' } : {},
    });
    const out = await r.json().catch(() => ({}));
    if (r.ok) return out;
    const text = out.error || (r.status === 413 ? 'الملف أكبر من المسموح.' : 'تعذر الاتصال. حاول مرة أخرى.');
    throw Object.assign(new Error(text), out);
  }

  // ── The form ──
  function addTopic(t = {}) {
    const card = el('div', 'ar-topic');
    const head = el('div', 'ar-topic-head');
    const remove = el('button', 'btn btn-sm btn-outline-danger bi bi-x-lg');
    remove.type = 'button';
    remove.setAttribute('aria-label', 'حذف الموضوع');
    remove.onclick = () => {
      card.remove();
      count();
    };
    const step = (icon, label, go) => {
      const b = el('button', 'btn btn-sm btn-light border bi ' + icon);
      b.type = 'button';
      b.title = label;
      b.setAttribute('aria-label', label);
      b.onclick = () => {
        go();
        count();
        dirty = true;
        b.focus();
        card.scrollIntoView({ block: 'nearest' });
      };
      return b;
    };
    const grip = el('span', 'grip bi bi-grip-vertical');
    grip.title = 'اسحب لتغيير الترتيب';
    const tools = el('span', 'd-flex gap-1');
    tools.append(
      step('bi-chevron-up', 'تقديم', () => card.previousElementSibling?.before(card)),
      step('bi-chevron-down', 'تأخير', () => card.nextElementSibling?.after(card)),
      remove,
    );
    head.append(grip, el('strong', 'me-auto'), tools);
    card.append(head);
    for (const [name, label, rows] of [
      ['section', 'اللجنة أو الوحدة', 1],
      ['title', 'الموضوع', 3],
      ['decision', 'القرار', 2],
    ]) {
      const box = el('label', 'f', label);
      const input = el('textarea', 'form-control');
      input.rows = rows;
      input.dataset.key = name;
      input.value = t[name] || '';
      box.append(input);
      card.append(box);
    }
    $('topics').append(card);
    count();
    return card;
  }
  function count() {
    const cards = [...$('topics').children];
    $('count').textContent = cards.length;
    cards.forEach((c, i) => (c.querySelector('strong').textContent = `الموضوع ${i + 1}`));
  }
  function fill(data) {
    for (const key of ['council_name', 'number', 'date', 'academic_year', 'time', 'code', 'chair', 'dean'])
      if (data[key]) form[key].value = data[key];
    if (data.members?.length) $('aMembers').value = data.members.map((m) => `${m.name} | ${m.role}`).join('\n');
    if (data.topics?.length) {
      $('topics').replaceChildren();
      data.topics.forEach(addTopic);
    }
    dirty = true;
  }
  sortable($('topics'), {
    item: '.ar-topic',
    grip: '.grip',
    drop: (from, to) => {
      const cards = [...$('topics').children],
        [card] = cards.splice(from, 1);
      cards.splice(to, 0, card);
      $('topics').replaceChildren(...cards);
      count();
      dirty = true;
    },
  });
  $('add').onclick = () => addTopic().querySelector('textarea').focus();
  $('form').addEventListener('input', () => (dirty = true));

  // ── The paper ──
  async function choose(files) {
    files = [...files];
    if (!files.length) return;
    if (dirty && !confirm('سيُستبدل ما كتبته ببيانات الملف الجديد. متابعة؟')) return;
    problem('');
    const done = Loading.start();
    try {
      const word = files.find((f) => /\.docx$/i.test(f.name));
      if (word && files.length > 1) throw new Error('اختر ملف Word وحده، بدون ملفات أخرى.');
      if (!word && files.some((f) => /\.pdf$/i.test(f.name)) && files.length > 1)
        throw new Error('اختر ملف PDF واحداً، أو صور الصفحات فقط.');
      if (word) {
        if (word.size > ARCHIVE.maxFile) throw new Error('الملف أكبر من المسموح.');
        const body = new FormData();
        body.set('file', word);
        const data = await send('/word', body);
        [file, pdf] = [word, null];
        reset();
        fill(data);
        $('pages').replaceChildren(el('p', 'hint', 'قُرئ ملف Word مباشرةً، بدون ذكاء اصطناعي. راجع البيانات ثم احفظ.'));
      } else {
        const isPdf = /\.pdf$/i.test(files[0].name);
        let bytes, opened;
        try {
          bytes = isPdf ? new Uint8Array(await files[0].arrayBuffer()) : await ScanPdf.imageFilesToPdf(files);
          opened = await ScanPdf.openPdf(bytes);
        } catch (e) {
          throw new Error(
            e.name === 'PasswordException'
              ? 'الملف محمي بكلمة مرور. احفظه بدون حماية ثم ارفعه.'
              : 'تعذر فتح الملف. استخدم ملف PDF أو JPG أو PNG سليماً.',
          );
        }
        if (opened.numPages > 100) throw new Error('الملف أكثر من 100 صفحة. ارفع كل مجلس في ملف وحده.');
        if (bytes.length > ARCHIVE.maxFile) bytes = await ScanPdf.shrink(opened, ARCHIVE.maxFile);
        file = new File([bytes], files[0].name.replace(/\.[^.]+$/, '') + '.pdf', { type: 'application/pdf' });
        pdf = opened;
        reset();
        $('reader').hidden = false;
        showPages();
      }
      $('work').hidden = false;
    } catch (e) {
      problem(e.message);
    }
    done();
  }
  function reset() {
    $('form').reset();
    $('topics').replaceChildren();
    count();
    found = [];
    dirty = false;
    $('reader').hidden = true;
    $('bar').hidden = true;
    $('progress').textContent = '';
    $('read').lastElementChild.textContent = 'قراءة الصفحات';
  }
  async function showPages() {
    const mine = pdf;
    $('pages').replaceChildren();
    for (let i = 1; i <= mine.numPages && mine === pdf; i++) {
      const picture = URL.createObjectURL(await ScanPdf.pagePicture(mine, i, 1400));
      if (mine !== pdf) return URL.revokeObjectURL(picture);
      const img = el('img');
      img.alt = `صفحة ${i}`;
      img.src = picture;
      img.onload = () => URL.revokeObjectURL(picture);
      $('pages').append(img);
    }
  }
  $('file').onchange = (e) => {
    choose(e.target.files);
    e.target.value = '';
  };
  for (const name of ['dragover', 'dragleave', 'drop'])
    $('drop').addEventListener(name, (e) => {
      e.preventDefault();
      $('drop').classList.toggle('over', name === 'dragover');
      if (name === 'drop') choose(e.dataTransfer.files);
    });

  // ── Reading ──
  async function pause(seconds, page) {
    for (let left = Math.ceil(seconds); left > 0 && !stopped; left--) {
      $('progress').textContent = `الصفحة ${page}: حد المزود المجاني، نكمل بعد ${left} ثانية…`;
      await wait(1000);
    }
  }
  async function readPage(number) {
    const body = new FormData();
    body.set('page', await ScanPdf.pagePicture(pdf, number), 'page.jpg');
    body.set('private', $('allowGemini').checked ? '0' : '1');
    for (let tries = 0; ; tries++) {
      try {
        return (await send('/page', body)).page;
      } catch (e) {
        if (stopped || tries >= 4 || !e.retry_after || e.retry_after > 90) throw e;
        await pause(e.retry_after + 1, number);
        if (stopped) throw e;
      }
    }
  }
  $('read').onclick = async () => {
    const total = pdf.numPages;
    if (dirty && !confirm('ستحل البيانات المقروءة محل ما كتبته. متابعة؟')) return;
    problem('');
    stopped = false;
    $('read').disabled = $('file').disabled = $('save').disabled = true;
    $('stop').hidden = $('bar').hidden = false;
    $('bar').max = total;
    let number = 1;
    try {
      for (; number <= total && !stopped; number++) {
        $('bar').value = number - 1;
        $('progress').textContent = `قراءة الصفحة ${number} من ${total}…`;
        found[number - 1] ??= await readPage(number); // a second press goes on from where it stopped
      }
    } catch (e) {
      problem(`الصفحة ${number}: ${e.message}`);
    }
    const read = found.filter(Boolean);
    if (read.length) {
      try {
        fill(await send('/merge', { pages: read }));
      } catch (e) {
        problem(e.message);
      }
    }
    $('bar').value = read.length;
    $('progress').textContent = read.length ? `قُرئت ${read.length} من ${total} صفحة. راجع البيانات مع الأصل.` : '';
    $('read').lastElementChild.textContent = read.length < total ? 'متابعة القراءة' : 'إعادة القراءة';
    if (read.length === total) found = [];
    $('read').disabled = $('file').disabled = $('save').disabled = false;
    $('stop').hidden = true;
  };
  $('stop').onclick = () => (stopped = true);

  // ── Saving ──
  $('form').onsubmit = async (e) => {
    e.preventDefault();
    problem('');
    const members = $('aMembers')
      .value.split('\n')
      .map((line) => line.split('|').map((part) => part.trim()))
      .filter(([name]) => name)
      .map(([name, role]) => ({ name, role: role || '' }));
    const topics = [...$('topics').children].map((card) =>
      Object.fromEntries([...card.querySelectorAll('textarea')].map((t) => [t.dataset.key, t.value.trim()])),
    );
    const body = new FormData();
    for (const key of ['council_name', 'number', 'date', 'academic_year', 'time']) body.set(key, form[key].value);
    const more = { chair: form.chair.value, dean: form.dean.value, code: form.code.value };
    body.set('found', JSON.stringify({ ...more, members, topics }));
    body.set('file', file, file.name);
    $('save').disabled = true;
    const done = Loading.start($('save'));
    try {
      let out;
      try {
        out = await send('', body);
      } catch (err) {
        if (!err.exists || !confirm(err.message + ' هل تريد إضافته مرة أخرى؟')) throw err;
        body.set('again', '1');
        out = await send('', body);
      }
      dirty = false;
      location.href = out.url;
    } catch (err) {
      problem(err.message);
      $('save').disabled = false;
    }
    done();
  };
  addEventListener('beforeunload', (e) => {
    if (dirty) e.preventDefault();
  });
})();
