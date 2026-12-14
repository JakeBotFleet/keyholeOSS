// A tab may have started before the server began returning the complete list.
export function citations(event) {
  if (event.sources) return event.sources;
  if (!event.source) return [];
  const { additional_sources = [], ...first } = event.source;
  return [first, ...additional_sources];
}

export function evidenceThread(history) {
  const related = new Set();
  return history.filter(event => {
    if (event.kind !== 'evidence' && !related.has(event.responds_to)) return false;
    related.add(event.revision);
    return !['working', 'finished', 'handoff'].includes(event.kind);
  });
}

// Each revision snapshots the wording, state and parents at that point in the journal.
export function project(events, liveSignals) {
  const nodes = new Map();
  const at = Date.parse(events.at(-1)?.at);
  for (const event of events) {
    const id = event.hunch_id;
    if (!nodes.has(id)) {
      nodes.set(id, {
        id, number: nodes.size + 1, history: [], children: [], links: [], active: new Map(),
        citationCount: 0, reviews: new Map(), earlier: new Map(),
      });
    }
    const node = nodes.get(id);
    if (event.kind === 'move') node.moved = true;
    if (event.kind === 'revise') node.edit = event;
    if (event.kind === 'propose' || event.kind === 'move') {
      for (const ref of event.parents) {
        if (node.current?.parents.some(p => p.id === ref.id && p.revision === ref.revision)) continue;
        nodes.get(ref.id).links.push({ revision: ref.revision, event });
      }
    }
    node.citationCount += citations(event).length;
    const answersChallenge = node.history[event.responds_to - 1]?.kind === 'challenge'
      && ['lead', 'evidence', 'negative_result'].includes(event.kind);
    if (event.kind === 'challenge' || answersChallenge) {
      if (!node.reviews.has(event.responds_to)) node.reviews.set(event.responds_to, []);
      node.reviews.get(event.responds_to).push(event);
    }
    node.history.push(event);
    node.current = event;
    if (!liveSignals) {
      if (event.kind === 'working' && at < Date.parse(event.at) + 3600000) {
        node.active.set(event.actor, { angle: event.body, revision: event.revision });
      } else if (event.kind === 'finished' || event.kind === 'handoff') {
        node.active.delete(event.actor);
      }
    }
  }
  for (const signal of liveSignals || []) {
    const node = nodes.get(signal.hunch_id);
    if (!node) continue;
    const work = node.history.findLast(e => e.kind === 'working' && e.actor === signal.actor);
    node.active.set(signal.actor, { angle: work.body, revision: work.revision });
  }
  for (const node of nodes.values()) {
    for (const parent of node.current.parents) nodes.get(parent.id).children.push(node);
    // Use only this replay prefix, never the handoff's live wording_change.
    if (!node.edit) continue;
    const wording = node.history.map(event => event.statement);
    for (const event of node.history) {
      if (!event.responds_to) continue;
      const original = wording[event.responds_to - 1];
      wording[event.revision - 1] = original;
      if (original !== node.current.statement) node.earlier.set(event.revision, original);
    }
  }
  return nodes;
}

// A move can put an older question after a newer one. Place each stop one
// column beyond its last parent, regardless of proposal order.
export function subway(nodes, selected) {
  const stops = new Map();
  const queue = [], columns = [], routes = [];
  for (const node of nodes.values()) {
    const stop = { node, col: 0, pending: node.current.parents.length, incoming: [], outgoing: [] };
    stops.set(node.id, stop);
    if (!stop.pending) queue.push(stop);
  }
  for (const stop of queue) {
    (columns[stop.col] ??= []).push(stop);
    for (const child of stop.node.children) {
      const next = stops.get(child.id);
      next.col = stop.col + 1;
      if (--next.pending === 0) queue.push(next);
    }
  }

  // Route long links through empty slots so they never cross another label.
  for (const to of queue) {
    for (const ref of to.node.current.parents) {
      const from = stops.get(ref.id);
      const points = [from];
      for (let col = from.col + 1; col < to.col; col++) {
        const via = { col, incoming: [], outgoing: [] };
        columns[col].push(via);
        points.push(via);
      }
      points.push(to);
      for (let i = 1; i < points.length; i++) {
        points[i - 1].outgoing.push(points[i]);
        points[i].incoming.push(points[i - 1]);
      }
      routes.push({ from, to, points, revision: ref.revision });
    }
  }

  const height = columns.reduce((max, column) => Math.max(max, column.length), 0);
  const middle = group => group.reduce((sum, p) => sum + p.row, 0) / group.length;
  for (const column of columns) {
    for (const p of column) p.row = p.incoming.length ? middle(p.incoming) : 0;
    column.sort((a, b) => a.row - b.row);
    column.forEach((p, i) => { p.row = i + (height - column.length) / 2; });
  }
  // Align sparse columns to the forks on either side of the busiest one.
  const widest = columns.findIndex(column => column.length === height);
  function align(column, side) {
    let floor = 0;
    column.forEach((p, i) => {
      const ideal = p[side].length ? middle(p[side]) : p.row;
      p.row = Math.min(height - column.length + i, Math.max(floor, ideal));
      floor = p.row + 1;
    });
  }
  for (let i = widest - 1; i >= 0; i--) align(columns[i], 'outgoing');
  for (let i = widest + 1; i < columns.length; i++) align(columns[i], 'incoming');

  // Walk each direction separately: a sibling isn't on the selected route
  // just because the two questions share an ancestor or a follow-up.
  for (const stop of queue) {
    stop.down = stop.node.id === selected || stop.node.current.parents.some(p => stops.get(p.id).down);
  }
  for (const stop of queue.toReversed()) {
    stop.up = stop.node.id === selected || stop.node.children.some(child => stops.get(child.id).up);
  }
  return { columns, height, routes, stops };
}

function matches(node, search, handoffs) {
  const hits = [];
  for (const event of node.history) {
    if (handoffs && event.kind !== 'handoff') continue;
    const fields = [event.body, ...citations(event).flatMap(source => Object.values(source))];
    if (handoffs) fields.push(node.earlier.get(event.revision) ?? event.statement);
    else if (event.kind === 'propose' || event.kind === 'revise') fields.push(event.statement);
    const text = fields.find(value => value?.toLowerCase().includes(search));
    if (text) hits.push({ event, text, index: text.toLowerCase().indexOf(search) });
  }
  return hits;
}

export function rows(nodes, collapsed, filter, query) {
  const all = [...nodes.values()];
  const search = query.trim().toLowerCase();
  if (search || filter !== 'all') {
    const visible = [];
    for (const node of all) {
      if (filter === 'leaves' && node.children.length) continue;
      if (filter === 'working' && !node.active.size) continue;
      const hits = search || filter === 'handoff' ? matches(node, search, filter === 'handoff') : null;
      if (hits?.length === 0) continue;
      visible.push({ node, depth: 0, nested: null, hits });
    }
    return visible;
  }
  // Draw a joined branch once. All incoming links remain in its review pane.
  const stack = all.filter(n => !n.current.parents.length).reverse().map(node => ({ node, depth: 0 }));
  const visible = [];
  while (stack.length) {
    const { node, depth } = stack.pop();
    const children = node.children.filter(n => n.current.parents[0].id === node.id);
    visible.push({ node, depth, nested: children.length });
    if (!collapsed.has(node.id)) {
      for (const child of children.reverse()) stack.push({ node: child, depth: depth + 1 });
    }
  }
  return visible;
}
