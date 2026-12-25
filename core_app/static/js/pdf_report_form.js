/* "Reformat a PDF report" on the New Document page: reads the PDF in the browser (pdf_report.js) and fills the form. */
(() => {
  const C = window.PDF_REPORT,
    input = document.getElementById('pdfReportFile'),
    drop = document.getElementById('pdfReportDrop');
  if (!C || !input) return;
  const form = document.getElementById('direct-form'),
    editor = document.getElementById('richBodyEditor');
  const title = document.getElementById('pdfReportTitle'),
    msg = document.getElementById('pdfReportMsg'),
    idle = title.textContent;
  let busy = false;

  const script = (src) =>
    new Promise((ok, no) => {
      const s = document.createElement('script');
      s.src = src;
      s.onload = ok;
      s.onerror = () => no(new Error('load'));
      document.head.append(s);
    });
  function say(kind, parts) {
    msg.className = 'alert alert-' + kind + ' py-2 mb-3';
    msg.style.display = '';
    msg.replaceChildren(...parts);
    msg.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }
  const el = (tag, text, props = {}) => Object.assign(document.createElement(tag), { textContent: text }, props);
  const check = (id, on) => {
    const b = document.getElementById(id);
    if (b && b.checked !== on) {
      b.checked = on;
      b.dispatchEvent(new Event('change', { bubbles: true }));
    }
  };
  const field = (name, value) => {
    const f = form.elements[name];
    if (f) {
      f.value = value || '';
      f.dispatchEvent(new Event('input', { bubbles: true }));
    }
  };

  function untouched() {
    const t = editor.textContent.replace(/\s+/g, ' ').trim();
    return !t || t === OPENING_SENTENCE.replace(/\s+/g, ' ').trim();
  }

  async function open(file) {
    if (!file || busy) return;
    const tab = document.getElementById('direct-tab'); // messages and results are on the first tab
    if (tab && !tab.classList.contains('active')) bootstrap.Tab.getOrCreateInstance(tab).show();
    if (!/\.pdf$/i.test(file.name))
      return say('danger', [el('span', 'اختر ملف PDF. ملفات Word تُرفع من «Upload Document».')]);
    if (!untouched() && !confirm('سيُستبدل النص الموجود في المحرر بنص الملف. هل تريد المتابعة؟')) return;
    busy = true;
    title.textContent = 'جارٍ قراءة الملف…';
    try {
      if (!window.pdfjsLib) await script(C.lib);
      if (!window.PdfReport) await script(C.reader);
      pdfjsLib.GlobalWorkerOptions.workerSrc = C.worker;
      const doc = await pdfjsLib.getDocument({ data: new Uint8Array(await file.arrayBuffer()), isEvalSupported: false })
        .promise;
      const r = await PdfReport.read(doc, pdfjsLib, (n, all) => {
        title.textContent = `جارٍ قراءة الصفحة ${n} من ${all}…`;
      });
      doc.destroy();
      if (r.empty) {
        return say('warning', [
          el('span', 'هذا الملف صورة ممسوحة ضوئياً ولا يحتوي على نص يمكن نقله. لإضافة رقم عليه استخدم '),
          el('a', 'ترقيم المستندات الممسوحة', { href: C.stampUrl, className: 'alert-link' }),
          el('span', '.'),
        ]);
      }
      fill(r, file.name.replace(/\.pdf$/i, ''));
    } catch (e) {
      console.error(e);
      say('danger', [
        el(
          'span',
          e && e.name === 'PasswordException'
            ? 'الملف محمي بكلمة مرور. احفظه بدون حماية ثم ارفعه مرة أخرى.'
            : 'تعذر قراءة الملف. تأكد أنه ملف PDF سليم وحاول مرة أخرى.',
        ),
      ]);
    } finally {
      busy = false;
      title.textContent = idle;
      input.value = '';
    }
  }

  function fill(r, name) {
    const f = r.fields;
    const same = !r.office || r.office === C.office,
      addressed = same && (f.recipient || f.holder_name);
    check('remove_header_table', false);
    check('remove_signature', false);
    check('manager_is_sender', false);
    check('is_internal', !!f.internal); // before the sender: this switch rewrites it
    document.getElementById('keep_office_codes').value = '1';
    field('file_title', f.subject || name);
    field('subject', f.subject || name);
    field('recipient', same ? f.recipient : '');
    field('holder_name', same ? f.holder_name : '');
    field('position', same ? f.position : '');
    field('sender', same ? f.sender : '');
    field('signer_name', f.internal ? r.signer : '');
    editor.innerHTML = r.html;
    editor.dispatchEvent(new Event('input', { bubbles: true }));
    syncEditorToHidden();
    syncLivePreview();
    if (window.scheduleExactPreview) scheduleExactPreview(0);

    const list = el('ul', '', { className: 'mb-1 mt-1 pe-3' }),
      add = (t) => list.append(el('li', t));
    if (!f.subject) add('لم أجد سطر «الموضوع»، فاستخدمت اسم الملف. عدّله إن لزم.');
    if (!same) add(`الملف الأصلي صادر من ${r.office}، لذلك تركت الراسل والمرسل إليه فارغين لتحددهما لهذه الجهة.`);
    else if (!addressed) add('لم أجد بيانات المرسل إليه في الملف. أكملها أدناه.');
    if (r.number) add(`الرقم القديم (${r.number}) لم يُنقل. يأخذ المستند رقماً جديداً عند الإصدار.`);
    if (r.warnings.includes('table')) add('وجدت جدولاً في الملف وأعدت بناءه. راجع الأعمدة والصفوف مع الأصل.');
    if (r.warnings.includes('picture')) add('قد يحتوي الملف على صور. الصور لا تُنقل، ويمكنك إضافتها من المحرر.');
    if (r.warnings.includes('letters')) add('بعض الحروف في الملف غير مقروءة. راجع النص بعناية.');
    const parts = [el('strong', `نُقل النص من ${r.pages} صفحة. راجعه مع الأصل قبل الإصدار.`), list];
    if (r.removed.length) {
      const d = el('details', '');
      d.append(el('summary', 'أسطر لم تُنقل إلى النص (ترويسة وخاتمة وتذييل)'));
      [...new Set(r.removed)].forEach((t) => d.append(el('div', t, { className: 'small text-muted', dir: 'auto' })));
      parts.push(d);
    }
    const better = el('button', '✨ تحسين بالذكاء الاصطناعي', {
        type: 'button',
        className: 'btn btn-sm btn-primary mt-2',
      }),
      after = el('span', '', { className: 'small me-2' });
    after.setAttribute('role', 'status');
    better.onclick = () =>
      AiImprove.open(editor, {
        ...C.improve,
        done: (n) => {
          syncEditorToHidden();
          syncLivePreview();
          if (window.scheduleExactPreview) scheduleExactPreview(0);
          after.textContent = `عُدّلت ${n} فقرة. للتراجع استخدم زر التراجع في المحرر.`;
        },
      });
    parts.push(el('div', ''));
    parts.at(-1).append(better, after);
    say(r.warnings.length ? 'warning' : 'info', parts);
  }

  input.addEventListener('change', () => open(input.files[0]));
  ['dragover', 'dragenter'].forEach((n) =>
    drop.addEventListener(n, (e) => {
      e.preventDefault();
      drop.classList.add('over');
    }),
  );
  ['dragleave', 'drop'].forEach((n) =>
    drop.addEventListener(n, (e) => {
      e.preventDefault();
      drop.classList.remove('over');
    }),
  );
  drop.addEventListener('drop', (e) => open(e.dataTransfer.files[0]));
})();
