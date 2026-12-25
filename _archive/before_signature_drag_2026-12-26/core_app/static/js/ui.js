// The adjustable frame: the menu as icons or in full, its labels, and the quick search (Ctrl/⌘ K)
(() => {
  const root = document.documentElement,
    $ = (id) => document.getElementById(id);
  const menu = $('sideMenu'),
    button = $('menuBtn'),
    narrow = matchMedia('(max-width: 768px)'),
    middle = matchMedia('(max-width: 1100px)');
  const kept = (v) => {
    try {
      if (v === undefined) return localStorage.getItem('sideMini');
      localStorage.setItem('sideMini', v);
    } catch {
      return null;
    }
  };
  const say = () =>
    button.setAttribute(
      'aria-expanded',
      narrow.matches ? menu.classList.contains('open') : !root.classList.contains('mini'),
    );
  const open = (on) => {
    menu.classList.toggle('open', on);
    say();
  };
  button.addEventListener('click', (e) => {
    e.stopPropagation();
    if (narrow.matches) return open(!menu.classList.contains('open'));
    kept(root.classList.toggle('mini') ? '1' : '0');
    say();
    tip.hidden = true;
    setTimeout(() => dispatchEvent(new Event('resize')), 300); // previews measure their width again
  });
  document.addEventListener('click', (e) => {
    if (!menu.contains(e.target)) open(false);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') open(false);
  });
  middle.addEventListener('change', () => {
    if (kept() === null) root.classList.toggle('mini', middle.matches);
    say();
  });
  say();

  // The name of a menu icon while the menu is small
  const tip = document.body.appendChild(
    Object.assign(document.createElement('div'), { className: 'side-tip', hidden: true }),
  );
  const links = [...menu.querySelectorAll('.sidebar-nav a')];
  const name = (a) => a.textContent.trim().replace(/\s+/g, ' ');
  for (const a of links) {
    const on = () => {
        if (!root.classList.contains('mini') || narrow.matches) return;
        const r = a.getBoundingClientRect();
        tip.textContent = name(a);
        tip.style.cssText = `left:${r.right + 12}px;top:${r.top + r.height / 2}px`;
        tip.hidden = false;
      },
      off = () => {
        tip.hidden = true;
      };
    a.addEventListener('mouseenter', on);
    a.addEventListener('focus', on);
    a.addEventListener('mouseleave', off);
    a.addEventListener('blur', off);
  }
  menu.querySelector('.sidebar-nav').addEventListener(
    'scroll',
    () => {
      tip.hidden = true;
    },
    { passive: true },
  );

  // Quick search
  const box = $('goto'),
    field = box.querySelector('input'),
    list = box.querySelector('ul');
  if (/Mac|iPhone|iPad/.test(navigator.platform)) document.querySelector('.find-btn kbd').textContent = '⌘ K';
  const icon = (a) => a.querySelector('i')?.className || 'bi bi-arrow-left';
  const all = [
    ...links.map((a) => ({ a, icon: icon(a), text: a.dataset.ar, note: name(a) })),
    ...[...document.querySelectorAll('.offices .office')].map((a) => ({
      a,
      icon: icon(a),
      text: name(a),
      note: 'جهة',
    })),
  ];
  const plain = (s) =>
    s
      .toLowerCase()
      .replace(/[أإآ]/g, 'ا')
      .replace(/ة/g, 'ه')
      .replace(/ى/g, 'ي')
      .replace(/[\u064b-\u0652]/g, '');
  let found = [],
    at = 0;
  const mark = () => {
    [...list.children].forEach((li, i) => li.setAttribute('aria-selected', i === at));
    field.setAttribute('aria-activedescendant', found.length ? 'goto-' + at : '');
    list.children[at]?.scrollIntoView({ block: 'nearest' });
  };
  const draw = () => {
    const typed = field.value.trim(),
      words = plain(typed)
        .split(/\s+/)
        .map((w) => (w.length > 3 ? w.replace(/^ال/, '') : w))
        .filter(Boolean);
    found = all.filter((x) => words.every((w) => plain(x.text + ' ' + x.note).includes(w)));
    if (typed)
      found.push({
        icon: 'bi bi-search',
        text: `ابحث في سجل الخطابات عن «${typed}»`,
        note: '',
        go: box.dataset.documents + '?find=' + encodeURIComponent(typed),
      });
    at = 0;
    list.replaceChildren(
      ...found.map((x, i) => {
        const li = document.createElement('li'),
          ic = document.createElement('i'),
          b = document.createElement('span'),
          s = document.createElement('small');
        li.id = 'goto-' + i;
        li.setAttribute('role', 'option');
        ic.className = x.icon;
        b.textContent = x.text;
        s.textContent = x.note;
        li.append(ic, b, s);
        li.onclick = () => go(x);
        li.onmousemove = () => {
          if (at !== i) {
            at = i;
            mark();
          }
        };
        return li;
      }),
    );
    mark();
  };
  const go = (x) => {
    box.close();
    if (x.a) x.a.click();
    else location.href = x.go;
  };
  const ask = () => {
    if (box.open) return;
    tip.hidden = true;
    field.value = '';
    draw();
    box.showModal();
    field.focus();
  };
  document.querySelector('.find-btn').addEventListener('click', ask);
  field.addEventListener('input', draw);
  field.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (found.length) at = (at + (e.key === 'ArrowDown' ? 1 : -1) + found.length) % found.length;
      mark();
    } else if (e.key === 'Enter' && !e.isComposing && found[at]) {
      e.preventDefault();
      go(found[at]);
    }
  });
  box.addEventListener('click', (e) => {
    if (e.target === box) box.close();
  });
  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.code === 'KeyK' && !e.target.isContentEditable) {
      e.preventDefault();
      ask();
    }
  });

  // Rows of a list follow one another while the page opens
  document
    .querySelectorAll('.table-custom tbody, .rg-table tbody')
    .forEach((b) => [...b.children].slice(0, 14).forEach((r, i) => r.style.setProperty('--n', i)));
  setTimeout(() => root.classList.remove('enter'), 1100);
})();
