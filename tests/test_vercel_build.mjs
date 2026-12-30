import test from 'node:test';
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {mkdtempSync, mkdirSync, cpSync, readdirSync, readFileSync, writeFileSync, existsSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';

const root = fileURLToPath(new URL('..', import.meta.url));
test('clean Vercel build includes every local JavaScript module dependency', () => {
  const dir = mkdtempSync(join(tmpdir(), 'kanban-build-test-'));
  try {
    for (const path of ['kanban', 'scripts/kanban']) cpSync(join(root, path), join(dir, path), {recursive: true});
    const oldViewer = join(dir, 'kanban/static/operators/viewer');
    mkdirSync(oldViewer, {recursive: true});
    writeFileSync(join(oldViewer, 'legacy.html'), 'Old locally installed viewer');
    execFileSync(process.execPath, ['scripts/kanban/build_vercel.mjs'], {cwd: dir});
    const output = join(dir, 'build/vercel-kanban');
    assert.ok(!existsSync(join(output, 'operators/viewer')));
    assert.ok(existsSync(join(output, 'operators/perfetto.mjs')));
    for (const name of readdirSync(output).filter(n => /\.(m?js)$/.test(n))) {
      const source = readFileSync(join(output, name), 'utf8');
      for (const match of source.matchAll(/\b(?:from\s*|import\s*)['"](\.\.?\/[^'"]+)['"]/g)) {
        assert.ok(existsSync(join(output, match[1])), `${name} imports missing ${match[1]}`);
      }
    }
    const read = name => readFileSync(join(output, name), 'utf8');
    assert.equal(read('operator-data/models.json'), readFileSync(join(dir, 'kanban/operator-data/models.json'), 'utf8'));
    for (const match of read('operators.html').matchAll(/(?:href|src)="(\/operators\/[^"]+)"/g)) {
      assert.ok(existsSync(join(output, match[1])), `Missing operator page asset ${match[1]}`);
    }
    for (const match of read('operators/app.mjs').matchAll(/from ['"](\.\/[^'"]+)['"]/g)) {
      assert.ok(existsSync(join(output, 'operators', match[1])), `Missing operator module ${match[1]}`);
    }
    const visible = read('visible-refresh.mjs');
    const sourceVisible = readFileSync(join(dir, 'kanban/static/visible-refresh.mjs'), 'utf8');
    const app = read('app.js');
    const summary = read('summary.js');
    const index = read('index.html');
    const detail = read('detail.html');
    assert.equal(visible, sourceVisible);
    assert.match(visible, /export const AUTO_REFRESH_MS = 15 \* 60 \* 1000/);
    assert.match(visible, /jobs: 30_000/);
    assert.ok(existsSync(join(output, 'daily-live.mjs')));
    assert.doesNotMatch(app, /setInterval/);
    assert.doesNotMatch(summary, /setInterval/);
    assert.doesNotMatch(app, /60 秒/);
    assert.doesNotMatch(summary, /60 秒/);
    assert.doesNotMatch(index, /60 秒/);
    assert.doesNotMatch(detail, /60 秒/);
    assert.match(app, /fetch\('\/runs\.json', \{cache:'no-store'\}\)/);
    assert.match(app, /fetch\('\/jobs\.json', \{cache:'no-store'\}\)/);
    assert.match(summary, /fetch\('\/runs\.json', \{cache:'no-store'\}\)/);
    assert.match(summary, /fetch\('\/jobs\.json', \{cache:'no-store'\}\)/);
    assert.match(summary, /bindAutoRefresh\(\(\) => refresh\('runs'\), refreshPolicy\.runs\)/);
    assert.match(app, /bindAutoRefresh\(refresh, refreshPolicy\.runs\)/);
    assert.match(app, /bindAutoRefresh\(refreshJobs, refreshPolicy\.jobs\)/);
    assert.match(index, /性能结果在页面可见时每 15 分钟检查更新/);
    assert.match(detail, /页面可见时每 15 分钟检查更新/);
    assert.doesNotMatch(detail, /写入服务器数据目录/);
    // A manually edited public index must pass the same provenance checks as imported measurements.
    const catalog = JSON.parse(read('operator-data/catalog.json'));
    const [relative] = Object.values(Object.values(catalog.operators)[0])[0];
    const record = JSON.parse(read('operator-data/' + relative));
    const recordPath = join(dir, 'kanban/operator-data', relative);
    function rejectsRecord(changed, expected) {
      writeFileSync(recordPath, JSON.stringify(changed));
      assert.throws(() => execFileSync(process.execPath, ['scripts/kanban/build_vercel.mjs'], {cwd: dir, stdio: 'pipe'}),
        error => expected.test(error.stderr.toString()));
    }
    rejectsRecord({...record, daily: undefined}, /Missing Daily package provenance/);
    rejectsRecord({...record, daily: {...record.daily, packaged_platforms: []}}, /Missing Daily package provenance/);
    const detached = {...record.cases[0], trace: {...record.cases[0].trace, omc_sha256: '0'.repeat(64)}};
    rejectsRecord({...record, cases: [detached]}, /Trace does not match the Daily OMC/);
  } finally { rmSync(dir, {recursive: true, force: true}); }
});
