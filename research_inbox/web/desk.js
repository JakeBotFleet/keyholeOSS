import { citations, evidenceThread, project, rows, subway } from './case.mjs';

const $ = id => document.getElementById(id);
const tree = $('tree'), main = $('question'), feed = $('feed');
const viewport = $('viewport'), network = $('network');
const collapsed = new Set();
const verbs = {
  propose: 'Opened question', revise: 'Revised wording', move: 'Moved question',
  challenge: 'Challenged', evidence: 'Added evidence', lead: 'Shared a lead',
  working: 'Started exploring', finished: 'Finished a search', handoff: 'Handed off',
  negative_result: 'Reported no match', track: 'Started tracking', park: 'Parked',
  reopen: 'Reopened', decline: 'Declined',
};
let events = [], signals = [], nodes = new Map(), selected, highlight;
let filter = 'all', tab = 'History', replay = null;

function add(parent, tag, cls, text = '') {
  const el = document.createElement(tag);
  el.className = cls;
  el.textContent = text;
  parent.append(el);
  return el;
}

function icon(parent, name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const use = document.createElementNS(svg.namespaceURI, 'use');
  use.setAttribute('href', '#' + name);
  svg.setAttribute('aria-hidden', 'true');
  svg.append(use);
  parent.append(svg);
}

function avatar(parent, actor) {
  const name = actor.split('/')[1];
  const color = [...actor].reduce((n, c) => n + c.charCodeAt(0), 0) % 6;
  const el = add(parent, 'span', `avatar color${color}`, name[0].toUpperCase());
  el.title = actor;
  el.setAttribute('aria-hidden', 'true');
}

function time(parent, event) {
  const el = add(parent, 'time', '', event.at.slice(11, 16));
  el.dateTime = event.at;
  el.title = event.at.slice(0, 19).replace('T', ' ') + ' UTC';
}

function pane(name) {
  document.body.dataset.pane = name;
  for (const button of $('panes').children) {
    button.setAttribute('aria-pressed', button.dataset.pane === name);
  }
}

function reveal(id, eventId, origin) {
  selected = id;
  highlight = eventId;
  if (origin !== main || tab !== 'Evidence' || !$('entry-' + eventId)) tab = 'History';
  if (!$('row-' + id)) {
    filter = 'all';
    $('searchBox').value = '';
    let parent = nodes.get(id).current.parents[0];
    while (parent) {
      collapsed.delete(parent.id);
      parent = nodes.get(parent.id).current.parents[0];
    }
  }
  pane(origin === network ? 'map' : 'question');
  drawTree();
  drawMap();
  drawQuestion();
  feed.querySelector('.picked')?.classList.remove('picked');
  if (eventId) $('feed-' + eventId)?.classList.add('picked');
  const row = $('row-' + id);
  (row?.querySelector('.hit.current') || row)?.scrollIntoView({ block: 'nearest' });
  locate();
  if (origin === network) $('stop-' + id).focus({ preventScroll: true });
  else if (origin === tree && row?.offsetWidth) row.focus({ preventScroll: true });
  else (main.querySelector('.picked') || main.querySelector('h1')).focus({ preventScroll: true });
  focusEntry();
}

function focusEntry() {
  main.scrollTop = 0;
  if (highlight) $('entry-' + highlight)?.scrollIntoView({ block: 'nearest' });
}

function toggle(id) {
  if (collapsed.has(id)) collapsed.delete(id);
  else collapsed.add(id);
  drawTree();
  $('row-' + id).focus();
}

function drawTree() {
  for (const b of $('filters').children) b.setAttribute('aria-pressed', filter === b.dataset.filter);
  const focused = tree.contains(document.activeElement) ? document.activeElement.id : null;
  const query = $('searchBox').value.trim();
  const visible = rows(nodes, collapsed, filter, query);
  $('total').textContent = query || filter !== 'all' ? `${visible.length} / ${nodes.size}` : nodes.size;
  tree.replaceChildren();
  if (!visible.length) {
    const msg = !nodes.size ? 'No questions yet.' : filter === 'working' && !$('searchBox').value
      ? 'No active searches right now.' : 'No matching questions.';
    add(tree, 'p', 'empty', msg);
    if (focused) $('searchBox').focus();
    return;
  }
  for (const { node, depth, nested, hits } of visible) {
    const expandable = nested > 0;
    const row = add(tree, 'div', 'row');
    row.id = 'row-' + node.id;
    row.tabIndex = -1;
    row.onfocus = () => {
      const previous = tree.querySelector('[tabindex="0"]');
      if (previous) previous.tabIndex = -1;
      row.tabIndex = 0;
    };
    row.setAttribute('role', 'treeitem');
    row.setAttribute('aria-selected', node.id === selected);
    row.setAttribute('aria-level', depth + 1);
    const guides = add(row, 'span', 'guides');
    guides.style.width = Math.min(depth, 6) * 15 + 'px';
    const control = add(row, 'span', 'toggle');
    if (expandable) {
      row.setAttribute('aria-expanded', !collapsed.has(node.id));
      icon(control, 'arrow');
    }
    const label = add(row, 'span', 'label');
    label.title = node.current.statement;
    add(label, 'span', 'clamp', node.current.statement);
    const meta = add(label, 'span', 'meta');
    add(meta, 'span', 'number', `Q${node.number}`);
    if (node.citationCount) {
      icon(meta, 'pages');
      meta.append(`${node.citationCount}`);
      meta.title = `${node.citationCount} citations`;
    }
    if (node.active.size) add(meta, 'span', 'active', `${node.active.size} active`);
    if (collapsed.has(node.id) && expandable) add(meta, 'span', '', `+${nested}`);
    if (nested !== null && nested < node.children.length) {
      const joins = node.children.filter(n => n.current.parents[0].id !== node.id);
      const badge = add(meta, 'span', 'cited', joins.length === 1 ? `Joins Q${joins[0].number}` : `${joins.length} joins`);
      badge.title = 'Also leads to questions under another parent. See Branches or Map.';
    }
    for (const { event, text, index } of hits || []) {
      const hit = add(label, 'span', 'hit clamp' + (event.id === highlight ? ' current' : ''));
      hit.dataset.event = event.id;
      hit.title = `${verbs[event.kind]} · r${event.revision} · ${event.actor}`;
      add(hit, 'span', 'number', `r${event.revision} `);
      if (node.earlier.has(event.revision)) add(hit, 'span', 'earlier', 'Earlier wording · ');
      const start = index > 26 ? text.indexOf(' ', index - 26) + 1 : 0;
      const left = start && start <= index ? start : Math.max(0, index - 26);
      hit.append((left ? '…' : '') + text.slice(left, index));
      if (query) add(hit, 'mark', '', text.slice(index, index + query.length));
      hit.append(text.slice(index + query.length));
    }
    const latest = hits?.at(-1).event.id;
    row.onclick = e => expandable && control.contains(e.target) ? toggle(node.id)
      : reveal(node.id, e.target.closest('.hit')?.dataset.event || latest, tree);
    row.onkeydown = e => {
      if (e.altKey || e.metaKey || e.ctrlKey) return;
      if (hits && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) {
        e.preventDefault();
        const current = hits.findIndex(hit => hit.event.id === highlight);
        const index = current + (e.key === 'ArrowRight' ? 1 : -1);
        reveal(node.id, hits[index]?.event.id || (index < 0 ? latest : hits[0].event.id), tree);
        return;
      }
      let target;
      switch (e.key) {
        case 'ArrowUp': target = row.previousElementSibling; break;
        case 'ArrowDown': target = row.nextElementSibling; break;
        case 'Home': target = tree.firstElementChild; break;
        case 'End': target = tree.lastElementChild; break;
        case 'ArrowLeft':
          if (expandable && !collapsed.has(node.id)) toggle(node.id);
          else if (depth) target = $('row-' + node.current.parents[0].id);
          break;
        case 'ArrowRight':
          if (expandable && collapsed.has(node.id)) toggle(node.id);
          else if (expandable) target = row.nextElementSibling;
          break;
        case 'Enter': case ' ': reveal(node.id, latest, tree); break;
        default: return;
      }
      e.preventDefault();
      target?.focus();
    };
  }
  const stop = (focused && $(focused)) || $('row-' + selected) || tree.firstElementChild;
  stop.tabIndex = 0;
  if (focused) stop.focus({ preventScroll: true });
}

const pitch = 228, spacing = 144;
let zoom, scale;

function locate() {
  $('stop-' + selected)?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}

function sizeMap() {
  if (!viewport.clientWidth || !nodes.size) return;
  const fit = Math.min(viewport.clientWidth / network.offsetWidth, viewport.clientHeight / network.offsetHeight, 1.2);
  scale = zoom === 'fit' ? fit : zoom ?? (fit < .7 ? .84 : Math.min(1, fit));
  network.style.zoom = scale;
  network.classList.toggle('compact', scale < .7);
  $('scale').textContent = `${Math.round(scale * 100)}%`;
  $('minus').disabled = scale <= .35;
  $('plus').disabled = scale >= 1.6;
}

function rail(points) {
  // Separate parallel branches as they leave a stop and reunite at a join.
  function offset(group, point) {
    const i = group.indexOf(point) - (group.length - 1) / 2;
    return i * Math.min(6, 22 / group.length);
  }
  let d = `M${points[0].x} ${points[0].y}`;
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1], b = points[i];
    const out = offset(a.outgoing, b), into = offset(b.incoming, a);
    const y = a.y + out, end = b.y + into;
    const turn = a.x + pitch / 2 + (into - out) * Math.sign(end - y);
    const r = Math.min(21, Math.abs(end - y) / 2), dy = Math.sign(end - y) * r;
    if (r < 10) {
      d += ` L${a.x + 14} ${y} C${turn} ${y} ${turn} ${end} ${b.x - 14} ${end} L${b.x} ${b.y}`;
      continue;
    }
    d += ` L${a.x + 14} ${y} H${turn - r} Q${turn} ${y} ${turn} ${y + dy}`
      + ` V${end - dy} Q${turn} ${end} ${turn + r} ${end} H${b.x - 14} L${b.x} ${b.y}`;
  }
  return d;
}

function drawMap() {
  const focused = network.contains(document.activeElement) ? document.activeElement.id : null;
  network.replaceChildren();
  $('preview').replaceChildren();
  $('preview').hidden = !nodes.size;
  $('summary').textContent = $('scale').textContent = '';
  for (const b of $('map').querySelectorAll('.zoom button')) b.disabled = !nodes.size;
  if (!nodes.size) {
    network.removeAttribute('style');
    return add(network, 'p', 'empty', 'No questions yet.');
  }
  if (!viewport.clientWidth) return;
  const { columns, height, routes, stops } = subway(nodes, selected);
  const all = [...nodes.values()];
  const leaves = all.filter(n => !n.children.length).length;
  const joins = all.filter(n => n.current.parents.length > 1).length;
  $('summary').textContent = `${nodes.size} ${nodes.size === 1 ? 'question' : 'questions'}  ·  `
    + `${leaves} ${leaves === 1 ? 'leaf' : 'leaves'}  ·  ${joins} ${joins === 1 ? 'join' : 'joins'}`;
  const current = nodes.get(selected);
  const event = current.history.find(e => e.id === highlight);
  add($('preview'), 'span', 'number', `Q${current.number}`);
  add($('preview'), 'span', 'clamp', event ? `${verbs[event.kind]} · r${event.revision}: ${event.body}` : current.current.statement);
  icon($('preview'), 'arrow');
  network.style.width = pitch * columns.length + 'px';
  network.style.height = spacing * height + 24 + 'px';
  const tracks = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  tracks.setAttribute('aria-hidden', 'true');
  network.append(tracks);
  const colors = ['#73c7ff', '#b59aff', '#5ed8b2', '#f3bd69', '#f38fa5', '#6edbe1'];
  for (const column of columns) {
    for (const point of column) {
      point.x = (point.col + .5) * pitch;
      point.y = point.row * spacing + 41;
      point.incoming.sort((a, b) => a.row - b.row);
      point.outgoing.sort((a, b) => a.row - b.row);
      const node = point.node;
      if (!node) continue;
      const parent = stops.get(node.current.parents[0]?.id);
      point.color = !parent ? '#ff994e' : parent.col && parent.node.children[0] === node
        ? parent.color : colors[(node.number + colors.length - 2) % colors.length];
      const button = add(network, 'button', 'station');
      button.id = 'stop-' + node.id;
      button.style.left = point.x + 'px';
      button.style.top = point.y + 'px';
      button.style.setProperty('--route', point.color);
      button.classList.toggle('dim', !point.up && !point.down);
      button.setAttribute('aria-pressed', node.id === selected);
      button.title = node.current.statement;
      const joined = node.current.parents.length > 1;
      const pin = add(button, 'span', joined ? 'pin join' : 'pin', `Q${node.number}`);
      if (node.moved) add(pin, 'span', 'moved', 'Moved');
      if (node.active.size) pin.dataset.active = node.active.size;
      add(button, 'span', 'clamp', node.current.statement);
      const meta = add(button, 'span', 'meta');
      if (joined) add(meta, 'span', 'transfer', `${node.current.parents.length} parents`);
      const count = node.citationCount;
      if (count) {
        icon(meta, 'pages');
        meta.append(joined || node.active.size ? `${count}` : `${count} ${count === 1 ? 'citation' : 'citations'}`);
      }
      if (node.active.size) add(meta, 'span', 'active', `${node.active.size} active`);
      button.onclick = () => reveal(node.id, null, network);
    }
  }
  for (const { from, to, points, revision } of routes) {
    const path = document.createElementNS(tracks.namespaceURI, 'path');
    path.setAttribute('d', rail(points));
    path.setAttribute('stroke', to.incoming.length > 1 ? from.color : to.color);
    const label = document.createElementNS(tracks.namespaceURI, 'title');
    label.textContent = `Q${from.node.number} · r${revision} → Q${to.node.number}`;
    path.append(label);
    if (from.down || to.up) tracks.append(path);
    else {
      path.classList.add('dim');
      tracks.prepend(path);
    }
  }
  sizeMap();
  if (focused) $(focused)?.focus({ preventScroll: true });
}

function jump(parent, ref, prefix) {
  const node = nodes.get(ref.id);
  const target = node.history[ref.revision - 1];
  const button = add(parent, 'button', 'jump');
  button.id = `${parent.closest('.entry')?.id || 'review'}-${prefix.replaceAll(' ', '-')}-${target.id}`;
  icon(button, 'branch');
  add(button, 'span', 'number', `${prefix} Q${node.number} · r${ref.revision}`);
  const wording = target.responds_to ? node.earlier.get(ref.revision) ?? node.current.statement : target.statement;
  add(button, 'span', 'linkTitle', wording);
  button.onclick = () => reveal(node.id, target.id);
}

function citation(parent, source, id) {
  const box = add(parent, 'div', 'citation');
  add(box, 'blockquote', '', `“${source.quote}”`);
  const link = add(box, 'a', 'source');
  link.id = 'citation-' + id;
  const url = new URL(source.url);
  link.href = url.href;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  icon(link, 'pages');
  add(link, 'span', '', source.locator);
  icon(link, 'out');
  const meta = add(box, 'div', 'meta', url.hostname);
  if (source.resolved_url && source.resolved_url !== source.url) {
    const resolved = new URL(source.resolved_url);
    const target = add(meta, 'a', 'source', `→ ${resolved.hostname}`);
    target.id = 'resolved-' + id;
    target.href = resolved.href;
    target.target = '_blank';
    target.rel = 'noopener noreferrer';
  }
  add(meta, 'span', '', `· Accessed ${source.accessed}`);
  if (source.captured) add(meta, 'span', '', `· Captured ${source.captured}`);
  if (source.printed) add(meta, 'span', '', `· Printed ${source.printed}`);
  if (source.sha256) add(box, 'div', 'digest', `SHA-256 ${source.sha256}`);
}

function entry(parent, node, event) {
  const prev = node.history[event.revision - 2];
  const line = add(parent, 'article', 'entry' + (highlight === event.id ? ' picked' : ''));
  line.id = 'entry-' + event.id;
  line.tabIndex = -1;
  avatar(line, event.actor);
  const card = add(line, 'div', 'card');
  const head = add(card, 'div', 'line');
  add(head, 'strong', '', event.actor);
  add(head, 'span', event.kind === 'evidence' ? 'cited' : event.kind === 'challenge' ? 'challenged' : '', verbs[event.kind]);
  time(head, event);
  add(head, 'span', 'rev', 'r' + event.revision);
  const earlier = node.earlier.get(event.revision);
  if (earlier && ['working', 'finished'].includes(event.kind)) {
    add(head, 'span', 'earlier', 'Earlier wording').title = earlier;
  } else if (earlier) {
    const context = add(card, 'div', 'context');
    const label = add(context, 'div', 'line');
    add(label, 'span', 'earlier', 'Thread started under earlier wording');
    const edit = add(label, 'button', 'ref', `See edit at r${node.edit.revision} →`);
    edit.id = 'edit-' + event.id;
    edit.onclick = () => reveal(node.id, node.edit.id, main);
    context.append(earlier);
  }
  if (event.kind === 'revise') {
    const diff = add(card, 'div', 'diff');
    add(diff, 'del', '', prev.statement);
    add(diff, 'ins', '', event.statement);
  } else if (event.kind === 'propose') {
    if (event.statement !== node.current.statement) add(card, 'strong', 'original', event.statement);
    if (node.moved) {
      for (const ref of event.parents) jump(card, ref, 'Opened from');
      if (!event.parents.length) add(card, 'p', 'meta', 'Opened as a root');
    }
  } else if (event.kind === 'move') {
    for (const ref of prev.parents) jump(card, ref, 'From');
    for (const ref of event.parents) jump(card, ref, 'To');
    if (!event.parents.length) add(card, 'p', 'meta', 'Moved to root');
  }
  for (const reply of node.reviews.get(event.revision) || []) {
    const name = reply.kind === 'challenge' ? 'Challenged' : 'Reply';
    const button = add(card, 'button', 'reviewLink', `${name} at r${reply.revision} · ${reply.actor} ↓`);
    button.id = 'review-' + reply.id;
    button.onclick = () => reveal(node.id, reply.id, main);
  }
  add(card, 'p', 'body', event.body);
  citations(event).forEach((source, index) => citation(card, source, `${event.id}-${index}`));
  if (event.responds_to) {
    const target = node.history[event.responds_to - 1];
    const ref = add(card, 'button', 'ref', `In reply to r${event.responds_to}`);
    ref.id = 'reply-' + event.id;
    ref.onclick = () => reveal(node.id, target.id, main);
  }
  for (const link of node.links) {
    if (link.revision === event.revision) {
      const child = link.event;
      jump(card, { id: child.hunch_id, revision: child.revision }, child.kind === 'move' ? 'Moved' : 'Opened');
    }
  }
}

function drawQuestion() {
  const node = nodes.get(selected);
  if (!node) {
    main.replaceChildren();
    return add(main, 'p', 'empty', 'The first question will appear here.');
  }
  const wrap = document.createElement('div');
  wrap.className = 'review';
  const top = add(wrap, 'div', 'topline');
  add(top, 'span', 'number', 'Q' + node.number);
  add(top, 'span', 'state ' + node.current.state, node.current.state);
  add(top, 'span', 'meta', node.history[0].at.slice(0, 10));
  add(wrap, 'h1', '', node.current.statement).tabIndex = -1;
  for (const p of node.current.parents) jump(wrap, p, node.moved ? 'Now under' : 'From');
  if (node.moved) {
    if (!node.current.parents.length) add(wrap, 'p', 'meta', 'Now at root');
    const original = node.history[0].parents;
    if (!original.length) add(wrap, 'p', 'meta', 'Opened as a root');
    for (const p of original) {
      if (!node.current.parents.some(q => q.id === p.id && q.revision === p.revision)) {
        jump(wrap, p, 'Opened from');
      }
    }
  }
  for (const [actor, { angle, revision }] of node.active) {
    const presence = add(wrap, 'div', 'presence');
    avatar(presence, actor);
    const text = add(presence, 'div', '');
    add(text, 'strong', '', actor);
    if (node.earlier.has(revision)) add(text, 'span', 'earlier', ' · Earlier wording');
    text.append(' · ' + angle);
  }
  const evidence = node.history.filter(e => e.kind === 'evidence');
  const tabs = add(wrap, 'div', 'tabs');
  for (const [name, data] of [['History', node.history], ['Evidence', evidence], ['Branches', node.children]]) {
    const b = add(tabs, 'button', '', name);
    b.id = 'tab-' + name;
    add(b, 'span', '', data.length);
    b.setAttribute('aria-pressed', tab === name);
    b.onclick = () => {
      tab = name;
      drawQuestion();
      main.scrollTop = 0;
      main.querySelector('[aria-pressed=true]').focus({ preventScroll: true });
    };
  }
  const list = add(wrap, 'div', 'timeline');
  if (tab === 'Branches') {
    for (const child of node.children) jump(list, { id: child.id, revision: child.current.revision }, 'Open');
    if (!node.children.length) add(list, 'p', 'empty', 'No follow-up questions yet.');
  } else {
    const history = tab === 'History' ? node.history : evidenceThread(node.history);
    for (const event of history) entry(list, node, event);
    if (!history.length) add(list, 'p', 'empty', 'No evidence entries yet. Check History for searches and leads.');
  }
  // Preserve text selection when an unrelated branch receives an update.
  if (!wrap.isEqualNode(main.firstElementChild)) main.replaceChildren(wrap);
}

function drawFeed(visible) {
  $('events').textContent = visible.length;
  feed.replaceChildren();
  let date;
  for (const event of visible.toReversed()) {
    const day = event.at.slice(0, 10);
    if (day !== date) {
      date = day;
      add(feed, 'div', 'day', date + ' · UTC');
    }
    const row = add(feed, 'button', 'update' + (event.id === highlight ? ' picked' : ''));
    row.id = 'feed-' + event.id;
    avatar(row, event.actor);
    const text = add(row, 'span', 'updateText');
    const head = add(text, 'span', 'line');
    add(head, 'strong', '', event.actor);
    time(head, event);
    const node = nodes.get(event.hunch_id);
    const verb = add(text, 'span', event.kind === 'evidence' ? 'cited' : 'verb', verbs[event.kind]);
    add(verb, 'span', 'number', `Q${node.number} · r${event.revision}`);
    const excerpt = add(text, 'span', 'clamp');
    if (node.earlier.has(event.revision)) add(excerpt, 'span', 'earlier', 'Earlier wording · ');
    excerpt.append(event.kind === 'propose' || event.kind === 'revise' ? event.statement : event.body);
    row.onclick = () => reveal(event.hunch_id, event.id);
  }
  if (!visible.length) add(feed, 'p', 'empty', 'No activity yet.');
}

function render() {
  const focused = document.activeElement;
  const restore = main.contains(focused) || feed.contains(focused);
  const visible = replay === null ? events : events.slice(0, replay);
  nodes = project(visible, replay === null ? signals : null);
  if (!nodes.has(selected)) selected = nodes.keys().next().value;
  const actors = new Set(visible.map(e => e.actor));
  const active = new Set([...nodes.values()].flatMap(n => [...n.active.keys()]));
  $('people').replaceChildren();
  for (const actor of [...actors].slice(0, 5)) avatar($('people'), actor);
  add($('people'), 'span', '', `${actors.size} ${actors.size === 1 ? 'agent' : 'agents'} · ${active.size} active`);
  drawTree();
  drawMap();
  drawQuestion();
  drawFeed(visible);
  if (restore && !focused.isConnected) ($(focused.id) || main.querySelector('h1'))?.focus({ preventScroll: true });
  updateScrubber(visible.length);
  connection();
}

function updateScrubber(count) {
  const focused = document.activeElement;
  $('scrub').max = Math.max(1, events.length);
  $('scrub').value = count;
  const intervals = Math.max(1, events.length - 1);
  $('scrub').style.setProperty('--progress', `${100 * Math.max(0, count - 1) / intervals}%`);
  $('scrub').style.setProperty('--step', `${100 / Math.min(intervals, 100)}%`);
  $('replay').disabled = $('scrub').disabled = !events.length;
  $('replay').setAttribute('aria-pressed', replay !== null);
  $('position').textContent = `${count} / ${events.length}`;
  $('back').disabled = count <= 1;
  $('next').disabled = count === events.length;
  $('live').disabled = replay === null;
  if (focused.disabled && focused.closest('footer')) $('scrub').focus();
}

function seek(position) {
  replay = position;
  const event = events[position - 1];
  highlight = event?.id;
  if (event) selected = event.hunch_id;
  if (document.body.dataset.pane === 'questions') pane('question');
  tab = 'History';
  filter = 'all';
  $('searchBox').value = '';
  collapsed.clear();
  render();
  feed.scrollTop = 0;
  $('row-' + selected)?.scrollIntoView({ block: 'nearest' });
  locate();
  focusEntry();
}

function connection() {
  const mode = !$('notice').hidden ? 'Offline' : replay === null ? 'Live' : 'Replay';
  $('connection').className = mode;
  $('connection').textContent = mode;
}

async function refresh() {
  try {
    let cursor = events.at(-1)?.id, data;
    const added = [];
    do {
      const res = await fetch(cursor ? `feed?after=${cursor}` : 'feed', {
        cache: 'no-store', signal: AbortSignal.timeout(12000),
      });
      if (res.status === 401 || res.status === 403) {
        document.body.replaceChildren();
        document.title = 'Keyhole';
        location.replace('login.html#expired');
        return;
      }
      if (res.status === 409) {
        events = []; signals = []; replay = null;
        render();
      }
      if (!res.ok) throw new Error();
      data = await res.json();
      added.push(...data.events);
      cursor = data.cursor;
    } while (data.more);
    const update = !$('case').textContent || added.length || JSON.stringify(signals) !== JSON.stringify(data.active);
    $('case').textContent = data.case;
    $('logout').title = `Sign out ${data.viewer}`;
    document.title = `${data.case} · Keyhole`;
    $('notice').hidden = true;
    if (update) {
      events = events.concat(added);
      signals = data.active;
      if (replay === null) render();
      else updateScrubber(replay);
    }
  } catch {
    $('notice').textContent = events.length ? 'Updates paused. Showing the last sync. Retrying…' : 'Cannot load this case. Retrying…';
    $('notice').hidden = false;
  }
  connection();
  setTimeout(refresh, 5000);
}

function view(name) {
  document.body.dataset.view = name;
  for (const button of $('views').children) button.setAttribute('aria-pressed', button.dataset.view === name);
  pane(name === 'map' ? 'map' : 'questions');
  $('row-' + selected)?.scrollIntoView({ block: 'nearest' });
}
$('views').onclick = e => {
  const target = e.target.closest('button');
  if (target) view(target.dataset.view);
};
$('panes').onclick = e => {
  const target = e.target.closest('button');
  if (!target) return;
  const name = target.dataset.pane;
  if (name === 'map' || name === 'questions') view(name === 'map' ? 'map' : 'desk');
  else {
    if (name === 'activity') view('desk');
    pane(name);
    if (name === 'question' && highlight) focusEntry();
  }
};
$('preview').onclick = () => {
  pane('question');
  (main.querySelector('.picked') || main.querySelector('h1')).focus({ preventScroll: true });
  focusEntry();
};
new ResizeObserver(() => {
  if (!network.firstChild) drawMap();
  else sizeMap();
  locate();
}).observe(viewport);
$('fitMap').onclick = () => { zoom = 'fit'; sizeMap(); };
for (const direction of [-1, 1]) {
  $(direction < 0 ? 'minus' : 'plus').onclick = () => {
    zoom = Math.min(1.6, Math.max(.35, scale + direction * .15));
    sizeMap();
    locate();
  };
}
viewport.onpointerdown = e => {
  if (e.pointerType !== 'mouse' || e.button !== 0 || e.target.closest('button')) return;
  viewport.setPointerCapture(e.pointerId);
  const x = e.clientX + viewport.scrollLeft, y = e.clientY + viewport.scrollTop;
  viewport.onpointermove = move => viewport.scrollTo(x - move.clientX, y - move.clientY);
  viewport.onlostpointercapture = () => { viewport.onpointermove = null; };
};
$('filters').onclick = e => {
  if (!e.target.dataset.filter) return;
  filter = e.target.dataset.filter;
  drawTree();
};
$('searchBox').oninput = drawTree;
$('back').onclick = () => seek((replay ?? events.length) - 1);
$('next').onclick = () => seek(replay + 1);
$('replay').onclick = () => seek(1);
$('scrub').oninput = e => seek(Number(e.target.value));
$('live').onclick = () => seek(null);
window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
refresh();
