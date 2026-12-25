// Draws what the room sees: the topic card, voting and attachments. Used by the big screen,
// the members' phones and the small picture in the presenter's console.
(() => {
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const OUTCOME = { accepted: 'موافقة', rejected: 'مرفوض', deferred: 'مؤجل' };
  // The artwork of each department's own letterhead, drawn for a wide screen
  const art = (inner) =>
    `<svg class="room-frame" viewBox="0 0 1600 900" preserveAspectRatio="none" aria-hidden="true">${inner}</svg>`;
  const stripes =
    '<g fill="none" stroke-linejoin="miter"><path d="M1010 -4H1240L1262 9H1420L1610 64" stroke="#b4881a" stroke-width="9"/><path d="M1130 -8H1330L1350 4H1480L1610 34" stroke="#16264f" stroke-width="17"/><path d="M1500 -4L1610 14" stroke="#b4881a" stroke-width="12"/></g>';
  const FRAMES = {
    CSED: art(`<defs><linearGradient id="rg1" x1="0" x2="1"><stop offset="0" stop-color="#C9A84A"/><stop offset="1" stop-color="#8f6418"/></linearGradient></defs>
      <path d="M90 14H1560M130 24H1550M1584 20V560M1574 30V520" stroke="#A98637" stroke-width="3" fill="none"/>
      <path d="M0 690C130 800 420 860 980 900H0Z" fill="#dcd8c8"/><path d="M0 720C120 815 380 868 800 900H0Z" fill="url(#rg1)"/><path d="M0 700C90 815 300 880 560 900H0Z" fill="#0f1c2e"/>`),
    ESSIC:
      art(`<g class="top"><path d="M0 0H700C430 8 120 22 0 92Z" fill="#b4871a"/><path d="M0 0H640C400 5 110 14 0 74Z" fill="#fff"/><path d="M0 0H600C370 3 100 10 0 62Z" fill="#292558"/></g>
      <path d="M0 846C480 868 1040 862 1600 742V900H0Z" fill="#b4871a"/><path d="M0 856C500 880 1080 874 1600 766V900H0Z" fill="#fff"/><path d="M0 864C520 888 1100 882 1600 782V900H0Z" fill="#292558"/>`),
    AIE: art(
      '<g class="top">' +
        stripes +
        '</g>' +
        `<g transform="translate(0 900) scale(1.25 2.1) rotate(180) translate(-1600 0)">${stripes}</g>`,
    ),
  };
  const DESIGN = window.COUNCIL_DESIGN || { code: 'CSED', logos: [] };
  const logos = () => {
    const d = el('div', 'dept-logos');
    DESIGN.logos.forEach((src) => d.append(Object.assign(el('img'), { src, alt: '' })));
    return d;
  };

  const loaded = {};
  const script = (src) =>
    (loaded[src] ||= new Promise((ok, no) => {
      const s = document.createElement('script');
      s.src = src;
      s.onload = ok;
      s.onerror = () => {
        delete loaded[src];
        no(new Error('script'));
      };
      document.head.append(s);
    }));

  class FileView {
    constructor(host, lib) {
      this.host = host;
      this.lib = lib;
      this.key = null;
    }
    close() {
      this.key = null;
      this.observer?.disconnect();
      this.pdf?.destroy();
      this.pdf = null;
      this.host.replaceChildren();
    }
    wait(text) {
      this.host.replaceChildren(Loading.note(text));
    }
    note(text) {
      this.host.replaceChildren(el('p', 'note', text));
    }
    async open(url, ext) {
      if (this.key === url) return;
      this.close();
      this.key = url;
      this.wait('جارٍ فتح المرفق…');
      try {
        if (!['pdf', 'docx', 'jpg', 'jpeg', 'png'].includes(ext)) throw new Error('missing');
        const r = await fetch(url);
        if (!r.ok) throw new Error('missing');
        const blob = await r.blob();
        if (this.key !== url) return;
        if (ext === 'pdf') await this.openPdf(blob, url);
        else if (ext === 'docx') await this.openWord(blob, url);
        else {
          const i = el('img', 'sheet');
          i.alt = '';
          i.src = URL.createObjectURL(blob);
          await i.decode().finally(() => URL.revokeObjectURL(i.src));
          if (this.key === url) this.host.replaceChildren(i);
        }
      } catch (e) {
        console.warn('[attachment]', e);
        if (this.key === url) {
          this.note('تعذر عرض هذا المرفق.');
          this.key = null;
          this.failed = url;
        }
      }
    }
    async openPdf(blob, url) {
      await script(this.lib.pdf);
      pdfjsLib.GlobalWorkerOptions.workerSrc = this.lib.worker;
      const pdf = await pdfjsLib.getDocument({ data: await blob.arrayBuffer(), isEvalSupported: false }).promise;
      if (this.key !== url) return pdf.destroy();
      this.pdf = pdf;
      const first = (await pdf.getPage(1)).getViewport({ scale: 1 });
      if (this.key !== url) return;
      const width = () => Math.min(this.host.clientWidth - 16, 1100);
      const sheets = Array.from({ length: pdf.numPages }, (_, i) => {
        const d = el('div', 'sheet');
        d.dataset.page = i + 1;
        d.style.width = width() + 'px';
        d.style.aspectRatio = first.width + '/' + first.height;
        return d;
      });
      this.host.replaceChildren(...sheets);
      this.observer = new IntersectionObserver(
        (list) =>
          list.forEach(async (x) => {
            if (!x.isIntersecting || x.target.dataset.drawn) return;
            x.target.dataset.drawn = 1;
            const canvas = el('canvas');
            const page = await pdf.getPage(+x.target.dataset.page),
              base = page.getViewport({ scale: 1 });
            x.target.style.aspectRatio = base.width + '/' + base.height;
            const v = page.getViewport({
              scale: (x.target.clientWidth * Math.min(devicePixelRatio || 1, 2)) / base.width,
            });
            canvas.width = v.width;
            canvas.height = v.height;
            await page.render({ canvasContext: canvas.getContext('2d'), viewport: v }).promise.catch(() => {});
            x.target.append(canvas);
          }),
        { root: this.host, rootMargin: '800px' },
      );
      sheets.forEach((s) => this.observer.observe(s));
    }
    async openWord(blob, url) {
      await script(this.lib.zip);
      await script(this.lib.docx);
      await script(this.lib.pages);
      const box = el('div');
      await renderDocxPages(blob, box);
      if (this.key !== url) return;
      box.style.zoom = Math.min(1.35, (this.host.clientWidth - 16) / 794);
      this.host.replaceChildren(box);
    }
    goto(n) {
      const pages = this.host.querySelectorAll('.sheet, section.docx');
      pages[Math.min(n, pages.length) - 1]?.scrollIntoView({
        block: 'start',
        behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
      });
    }
  }

  // Movement: the next topic comes from the left, as a page of an Arabic book, and the previous one from the right
  const still = matchMedia('(prefers-reduced-motion: reduce)');
  const move = (e, frames, ms, delay = 0) => {
    if (e && !still.matches && e.animate)
      e.animate(frames, { duration: ms, delay, easing: 'cubic-bezier(.2,.7,.2,1)', fill: 'backwards' });
  };
  const place = (s) => (s.end || s.status === 'closed' ? 1e6 : s.topic ? s.topic.n || 0.5 : 0);

  // opts: screen (fit the text to the screen, follow the presenter), fileUrl(id), lib, qr
  window.RoomView = class {
    constructor(host, opts) {
      this.o = opts;
      this.host = host;
      host.classList.add('room');
      host.innerHTML =
        (FRAMES[DESIGN.code] || FRAMES.CSED) +
        '<div class="room-head"><b></b><span></span></div><div class="room-main"></div><div class="room-file" hidden><header><div></div><button type="button">العودة للموضوع</button></header><div class="file-pages" tabindex="0"></div></div>';
      this.head = host.querySelector('.room-head');
      this.main = host.querySelector('.room-main');
      this.panel = host.querySelector('.room-file');
      this.main.append(Loading.note('جارٍ تحميل الاجتماع…'));
      this.files = new FileView(this.panel.querySelector('.file-pages'), opts.lib);
      const back = this.panel.querySelector('button');
      back.hidden = !!opts.screen;
      back.onclick = () => {
        this.own = null;
        this.dismissed = this.s?.file;
        this.showFile();
      };
      new ResizeObserver(() => this.fit()).observe(host);
    }
    render(s) {
      const key = JSON.stringify({ ...s, me: null, names: null });
      if (key === this.key) return;
      const before = this.s;
      this.key = key;
      this.s = s;
      if (before?.topic?.id !== s.topic?.id) {
        this.own = null;
        this.dismissed = null;
      }
      if (before?.file !== s.file) {
        this.dismissed = null;
        if (s.file) this.own = null;
      }
      const turn = before && (before.topic?.id !== s.topic?.id || before.status !== s.status || before.end !== s.end);
      const ghost = turn && !still.matches && this.leave();
      this.head.firstChild.textContent = s.name;
      this.head.lastChild.textContent = s.topic?.n ? `${s.topic.n} من ${s.total}` : '';
      this.head.style.visibility = s.topic ? 'visible' : 'hidden';
      this.main.replaceChildren(...(s.topic ? this.card(s) : [this.cover(s)]));
      this.fit();
      this.showFile();
      if (!before) move(this.main, [{ opacity: 0 }, { opacity: 1 }], 350);
      else if (turn) {
        const side = place(s) >= place(before) ? 1 : -1,
          far = this.host.clientWidth * (this.o.screen ? 0.3 : 0.6);
        ghost?.animate([{ opacity: 1 }, { opacity: 0, transform: `translateX(${side * far}px)` }], {
          duration: 190,
          easing: 'ease-in',
          fill: 'forwards',
        });
        move(
          this.main,
          [
            { opacity: 0, transform: `translateX(${-side * far}px)` },
            { opacity: 1, transform: 'none' },
          ],
          420,
          170,
        );
      } else if (s.topic) {
        const a = before.topic,
          b = s.topic;
        if (a.decision !== b.decision)
          move(
            this.main.querySelector('.room-decision'),
            [{ background: '#fff3c9' }, { background: '#fff3c900' }],
            1400,
          );
        if (a.voting !== b.voting || a.outcome !== b.outcome)
          this.main.querySelectorAll('.room-vote > *').forEach((x, i) =>
            move(
              x,
              [
                { opacity: 0, transform: 'translateY(.8em)' },
                { opacity: 1, transform: 'none' },
              ],
              380,
              i * 90,
            ),
          );
      }
      if (s.file && s.page !== before?.page && this.o.screen) this.files.goto(s.page || 1);
    }
    // A picture of what is leaving, laid over the same place while it moves away
    leave() {
      this.host.querySelector('.room-ghost')?.remove();
      const g = this.main.cloneNode(true),
        m = this.main;
      g.classList.add('room-ghost');
      g.setAttribute('aria-hidden', 'true');
      g.inert = true;
      g.style.cssText = `top:${m.offsetTop}px;left:${m.offsetLeft}px;width:${m.offsetWidth}px;height:${m.offsetHeight}px`;
      m.after(g);
      g.scrollTop = m.scrollTop;
      setTimeout(() => g.remove(), 320);
      return g;
    }
    cover(s) {
      const c = el('div', 'room-center'),
        h = el('h1');
      if (s.status === 'closed' || s.end) h.textContent = s.end ? 'انتهت الموضوعات' : 'انتهت الجلسة';
      else {
        h.append('اجتماع المجلس رقم (', el('em', '', s.number), ')');
      }
      c.append(logos(), h, el('p', '', s.name), el('p', '', `جلسة ${s.day}`));
      if (s.status === 'draft') c.append(el('p', '', 'لم تبدأ الجلسة بعد. ستظهر الموضوعات هنا تلقائياً.'));
      if (s.status === 'live' && !s.end && this.o.qr) {
        const i = el('img');
        i.src = this.o.qr;
        i.alt = 'رمز الانضمام';
        c.append(i, el('p', '', 'امسح الرمز للمتابعة والتصويت من هاتفك'));
      }
      return c;
    }
    card(s) {
      const t = s.topic,
        out = [];
      if (t.section) out.push(el('div', 'room-bar', t.section));
      const g = el('div', 'room-table'),
        lab = el('div', 'lab'),
        body = el('div');
      lab.append(el('span', '', 'الموضوع'));
      if (t.n) lab.append(el('span', '', `(${t.n})`));
      body.append(el('div', 'room-title', t.title));
      if (t.files.length) {
        const f = el('div', 'room-files');
        t.files.forEach((x) => {
          if (this.o.screen) return f.append(el('span', 'mute', `📎 ${x.label}`));
          const b = el('button', '', `📎 ${x.label}`);
          b.type = 'button';
          b.onclick = () => {
            this.own = x.id;
            this.dismissed = null;
            this.showFile();
          };
          f.append(b);
        });
        body.append(f);
      }
      const dec = el('div', 'room-decision', t.decision);
      g.append(lab, body, el('div', 'lab gold', 'القرار'), dec);
      out.push(g);
      const v = el('div', 'room-vote');
      if (t.voting === 'open')
        v.append(el('span', 'room-open', 'التصويت مفتوح'), el('span', '', `صوّت ${t.voted} من ${s.voters}`));
      else if (t.votes && t.voted)
        for (const [k, name] of [
          ['yes', 'موافق'],
          ['no', 'غير موافق'],
          ['abstain', 'ممتنع'],
        ]) {
          const x = el('span', k);
          x.append(el('b', 'n', t.votes[k]), ' ' + name);
          v.append(x);
        }
      if (t.outcome) v.append(el('span', 'room-outcome ' + t.outcome, OUTCOME[t.outcome]));
      if (v.childNodes.length) out.push(v);
      return out;
    }
    // On the big screen the text is as large as the space allows
    fit() {
      const w = this.host.clientWidth,
        h = this.host.clientHeight;
      if (!w) return;
      if (!this.o.screen) return this.host.style.setProperty('--s', Math.max(16, Math.min(22, w / 45)) + 'px');
      let s = Math.min(w / 46, h / 24);
      const set = () => this.host.style.setProperty('--s', s + 'px');
      set();
      // also clear of the artwork at the bottom, which is the padding of the main part
      const over = () =>
        this.main.scrollHeight > this.main.clientHeight + 1 ||
        (this.main.lastElementChild &&
          this.main.lastElementChild.getBoundingClientRect().bottom >
            this.main.getBoundingClientRect().bottom - parseFloat(getComputedStyle(this.main).paddingBottom) + 1);
      while (s > 5 && over()) {
        s *= 0.95;
        set();
      }
    }
    showFile() {
      const t = this.s?.topic;
      const id = this.own || (this.s?.file && this.s.file !== this.dismissed ? this.s.file : null),
        f = t?.files.find((x) => x.id === id);
      if (f && this.panel.hidden)
        move(
          this.panel,
          [
            { opacity: 0, transform: 'translateY(40px)' },
            { opacity: 1, transform: 'none' },
          ],
          320,
        );
      this.panel.hidden = !f;
      if (!f) return this.files.close();
      const title = this.panel.querySelector('header div');
      title.replaceChildren(el('small', '', `${t.n ? `الموضوع (${t.n})` : 'الموضوع'} · `), f.label);
      const url = this.o.fileUrl(f.id);
      this.files.open(url, f.ext).then(() => {
        if (this.o.screen && this.s.file === f.id && this.s.page > 1) this.files.goto(this.s.page);
      });
    }
  };
})();
