/* Scans in the browser: photos to PDF, and big PDFs to lighter ones. Needs vendor/pdf (pdfjsLib). */
const ScanPdf = (() => {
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

  async function imagePage(file) {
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
    return { jpeg: await toJpeg(c, 0.88), pw: c.width, ph: c.height, w: c.width * fit, h: c.height * fit };
  }
  async function imageFilesToPdf(files) {
    const pages = [];
    for (const file of files) pages.push(await imagePage(file));
    return imagesToPdf(pages);
  }
  const imageFileToPdf = (file) => imageFilesToPdf([file]);

  /* Redraw a scan that is too big to upload as lighter page images. */
  async function shrink(pdf, maxBytes) {
    for (const [dpi, q] of [
      [200, 0.7],
      [150, 0.65],
      [120, 0.55],
      [100, 0.45],
    ]) {
      const pages = [];
      let total = 0;
      for (let i = 1; i <= pdf.numPages && total < maxBytes; i++) {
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
      if (total < maxBytes) return imagesToPdf(pages);
    }
    throw new Error('الملف كبير جداً. قسّمه إلى ملفات أصغر أو امسحه بدقة أقل (150‎ dpi).');
  }


  /* One page as a JPEG that is sharp enough to read, no more than `most` pixels high. */
  async function pagePicture(pdf, number, most = 1700) {
    const page = await pdf.getPage(number);
    const base = page.getViewport({ scale: 1 });
    const viewport = page.getViewport({ scale: most / Math.max(base.width, base.height) });
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(viewport.width);
    canvas.height = Math.round(viewport.height);
    await page.render({ canvasContext: canvas.getContext('2d'), viewport }).promise;
    const jpeg = await toJpeg(canvas, 0.82);
    canvas.width = 0;
    page.cleanup();
    return new Blob([jpeg], { type: 'image/jpeg' });
  }

  return { openPdf, toJpeg, imageFileToPdf, imageFilesToPdf, shrink, pagePicture };
})();
