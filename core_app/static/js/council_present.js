// The presenter's console.
(() => {
  const C = window.COUNCIL,
    $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const button = (text, cls, fn) => {
    const b = el('button', 'btn ' + cls, text);
    b.type = 'button';
    b.onclick = fn;
    return b;
  };
  let d = C.data,
    busy = false,
    edited = false,
    shownTopic,
    turn = 0,
    clockTopic = null,
    clockFrom = Date.now();
  $('stage').style.height = '100%';
  const stage = new RoomView($('stage'), { screen: true, fileUrl: (id) => `/council/${C.id}/file/${id}`, lib: C.lib });
  const channel = 'BroadcastChannel' in window ? new BroadcastChannel('council-' + C.id) : null;

  async function api(path, body) {
    const r = await fetch(
      `/api/council/${C.id}/${path}`,
      body
        ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
        : { cache: 'no-store' },
    );
    const out = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(out.error || 'تعذر الحفظ. حدّث الصفحة وحاول مرة أخرى.');
    return out;
  }
  const say = (text, bad) => {
    $('saveNote').textContent = text;
    $('saveNote').classList.toggle('err', !!bad);
  };
  async function act(action, more = {}) {
    if (busy) return false;
    busy = true;
    turn++;
    const done = Loading.start();
    try {
      const out = await api('live', { action, ...more });
      d = out;
      if (out.address) C.address = out.address;
      say('');
      draw();
      channel?.postMessage('changed');
      return true;
    } catch (e) {
      say(e.message, true);
      return false;
    } finally {
      busy = false;
      done();
    }
  }
  const live = () => d.room.status === 'live';
  const current = () => d.topics.find((t) => t.id === d.room.topic?.id);

  async function go(step) {
    if (!live()) return;
    if (!(await keepDecision())) return;
    const at = d.topics.findIndex((t) => t.id === d.room.topic?.id);
    let i = d.room.end ? d.topics.length : at;
    if (i === -1 && step < 0) return;
    do i += step;
    while (d.topics[i]?.skipped);
    act('show', { topic: i < 0 ? null : i >= d.topics.length ? 'end' : d.topics[i].id });
  }
  // Text typed in the decision box is never lost by moving on
  async function keepDecision() {
    const t = current();
    return (
      !t ||
      !edited ||
      ((edited = false),
      (await act('decide', { topic: t.id, outcome: t.outcome, decision: $('decision').value })) ||
        ((edited = true), false))
    );
  }
  async function reorder(from, to, joined) {
    if (to < 0 || to >= d.topics.length || (from === to && joined === d.topics[from].section)) return;
    const done = Loading.start();
    try {
      await api('topics', { action: 'order', order: moveTopic(d.topics, from, to, joined) });
      d = await api('live');
      draw();
      channel?.postMessage('changed');
    } catch (e) {
      say(e.message, true);
    } finally {
      done();
    }
  }

  function draw() {
    const t = current(),
      on = live();
    stage.render(d.room);
    $('start').hidden = on;
    $('finish').hidden = !on;
    $('start').lastChild.textContent = d.room.status === 'closed' ? ' استئناف الجلسة' : ' بدء الجلسة';
    $('previous').disabled = !on || (!t && !d.room.end);
    $('next').disabled = !on || d.room.end;
    $('skip').disabled = !t;
    $('next').firstChild.textContent = !on ? 'ابدأ الجلسة أولاً ' : t || d.room.end ? 'التالي ' : 'عرض أول موضوع ';
    const list = $('agenda'),
      scroll = list.scrollTop;
    list.replaceChildren();
    let section = null;
    d.topics.forEach((x, i) => {
      if (x.section !== section) {
        section = x.section;
        if (section) list.append(Object.assign(el('li', 'sec', section), { committee: section }));
      }
      const li = el('li', 'pc-item' + (x.id === t?.id ? ' on' : '') + (x.skipped ? ' skipped' : ''));
      li.committee = x.section;
      const grip = el('span', 'grip bi bi-grip-vertical');
      grip.title = 'اسحب لتغيير الترتيب';
      li.append(grip);
      const b = el('button', 't', `${x.n ? `(${x.n}) ` : ''}${x.title}`);
      b.type = 'button';
      b.title = x.title;
      b.disabled = !on;
      b.onclick = async () => {
        if (await keepDecision()) act('show', { topic: x.id });
      };
      const tools = el('div', 'tools');
      const tool = (icon, label, fn) => {
        const q = el('button', 'bi ' + icon);
        q.type = 'button';
        q.title = label;
        q.setAttribute('aria-label', label);
        q.onclick = fn;
        tools.append(q);
      };
      tool('bi-chevron-up', 'تقديم', () => reorder(i, i - 1));
      tool('bi-chevron-down', 'تأخير', () => reorder(i, i + 1));
      const mark = { accepted: '✓', rejected: '✕', deferred: '⏸' }[x.outcome] || (x.decision ? '•' : '');
      if (x.files.length) li.append(el('i', 'bi bi-paperclip mt-2'));
      li.append(b);
      if (mark) li.append(el('span', 'mt-1', mark));
      li.append(tools);
      list.append(li);
    });
    list.scrollTop = scroll;
    if (shownTopic !== t?.id) {
      list.querySelector('.on')?.scrollIntoView({ block: 'nearest' });
      edited = false;
    }

    $('controls').hidden = !t;
    if (t) {
      if (shownTopic !== t.id || (!edited && document.activeElement !== $('decision')))
        $('decision').value = t.decision;
      $('fileCard').hidden = !t.files.length;
      const f = $('fileButtons');
      f.replaceChildren(
        ...t.files.map((x) =>
          button(x.label, d.room.file === x.id ? 'btn-navy' : 'btn-light border', () =>
            act('file', { file: d.room.file === x.id ? null : x.id }),
          ),
        ),
      );
      if (d.room.file)
        f.append(
          button('إخفاء المرفق', 'btn-outline-danger', () => act('file', { file: null })),
          button('الصفحة السابقة', 'btn-light border', () => act('page', { page: (d.room.page || 1) - 1 })),
          el('span', 'hint', 'صفحة ' + (d.room.page || 1)),
          button('الصفحة التالية', 'btn-light border', () => act('page', { page: (d.room.page || 1) + 1 })),
        );
      const v = $('voteBox'),
        total = d.members.filter((p) => p.can_vote).length,
        n = Object.values(t.votes).reduce((a, b) => a + b, 0);
      v.replaceChildren();
      if (t.voting !== 'open')
        v.append(button(n ? 'إعادة فتح التصويت' : 'فتح التصويت', 'btn-navy', () => act('vote_open', { topic: t.id })));
      else v.append(button('إغلاق التصويت وإعلان النتيجة', 'btn-danger', () => act('vote_close', { topic: t.id })));
      v.append(el('span', '', `صوّت ${n} من ${total}`));
      if (n)
        v.append(
          el('span', 'rg-tag ok', `موافق ${t.votes.yes}`),
          el('span', 'rg-tag bad', `غير موافق ${t.votes.no}`),
          el('span', 'rg-tag', `ممتنع ${t.votes.abstain}`),
          button(
            'مسح الأصوات',
            'btn-sm btn-outline-secondary',
            () => confirm('مسح كل الأصوات على هذا الموضوع؟') && act('vote_reset', { topic: t.id }),
          ),
        );
      document.querySelectorAll('[data-outcome]').forEach((b) => {
        if (b.dataset.outcome) b.setAttribute('aria-pressed', t.outcome === b.dataset.outcome);
        b.classList.toggle('active', !!b.dataset.outcome && t.outcome === b.dataset.outcome);
      });
    }
    shownTopic = t?.id;

    const here = d.members.filter((p) => p.attendance === 'present').length;
    $('count').textContent = d.members.length ? `(حضر ${here} من ${d.members.length})` : '';
    $('majority').hidden = !d.members.length;
    $('majority').className = 'rg-tag ' + (here > d.members.length / 2 ? 'ok' : 'wait');
    $('majority').textContent = here > d.members.length / 2 ? 'حضر أكثر من نصف الأعضاء' : 'لم يحضر أكثر من النصف بعد';
    if (clockTopic !== (on ? t?.id : null)) {
      clockTopic = on ? t?.id : null;
      clockFrom = Date.now();
    }
    tickClock();
    if (!$('people').contains(document.activeElement))
      $('people').replaceChildren(
        ...d.members.map((p) => {
          const li = el('li'),
            name = el('span'),
            s = el('select');
          name.append(
            el('i', 'dot' + (p.here ? ' on' : p.online ? ' away' : '')),
            p.name + (t?.voting === 'open' && p.voted ? ' ✓' : ''),
          );
          name.title = p.here ? 'متصل الآن' : p.online ? 'أغلق الصفحة، ويمكنه العودة وحده' : 'لم ينضم بعد';
          [
            ['', '—'],
            ['present', 'حاضر'],
            ['absent', 'غائب'],
            ['excused', 'معتذر'],
          ].forEach(([k, x]) => s.append(new Option(x, k)));
          s.value = p.attendance;
          s.setAttribute('aria-label', 'حضور ' + p.name);
          s.onchange = () => {
            s.blur();
            act('attendance', { member: p.id, value: s.value });
          };
          li.append(name);
          if (p.online) {
            const r = button(
              'تحرير',
              'btn-sm btn-link p-0',
              () =>
                confirm('إلغاء تسجيل هذا الاسم من جهازه؟ لا تحتاج إلى ذلك ليعود العضو، فهو يعود وحده.') &&
                act('release', { member: p.id }),
            );
            r.style.fontSize = '12px';
            li.append(r);
          }
          li.append(s);
          return li;
        }),
      );
    if (!d.members.length) $('people').replaceChildren(el('li', 'hint', 'أضف الأعضاء من صفحة التحضير.'));
  }

  function tickClock() {
    const s = Math.floor((Date.now() - clockFrom) / 1000);
    $('clock').textContent = clockTopic ? `وقت الموضوع ${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` : '';
  }
  setInterval(tickClock, 1000);

  const phrase = (text) =>
    button(text, 'btn-sm btn-light border', () => {
      $('decision').value = text;
      edited = true;
      $('decision').focus();
    });
  $('phrases').append(
    ...['وافق المجلس.', 'أُحيط المجلس علماً.', 'يوصي المجلس بـ', 'تأجيل الموضوع إلى الاجتماع القادم.'].map(phrase),
  );
  $('decision').oninput = () => {
    edited = true;
  };
  document.querySelectorAll('[data-outcome]').forEach(
    (b) =>
      (b.onclick = async () => {
        const t = current();
        if (!t) return;
        const standard = {
            accepted: 'وافق المجلس.',
            rejected: 'لم يوافق المجلس.',
            deferred: 'تأجيل الموضوع إلى الاجتماع القادم.',
          },
          box = $('decision');
        const outcome = b.dataset.outcome || t.outcome;
        // An empty box, or the standard sentence of another outcome, follows the button
        if (b.dataset.outcome && (!box.value.trim() || Object.values(standard).includes(box.value.trim())))
          box.value = standard[outcome];
        if (await act('decide', { topic: t.id, outcome, decision: box.value })) {
          edited = false;
          say('حُفظ القرار');
        }
      }),
  );
  sortable($('agenda'), {
    item: '.pc-item',
    grip: '.grip',
    drop: (from, to, previous) => reorder(from, to, previous?.committee ?? d.topics[from].section),
  });
  $('next').onclick = () => go(1);
  $('previous').onclick = () => go(-1);
  $('skip').onclick = async () => {
    const t = current();
    if (t && (await keepDecision()) && (await act('skip', { topic: t.id, skipped: true }))) go(1);
  };
  $('start').onclick = () => act('start');
  $('finish').onclick = async () => {
    if (confirm('إنهاء الجلسة؟ سيتوقف العرض والتصويت عند الأعضاء، ويمكنك استئنافها اليوم فقط.') && (await keepDecision()))
      (await act('finish')) && (location.href = `/council/${C.id}#minutes`);
  };
  $('openScreen').onclick = () => window.open(C.screen, 'council-screen-' + C.id);
  $('copyLink').onclick = async () => {
    try {
      await navigator.clipboard.writeText(C.address);
      say('نُسخ الرابط');
    } catch {
      prompt('رابط الأعضاء:', C.address);
    }
  };
  $('newLink').onclick = async () => {
    if (
      confirm('سيتوقف الرابط الحالي عند الجميع، ويحتاج الأعضاء إلى مسح الرمز الجديد. متابعة؟') &&
      (await act('new_link'))
    ) {
      $('qr').src = C.qr + '?' + Date.now();
      say('تغيّر الرابط. أعد فتح شاشة العرض.');
    }
  };
  document.addEventListener('keydown', (e) => {
    if (e.target.closest('input, textarea, select, button, a') || e.ctrlKey || e.metaKey) return;
    if (['ArrowLeft', 'PageDown'].includes(e.key)) {
      e.preventDefault();
      go(1);
    }
    if (['ArrowRight', 'PageUp'].includes(e.key)) {
      e.preventDefault();
      go(-1);
    }
  });
  if (channel)
    channel.onmessage = (e) => {
      if (e.data === 'next') go(1);
      if (e.data === 'previous') go(-1);
    };
  setInterval(async () => {
    if (busy || document.hidden || !live()) return;
    const mine = turn;
    try {
      const fresh = await api('live');
      if (!busy && mine === turn) {
        d = fresh;
        draw();
      }
    } catch {
      /* the next round tries again */
    }
  }, 2000);
  addEventListener('beforeunload', (e) => {
    if (edited) e.preventDefault();
  });
  draw();
})();
