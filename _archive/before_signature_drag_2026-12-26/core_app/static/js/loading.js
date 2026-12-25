// Shows that the page is working: a thin line at the top, a spinner on the pressed button, and the ESSIC mark when it takes longer.
// const done = Loading.start(button); … done();
window.Loading = (() => {
  // Read once and kept in the page, so that a slow connection never delays the indicator itself
  let MARK = new URL('../assets/essic_loader.svg?d=2', document.currentScript.src).href;
  fetch(MARK)
    .then((r) => (r.ok ? r.text() : Promise.reject()))
    .then((t) => {
      MARK = 'data:image/svg+xml,' + encodeURIComponent(t);
    })
    .catch(() => {});
  const make = (tag, cls, ...kids) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    n.append(...kids);
    return n;
  };
  const mark = () => Object.assign(document.createElement('img'), { src: MARK, alt: '' });
  const by = () => make('span', 'essic-by', 'Developed by', make('b', '', 'ESSIC'));
  function card(kind) {
    const c = make('div', 'load-card ' + kind, mark(), by());
    c.setAttribute('aria-hidden', 'true');
    (document.querySelector('dialog[open]') || document.body).append(c);
    return c;
  }
  let running = 0,
    bar,
    slow,
    shown,
    timer,
    pressed = null,
    pressedAt = 0;
  document.addEventListener(
    'click',
    (e) => {
      pressed = e.target.closest?.('button, a.btn') || null;
      pressedAt = Date.now();
    },
    true,
  );

  function start(button) {
    if (button === undefined && Date.now() - pressedAt < 400) button = pressed;
    button?.classList.add('is-loading');
    button?.setAttribute('aria-busy', 'true');
    if (!running++)
      timer = setTimeout(() => {
        // quick answers do not flash the line
        bar ||= Object.assign(document.createElement('div'), { className: 'load-bar' });
        bar.setAttribute('role', 'progressbar');
        bar.setAttribute('aria-label', 'جارٍ التحميل');
        (document.querySelector('dialog[open]') || document.body).append(bar);
        slow = setTimeout(() => {
          if (!document.querySelector('.load-note, .load-card')) shown = card('small');
        }, 500);
      }, 200);
    let ended = false;
    return () => {
      if (ended) return;
      ended = true;
      button?.classList.remove('is-loading');
      button?.removeAttribute('aria-busy');
      if (!--running) {
        clearTimeout(timer);
        clearTimeout(slow);
        bar?.remove();
        shown?.remove();
      }
    };
  }
  // "loading…" with a spinner, for a place that is still empty
  function note(text) {
    const p = document.createElement('p');
    p.className = 'load-note';
    p.setAttribute('role', 'status');
    p.append(mark(), make('span', '', text), by());
    return p;
  }
  // Moving to another page: the line stays until the new page replaces this one
  const leaving = [];
  const leave = (button) => {
    const done = start(button);
    let big;
    const wait = setTimeout(() => {
      shown?.remove();
      big = card('page');
    }, 350);
    const end = () => {
      clearTimeout(wait);
      big?.remove();
      done();
    };
    leaving.push(end);
    setTimeout(end, 20000);
  };
  addEventListener('pageshow', () => leaving.splice(0).forEach((f) => f()));
  document.addEventListener('click', (e) => {
    const a = e.target.closest?.('a[href]');
    if (
      !a ||
      e.defaultPrevented ||
      e.button ||
      e.ctrlKey ||
      e.metaKey ||
      e.shiftKey ||
      a.target ||
      a.hasAttribute('download') ||
      a.origin !== location.origin
    )
      return;
    if (
      a.getAttribute('href').startsWith('#') ||
      /^\/(download|documents\/export|uploads\/|incoming\/\d+\/file)|\.docx$/.test(a.pathname)
    )
      return;
    leave(a.classList.contains('btn') ? a : null);
  });
  document.addEventListener('submit', (e) => {
    if ((window.LOAD_FORMS || e.target.method === 'get') && !e.defaultPrevented && !e.target.target) leave(e.submitter);
  });
  return { start, note, leave };
})();
