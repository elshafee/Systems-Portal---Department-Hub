// Shows that the page is working: a thin line at the top, and a spinner on the pressed button.
// const done = Loading.start(button); … done();
window.Loading = (() => {
  let running = 0, bar, timer, pressed = null, pressedAt = 0;
  document.addEventListener('click', e => { pressed = e.target.closest?.('button, a.btn') || null; pressedAt = Date.now(); }, true);

  function start(button) {
    if (button === undefined && Date.now() - pressedAt < 400) button = pressed;
    button?.classList.add('is-loading'); button?.setAttribute('aria-busy', 'true');
    if (!running++) timer = setTimeout(() => {          // quick answers do not flash the line
      bar ||= Object.assign(document.createElement('div'), { className: 'load-bar' });
      bar.setAttribute('role', 'progressbar'); bar.setAttribute('aria-label', 'جارٍ التحميل');
      (document.querySelector('dialog[open]') || document.body).append(bar);
    }, 200);
    let ended = false;
    return () => {
      if (ended) return; ended = true;
      button?.classList.remove('is-loading'); button?.removeAttribute('aria-busy');
      if (!--running) { clearTimeout(timer); bar?.remove(); }
    };
  }
  // "loading…" with a spinner, for a place that is still empty
  function note(text) {
    const p = document.createElement('p'); p.className = 'load-note'; p.setAttribute('role', 'status');
    p.append(Object.assign(document.createElement('span'), { className: 'load-spin' }), text); return p;
  }
  // Moving to another page: the line stays until the new page replaces this one
  const leaving = [];
  const leave = button => { const done = start(button); leaving.push(done); setTimeout(done, 20000); };
  addEventListener('pageshow', () => leaving.splice(0).forEach(f => f()));
  document.addEventListener('click', e => {
    const a = e.target.closest?.('a[href]');
    if (!a || e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || a.target || a.origin !== location.origin) return;
    if (a.getAttribute('href').startsWith('#') || /^\/(download|documents\/export)|\.docx$/.test(a.pathname)) return;
    leave(a.classList.contains('btn') ? a : null);
  });
  document.addEventListener('submit', e => { if (!e.defaultPrevented && !e.target.target) leave(e.submitter); });
  return { start, note, leave };
})();
