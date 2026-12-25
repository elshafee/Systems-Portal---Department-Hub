// Behaviour of the Word-style letter editor (templates/_editor.html).
// Everything it writes is understood by services/word_editor.py, so it reaches the Word file.
(function () {
  const $ = (id) => document.getElementById(id);
  const editor = $('richBodyEditor'),
    hidden = $('full_body_hidden'),
    box = $('letterEditor');
  if (!editor || !box) return;
  const BLOCKS = 'p,div,h1,h2,h3,h4,h5,h6,li';
  let saved = null;

  const focusQuietly = () => {
    if (document.activeElement !== editor) editor.focus({ preventScroll: true });
  };
  function saveCurrentSelection() {
    const sel = getSelection();
    if (sel.rangeCount && editor.contains(sel.getRangeAt(0).commonAncestorContainer))
      saved = sel.getRangeAt(0).cloneRange();
  }
  function restoreSavedSelection() {
    if (!saved || !editor.contains(saved.commonAncestorContainer)) return;
    const sel = getSelection();
    sel.removeAllRanges();
    sel.addRange(saved);
  }
  function syncEditorToHidden() {
    let html = editor.innerHTML.trim();
    if (html && !/^<(p|div|h\d|hr|ul|ol|table)\b/i.test(html))
      html = `<p dir="rtl" style="text-align: right;">${html}</p>`;
    hidden.value = html;
  }
  function changed() {
    saveCurrentSelection();
    syncEditorToHidden();
    refresh();
    if (typeof syncLivePreview === 'function') syncLivePreview();
  }
  function exec(cmd, val = null, css = true) {
    focusQuietly();
    restoreSavedSelection();
    document.execCommand('styleWithCSS', false, css);
    document.execCommand(cmd, false, val);
    changed();
  }

  // --- Paragraph-level settings: apply to every paragraph the selection touches ------------
  function selectedBlocks() {
    focusQuietly();
    restoreSavedSelection();
    const sel = getSelection();
    if (!sel.rangeCount) return [];
    const find = () => {
      const r = sel.getRangeAt(0);
      return [...editor.querySelectorAll(BLOCKS)].filter(
        (b) => r.intersectsNode(b) && !b.querySelector(BLOCKS + ',table') && !b.closest('table'),
      );
    };
    let list = find();
    if (!list.length && !currentTable()) {
      document.execCommand('formatBlock', false, '<p>');
      list = find();
    }
    // A selection that merely ends at the start of the next paragraph does not include it
    const r = sel.getRangeAt(0);
    if (list.length > 1 && r.endOffset === 0) {
      const last = list[list.length - 1],
        probe = document.createRange();
      probe.setStart(last, 0);
      probe.setEnd(r.endContainer, r.endOffset);
      if (last.contains(r.endContainer) && !probe.toString()) list.pop();
    }
    return list;
  }
  const styleBlocks = (fn) => {
    selectedBlocks().forEach(fn);
    changed();
  };
  const isRtl = (b) => getComputedStyle(b).direction === 'rtl';

  function applyAlignment(align) {
    styleBlocks((b) => {
      b.style.textAlign = align;
    });
  }
  function applyTextDirection(dir) {
    styleBlocks((b) => {
      b.dir = dir;
      b.style.direction = '';
      if (!['center', 'justify'].includes(b.style.textAlign)) b.style.textAlign = dir === 'rtl' ? 'right' : 'left';
    });
  }
  function indent(step) {
    styleBlocks((b) => {
      const side = isRtl(b) ? 'marginRight' : 'marginLeft';
      const next = Math.max(0, Math.min(288, (parseFloat(b.style[side]) || 0) + step * 36));
      b.style.marginRight = b.style.marginLeft = '';
      if (next) b.style[side] = next + 'px';
    });
  }
  function fontSize(pt) {
    focusQuietly();
    restoreSavedSelection();
    const sel = getSelection();
    const clean = (root) =>
      root.querySelectorAll('[style*="font-size"]').forEach((e) => {
        e.style.fontSize = '';
      });
    if (!sel.rangeCount) return;
    if (sel.isCollapsed) {
      // nothing selected: the whole paragraph
      styleBlocks((b) => {
        clean(b);
        b.style.fontSize = pt ? pt + 'pt' : '';
      });
      return;
    }
    document.execCommand('styleWithCSS', false, false);
    document.execCommand('fontSize', false, '7');
    const spans = [...editor.querySelectorAll('font[size="7"]')].map((f) => {
      const s = document.createElement('span');
      if (pt) s.style.fontSize = pt + 'pt';
      if (f.color) s.style.color = f.color;
      s.append(...f.childNodes);
      clean(s);
      f.replaceWith(s);
      return s;
    });
    if (spans.length) {
      // keep the text selected for the next button
      const r = document.createRange();
      r.setStart(spans[0], 0);
      r.setEnd(spans[spans.length - 1], spans[spans.length - 1].childNodes.length);
      sel.removeAllRanges();
      sel.addRange(r);
      saveCurrentSelection();
    }
    if (!pt)
      selectedBlocks().forEach((b) => {
        b.style.fontSize = '';
      });
    changed();
  }
  function clearFormatting() {
    exec('removeFormat');
    styleBlocks((b) => {
      ['fontSize', 'lineHeight', 'marginRight', 'marginLeft'].forEach((k) => {
        b.style[k] = '';
      });
    });
  }

  // --- Insert: line, page break, table -----------------------------------------------------
  function topBlock() {
    let n = saved && editor.contains(saved.startContainer) ? saved.startContainer : null;
    if (n === editor) n = editor.childNodes[Math.max(0, saved.startOffset - 1)] || null;
    while (n && n.parentNode !== editor) n = n.parentNode;
    return n;
  }
  function insertBlock(node) {
    focusQuietly();
    restoreSavedSelection();
    const sel = getSelection();
    let at = topBlock(),
      rest = null;
    if (at && at.nodeType === 1 && /^(P|DIV|H\d)$/.test(at.tagName) && sel.rangeCount) {
      // Split the paragraph at the cursor, as Word does
      const r = sel.getRangeAt(0);
      r.collapse(true);
      const tail = document.createRange();
      tail.setStart(r.startContainer, r.startOffset);
      tail.setEnd(at, at.childNodes.length);
      if (tail.toString().trim() || tail.cloneContents().querySelector('img')) {
        rest = at.cloneNode(false);
        rest.append(tail.extractContents());
      }
    }
    if (at) at.after(node);
    else editor.append(node);
    if (rest) node.after(rest);
    if (at && at.nodeType === 1 && at.tagName === 'P' && !at.textContent.trim() && !at.querySelector('img'))
      at.remove();
    if (!node.nextElementSibling) {
      const p = document.createElement('p');
      p.dir = 'rtl';
      p.style.textAlign = 'right';
      p.innerHTML = '<br>';
      node.after(p);
    }
    const target = node.querySelector('td') || node.nextElementSibling;
    const r = document.createRange();
    r.selectNodeContents(target);
    r.collapse(true);
    sel.removeAllRanges();
    sel.addRange(r);
    changed();
    recordUndo();
  }
  const makeHr = (cls) => {
    const hr = document.createElement('hr');
    if (cls) hr.className = cls;
    return hr;
  };
  function insertTable(rows, cols) {
    const t = document.createElement('table');
    t.dataset.design = 'navy';
    for (let i = 0; i < rows; i++) {
      const tr = t.insertRow();
      for (let j = 0; j < cols; j++) tr.insertCell().innerHTML = '<br>';
    }
    insertBlock(t);
  }
  function currentCell() {
    const n = saved && editor.contains(saved.startContainer) ? saved.startContainer : null;
    const el = n && (n.nodeType === 1 ? n : n.parentElement);
    return el && el.closest('td,th');
  }
  const currentTable = () => {
    const c = currentCell();
    return c && c.closest('table');
  };
  function goTo(el) {
    const r = document.createRange();
    r.selectNodeContents(el);
    r.collapse(true);
    const sel = getSelection();
    sel.removeAllRanges();
    sel.addRange(r);
    saveCurrentSelection();
  }
  function addRow(t, after) {
    const tr = t.insertRow(after + 1);
    for (let i = 0; i < t.rows[0].cells.length; i++) tr.insertCell().innerHTML = '<br>';
    return tr;
  }
  function tableAction(act) {
    const cell = currentCell(),
      t = currentTable();
    if (!t) return;
    const row = cell.parentElement,
      ci = cell.cellIndex,
      ri = row.rowIndex;
    if (act === 'row') goTo(addRow(t, ri).cells[0]);
    if (act === 'col')
      [...t.rows].forEach((r) => {
        const c = document.createElement('td');
        c.innerHTML = '<br>';
        const ref = r.cells[ci];
        ref ? ref.after(c) : r.append(c);
      });
    if (act === 'delete' || (act === 'delrow' && t.rows.length === 1) || (act === 'delcol' && row.cells.length === 1)) {
      const next = t.nextElementSibling || t.previousElementSibling;
      t.remove();
      if (next) goTo(next);
    } else if (act === 'delrow') {
      row.remove();
      goTo(t.rows[Math.max(0, ri - 1)].cells[0]);
    } else if (act === 'delcol') {
      [...t.rows].forEach((r) => r.cells[ci] && r.deleteCell(ci));
      goTo(t.rows[0].cells[0]);
    }
    changed();
    recordUndo();
  }

  // --- Undo / redo: own history, because the browser's does not see structural changes ------
  let history = [],
    pos = -1,
    undoTimer = null;
  const path = (n, o) => {
    const p = [o];
    while (n && n !== editor) {
      p.unshift([...n.parentNode.childNodes].indexOf(n));
      n = n.parentNode;
    }
    return p;
  };
  function recordUndo() {
    clearTimeout(undoTimer);
    undoTimer = null;
    const html = editor.innerHTML;
    if (pos >= 0 && history[pos].html === html) return;
    history = history.slice(Math.max(0, pos - 60), pos + 1);
    history.push({
      html,
      at: saved && editor.contains(saved.startContainer) ? path(saved.startContainer, saved.startOffset) : null,
    });
    pos = history.length - 1;
  }
  function travel(step) {
    if (undoTimer) recordUndo();
    if (!history[pos + step]) return;
    pos += step;
    editor.innerHTML = history[pos].html;
    const at = history[pos].at;
    if (at) {
      let n = editor;
      at.slice(0, -1).forEach((i) => {
        n = (n && n.childNodes[i]) || n;
      });
      const r = document.createRange();
      try {
        r.setStart(n, Math.min(at[at.length - 1], n.nodeType === 3 ? n.length : n.childNodes.length));
      } catch (e) {
        r.selectNodeContents(editor);
      }
      r.collapse(true);
      editor.focus({ preventScroll: true });
      const sel = getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
    }
    changed();
  }
  new MutationObserver(() => {
    clearTimeout(undoTimer);
    undoTimer = setTimeout(recordUndo, 400);
  }).observe(editor, {
    childList: true,
    characterData: true,
    subtree: true,
    attributes: true,
    attributeFilter: ['style', 'dir', 'src', 'data-design'],
  });

  // --- Find and replace (inside one run of same-format text) -------------------------
  const texts = () => {
    const w = document.createTreeWalker(editor, NodeFilter.SHOW_TEXT),
      out = [];
    while (w.nextNode()) out.push(w.currentNode);
    return out;
  };
  function findNext() {
    const q = $('wtFindText').value;
    if (!q) return false;
    const list = texts(),
      from = saved && editor.contains(saved.endContainer) ? saved.endContainer : null;
    const start = Math.max(0, list.indexOf(from));
    for (let k = 0; k <= list.length; k++) {
      const n = list[(start + k) % list.length];
      if (!n) break;
      const i = n.data.toLowerCase().indexOf(q.toLowerCase(), k === 0 && n === from ? saved.endOffset : 0);
      if (i < 0) continue;
      const r = document.createRange();
      r.setStart(n, i);
      r.setEnd(n, i + q.length);
      editor.focus({ preventScroll: true });
      const sel = getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
      saveCurrentSelection();
      n.parentElement.scrollIntoView({ block: 'nearest' });
      $('wtFindInfo').textContent = '';
      return true;
    }
    $('wtFindInfo').textContent = 'غير موجود';
    return false;
  }
  function replaceAll() {
    const q = $('wtFindText').value;
    if (!q) return;
    const re = new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi');
    let n = 0;
    texts().forEach((t) => {
      const v = t.data.replace(re, () => {
        n++;
        return $('wtReplaceText').value;
      });
      if (v !== t.data) t.data = v;
    });
    $('wtFindInfo').textContent = n ? `تم استبدال ${n}` : 'غير موجود';
    changed();
    recordUndo();
  }
  function findAction(act) {
    if (act === 'close') {
      $('wtFind').hidden = true;
      editor.focus();
    }
    if (act === 'next') findNext();
    if (act === 'all') replaceAll();
    if (act === 'one') {
      const q = $('wtFindText').value;
      if (q && saved && saved.toString().toLowerCase() === q.toLowerCase()) {
        saved.deleteContents();
        saved.insertNode(document.createTextNode($('wtReplaceText').value));
        saved.collapse(false);
        editor.normalize();
        changed();
        recordUndo();
      }
      findNext();
    }
  }

  // --- AI assistant: works on the selected paragraphs, or on the whole text --------------------
  function aiTargets() {
    const all = [...editor.children],
      sel = saved && editor.contains(saved.commonAncestorContainer) && !saved.collapsed ? saved : null;
    const picked = sel ? all.filter((el) => sel.intersectsNode(el)) : [];
    return picked.length ? picked : all;
  }
  function aiScope() {
    const n = aiTargets().length;
    $('wtAiScope').textContent =
      n && n < editor.children.length
        ? `سيعمل المساعد على الجزء المحدد (${n} من الفقرات)`
        : 'سيعمل المساعد على النص كله. حدد جزءاً ليعمل عليه فقط.';
  }
  async function runAi(action) {
    if (action === 'close') {
      $('wtAi').hidden = true;
      editor.focus();
      return;
    }
    const info = $('wtAiInfo'),
      say = (t, bad) => {
        info.textContent = t;
        info.classList.toggle('bad', !!bad);
      };
    const instruction = $('wtAiText').value.trim();
    if (action === 'custom' && !instruction) {
      $('wtAiText').focus();
      return;
    }
    // Loose text directly in the editor has no element to replace: give it a paragraph first
    [...editor.childNodes].forEach((n) => {
      if (n.nodeType === 3 && n.data.trim()) {
        const p = document.createElement('p');
        n.before(p);
        p.append(n);
      }
    });
    const targets = aiTargets(),
      images = [],
      designs = [];
    const holder = document.createElement('div');
    targets.forEach((t) => holder.append(t.cloneNode(true)));
    // Pictures stay here; only their position travels to the AI
    holder.querySelectorAll('img').forEach((img) => {
      images.push(img);
      img.replaceWith(`[[IMG${images.length}]]`);
    });
    holder.querySelectorAll('table').forEach((t) => designs.push(t.dataset.design || 'navy'));
    recordUndo();
    $('wtAi').classList.add('busy');
    box.classList.add('ai-busy');
    say('جارٍ العمل على النص…');
    try {
      const resp = await fetch($('wtAi').dataset.url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ html: holder.innerHTML, action, instruction, private: $('wtAiPrivate').checked }),
      });
      const type = resp.headers.get('content-type') || '';
      if (!resp.ok || !type.includes('json'))
        throw new Error(
          resp.status === 504
            ? 'استغرق الطلب وقتاً طويلاً. حدد جزءاً أقصر.'
            : 'تعذر الوصول إلى المساعد. حدّث الصفحة وحاول مرة أخرى.',
        );
      const data = await resp.json();
      if (!data.success) throw new Error(data.error);
      const fresh = document.createElement('div');
      fresh.innerHTML = data.html;
      images.forEach((img, i) => {
        const tag = `[[IMG${i + 1}]]`,
          w = document.createTreeWalker(fresh, NodeFilter.SHOW_TEXT);
        let hit = null;
        while (w.nextNode())
          if (w.currentNode.data.includes(tag)) {
            hit = w.currentNode;
            break;
          }
        if (hit) {
          const rest = hit.splitText(hit.data.indexOf(tag));
          rest.data = rest.data.slice(tag.length);
          rest.before(img);
        } else {
          const p = document.createElement('p');
          p.style.textAlign = 'center';
          p.append(img);
          fresh.append(p);
        }
        const holderP = img.closest('p');
        if (holderP && !holderP.textContent.trim()) holderP.style.textAlign = 'center';
      });
      fresh.querySelectorAll('table').forEach((t, i) => {
        if (designs[i]) t.dataset.design = designs[i];
      });
      const nodes = [...fresh.childNodes],
        live = targets.filter((t) => t.parentNode === editor);
      if (live.length) live[0].before(...nodes);
      else editor.append(...nodes);
      live.forEach((t) => t.remove());
      if (!editor.lastElementChild || !/^(P|H\d)$/.test(editor.lastElementChild.tagName)) {
        const p = document.createElement('p');
        p.dir = 'rtl';
        p.style.textAlign = 'right';
        p.innerHTML = '<br>';
        editor.append(p);
      }
      saved = null;
      $('wtAiText').value = '';
      changed();
      recordUndo();
      aiScope();
      say(`تم (${data.model}). راجع النتيجة، أو اضغط تراجع لإرجاع النص السابق.`);
    } catch (e) {
      say(e.message || 'حدث خطأ.', true);
    } finally {
      $('wtAi').classList.remove('busy');
      box.classList.remove('ai-busy');
    }
  }

  // --- Toolbar state -------------------------------------------------------------------------
  function refresh() {
    const inside = saved && editor.contains(saved.startContainer);
    const t = currentTable();
    if (!$('wtAi').hidden) aiScope();
    $('wtTable').hidden = !t;
    if (t) $('wtDesign').value = t.dataset.design || 'navy';
    const words = (editor.innerText.match(/[^\s]+/g) || []).length;
    $('wtCount').textContent = `${words} كلمة`;
    if (!inside) return;
    box.querySelectorAll('[data-cmd]').forEach((b) => {
      if (['undo', 'redo'].includes(b.dataset.cmd)) return;
      let on = false;
      try {
        on = document.queryCommandState(b.dataset.cmd);
      } catch (e) {}
      b.classList.toggle('active', on);
    });
    let el = saved.startContainer;
    if (el.nodeType !== 1) el = el.parentElement;
    const block = el.closest(BLOCKS);
    const inEditor = block && editor.contains(block) && block !== editor ? block : null;
    const cs = getComputedStyle(inEditor || editor);
    const align =
      { start: cs.direction === 'rtl' ? 'right' : 'left', end: cs.direction === 'rtl' ? 'left' : 'right' }[
        cs.textAlign
      ] || cs.textAlign;
    box.querySelectorAll('[data-align]').forEach((b) => b.classList.toggle('active', b.dataset.align === align));
    box.querySelectorAll('[data-dir]').forEach((b) => b.classList.toggle('active', b.dataset.dir === cs.direction));
    $('wtStyle').value = inEditor && /^H[123]$/.test(inEditor.tagName) ? inEditor.tagName.toLowerCase() : 'p';
    $('wtSpacing').value = inEditor ? inEditor.style.lineHeight : '';
    if ($('wtSpacing').selectedIndex < 0) $('wtSpacing').value = '';
    let size = '';
    for (let n = el; n && n !== editor; n = n.parentElement)
      if (/pt$/.test(n.style.fontSize)) {
        size = String(parseFloat(n.style.fontSize));
        break;
      }
    $('wtSize').value = size;
    if ($('wtSize').selectedIndex < 0) $('wtSize').value = '';
  }

  // --- Wiring ----------------------------------------------------------------------------------
  const closeMenus = () => box.querySelectorAll('.wt-menu.open').forEach((m) => m.classList.remove('open'));
  const ACTS = {
    clear: clearFormatting,
    line: () => insertBlock(makeHr()),
    pagebreak: () => insertBlock(makeHr('page-break')),
    image: () => $('editorImageInput').click(),
    find: () => {
      $('wtFind').hidden = false;
      $('wtFindText').focus();
    },
    ai: () => {
      $('wtAi').hidden = !$('wtAi').hidden;
      if (!$('wtAi').hidden) {
        aiScope();
        $('wtAiText').focus();
      }
    },
    full: () => setFull(!box.classList.contains('full')),
  };
  const home = document.createComment('letter editor');
  function setFull(on) {
    // Out of the page's own containers, so nothing (sidebar, header) can cover it
    if (on && !home.isConnected) {
      box.before(home);
      document.body.append(box);
    } else if (!on && home.isConnected) home.replaceWith(box);
    box.classList.toggle('full', on);
    document.body.style.overflow = on ? 'hidden' : '';
    $('wtFull').title = on ? 'خروج من ملء الشاشة (Esc)' : 'ملء الشاشة';
    $('wtFull').querySelector('i').className = on ? 'bi bi-fullscreen-exit' : 'bi bi-arrows-fullscreen';
    editor.focus({ preventScroll: true });
    restoreSavedSelection();
  }
  // Buttons must not take the cursor out of the letter
  box.addEventListener('mousedown', (e) => {
    if (e.target.closest('button, .wt-grid')) e.preventDefault();
  });
  box.addEventListener('click', (e) => {
    const b = e.target.closest('button');
    if (!b || editor.contains(b)) return;
    const d = b.dataset;
    if ('menu' in d) {
      const m = b.parentElement,
        open = m.classList.contains('open');
      closeMenus();
      m.classList.toggle('open', !open);
      return;
    }
    if (d.cmd === 'undo') travel(-1);
    else if (d.cmd === 'redo') travel(1);
    else if (d.cmd) exec(d.cmd, null, !/script|List/.test(d.cmd));
    else if (d.align) applyAlignment(d.align);
    else if (d.dir) applyTextDirection(d.dir);
    else if (d.indent) indent(+d.indent);
    else if (d.color) exec('foreColor', d.color);
    else if (d.highlight) exec('hiliteColor', d.highlight);
    else if (d.table) tableAction(d.table);
    else if (d.find) findAction(d.find);
    else if (d.ai) runAi(d.ai);
    else if (d.act && ACTS[d.act]) ACTS[d.act]();
    closeMenus();
  });
  document.addEventListener('click', (e) => {
    if (!e.target.closest('.wt-menu')) closeMenus();
  });
  $('wtStyle').addEventListener('change', (e) => exec('formatBlock', `<${e.target.value}>`));
  $('wtSize').addEventListener('change', (e) => fontSize(e.target.value));
  $('wtSpacing').addEventListener('change', (e) =>
    styleBlocks((b) => {
      b.style.lineHeight = e.target.value;
    }),
  );
  $('wtColor').addEventListener('change', (e) => {
    exec('foreColor', e.target.value);
    closeMenus();
  });
  $('wtDesign').addEventListener('change', (e) => {
    const t = currentTable();
    if (t) {
      t.dataset.design = e.target.value;
      changed();
    }
  });
  $('wtFind').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      findNext();
    }
    if (e.key === 'Escape') {
      e.stopPropagation();
      findAction('close');
    }
  });

  $('wtAiText').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      runAi('custom');
    }
    if (e.key === 'Escape') {
      e.stopPropagation();
      runAi('close');
    }
  });

  const grid = $('wtGrid');
  for (let i = 0; i < 48; i++) grid.append(document.createElement('i'));
  const cellAt = (e) => {
    const i = [...grid.children].indexOf(e.target);
    return i < 0 ? null : [Math.floor(i / 8) + 1, (i % 8) + 1];
  };
  grid.addEventListener('mouseover', (e) => {
    const c = cellAt(e);
    if (!c) return;
    [...grid.children].forEach((el, i) => el.classList.toggle('on', Math.floor(i / 8) < c[0] && i % 8 < c[1]));
    $('wtGridLabel').textContent = `${c[0]} صف × ${c[1]} عمود`;
  });
  grid.addEventListener('click', (e) => {
    const c = cellAt(e);
    if (c) {
      insertTable(...c);
      closeMenus();
    }
  });

  editor.addEventListener('keydown', (e) => {
    const ctrl = e.ctrlKey || e.metaKey,
      k = e.key.toLowerCase();
    if (ctrl && e.key === 'Enter') {
      e.preventDefault();
      saveCurrentSelection();
      ACTS.pagebreak();
    } else if (ctrl && (k === 'z' || e.code === 'KeyZ')) {
      e.preventDefault();
      travel(e.shiftKey ? 1 : -1);
    } else if (ctrl && (k === 'y' || e.code === 'KeyY')) {
      e.preventDefault();
      travel(1);
    } else if (ctrl && (k === 'f' || e.code === 'KeyF')) {
      e.preventDefault();
      ACTS.find();
    } else if (e.key === 'Tab' && currentTable()) {
      e.preventDefault();
      const cells = [...currentTable().querySelectorAll('td,th')],
        i = cells.indexOf(currentCell()) + (e.shiftKey ? -1 : 1);
      if (cells[i]) goTo(cells[i]);
      else if (i > 0) {
        goTo(addRow(currentTable(), currentTable().rows.length - 1).cells[0]);
        changed();
      }
    }
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      closeMenus();
      if (box.classList.contains('full')) setFull(false);
    }
  });
  document.addEventListener('selectionchange', () => {
    if (document.activeElement === editor) {
      saveCurrentSelection();
      refresh();
    }
  });
  editor.addEventListener('input', changed);
  editor.addEventListener('blur', syncEditorToHidden);
  // Text pasted from Word or the web keeps its structure but takes the letter's own font and sizes
  editor.addEventListener('paste', () => {
    const before = new Set(editor.querySelectorAll('*'));
    setTimeout(() => {
      editor.querySelectorAll('[style], font').forEach((el) => {
        if (before.has(el)) return;
        ['font-size', 'font-family', 'line-height', 'margin', 'margin-left', 'margin-right', 'text-indent'].forEach(
          (k) => el.style.removeProperty(k),
        );
        if (el.tagName === 'FONT') {
          el.removeAttribute('size');
          el.removeAttribute('face');
        }
      });
      changed();
    }, 10);
  });
  // Blanks the AI left for the user, e.g. [تاريخ الاجتماع]
  hidden.form &&
    hidden.form.addEventListener(
      'submit',
      (e) => {
        const blanks = [...editor.querySelectorAll('span')]
          .filter((s) => s.style.backgroundColor && /^\[[^\[\]]+\]$/.test(s.textContent.trim()))
          .map((s) => s.textContent.trim());
        if (
          blanks.length &&
          !confirm(
            `ما زالت هناك بيانات لم تُستكمل:\n${[...new Set(blanks)].slice(0, 8).join('\n')}\n\nهل تريد المتابعة على أي حال؟`,
          )
        ) {
          e.preventDefault();
          e.stopImmediatePropagation();
        }
      },
      true,
    );
  document.execCommand('defaultParagraphSeparator', false, 'p');

  Object.assign(window, { saveCurrentSelection, restoreSavedSelection, syncEditorToHidden });
  document.addEventListener('DOMContentLoaded', () =>
    setTimeout(() => {
      refresh();
      recordUndo();
    }, 0),
  );
})();
