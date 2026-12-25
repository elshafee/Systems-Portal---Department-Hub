// Moving a topic in the agenda: it joins the committee it lands in.
window.moveTopic = (topics, from, to) => {
  const list = topics.map(t => ({ id: t.id, section: t.section }));
  const [one] = list.splice(from, 1);
  const after = list[to - 1], before = list[to];
  const near = to > from ? after || before : before || after;       // moving down joins the topic above it, moving up the one below
  if (near && !(after?.section === one.section || before?.section === one.section)) one.section = near.section;
  list.splice(to, 0, one);
  return list;
};
