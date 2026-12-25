/* "Improve with AI" for a reformatted report: sends the paragraphs in small parts, shows the old and the new
   text side by side, and changes only what the user ticks. AiImprove.open(editor, { url, settings, private, done }) */
window.AiImprove = (() => {
  const BLOCK = /^(P|LI|H[1-6]|DIV)$/,
    PART_ITEMS = 12,
    PART_CHARS = 3000,
    LONGEST = 5500;
  const el = (tag, props = {}, ...kids) => {
    const n = Object.assign(document.createElement(tag), props);
    n.append(...kids);
    return n;
  };
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));

  // The nodes that hold a paragraph's own words (a list item ends where its inner list starts); null when it has other formatting
  function own(block) {
    const nodes = [...block.childNodes],
      inner = nodes.findIndex((n) => /^(UL|OL)$/.test(n.nodeName));
    const mine = inner < 0 ? nodes : nodes.slice(0, inner);
    if (inner >= 0 && nodes.slice(inner).some((n) => !/^(UL|OL)$/.test(n.nodeName) && n.textContent.trim()))
      return null;
    const simple = (n) =>
      n.nodeType === 3 ||
      (/^(B|STRONG)$/.test(n.nodeName) && !n.attributes.length && [...n.childNodes].every((c) => c.nodeType === 3));
    return mine.every(simple) && !mine.some((n) => n.textContent.includes('**')) ? mine : null;
  }
  const marked = (nodes) =>
    nodes
      .map((n) => {
        const [, a, t, b] = n.textContent.match(/^(\s*)([\s\S]*?)(\s*)$/);
        return n.nodeType === 1 && t ? `${a}**${t}**${b}` : n.textContent;
      })
      .join('')
      .replace(/\s+/g, ' ')
      .trim();
  const rebuilt = (text) =>
    text
      .split('**')
      .map((t, i) => (i % 2 ? el('b', { textContent: t }) : document.createTextNode(t)))
      .filter((n) => n.textContent);

  function collect(editor) {
    const items = [];
    let skipped = 0;
    editor.querySelectorAll('p,li,h1,h2,h3,h4,h5,h6,div').forEach((b) => {
      if (
        b.closest('table') ||
        !b.textContent.trim() ||
        [...b.children].some((c) => BLOCK.test(c.nodeName) || c.nodeName === 'TABLE')
      )
        return;
      const nodes = own(b),
        text = nodes && marked(nodes);
      if (nodes && !/\p{L}{2}/u.test(text)) return; // a line of numbers or signs has nothing to improve
      if (!nodes || text.length > LONGEST) {
        skipped++;
        return;
      }
      items.push({ nodes, text });
    });
    return { items, skipped, tables: editor.querySelectorAll('table').length };
  }
  function parts(items) {
    const out = [];
    let size = 0;
    items.forEach((it) => {
      if (!out.length || out.at(-1).length >= PART_ITEMS || size + it.text.length > PART_CHARS) {
        out.push([]);
        size = 0;
      }
      out.at(-1).push(it);
      size += it.text.length;
    });
    return out;
  }

  // Words that are only in one of the two texts are highlighted
  function marks(a, b) {
    const x = a.replaceAll('**', '').split(' '),
      y = b.replaceAll('**', '').split(' ');
    const L = Array.from({ length: x.length + 1 }, () => new Uint16Array(y.length + 1));
    for (let i = x.length - 1; i >= 0; i--)
      for (let j = y.length - 1; j >= 0; j--)
        L[i][j] = x[i] === y[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
    const l = [],
      r = [],
      word = (w, on, tag) => (on ? el(tag, { textContent: w }) : w);
    for (let i = 0, j = 0; i < x.length || j < y.length;) {
      if (i < x.length && j < y.length && x[i] === y[j]) {
        l.push(x[i++], ' ');
        r.push(y[j++], ' ');
      } else if (j >= y.length || (i < x.length && L[i + 1][j] >= L[i][j + 1])) l.push(word(x[i++], true, 'del'), ' ');
      else r.push(word(y[j++], true, 'ins'), ' ');
    }
    return [l, r];
  }

  function open(editor, o) {
    const { items, skipped, tables } = collect(editor),
      work = parts(items);
    let stopped = false,
      changes = [];
    const radio = (value, title, text, on) =>
      el(
        'label',
        { className: 'aim-mode' },
        el('input', { type: 'radio', name: 'aimMode', value, checked: on }),
        el('span', {}, el('strong', { textContent: title }), el('small', { textContent: text })),
      );
    const secret = el('input', { type: 'checkbox', checked: !!o.private, disabled: !!o.private });
    const body = el('div', { className: 'aim-body' }),
      info = el('div', { className: 'aim-info' }),
      bar = el('progress', { max: work.length || 1, value: 0 });
    info.setAttribute('role', 'status');
    const go = el('button', {
      type: 'button',
      className: 'btn btn-primary',
      textContent: 'ابدأ المراجعة',
      disabled: !items.length,
    });
    const close = el('button', { type: 'button', className: 'btn btn-outline-secondary', textContent: 'إلغاء' });
    const d = el(
      'dialog',
      { className: 'aim', dir: 'rtl' },
      el('h3', { textContent: 'تحسين النص بالذكاء الاصطناعي' }),
      body,
      info,
      el('div', { className: 'aim-foot' }, go, close),
    );
    d.setAttribute('aria-label', 'تحسين النص بالذكاء الاصطناعي');
    d.addEventListener('close', () => {
      stopped = true;
      d.remove();
    });
    close.onclick = () => d.close();
    document.body.append(d);
    d.showModal();

    const left = [tables && 'الجداول', skipped && `${skipped} فقرة ذات تنسيق خاص أو طويلة جداً`]
      .filter(Boolean)
      .join(' و');
    body.append(
      radio('fix', 'تصحيح لغوي فقط', 'الإملاء والنحو وعلامات الترقيم، بدون تغيير الأسلوب.', true),
      radio('formal', 'تحسين الصياغة الرسمية', 'إعادة صياغة الجمل مع الحفاظ على المعنى.', false),
      el('label', { className: 'aim-secret' }, secret, ' نص سري: استخدم Groq أو Cloudflare فقط'),
      el('p', {
        className: 'aim-note',
        textContent:
          'بدون اختيار «نص سري» قد يُرسل النص إلى Gemini، وتستخدمه Google لتحسين منتجاتها في الخطة المجانية. لن يتغير شيء في الخطاب قبل أن تراجع النتيجة وتوافق عليها.' +
          (left ? ` لن تُراجع: ${left}.` : ''),
      }),
    );
    if (!items.length) info.textContent = 'لا يوجد نص يمكن مراجعته.';

    async function ask(part, mode) {
      for (let attempt = 0; ; attempt++) {
        let r;
        try {
          const res = await fetch(o.url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ items: part.map((i) => i.text), mode, private: secret.checked }),
          });
          r = await res.json();
        } catch {
          r = { success: false, error: 'تعذر الاتصال بالخادم. حاول مرة أخرى.' };
        }
        if (r.success || stopped || r.retry_after == null || attempt >= 3) return r;
        for (let s = r.retry_after; s > 0 && !stopped; s--) {
          info.textContent = `وصلنا إلى حد الدقيقة المجاني. نكمل بعد ${s} ثانية…`;
          await wait(1000);
        }
        if (stopped) return r;
      }
    }

    go.onclick = async () => {
      const mode = body.querySelector('[name=aimMode]:checked').value;
      go.disabled = true;
      body.replaceChildren(bar);
      changes = [];
      bar.value = 0;
      let checked = 0,
        missing = 0,
        error = '';
      for (const [n, part] of work.entries()) {
        info.textContent = `جارٍ مراجعة الجزء ${n + 1} من ${work.length}…`;
        const r = await ask(part, mode);
        if (stopped) return;
        if (!r.success) {
          error = r.error || 'حدث خطأ. حاول مرة أخرى.';
          break;
        }
        part.forEach((it, i) => {
          const a = r.items[i];
          checked++;
          if (!a?.text) missing++;
          else if (a.text !== it.text) changes.push({ it, text: a.text, check: a.check });
        });
        bar.value = n + 1;
      }
      results(checked, missing, error);
    };

    function results(checked, missing, error) {
      body.replaceChildren();
      info.replaceChildren();
      if (error) {
        info.append(
          el(
            'div',
            {
              className: 'aim-error',
              textContent: (checked ? `توقفت المراجعة بعد ${checked} من ${items.length} فقرة. ` : '') + error + ' ',
            },
            el('a', { href: o.settings, target: '_blank', textContent: 'إعدادات الذكاء الاصطناعي' }),
          ),
        );
        if (!checked) {
          go.textContent = 'حاول مرة أخرى';
          go.disabled = false;
          body.append(el('input', { type: 'radio', name: 'aimMode', value: 'fix', checked: true, hidden: true }));
          return;
        }
      }
      if (missing) info.append(el('div', { textContent: `${missing} فقرة لم يُرجعها النموذج، وبقيت كما هي.` }));
      if (!changes.length) {
        info.append(el('div', { textContent: 'لا توجد تعديلات مقترحة.' }));
        go.hidden = true;
        close.textContent = 'إغلاق';
        return;
      }
      const flagged = changes.filter((c) => c.check.length).length;
      body.append(
        el('p', {
          className: 'aim-note',
          textContent:
            `${changes.length} فقرة فيها تعديل مقترح.` +
            (flagged
              ? ` ${flagged} منها غير محددة لأن رقماً أو اسماً أو معنى قد يكون تغيّر فيها. قارنها بالأصل قبل تحديدها.`
              : ''),
        }),
        el(
          'div',
          { className: 'aim-row aim-head' },
          el('span'),
          el('b', { textContent: 'النص الحالي' }),
          el('b', { textContent: 'النص المقترح' }),
        ),
      );
      const count = () => {
        const n = changes.filter((c) => c.box.checked).length;
        go.textContent = `تطبيق المحدد (${n})`;
        go.disabled = !n;
      };
      changes.forEach((c) => {
        const [a, b] = marks(c.it.text, c.text);
        c.box = el('input', { type: 'checkbox', checked: !c.check.length, onchange: count });
        c.box.setAttribute('aria-label', 'تطبيق هذا التعديل');
        body.append(
          el(
            'label',
            { className: 'aim-row' + (c.check.length ? ' flag' : '') },
            c.box,
            el('div', {}, ...a),
            el('div', {}, ...b, ...c.check.map((t) => el('small', { className: 'aim-warn', textContent: '⚠ ' + t }))),
          ),
        );
      });
      count();
      go.onclick = () => {
        const chosen = changes.filter((c) => c.box.checked);
        chosen.forEach((c) => {
          c.it.nodes[0].before(...rebuilt(c.text));
          c.it.nodes.forEach((n) => n.remove());
        });
        d.close();
        editor.dispatchEvent(new Event('input', { bubbles: true }));
        o.done?.(chosen.length);
      };
    }
  }
  return { open };
})();
