// Preparing a council meeting: agenda, attachments, members and the minutes.
(() => {
  const C = window.COUNCIL,
    $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  let blocks = C.data.blocks,
    qr = C.data.qr;
  let topics = C.data.topics,
    members = C.data.members,
    signers = C.data.signers,
    pending = 0;

  const say = (text, bad) => {
    $('saveNote').textContent = text ? '· ' + text : '';
    $('saveNote').classList.toggle('err', !!bad);
  };
  // quiet: saving while typing only says so beside the title
  async function api(path, body, quiet) {
    const file = body instanceof FormData,
      done = quiet === 'silent' ? null : quiet ? say('جارٍ الحفظ…') : Loading.start();
    pending++;
    try {
      const r = await fetch(`/api/council/${C.data.id}/${path}`, {
        method: 'POST',
        body: file ? body : JSON.stringify(body),
        headers: file ? {} : { 'Content-Type': 'application/json' },
      });
      const out = await r.json().catch(() => ({}));
      if (!r.ok)
        throw new Error(
          out.error || (r.status === 413 ? 'الملف أكبر من المسموح.' : 'تعذر الحفظ. تحقق من الاتصال ثم حاول مرة أخرى.'),
        );
      return out;
    } finally {
      pending--;
      done?.();
    }
  }
  async function topicAction(body) {
    try {
      await ordering;
      const out = await api('topics', body);
      topics = out.topics;
      drawTopics();
      redraw();
      say('حُفظ');
      return out;
    } catch (e) {
      say(e.message, true);
      return null;
    }
  }

  // ── Tabs ──
  const tabs = [...document.querySelectorAll('[data-tab]')];
  function openTab(name) {
    if (!tabs.some((b) => b.dataset.tab === name)) name = 'topics';
    tabs.forEach((b) => {
      const on = b.dataset.tab === name;
      b.setAttribute('aria-selected', on);
      $('tab-' + b.dataset.tab).hidden = !on;
    });
    history.replaceState(null, '', '#' + name);
    if (name === 'minutes') drawMinutes();
    if (name === 'invites') window.councilInvites?.open();
  }
  tabs.forEach((b) => (b.onclick = () => openTab(b.dataset.tab)));

  // ── Agenda ──
  // The page shows the new order at once; the server gets the last one, however fast the clicks are
  let nextOrder = null,
    ordering = null;
  function reorder(order, moved) {
    if (!order || order.every((o, i) => o.id === topics[i].id && o.section === topics[i].section)) return;
    topics = order.map((o) => ({ ...topics.find((t) => t.id === o.id), section: o.section }));
    drawTopics();
    if (moved) document.querySelector(`.ag-topic[data-id="${moved}"]`)?.classList.add('moved');
    nextOrder = order;
    ordering ??= sendOrder().finally(() => (ordering = null));
  }
  async function sendOrder() {
    try {
      let out;
      while (nextOrder) {
        const order = nextOrder;
        nextOrder = null;
        out = await api('topics', { action: 'order', order }, true);
      }
      topics = out.topics; // with their new numbers
      drawTopics();
      say('حُفظ الترتيب');
    } catch (e) {
      nextOrder = null;
      say(e.message + ' لم يُحفظ الترتيب.', true);
    }
  }
  const move = (from, to, section) => {
    if (to >= 0 && to < topics.length) reorder(moveTopic(topics, from, to, section), topics[from].id);
  };
  sortable($('agenda'), {
    item: '.ag-topic',
    grip: '.grip',
    drop: (from, to, previous) => move(from, to, previous?.dataset.section),
  });
  function drawTopics() {
    const box = $('agenda'),
      // the arrow just pressed keeps the keyboard on the topic it moved
      held = box.contains(document.activeElement) ? document.activeElement.dataset.key : null;
    box.replaceChildren();
    $('sections').replaceChildren(
      ...[...new Set(topics.map((t) => t.section).filter(Boolean))].map((s) => new Option(s)),
    );
    if (!topics.length) {
      const e = el('div', 'rg-card rg-empty');
      e.append(el('i', 'bi bi-list-ol'), 'لا توجد موضوعات بعد. أضف الأول، أو استورد محضراً سابقاً بصيغة Word.');
      box.append(e);
      return;
    }
    let section = null;
    topics.forEach((t, i) => {
      if (t.section !== section) {
        section = t.section;
        const bar = el('div', 'ag-sec', ''),
          edit = el('button', '', 'تعديل الاسم');
        edit.type = 'button';
        bar.dataset.section = section;
        const side = el('span', 'ag-sec-tools');
        for (const [icon, label, step] of [
          ['bi-chevron-up', 'تقديم اللجنة كلها', -1],
          ['bi-chevron-down', 'تأخير اللجنة كلها', 1],
        ]) {
          const order = moveCommittee(topics, i, step);
          const b = el('button', 'bi ' + icon);
          b.type = 'button';
          b.title = label;
          b.setAttribute('aria-label', label);
          b.dataset.key = `sec${t.id}${step}`;
          b.disabled = !order;
          b.onclick = () => reorder(order);
          side.append(b);
        }
        side.append(edit);
        bar.append(el('span', '', section || 'بدون عنوان'), side);
        edit.onclick = () => {
          const n = prompt('اسم اللجنة أو الوحدة:', t.section);
          if (n !== null) topicAction({ action: 'section', old: t.section, new: n.trim() });
        };
        box.append(bar);
      }
      const row = el('div', 'ag-topic' + (t.skipped ? ' skipped' : '')),
        body = el('div'),
        tools = el('div', 'ag-tools');
      row.dataset.id = t.id;
      row.dataset.section = section;
      const grip = el('span', 'grip bi bi-grip-vertical');
      grip.title = 'اسحب لتغيير الترتيب';
      body.append(el('div', 'ti', t.title));
      if (t.decision) body.append(el('div', 'de', 'القرار: ' + t.decision));
      if (t.skipped) body.append(el('span', 'rg-tag wait', 'مؤجل'));
      if (t.files.length) {
        const f = el('div', 'fi');
        t.files.forEach((x) => {
          const a = el('a', '', '📎 ' + x.label);
          a.href = `/council/${C.data.id}/file/${x.id}`;
          a.target = '_blank';
          a.rel = 'noopener';
          f.append(a);
        });
        body.append(f);
      }
      const tool = (icon, label, fn) => {
        const b = el('button', 'bi ' + icon);
        b.type = 'button';
        b.title = label;
        b.setAttribute('aria-label', label);
        b.dataset.key = t.id + icon;
        b.onclick = fn;
        tools.append(b);
        return b;
      };
      tool('bi-chevron-up', 'تقديم', () => move(i, i - 1)).disabled = i === 0;
      tool('bi-chevron-down', 'تأخير', () => move(i, i + 1)).disabled = i === topics.length - 1;
      tool(t.skipped ? 'bi-arrow-counterclockwise' : 'bi-skip-forward', t.skipped ? 'إلغاء التأجيل' : 'تأجيل', () =>
        topicAction({ action: 'skip', id: t.id, skipped: !t.skipped }),
      );
      tool('bi-pencil', 'تعديل', () => editTopic(t));
      tool(
        'bi-trash',
        'حذف',
        () => confirm('حذف هذا الموضوع ومرفقاته المرفوعة نهائياً؟') && topicAction({ action: 'delete', id: t.id }),
      );
      row.append(grip, el('span', 'no', t.n ? `(${t.n})` : '—'), body, tools);
      box.append(row);
    });
    if (held) [...box.querySelectorAll('[data-key]')].find((b) => b.dataset.key === held)?.focus();
  }

  // ── One topic, with its attachments ──
  let editing = null,
    staged = [],
    saving = false;
  function drawAttached() {
    const rows = [
      ...(editing?.files || []).map((f) => [
        f.label,
        async () => {
          if (!confirm('إزالة هذا المرفق من الموضوع؟')) return;
          try {
            updateTopic((await api('files/' + f.id, { action: 'delete' })).topic);
          } catch (e) {
            $('tdError').textContent = e.message;
          }
        },
      ]),
      ...staged.map((s) => [
        s.label + ' (يُضاف عند الحفظ)',
        () => {
          staged = staged.filter((x) => x !== s);
          drawAttached();
          if (!$('docPicker').hidden) findDocuments();
        },
      ]),
    ];
    $('attached').replaceChildren(
      ...rows.map(([label, remove]) => {
        const r = el('div', 'at-row'),
          b = el('button', 'btn btn-sm btn-link text-danger p-0', 'إزالة');
        b.type = 'button';
        b.onclick = remove;
        r.append(el('span', '', '📎 ' + label), b);
        return r;
      }),
    );
  }
  function updateTopic(t) {
    topics = topics.map((x) => (x.id === t.id ? t : x));
    if (editing) editing = t;
    drawTopics();
    drawAttached();
  }
  function editTopic(t) {
    editing = t;
    staged = [];
    $('tdTitle').textContent = t ? `تعديل الموضوع ${t.n ? `(${t.n})` : ''}` : 'إضافة موضوع';
    $('tSection').value = t ? t.section : (topics.at(-1)?.section ?? 'الموضوعات العامة');
    $('tTitle').value = t?.title || '';
    $('tDecision').value = t?.decision || '';
    $('docSearchBox').value = '';
    $('docPeriod').value = 'month';
    $('docPicker').hidden = true;
    $('tdError').textContent = '';
    $('tdDelete').hidden = !t;
    $('tPlaceBox').hidden = !t || topics.length < 2;
    $('tPlace').replaceChildren(
      ...topics.map((x, i) => {
        const name = x.title.split('\n')[0].slice(0, 70);
        return new Option(x.id === t?.id ? `${i + 1} (مكانه الحالي)` : `${i + 1}: مكان «${name}»`, i);
      }),
    );
    $('tPlace').value = topics.findIndex((x) => x.id === t?.id);
    drawAttached();
    $('topicDialog').showModal();
    $('tTitle').focus();
  }
  $('addTopic').onclick = $('mnTopic').onclick = () => editTopic(null);
  $('tdDelete').onclick = async () => {
    if (!confirm('حذف هذا الموضوع ومرفقاته المرفوعة نهائياً؟')) return;
    if (await topicAction({ action: 'delete', id: editing.id })) $('topicDialog').close();
    else $('tdError').textContent = 'تعذر الحذف. حاول مرة أخرى.';
  };
  // Topics put off by the previous council
  if (C.data.postponed) {
    $('carry').hidden = false;
    $('carry').firstElementChild.textContent = `أجّل المجلس السابق موضوعات لم تُدرج هنا بعد، وعددها ${C.data.postponed}.`;
    $('carry').lastElementChild.onclick = async () => {
      if (await topicAction({ action: 'carry' })) $('carry').hidden = true;
    };
  }
  $('tdCancel').onclick = () => $('topicDialog').close();
  $('topicDialog').addEventListener('cancel', (e) => {
    if (saving) e.preventDefault();
  });
  $('topicForm').onsubmit = async (e) => {
    e.preventDefault();
    if (saving) return;
    saving = true;
    $('tdSave').disabled = true;
    const done = Loading.start($('tdSave'));
    $('tdError').textContent = '';
    try {
      await ordering;
      const was = editing && topics.findIndex((t) => t.id === editing.id),
        committee = editing?.section;
      const out = await api('topics', {
        action: editing ? 'edit' : 'add',
        id: editing?.id,
        title: $('tTitle').value,
        decision: $('tDecision').value,
        section: $('tSection').value,
      });
      topics = out.topics;
      editing = topics.find((t) => t.id === (editing?.id || out.id));
      drawTopics();
      while (staged.length) {
        // one by one: a refused file leaves the others saved
        const s = staged[0],
          form = new FormData();
        form.set('topic', editing.id);
        if (s.document) form.set('document', s.document);
        else form.set('file', s.file);
        const done = await api('files', form);
        staged.shift();
        updateTopic(done.topic);
        if (done.warning) say(done.warning, true);
      }
      const place = Number($('tPlace').value);
      if (was !== null && place !== was) {
        // a committee typed now is kept; otherwise the topic joins the one it moves into
        move(was, place, editing.section === committee ? undefined : editing.section);
        await ordering;
      }
      $('topicDialog').close();
      redraw();
      say('حُفظ');
    } catch (err) {
      $('tdError').textContent = err.message;
      drawAttached();
    }
    saving = false;
    $('tdSave').disabled = false;
    done();
  };
  $('attachFile').onchange = (e) => {
    $('tdError').textContent = '';
    for (const f of e.target.files) {
      if (f.size > C.maxFile)
        $('tdError').textContent = `«${f.name}» أكبر من ${Math.floor(C.maxFile / 1e6)} ميجابايت. صغّر الملف ثم ارفعه.`;
      else staged.push({ file: f, label: f.name });
    }
    e.target.value = '';
    drawAttached();
  };
  let timer,
    asked = 0;
  async function findDocuments() {
    const mine = ++asked,
      box = $('found');
    if ($('docPicker').hidden) {
      $('docPicker').hidden = false;
      box.replaceChildren(Loading.note('جارٍ البحث…'));
    }
    const done = Loading.start(null);
    try {
      await saveDetails.now(); // the list follows the meeting's date
      const r = await fetch(
        `/api/council/${C.data.id}/documents?` +
          new URLSearchParams({ q: $('docSearchBox').value, period: $('docPeriod').value, sort: $('docSort').value }),
      );
      if (!r.ok) throw new Error();
      const d = await r.json();
      if (mine !== asked) return;
      $('docPeriod').replaceChildren(...d.periods.map((p) => new Option(p.label, p.key, false, p.key === d.period)));
      const rows = d.documents.map((x) => {
        const b = el('button'),
          on = () => staged.some((s) => s.document === x.id),
          mark = () => {
            b.classList.toggle('on', on());
            b.setAttribute('aria-pressed', on());
          };
        b.type = 'button';
        b.append(el('span', 'rg-code', x.code), el('span', 't', x.title), el('time', '', x.day));
        mark();
        b.onclick = () => {
          staged = on() ? staged.filter((s) => s.document !== x.id) : [...staged, { document: x.id, label: x.title }];
          mark();
          drawAttached();
        };
        return b;
      });
      if (!rows.length)
        rows.push(
          el(
            'p',
            'hint p-2 m-0',
            $('docSearchBox').value
              ? 'لا توجد مستندات مطابقة في هذه الفترة.'
              : 'لا توجد مستندات في هذه الفترة. اختر فترة أخرى من القائمة.',
          ),
        );
      if (d.total > d.documents.length)
        rows.push(
          el('p', 'hint p-2 m-0', `تظهر ${d.documents.length} من ${d.total}. اكتب كلمة في البحث لتضييق القائمة.`),
        );
      box.replaceChildren(...rows);
    } catch {
      if (mine === asked) box.replaceChildren(el('p', 'hint p-2 m-0', 'تعذر تحميل المستندات. حاول مرة أخرى.'));
    } finally {
      done();
    }
  }
  $('docSearchBox').onfocus = $('docSearchBox').onclick = () => {
    if ($('docPicker').hidden) findDocuments();
  };
  $('docSearchBox').oninput = () => {
    clearTimeout(timer);
    timer = setTimeout(findDocuments, 250);
  };
  $('docPeriod').onchange = $('docSort').onchange = findDocuments;
  $('docSearchBox').onkeydown = (e) => {
    if (e.key === 'Enter') e.preventDefault();
  };

  // ── Paste and import ──
  let onPaste;
  function askText(title, hint, fn) {
    $('pdTitle').textContent = title;
    $('pdHint').textContent = hint;
    $('pasteText').value = '';
    $('pdError').textContent = '';
    onPaste = fn;
    $('pasteDialog').showModal();
  }
  $('pasteForm').onsubmit = async (e) => {
    e.preventDefault();
    try {
      await onPaste($('pasteText').value);
      $('pasteDialog').close();
      say('حُفظ');
    } catch (err) {
      $('pdError').textContent = err.message;
    }
  };
  $('pasteTopics').onclick = () =>
    askText(
      'لصق عدة موضوعات',
      'كل سطر موضوع. ابدأ السطر بعلامة # لاسم اللجنة، واكتب القرار بعد => إن وجد.',
      async (text) => {
        topics = (await api('topics', { action: 'lines', text })).topics;
        drawTopics();
      },
    );
  $('importFile').onchange = async (e) => {
    const f = e.target.files[0];
    e.target.value = '';
    if (!f) return;
    if (f.size > C.maxFile) return say('الملف أكبر من المسموح.', true);
    if (topics.length && !confirm('ستُضاف موضوعات الملف بعد الموضوعات الحالية. متابعة؟')) return;
    const form = new FormData();
    form.set('file', f);
    say('جارٍ قراءة الملف…');
    try {
      const out = await api('import', form);
      topics = out.topics;
      members = out.members;
      drawTopics();
      drawMembers();
      say(`أُضيف ${out.added} موضوعاً${out.people ? ` و${out.people} عضواً` : ''}. راجعها قبل العرض.`);
    } catch (err) {
      say(err.message, true);
    }
  };

  // ── Details, members, signatures: saved a moment after typing stops ──
  const later = (fn) => {
    let t;
    const run = () => {
      clearTimeout(t);
      t = null;
      return fn();
    };
    const f = () => {
      clearTimeout(t);
      t = setTimeout(run, 700);
    };
    f.now = () => (t ? run() : null);
    f.waiting = () => !!t;
    return f;
  };
  const form = $('details').elements;
  for (const k of ['council_name', 'number', 'academic_year', 'date', 'time', 'opening', 'dean', 'chair'])
    form[k].value = C.data[k];
  form.opening.placeholder = C.autoOpening;
  $('withSkipped').checked = C.data.with_skipped;
  $('showVotes').checked = C.data.show_votes;
  $('showMembers').checked = C.data.show_members;
  $('showFiles').checked = C.data.show_files;
  const saveDetails = later(async () => {
    const body = {
      signers,
      blocks,
      qr,
      with_skipped: $('withSkipped').checked,
      show_votes: $('showVotes').checked,
      show_members: $('showMembers').checked,
      show_files: $('showFiles').checked,
    };
    for (const k of ['council_name', 'number', 'academic_year', 'date', 'time', 'opening', 'dean', 'chair'])
      body[k] = form[k].value;
    try {
      const out = await api('details', body, true);
      form.opening.placeholder = out.auto_opening;
      topics = out.topics;
      drawTopics();
      $('presentBtn').hidden = !out.can_present;
      $('overNote').hidden = out.can_present || C.data.status !== 'draft';
      $('headNo').textContent = body.number;
      say('حُفظ');
    } catch (e) {
      say(e.message, true);
    }
  });
  $('details').oninput = saveDetails;
  $('details').onsubmit = (e) => e.preventDefault();
  let again = false,
    sending = false;
  const saveMembers = later(async () => {
    if (sending) {
      again = true;
      return;
    } // new rows get their ids from the first answer
    sending = true;
    const sent = members.slice();
    try {
      const out = await api('members', { members: sent }, true),
        kept = sent.filter((p) => p.name.trim());
      out.members.forEach((p, i) => {
        kept[i].id = p.id;
      });
      say('حُفظ');
    } catch (e) {
      say(e.message, true);
    }
    sending = false;
    if (again) {
      again = false;
      saveMembers();
    }
  });
  function drawMembers() {
    $('members').replaceChildren(
      ...members.map((p, i) => {
        const row = el('div', 'mb-row'),
          name = el('input', 'form-control'),
          role = el('input', 'form-control'),
          vote = el('label'),
          box = el('input'),
          del = el('button', 'btn btn-sm btn-outline-danger bi bi-x-lg');
        name.value = p.name;
        name.placeholder = 'الاسم';
        name.setAttribute('aria-label', 'اسم العضو');
        name.oninput = () => {
          p.name = name.value;
          saveMembers();
        };
        role.value = p.role;
        role.setAttribute('aria-label', 'الصفة');
        role.oninput = () => {
          p.role = role.value;
          saveMembers();
        };
        box.type = 'checkbox';
        box.checked = p.can_vote;
        box.onchange = () => {
          p.can_vote = box.checked;
          saveMembers();
        };
        vote.append(box, ' له صوت');
        del.type = 'button';
        del.setAttribute('aria-label', 'حذف العضو');
        del.onclick = () => {
          members.splice(i, 1);
          drawMembers();
          saveMembers();
        };
        row.append(el('span', '', i + 1), name, role, vote, del);
        return row;
      }),
    );
  }
  const addMember = (name) => members.push({ id: null, name, role: 'عضواً', can_vote: true, attendance: '' });
  $('addMember').onclick = () => {
    addMember('');
    drawMembers();
    $('members').lastElementChild.querySelector('input').focus();
  };
  $('pasteMembers').onclick = () =>
    askText('لصق قائمة أسماء', 'كل سطر اسم.', async (text) => {
      text
        .split('\n')
        .map((l) => l.replace(/^\s*\d+\s*[-.)]?\s*/, '').trim())
        .filter(Boolean)
        .forEach(addMember);
      drawMembers();
      saveMembers();
    });
  function drawSigners() {
    $('signers').replaceChildren(
      ...signers.map((s, i) => {
        const card = el('div', 'sg-card'),
          head = el('div', 'sg-card-head'),
          name = el('input', 'form-control form-control-sm'),
          del = el('button', 'btn btn-sm btn-outline-danger bi bi-x-lg');
        head.append(`التوقيع ${i + 1}`, del);
        name.value = s.name;
        name.placeholder = 'الاسم';
        name.setAttribute('aria-label', 'الاسم');
        name.oninput = () => {
          s.name = name.value;
          if (s.place) s.place[2] = 0; // measured again on the page
          saveDetails();
        };
        del.type = 'button';
        del.setAttribute('aria-label', 'حذف التوقيع');
        del.onclick = () => {
          signers.splice(i, 1);
          drawSigners();
          saveDetails();
        };
        const titles = Signatures.titles(s.title, (text) => {
          s.title = text;
          if (s.place) s.place[2] = 0;
          saveDetails();
        });
        card.append(head, titles, name);
        return card;
      }),
    );
    $('addSignerRow').disabled = signers.length >= 5;
    $('resetPlaces').hidden = !signers.some((s) => s.place);
  }
  $('resetPlaces').onclick = () => {
    signers.forEach((s) => delete s.place);
    drawSigners();
    saveDetails();
  };
  $('addSignerRow').onclick = () => {
    signers.push({ title: '', name: '' });
    drawSigners();
  };

  // ── Minutes ──
  const redraw = () => $('tab-minutes').hidden || drawMinutes();

  // An added paragraph, or the opening one
  let block = null; // its number, null for a new one, 'opening'
  function editBlock(which) {
    block = which;
    const opening = which === 'opening',
      b = blocks[which] || { place: 'after', title: '', text: '' };
    $('bkHead').textContent = opening ? 'فقرة الافتتاح' : which === null ? 'فقرة إضافية' : 'تعديل الفقرة';
    $('bkMore').hidden = opening;
    $('bkDelete').hidden = opening || which === null;
    $('bkTitle').value = b.title;
    $('bkPlace').value = b.place;
    $('bkText').value = opening ? form.opening.value || C.autoOpening : b.text;
    $('bkHint').textContent = opening
      ? 'امسح النص كله لتُكتب الفقرة من بيانات الاجتماع.'
      : 'مثل: ما يستجد من أعمال، أو ختام الجلسة. كل سطر فقرة.';
    $('blockDialog').showModal();
    $('bkText').focus();
  }
  $('mnBlock').onclick = () => (blocks.length < 12 ? editBlock(null) : say('أقصى عدد 12 فقرة إضافية.', true));
  $('bkDelete').onclick = () => {
    if (!confirm('حذف هذه الفقرة؟')) return;
    blocks.splice(block, 1);
    $('blockDialog').close();
    saveDetails();
    drawMinutes();
  };
  $('blockForm').onsubmit = (e) => {
    e.preventDefault();
    const text = $('bkText').value.trim(),
      title = $('bkTitle').value.trim();
    if (block === 'opening') form.opening.value = text === form.opening.placeholder.trim() ? '' : text;
    else if (title || text) {
      const b = { place: $('bkPlace').value, title, text };
      if (block === null) blocks.push(b);
      else blocks[block] = b;
    } else if (block !== null) return $('bkDelete').click();
    $('blockDialog').close();
    saveDetails();
    drawMinutes();
  };

  // A click on a part of the page opens what it was written from
  function editSpots(root) {
    const seen = new Set();
    root.querySelectorAll('[id^="_edit_"]').forEach((mark) => {
      const [, kind, id] = /^_edit_([a-z]+)_?(\d*)$/.exec(mark.id) || [];
      const part = mark.closest('td') || mark.closest('p'),
        page = part?.closest('section.docx');
      const t = topics.find((x) => x.id === Number(id));
      if (!page || seen.has(part) || ((kind === 'title' || kind === 'decision') && !t)) return;
      seen.add(part);
      const zoom = page.getBoundingClientRect().width / page.offsetWidth || 1,
        a = page.getBoundingClientRect(),
        r = part.getBoundingClientRect();
      const spot = el('button', 'edit-spot');
      spot.type = 'button';
      spot.setAttribute(
        'aria-label',
        { title: 'تعديل الموضوع', decision: 'تعديل القرار', opening: 'تعديل فقرة الافتتاح' }[kind] || 'تعديل الفقرة',
      );
      Object.assign(spot.style, {
        left: `${(r.left - a.left) / zoom}px`,
        top: `${(r.top - a.top) / zoom}px`,
        width: `${r.width / zoom}px`,
        height: `${r.height / zoom}px`,
      });
      spot.onclick = () => {
        if (kind === 'opening') return editBlock('opening');
        if (kind === 'block') return editBlock(Number(id));
        editTopic(t);
        if (kind === 'decision') $('tDecision').focus();
      };
      page.append(spot);
    });
  }

  // The QR code of the minutes
  function drawQr() {
    $('qrOn').checked = qr.on;
    $('qrSizeBox').hidden = !qr.on;
    $('qrSize').value = qr.box?.[3] || qr.size || 59.5;
    $('qrBack').hidden = !qr.on || !(qr.box || qr.size || qr.place);
  }
  const qrChanged = () => {
    drawQr();
    saveDetails();
    drawMinutes();
  };
  $('qrOn').onchange = () => {
    qr.on = $('qrOn').checked;
    qrChanged();
  };
  $('qrSize').onchange = () => {
    const side = Number($('qrSize').value);
    if (qr.box) qr.box[3] = side;
    else qr.size = side;
    qrChanged();
  };
  $('qrBack').onclick = () => {
    qr = { on: true };
    qrChanged();
  };
  drawQr();
  $('ownForm')?.addEventListener('change', async (e) => {
    const f = e.target.files[0];
    if (!f) return;
    if (f.size > C.maxFile) return say('الملف أكبر من المسموح.', true);
    if (!confirm(`سيصبح «${f.name}» هو المحضر الصادر بالرقم نفسه. متابعة؟`)) return (e.target.value = '');
    await saveDetails.now();
    Loading.leave?.();
    $('ownForm').submit();
  });

  let drawing = 0;
  async function drawMinutes() {
    const mine = ++drawing;
    $('pagesNote').replaceChildren(Loading.note('جارٍ تجهيز المعاينة…'));
    $('pages').classList.add('is-updating');
    try {
      await ordering;
      await saveDetails.now();
      await saveMembers.now();
      const r = await fetch(C.minutes + '?mark=1', { cache: 'no-store' });
      if (!r.ok) throw new Error(r.status);
      const box = el('div');
      await renderDocxPages(await r.blob(), box);
      if (mine !== drawing) return;
      $('pages').replaceChildren(...box.childNodes);
      $('pages').style.zoom = Math.min(1, ($('pages').parentElement.clientWidth - 28) / 794);
      editSpots($('pages'));
      Signatures.drag($('pages'), (places) => {
        if (places.qr_box) qr = { ...qr, box: places.qr_box };
        if (places.qr) qr.place = places.qr;
        drawQr();
        const filled = signers.filter((s) => s.title.trim() || s.name.trim());
        filled.forEach((s, i) => {
          if (places[i]) s.place = places[i];
        });
        drawSigners();
        saveDetails();
        drawMinutes();
      });
      $('pagesNote').textContent = '';
    } catch (e) {
      console.warn('[minutes]', e);
      if (mine === drawing) $('pagesNote').textContent = 'تعذر عرض المعاينة. يمكنك تحميل ملف Word.';
    }
    if (mine === drawing) $('pages').classList.remove('is-updating');
  }
  for (const id of ['withSkipped', 'showVotes', 'showMembers', 'showFiles'])
    $(id).onchange = () => {
      saveDetails();
      drawMinutes();
    };
  $('wordMinutes').onclick = async (e) => {
    e.preventDefault();
    const done = Loading.start($('wordMinutes'));
    try {
      await saveDetails.now();
      await saveMembers.now();
      const r = await fetch(C.minutes, { cache: 'no-store' });
      if (!r.ok) throw new Error(r.status);
      const a = el('a');
      a.href = URL.createObjectURL(await r.blob());
      a.download = `محضر المجلس رقم ${form.number.value}.docx`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 60000);
    } catch {
      say('تعذر تجهيز ملف Word. حاول مرة أخرى.', true);
    }
    done();
  };
  $('printMinutes').onclick = () => printDocxPages($('pages'), `محضر المجلس رقم ${form.number.value}`);
  $('issueForm').onsubmit = async (e) => {
    e.preventDefault();
    e.submitter.disabled = true;
    Loading.leave(e.submitter);
    await ordering;
    await saveDetails.now();
    await saveMembers.now();
    HTMLFormElement.prototype.submit.call(e.target);
  };
  addEventListener('beforeunload', (e) => {
    if (pending || saveDetails.waiting() || saveMembers.waiting()) e.preventDefault();
  });

  // For council_invites.js: what was typed in the other tabs is saved before a message is written
  window.councilEdit = {
    api,
    askText,
    saved: async () => {
      await ordering;
      await saveDetails.now();
      while (sending || saveMembers.waiting()) {
        await saveMembers.now();
        await new Promise((ok) => setTimeout(ok, 60));
      }
    },
  };
  drawTopics();
  drawMembers();
  drawSigners();
  openTab(location.hash.slice(1) || (C.data.members.length || topics.length ? 'topics' : 'details'));
})();
