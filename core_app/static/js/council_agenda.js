// Ordering the agenda, for the preparation page, the live session and the older councils.

// Moving a topic: it joins the committee it lands in, or the one named.
window.moveTopic = (topics, from, to, section) => {
  const list = topics.map((t) => ({ id: t.id, section: t.section }));
  const [one] = list.splice(from, 1);
  const after = list[to - 1],
    before = list[to];
  const near = to > from ? after || before : before || after; // moving down joins the topic above it, moving up the one below
  if (section != null) one.section = section;
  else if (near && !(after?.section === one.section || before?.section === one.section)) one.section = near.section;
  list.splice(to, 0, one);
  return list;
};

// Moving a whole committee past its neighbour. at: the place of its first topic; step: -1 up, 1 down.
window.moveCommittee = (topics, at, step) => {
  const groups = [];
  topics.forEach((t, i) => {
    if (!i || t.section !== topics[i - 1].section) groups.push([]);
    groups.at(-1).push({ id: t.id, section: t.section, i });
  });
  const from = groups.findIndex((g) => g[0].i === at),
    to = from + step;
  if (from < 0 || to < 0 || to >= groups.length) return null;
  groups.splice(to, 0, ...groups.splice(from, 1));
  return groups.flat().map(({ id, section }) => ({ id, section }));
};

// Dragging by the handle, with a mouse, a pen or a finger.
// drop(from, to, previous): places among `item`, and the element that will stand above the moved one.
window.sortable = (box, { item, grip, drop }) => {
  const scroller = () => {
    for (let e = box; e && e !== document.body; e = e.parentElement)
      if (/auto|scroll/.test(getComputedStyle(e).overflowY) && e.scrollHeight > e.clientHeight + 1) return e;
    return document.scrollingElement;
  };
  box.addEventListener('pointerdown', (e) => {
    const handle = e.target.closest(grip),
      row = handle?.closest(item);
    if (!row || e.button || !box.contains(row)) return;
    e.preventDefault();
    handle.setPointerCapture(e.pointerId);
    const line = document.createElement('div'),
      moving = scroller(),
      page = moving === document.scrollingElement;
    line.className = 'drop-line';
    let y = e.clientY,
      started = false,
      frame = 0,
      place = null;

    function find() {
      const parts = [...box.children].filter((c) => c !== line);
      const first = parts.findIndex((c) => c.matches(item)); // never above the first committee's name
      let next = parts.find((c, i) => {
        const r = c.getBoundingClientRect();
        return i >= first && y < r.top + r.height / 2;
      });
      const at = next ? parts.indexOf(next) : parts.length;
      const rows = parts.filter((c) => c.matches(item));
      const from = rows.indexOf(row);
      const above = parts.slice(0, at).filter((c) => c.matches(item)).length;
      let previous = parts[at - 1];
      if (previous === row) previous = parts[at - 2]; // stays where it was
      place = { from, to: above > from ? above - 1 : above, previous };
      const edge = next ? next.getBoundingClientRect().top : parts.at(-1).getBoundingClientRect().bottom;
      line.style.top = `${edge - box.getBoundingClientRect().top + box.scrollTop - box.clientTop}px`;
    }
    function follow() {
      const r = page ? { top: 0, bottom: innerHeight } : moving.getBoundingClientRect();
      const top = Math.max(r.top, 0) + 70 - y,
        bottom = y - Math.min(r.bottom, innerHeight) + 70;
      if (top > 0) moving.scrollTop -= Math.min(top / 4, 16);
      else if (bottom > 0) moving.scrollTop += Math.min(bottom / 4, 16);
      find();
      frame = requestAnimationFrame(follow);
    }
    const move = (ev) => {
      if (!started && Math.abs(ev.clientY - e.clientY) < 5) return;
      y = ev.clientY;
      if (started) return;
      started = true;
      row.classList.add('drag');
      box.append(line);
      follow();
    };
    let cancelled = false;
    const escape = (ev) => {
      if (ev.key !== 'Escape') return;
      cancelled = true;
      handle.releasePointerCapture(e.pointerId);
    };
    const stop = () => {
      cancelAnimationFrame(frame);
      if (started && !cancelled) find();
      line.remove();
      row.classList.remove('drag');
      handle.removeEventListener('pointermove', move);
      removeEventListener('keydown', escape);
      if (started && !cancelled) drop(place.from, place.to, place.previous);
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointercancel', () => (cancelled = true), { once: true });
    handle.addEventListener('lostpointercapture', stop, { once: true });
    addEventListener('keydown', escape);
  });
};
