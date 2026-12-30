// The invitations tab: addresses, sending in small groups, and who answered.
(() => {
  const E = window.councilEdit,
    C = window.COUNCIL,
    $ = (id) => document.getElementById(id),
    form = $('ivForm').elements;
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  let d = null,
    typed = new Map(),
    timer,
    saving = null,
    sendingNow = false;
  const note = (text, bad) => {
    $('ivNote').textContent = text;
    $('ivNote').classList.toggle('err', !!bad);
  };
  const plain = (t) =>
    t
      .replace(/[\u064B-\u0652\u0640]/g, '')
      .replace(/[أإآ]/g, 'ا')
      .replace(/ى/g, 'ي')
      .replace(/ة/g, 'ه')
      .replace(/[^\u0621-\u064Aa-z ]/gi, ' ')
      .split(/\s+/)
      .filter((w) => w.length > 1 && !['السيد', 'السيده', 'الدكتور', 'الاستاذ'].includes(w))
      .join(' ');

  async function load() {
    const r = await fetch(`/api/council/${C.data.id}/invitations`, { cache: 'no-store' });
    if (!r.ok) throw new Error('تعذر تحميل الدعوات. حدّث الصفحة.');
    return r.json();
  }
  async function open() {
    if (!d) $('ivRows').replaceChildren(wide(Loading.note('جارٍ التحميل…')));
    const done = Loading.start(null);
    try {
      await E.saved();
      await save();
      d = await load();
      fill();
      draw();
    } catch (e) {
      note(e.message, true);
    }
    done();
  }
  const wide = (child) => {
    const tr = el('tr'),
      td = el('td');
    td.colSpan = 4;
    td.append(child);
    tr.append(td);
    return tr;
  };
  function fill() {
    const s = d.settings;
    for (const k of ['place', 'clock', 'text', 'minutes', 'reply_to'])
      if (document.activeElement !== form[k]) form[k].value = s[k];
    form.agenda.checked = s.agenda;
    form.remind.checked = s.remind;
    form.attach.checked = s.attach;
    form.reply_to.placeholder = d.me || '';
    $('ivNoMail').hidden = d.configured;
  }
  const body = () => ({
    action: 'save',
    emails: [...typed].map(([id, email]) => ({ id, email })),
    settings: {
      place: form.place.value,
      clock: form.clock.value,
      text: form.text.value,
      minutes: +form.minutes.value,
      agenda: form.agenda.checked,
      remind: form.remind.checked,
      attach: form.attach.checked,
      reply_to: form.reply_to.value,
    },
  });
  let dirty = false;
  async function save() {
    // one at a time, and nothing typed meanwhile is lost
    clearTimeout(timer);
    if (saving) await saving.catch(() => {});
    if (!dirty || !d) return;
    dirty = false;
    const sent = body();
    saving = E.api('invitations', sent, 'silent');
    try {
      const out = await saving;
      for (const [id, email] of sent.emails.map((x) => [x.id, x.email]))
        if (typed.get(id) === email && !out.wrong.includes(d.rows.find((r) => r.id === id)?.name)) typed.delete(id);
      d = { ...d, ...out };
      note(out.wrong.length ? `راجع البريد: ${out.wrong.join('، ')}` : 'حُفظ', out.wrong.length);
      draw();
    } catch (e) {
      dirty = true;
      note(e.message, true);
      throw e;
    } finally {
      saving = null;
    }
  }
  const later = () => {
    dirty = true;
    clearTimeout(timer);
    timer = setTimeout(() => save().catch(() => {}), 800);
  };
  $('ivForm').oninput = later;
  $('ivForm').onsubmit = (e) => e.preventDefault();
  addEventListener('beforeunload', (e) => {
    if (dirty || sendingNow) e.preventDefault();
  });

  const groups = () => {
    const has = d.rows.filter((r) => r.email);
    return {
      invite: has.filter((r) => !r.sent),
      update: has.filter((r) => r.stale),
      remind: has.filter((r) => r.sent && !r.stale && !r.reply),
      minutes: has,
    };
  };
  function draw() {
    const g = groups(),
      n = (v) => d.rows.filter((r) => r.reply === v).length,
      sent = d.rows.filter((r) => r.sent).length;
    $('ivCount').textContent = d.rows.length
      ? `عدد الأعضاء ${d.rows.length}: سيحضر ${n('yes')}، اعتذر ${n('no')}، لم يرد ${sent - d.rows.filter((r) => r.sent && r.reply).length}، بدون بريد ${d.rows.filter((r) => !r.email).length}`
      : 'أضف الأعضاء أولاً من «البيانات والأعضاء».';
    const button = (id, text, list, off) => {
      ($(id).querySelector('span') || $(id)).textContent = `${text} (${list.length})`;
      $(id).disabled = sendingNow || off || !d.configured || !list.length;
    };
    button('ivSend', 'إرسال الدعوات', g.invite);
    button('ivRemind', 'تذكير من لم يرد', g.remind);
    button('ivUpdate', 'إرسال الموعد الجديد', g.update);
    $('ivUpdate').hidden = !g.update.length;
    button('ivMinutesSend', 'إرسال المحضر المعتمد', g.minutes, !d.minutes_ready);
    $('ivMinutesSend').title = d.minutes_ready ? '' : 'يعمل بعد إصدار المحضر واعتماده';
    $('ivTest').disabled = !d.configured;
    if ($('ivRows').contains(document.activeElement) && $('ivRows').dataset.ids === d.rows.map((r) => r.id).join())
      return d.rows.forEach((r) => status($('iv' + r.id), r));
    $('ivRows').dataset.ids = d.rows.map((r) => r.id).join();
    $('ivRows').replaceChildren(
      ...(d.rows.length
        ? d.rows.map((r) => {
            const tr = el('tr'),
              mailCell = el('td'),
              box = el('input', 'form-control form-control-sm');
            tr.id = 'iv' + r.id;
            box.type = 'email';
            box.dir = 'ltr';
            box.value = typed.get(r.id) ?? r.email;
            box.placeholder = 'name@horus.edu.eg';
            box.setAttribute('aria-label', 'بريد ' + r.name);
            box.autocomplete = 'off';
            box.oninput = (e) => {
              e.stopPropagation();
              typed.set(r.id, box.value.trim());
              later();
            };
            mailCell.append(box);
            tr.append(el('td', '', r.name), mailCell, el('td', 'iv-sent'), el('td', 'iv-reply'));
            status(tr, r);
            return tr;
          })
        : [wide(el('span', 'hint', 'لا يوجد أعضاء بعد.'))]),
    );
  }
  function status(tr, r) {
    if (!tr) return;
    const s = tr.querySelector('.iv-sent'),
      a = tr.querySelector('.iv-reply');
    s.replaceChildren();
    a.replaceChildren();
    if (r.error) s.append(el('span', 'rg-tag bad', 'لم تصل'), el('div', 'hint', r.error));
    else if (r.stale) s.append(el('span', 'rg-tag wait', 'تغيّر الموعد بعد الإرسال'));
    else s.append(el('span', 'rg-tag' + (r.sent ? ' ok' : ''), r.sent ? `أُرسلت ${r.sent}` : 'لم تُرسل'));
    if (r.reminded) s.append(el('div', 'hint', `تذكير ${r.reminded}`));
    if (r.minutes) s.append(el('div', 'hint', `المحضر ${r.minutes}`));
    if (r.sent || r.reply)
      a.append(
        el(
          'span',
          'rg-tag ' + ({ yes: 'ok', no: 'bad' }[r.reply] || 'wait'),
          { yes: 'سيحضر', no: 'اعتذر' }[r.reply] || 'لم يرد',
        ),
      );
    if (r.note) a.append(el('div', 'hint', r.note));
  }

  async function send(kind, button, question) {
    if (sendingNow || !d) return;
    const done = Loading.start(button);
    let ok = 0,
      failed = 0;
    try {
      await E.saved();
      await save();
      if (typed.size) throw new Error('صحح عناوين البريد أولاً.');
      d = { ...d, ...(await load()) };
      const ids = groups()[kind].map((r) => r.id);
      if (!ids.length || !confirm(question(ids.length))) {
        draw();
        return done();
      }
      sendingNow = true;
      draw();
      for (let i = 0; i < ids.length; i += 5) {
        note(`جارٍ الإرسال: ${i} من ${ids.length}. لا تغلق الصفحة.`);
        const out = await E.api('invitations', { action: 'send', kind, members: ids.slice(i, i + 5) }, 'silent');
        ok += out.sent;
        failed += out.failed;
        d = { ...d, ...out };
      }
      note(`تم الإرسال: ${ok}.` + (failed ? ` لم يصل: ${failed}، والسبب أمام كل اسم.` : ''), failed);
    } catch (e) {
      note((ok ? `توقف الإرسال بعد ${ok}. ` : '') + e.message, true);
    }
    sendingNow = false;
    done();
    if (d) draw();
  }
  $('ivSend').onclick = () => send('invite', $('ivSend'), (n) => `إرسال الدعوات الآن؟ عدد المستلمين: ${n}`);
  $('ivUpdate').onclick = () =>
    send(
      'update',
      $('ivUpdate'),
      (n) => `إرسال البيانات الجديدة الآن؟ عدد المستلمين: ${n}. سيُطلب منهم تأكيد الحضور من جديد.`,
    );
  $('ivRemind').onclick = () => send('remind', $('ivRemind'), (n) => `إرسال تذكير لمن لم يرد؟ عدد المستلمين: ${n}`);
  $('ivMinutesSend').onclick = () =>
    send(
      'minutes',
      $('ivMinutesSend'),
      (n) =>
        `إرسال المحضر المعتمد الآن؟ عدد المستلمين: ${n}.` +
        (d.rows.some((r) => r.minutes) ? ' أُرسل لبعضهم من قبل وسيصلهم مرة أخرى.' : ''),
    );
  $('ivPreview').onclick = async () => {
    const done = Loading.start($('ivPreview'));
    try {
      await E.saved();
      await save();
      $('ivFrame').src = `/council/${C.data.id}/invitation.html?` + Date.now();
      $('ivDialog').showModal();
    } catch (e) {
      note(e.message, true);
    }
    done();
  };
  $('ivTest').onclick = async () => {
    const done = Loading.start($('ivTest'));
    try {
      await E.saved();
      await save();
      note(`أُرسلت التجربة إلى ${(await E.api('invitations/test', {}, 'silent')).to}. راجع البريد غير الهام أيضاً.`);
    } catch (e) {
      note(e.message, true);
    }
    done();
  };
  $('ivPaste').onclick = () =>
    E.askText(
      'لصق قائمة البريد',
      'كل سطر: الاسم ثم البريد. إن كتبت البريد وحده يُوزَّع بترتيب الأعضاء الذين ليس لهم بريد.',
      async (text) => {
        const left = [],
          free = d.rows.filter((r) => !(typed.get(r.id) ?? r.email));
        let n = 0;
        for (const line of text.split('\n').filter((l) => l.trim())) {
          const address = line.match(/[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/)?.[0],
            name = plain(line.replace(address || '', ''));
          const fits = name
            ? d.rows.filter((r) => {
                const a = plain(r.name).split(' '),
                  b = name.split(' '),
                  [s, l] = a.length < b.length ? [a, b] : [b, a];
                return s.length > 1 && s.every((w) => l.includes(w));
              })
            : [];
          const r = !address ? null : name ? (fits.length === 1 ? fits[0] : null) : free.shift();
          if (r) {
            typed.set(r.id, address);
            n++;
            if (free.includes(r)) free.splice(free.indexOf(r), 1);
          } else left.push(line.trim());
        }
        if (n) {
          dirty = true;
          await save();
          $('ivRows').dataset.ids = '';
          draw();
        }
        if (left.length) {
          $('pasteText').value = left.join('\n');
          throw new Error(`حُفظ ${n}. الأسطر الباقية لم أتعرف على صاحبها، فاكتب الاسم كما في القائمة أو أدخلها يدوياً.`);
        }
      },
    );
  window.councilInvites = { open };
  if (location.hash === '#invites') open();
})();
