import test from 'node:test';
import assert from 'node:assert/strict';
import {baselineItem, dateChoices, horizontalLabels, itemsByDate, measuredDates, pointX} from '../kanban/static/operators/trends.mjs';

test('default detail prefers the latest Daily in the selection and can fall back to source history', () => {
  const items = [{record: {}}, {record: {daily: {}}}, {record: {daily: {}}}, {record: {}}];
  assert.equal(baselineItem(items), items[2]);
  assert.equal(baselineItem(items.filter(x => !x.record.daily)), items[3]);
  assert.equal(baselineItem([]), undefined);
});

test('recorded dates occupy equal intervals and recent windows retain all observations on a date', () => {
  const items = ['11-23', '11-24', '11-25', '11-25', '12-08'].map(day => ({record: {date: '2026-' + day}}));
  const dates = measuredDates(items);
  assert.deepEqual(dates, ['2026-12-08', '2026-11-25', '2026-11-24', '2026-11-23']);
  assert.deepEqual(dates.map((_, index) => pointX(index, dates.length, 40, 340)), [40, 140, 240, 340]);
  assert.equal(pointX(0, 1, 40, 340), 190);
  assert.deepEqual(itemsByDate(items, 'recent-2'), items.slice(2));
  assert.deepEqual(itemsByDate(items, 'recent-3'), items.slice(1));
  assert.deepEqual(itemsByDate(items, '2026-11-25'), items.slice(2, 4));
  assert.ok(!dateChoices(dates.slice(0, 2)).some(([key]) => key.startsWith('recent-')));
});

test('tick labels keep their endpoints when space allows, with room between adjacent labels', () => {
  for (const width of [260, 320, 450, 1024]) {
    const labelWidths = Array.from({length: 160}, (_, i) => i % 3 ? 68 : 115);
    const visible = horizontalLabels(labelWidths, 50, width - 12, width);
    assert.ok(visible.has(0) && visible.has(labelWidths.length - 1));
    let end = -14;
    for (const [index, x] of visible) {
      const half = labelWidths[index] / 2;
      assert.ok(x - half >= end + 14 && x + half <= width);
      end = x + half;
    }
  }
  assert.deepEqual([...horizontalLabels([128, 128], 30, 130, 140).keys()], [1]);
  assert.equal(horizontalLabels([], 20, 120, 140).size, 0);
});
