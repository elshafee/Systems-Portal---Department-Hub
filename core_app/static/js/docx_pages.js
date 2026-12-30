// Shows a .docx as real pages in the browser. Needs vendor/jszip and vendor/docx-preview.
const EXACT_PAGE_WIDTH_PX = 794; // A4 width at 96 dpi

// Full-page background pictures are anchored to the page in Word; the renderer
// places them inside the header box, so pin them to the page's top-left corner.
function pinPageBackgrounds(root) {
  root.querySelectorAll('section.docx').forEach((section) => {
    const sectionWidth = section.getBoundingClientRect().width || EXACT_PAGE_WIDTH_PX;
    section.querySelectorAll('header img, footer img').forEach((img) => {
      const w = img.getBoundingClientRect().width;
      if (w >= sectionWidth * 0.9) {
        const holder = img.parentElement;
        img.style.position = 'absolute';
        img.style.left = '0';
        img.style.top = '0';
        img.style.zIndex = '0';
        img.style.pointerEvents = 'none';
        section.insertBefore(img, section.firstChild);
        if (holder && !holder.children.length) holder.remove();
      }
    });
  });
}

// Word ignores "even page" headers unless the document switches them on; the renderer always
// uses them, so page 2 would lose its letterhead. Drop them from the copy being shown.
async function dropUnusedEvenHeaders(blob) {
  try {
    const zip = await JSZip.loadAsync(blob);
    const settings = zip.file('word/settings.xml') ? await zip.file('word/settings.xml').async('string') : '';
    if (/<w:evenAndOddHeaders\b(?![^>]*w:val="(?:0|false|off)")/.test(settings)) return blob;
    const xml = await zip.file('word/document.xml').async('string');
    zip.file('word/document.xml', xml.replace(/<w:(?:header|footer)Reference\b[^>]*w:type="even"[^>]*\/>/g, ''));
    return await zip.generateAsync({ type: 'blob' });
  } catch (e) {
    return blob;
  }
}

// The renderer does not understand Word's right-to-left rules, so apply them here.
// 1) Read which tables are RTL (w:bidiVisual) from the .docx itself, in document order.
async function readRtlTableFlags(blob) {
  try {
    const zip = await JSZip.loadAsync(blob);
    const xml = await zip.file('word/document.xml').async('string');
    const doc = new DOMParser().parseFromString(xml, 'application/xml');
    const W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main';
    // Footer distance from the page's bottom edge (w:pgMar/@w:footer, in twentieths of a point).
    // One value per rendered page: a cover letter and its attachment have different layouts.
    const footers = [];
    let pages = 1;
    Array.from(doc.getElementsByTagNameNS(W, '*')).forEach((el) => {
      if (el.localName === 'br' && el.getAttributeNS(W, 'type') === 'page') pages++;
      if (el.localName !== 'sectPr') return;
      const mar = Array.from(el.children).find((c) => c.localName === 'pgMar');
      const v = mar && mar.getAttributeNS(W, 'footer');
      while (pages-- > 0) footers.push(v ? parseFloat(v) / 20 : null);
      pages = 1;
    });
    window.__docxFooterPts = footers;
    // Cells marked "don't wrap" (w:noWrap), e.g. the signature lines, in document order.
    window.__docxNoWrapCells = Array.from(doc.getElementsByTagNameNS(W, 'tc')).map((tc) => {
      const tcPr = Array.from(tc.children).find((c) => c.localName === 'tcPr');
      return !!(tcPr && Array.from(tcPr.children).some((c) => c.localName === 'noWrap'));
    });
    return Array.from(doc.getElementsByTagNameNS(W, 'tbl')).map((tbl) => {
      const tblPr = Array.from(tbl.children).find((c) => c.localName === 'tblPr');
      const flag = tblPr && Array.from(tblPr.children).find((c) => c.localName === 'bidiVisual');
      if (!flag) return false;
      const v = flag.getAttributeNS(W, 'val');
      return v === null || v === '' || !['0', 'false', 'off'].includes(v);
    });
  } catch (e) {
    return null;
  }
}

// 2) Apply them to the rendered HTML (must run while it is attached to the page).
function applyWordRtlRules(root, rtlTableFlags) {
  const tables = root.querySelectorAll('article table');
  if (rtlTableFlags && rtlTableFlags.length === tables.length) {
    tables.forEach((t, i) => {
      if (rtlTableFlags[i]) t.setAttribute('dir', 'rtl');
    });
  }
  const noWrap = window.__docxNoWrapCells;
  const cells = root.querySelectorAll('article td');
  if (noWrap && noWrap.length === cells.length) {
    cells.forEach((td, i) => {
      if (!noWrap[i]) return;
      td.style.whiteSpace = 'nowrap';
      td.querySelectorAll('span').forEach((sp) => {
        sp.style.whiteSpace = 'pre';
      });
    });
  }
  // In an RTL Word paragraph, jc="left" means the leading (right) edge and
  // jc="right" means the trailing (left) edge: mirror what the renderer wrote.
  root.querySelectorAll('section.docx p').forEach((p) => {
    const cs = getComputedStyle(p);
    if (cs.direction !== 'rtl') return;
    if (cs.textAlign === 'left' || cs.textAlign === 'start') p.style.textAlign = 'right';
    else if (cs.textAlign === 'right' || cs.textAlign === 'end') p.style.textAlign = 'left';
  });
}

// The renderer only breaks pages at explicit page breaks, so a long letter would run
// over the footer. Split overflowing content onto new pages that repeat the page
// design (background, header, footer), the way Word flows text onto page 2.
// Word puts the footer at the footer distance from the page's bottom edge; the renderer
// stacks it at the top of the bottom margin instead (too high). Pin it where Word puts it.
function placeFooters(root) {
  const footers = window.__docxFooterPts || [];
  root.querySelectorAll('section.docx').forEach((sec, i) => {
    const footerPt = footers[Math.min(i, footers.length - 1)];
    if (footerPt == null) return;
    const footer = sec.querySelector(':scope > footer');
    if (!footer) return;
    const cs = getComputedStyle(sec);
    footer.style.position = 'absolute';
    footer.style.left = cs.paddingLeft;
    footer.style.right = cs.paddingRight;
    footer.style.bottom = footerPt + 'pt';
    footer.style.margin = '0';
    footer.style.minHeight = '0'; // content sits on the footer distance, like Word
    footer.style.zIndex = '1';
  });
}

// Marks of the minutes: a gold bar or a topic row must not be the last thing on a page.
function staysWithNext(el) {
  return el.tagName === 'TABLE'
    ? el.rows.length === 1 && el.rows[0].cells.length === 1
    : el.tagName === 'P' && !el.textContent.trim() && !el.querySelector('img') && !!el.nextElementSibling;
}

// Keep the rows of `table` that end above `limit` and return a table with the others, or null when
// nothing can be split. `alone`: the table starts the page, so its first row may itself be divided.
function splitTable(table, limit, alone) {
  if (!table || table.tagName !== 'TABLE') return null;
  const rows = Array.from(table.rows);
  let at = rows.findIndex((r) => r.getBoundingClientRect().bottom > limit);
  if (at === -1) return null;
  const topicRow = (r) => /^\s*الموضوع\s*\(\s*\d+\s*\)\s*$/.test(r.cells[0]?.textContent || '');
  const fits = at;
  while (at > 0 && (topicRow(rows[at - 1]) || (at === 1 && /^\s*م\s*$/.test(rows[0].cells[0]?.textContent || ''))))
    at--;
  if (at === 0 && alone) at = fits; // the pair is taller than a page: break it after all
  const rest = table.cloneNode(false);
  Array.from(table.children)
    .filter((c) => c.tagName === 'COLGROUP')
    .forEach((c) => rest.append(c.cloneNode(true)));
  if (at === 0) {
    if (!alone) return null;
    const tail = splitRow(rows[0], limit);
    if (!tail) {
      if (rows.length < 2) return null;
      at = 1;
    } else rest.append(tail);
    rows.slice(1).forEach((r) => rest.append(r));
    return rest;
  }
  rows.slice(at).forEach((r) => rest.append(r));
  return rest;
}

// The lines of a row that do not fit, as a second row with the same cells.
function splitRow(row, limit) {
  const tail = row.cloneNode(true);
  let moved = false,
    kept = false;
  Array.from(row.cells).forEach((cell, i) => {
    const lines = Array.from(cell.children);
    const from = lines.findIndex((l) => l.getBoundingClientRect().bottom > limit);
    const twin = tail.cells[i];
    if (from === -1) {
      twin.replaceChildren();
      return;
    }
    if (from > 0) kept = true;
    Array.from(twin.children)
      .slice(0, from)
      .forEach((l) => l.remove());
    lines.slice(from).forEach((l) => l.remove());
    moved = true;
  });
  if (moved && !kept) {
    row.replaceWith(tail);
    return null;
  } // one line taller than the page
  return moved ? tail : null;
}

function paginateSections(root) {
  const sections = Array.from(root.querySelectorAll('section.docx'));
  for (let i = 0; i < sections.length && i < 150; i++) {
    const sec = sections[i];
    sec.style.height = sec.style.minHeight || '842pt';
    sec.style.overflow = 'hidden';
    const art = sec.querySelector(':scope > article');
    if (!art) continue;
    const footer = sec.querySelector(':scope > footer');
    const secRect = sec.getBoundingClientRect();
    const padBottom = parseFloat(getComputedStyle(sec).paddingBottom) || 0;
    // A tall footer reaches above the bottom margin: Word stops the text before it
    const footerText = footer ? Array.from(footer.querySelectorAll('span')).filter((s) => s.textContent.trim()) : [];
    const footerTop =
      footer && footer.offsetHeight && footer.style.position !== 'absolute'
        ? footer.getBoundingClientRect().top
        : Math.min(Infinity, ...footerText.map((s) => s.getBoundingClientRect().top));
    const limit = Math.min(secRect.bottom - padBottom, footerTop) + 1;

    const blocks = Array.from(art.children);
    let cut = blocks.findIndex((el) => el.getBoundingClientRect().bottom > limit);
    if (cut === -1) continue;
    // A table that crosses the page end continues on the next page, row by row
    const rest = splitTable(blocks[cut], limit, cut === 0);
    if (rest) blocks.splice(++cut, 0, rest);
    else {
      if (cut === 0) cut = 1; // a single block taller than a page stays put
      while (cut > 1 && staysWithNext(blocks[cut - 1])) cut--; // a heading never ends a page
    }
    if (cut >= blocks.length) continue;

    const next = sec.cloneNode(true); // same background, header and footer
    next.querySelector(':scope > article').replaceChildren(...blocks.slice(cut));
    sec.after(next);
    sections.splice(i + 1, 0, next);
  }
}

// "Page 1 of 16" fields: the renderer prints the number saved in the file, so fill in the real ones.
function numberPages(root) {
  const pages = Array.from(root.querySelectorAll('section.docx'));
  pages.forEach((sec, i) =>
    sec.querySelectorAll('footer p').forEach((p) => {
      const m = /^\s*Page\s*\d*\s*of\s*\d*\s*$/.exec(p.textContent);
      if (!m) return;
      const spans = Array.from(p.querySelectorAll('span')).filter((s) => !s.children.length);
      spans.slice(1).forEach((s) => {
        s.textContent = '';
      });
      spans[0].textContent = `Page ${i + 1} of ${pages.length}`;
    }),
  );
}

// A QR code placed freely belongs to the page, not to the text: the server names its place in a bookmark
// (_qrbox_<page>_<left>_<top>_<side>, in tenths of a point). It is taken out while the pages are divided.
function takeFreeQr(root) {
  return [...root.querySelectorAll('[id^="_qrbox_"]')].flatMap((mark) => {
    const [, x, y, size] = /^_qrbox_\w+?_(\d+)_(\d+)_(\d+)$/.exec(mark.id) || [];
    const after = [...(mark.closest('p')?.querySelectorAll('img') || [])].find(
      (i) => mark.compareDocumentPosition(i) & Node.DOCUMENT_POSITION_FOLLOWING,
    );
    if (!size || !after) return [];
    const img = document.createElement('img');
    img.src = after.src;
    img.alt = 'QR';
    img.className = 'qr-free';
    img.style.cssText = `position:absolute;left:${x / 10}pt;top:${y / 10}pt;width:${size / 10}pt;height:${size / 10}pt;z-index:3`;
    const holder = after.parentElement;
    after.remove();
    if (holder.tagName === 'DIV' && !holder.children.length) holder.remove();
    return [{ mark, img }];
  });
}

// Turn a .docx into pages inside `host` (used by the letter preview, the minutes and the meeting screen).
async function renderDocxPages(blob, host) {
  blob = await dropUnusedEvenHeaders(blob);
  const flags = await readRtlTableFlags(blob);
  const staging = document.createElement('div');
  staging.style.cssText = 'position:absolute; left:-10000px; top:0; width:' + EXACT_PAGE_WIDTH_PX + 'px;';
  document.body.appendChild(staging);
  try {
    await docx.renderAsync(blob, staging, null, {
      inWrapper: false,
      breakPages: true,
      ignoreLastRenderedPageBreak: true,
      renderHeaders: true,
      renderFooters: true,
      experimental: true,
      useBase64URL: true,
    });
    pinPageBackgrounds(staging);
    applyWordRtlRules(staging, flags);
    placeFooters(staging);
    const codes = takeFreeQr(staging);
    paginateSections(staging);
    codes.forEach(({ mark, img }) => mark.closest('section.docx')?.append(img));
    numberPages(staging);
    host.replaceChildren(...staging.childNodes);
  } finally {
    staging.remove();
  }
}

// "Save PDF": print exactly the rendered pages, A4, no margins, colours kept.
function printDocxPages(inner, name) {
  if (!inner || !inner.querySelector('section.docx')) {
    alert('المعاينة غير جاهزة بعد، انتظر لحظة ثم حاول مرة أخرى.');
    return;
  }
  const title = (name || 'مستند').replace(/[\\/:*?"<>|]+/g, ' ').slice(0, 80);
  const win = window.open('', '_blank');
  if (!win) {
    alert('اسمح بالنوافذ المنبثقة (pop-ups) لهذا الموقع لحفظ PDF.');
    return;
  }
  const doc = win.document;
  doc.open();
  doc.write('<!DOCTYPE html><html><head><meta charset="utf-8"><title></title></head><body></body></html>');
  doc.close();
  doc.title = title;
  const pageCss = doc.createElement('style');
  pageCss.textContent = `
        @page { size: A4; margin: 0; }
        html, body { margin: 0; padding: 0; background: #fff; }
        *, *::before, *::after { box-sizing: border-box; }   /* same box model as the on-page preview */
        * { -webkit-print-color-adjust: exact !important; print-color-adjust: exact !important; }
        /* Each rendered page is exactly one A4 sheet; anything past its edge is clipped
           so a few pixels of overflow can never spill onto an extra blank page. */
        section.docx {
            box-shadow: none !important; margin: 0 !important;
            width: 210mm !important; height: 297mm !important; min-height: 0 !important;
            max-height: 297mm !important; overflow: hidden !important; box-sizing: border-box !important;
            break-inside: avoid; page-break-inside: avoid;
            break-after: page; page-break-after: always;
        }
        section.docx:last-of-type { break-after: auto !important; page-break-after: auto !important; }`;
  doc.head.appendChild(pageCss);
  // Copy the live nodes, never innerHTML: the renderer puts each picture in a <div> inside
  // its <p>, which the HTML parser would split apart (logos lose centring and move down).
  doc.body.replaceChildren(...Array.from(inner.childNodes).map((n) => doc.importNode(n, true)));
  doc.querySelectorAll('.sig-handle, .sig-guide, .edit-spot').forEach((n) => n.remove()); // screen-only frames
  while (doc.body.lastChild && doc.body.lastChild.nodeType === 3) doc.body.lastChild.remove();
  const imgs = Array.from(doc.images);
  Promise.all(
    imgs.map((img) =>
      img.complete
        ? null
        : new Promise((r) => {
            img.onload = img.onerror = r;
          }),
    ),
  ).then(() =>
    setTimeout(() => {
      win.focus();
      win.print();
    }, 300),
  );
}
