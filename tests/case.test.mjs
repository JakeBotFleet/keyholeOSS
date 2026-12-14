import assert from 'node:assert/strict';
import test from 'node:test';
import { citations, evidenceThread, project, rows, subway } from '../research_inbox/web/case.mjs';

function question(id, ...parents) {
  return {
    kind: 'propose', hunch_id: id, statement: id, revision: 1,
    parents: parents.map(id => ({ id, revision: 1 })),
  };
}

test('replay distinguishes the original prompt from a later move or join', () => {
  const events = [question('bill'), question('paper'), question('author', 'paper')];
  const move = { ...question('author', 'bill', 'paper'), kind: 'move', revision: 2 };
  const before = project(events), after = project([...events, move]);
  const list = (nodes, filter = 'all') => rows(nodes, new Set(), filter, '').map(r => r.node.id);
  assert.deepEqual(list(before, 'leaves'), ['bill', 'author']);
  assert.deepEqual(list(after, 'leaves'), ['author']);
  assert.deepEqual(list(after), ['bill', 'author', 'paper']);
  assert.equal(before.get('bill').links.length, 0);
  assert.equal(after.get('bill').links[0].event.revision, 2);
  assert.deepEqual(after.get('paper').links.map(link => link.event.revision), [1]);
  assert.deepEqual(rows(after, new Set(['bill']), 'all', '').map(r => r.nested), [1, 0]);
  assert.equal(rows(after, new Set(['bill']), 'all', 'AUTHOR')[0].node.id, 'author');
});

test('a joined stop traces both source revisions without lighting unrelated branches', () => {
  const events = [
    question('root'), question('paper', 'root'), question('state', 'root'),
    { ...question('paper', 'root'), revision: 2, kind: 'evidence' },
    { ...question('paper', 'root'), revision: 3, kind: 'finished' },
    question('funding', 'paper'),
    { ...question('compare'), parents: [{ id: 'state', revision: 1 }, { id: 'paper', revision: 2 }] },
    question('next', 'compare'),
  ];
  const nodes = project(events);
  const { stops, routes } = subway(nodes, 'compare');
  assert.equal(stops.size, 6);
  assert.deepEqual(routes.filter(r => r.to === stops.get('compare')).map(r => [r.from.node.id, r.revision]),
    [['state', 1], ['paper', 2]]);
  assert.deepEqual([...stops].filter(([, p]) => p.up).map(([id]) => id), ['root', 'paper', 'state', 'compare']);
  assert.deepEqual([...stops].filter(([, p]) => p.down).map(([id]) => id), ['compare', 'next']);
  const branch = subway(nodes, 'paper');
  assert.ok(branch.stops.get('compare').down);
  assert.ok(!branch.stops.get('state').up && !branch.stops.get('state').down);
});

test('replay reroutes an older stop after a move and leaves room for a long join', () => {
  const events = [question('old'), question('child', 'old'), question('root'), question('deep', 'root')];
  const before = subway(project(events), 'child');
  events.push({ ...question('child', 'root', 'deep'), revision: 2, kind: 'move' });
  const after = subway(project(events), 'child');
  assert.equal(before.stops.get('child').col, 1);
  assert.equal(after.stops.get('child').col, 2);
  assert.ok(!after.stops.get('old').up);
  assert.equal(after.routes.length, 3);
  const long = after.routes.find(r => r.from.node.id === 'root' && r.to.node.id === 'child');
  assert.deepEqual(long.points.map(p => p.col), [0, 1, 2]);
  assert.ok(Math.abs(long.points[1].row - after.stops.get('deep').row) >= 1);
  events.push({ ...question('child'), revision: 3, kind: 'move' });
  const detached = subway(project(events), 'child');
  assert.equal(detached.stops.get('child').col, 0);
  assert.equal(detached.routes.length, 1);
});

test('parallel activity ends per person, expires in replay and respects live grants', () => {
  const work = { ...question('bill'), kind: 'working', at: '2026-12-14T12:00:00Z' };
  const events = [question('bill'), { ...work, actor: 'one' }, { ...work, actor: 'two' }];
  const people = signals => [...project(events, signals).get('bill').active.keys()];
  assert.deepEqual(people(), ['one', 'two']);
  events.push({ ...work, actor: 'one', kind: 'handoff' });
  assert.deepEqual(people(), ['two']);
  assert.deepEqual(people([]), []);
  events.push({ ...question('new'), at: '2026-12-14T13:00:00Z' });
  assert.deepEqual(people(), []);
});

test('a pivot flags the earlier handoff, live work and late reply chain only after the edit', () => {
  const opened = { ...question('placements'), statement: 'Who moved?', at: '2026-12-14T12:00:00Z' };
  const revised = { ...opened, kind: 'revise', revision: 4, statement: 'Who funded it?' };
  const events = [opened,
    { ...opened, kind: 'handoff', revision: 2, responds_to: 1, body: 'Read the roster' },
    { ...opened, kind: 'working', revision: 3, responds_to: 2, actor: 'one', body: 'Comparing names' },
    revised,
    { ...revised, kind: 'negative_result', revision: 5, responds_to: 2, source: { quote: 'Roster' } },
    { ...revised, kind: 'challenge', revision: 6, responds_to: 5 },
    { ...revised, kind: 'evidence', revision: 7, responds_to: 4, source: { quote: 'Grant' } },
  ];
  const before = project(events.slice(0, 3)).get('placements');
  assert.equal(before.earlier.size, 0);
  const live = [{ hunch_id: 'placements', actor: 'one', angle: 'Comparing' }];
  for (const signals of [live, null]) {
    const node = project(events, signals).get('placements');
    assert.equal(node.active.get('one').revision, 3);
    assert.equal(node.active.get('one').angle, 'Comparing names');
    assert.deepEqual([...node.earlier.keys()], [2, 3, 5, 6]);
    assert.equal(node.earlier.get(6), opened.statement);
    assert.equal(node.citationCount, 2);
    assert.deepEqual(evidenceThread(node.history).map(e => e.revision), [7]);
  }
  const restored = project([...events, { ...opened, kind: 'revise', revision: 8 }]);
  assert.deepEqual([...restored.get('placements').earlier.keys()], [7]);
  assert.equal(before.earlier.size, 0);
});

test('search jumps to the revision with the match and can isolate handoffs', () => {
  const opened = question('original');
  const current = { ...opened, statement: 'Replacement?' };
  const source = { quote: 'A phrase in both' }, second = { locator: '§ 20', quote: 'North Quay' };
  const events = [opened, { ...current, kind: 'revise', revision: 2 },
    { ...current, kind: 'handoff', revision: 3, body: 'Check North Quay' },
    { ...current, kind: 'evidence', revision: 4, source },
    { ...current, kind: 'evidence', revision: 5, source, sources: [source, second] }];
  const nodes = project(events);
  const hits = (q, filter = 'all') => rows(nodes, new Set(), filter, q)[0].hits.map(h => h.event.revision);
  assert.deepEqual(hits('original'), [1]);
  assert.deepEqual(hits('replacement'), [2]);
  assert.deepEqual(hits('nOrTh qUaY'), [3, 5]);
  assert.deepEqual(hits('North Quay', 'handoff'), [3]);
  assert.deepEqual(hits('', 'handoff'), [3]);
  assert.deepEqual(hits('phrase'), [4, 5]);
  assert.equal(nodes.get('original').citationCount, 3);
  assert.deepEqual(citations({ source: { ...source, additional_sources: [second] } }), [source, second]);
  assert.equal(rows(project(events.slice(0, 4)), new Set(), 'all', '§ 20').length, 0);
});

test('the evidence trail includes challenges and their replies only once they happen', () => {
  const opened = question('print');
  const events = [opened];
  function post(kind, responds_to) {
    events.push({ ...opened, kind, responds_to, revision: events.length + 1, source: kind === 'evidence' ? {} : null });
  }
  post('evidence', 1);
  post('challenge', 1);
  post('handoff', 2);
  const before = project(events).get('print');
  post('challenge', 2);
  post('finished', 5);
  post('lead', 5);
  post('negative_result', 7);
  const after = project(events).get('print');
  assert.equal(before.reviews.size, 1);
  assert.equal(before.reviews.has(2), false);
  assert.deepEqual(evidenceThread(before.history).map(e => e.revision), [2]);
  assert.deepEqual(evidenceThread(after.history).map(e => e.revision), [2, 5, 7, 8]);
  assert.deepEqual(after.reviews.get(2), [events[4]]);
  assert.deepEqual(after.reviews.get(5), [events[6]]);
});
