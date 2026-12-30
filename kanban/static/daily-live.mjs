// Read the public model workflow only. Never include the operator workflow or its jobs.
const repo = 'vincentzhu007/msl-kanban';
const base = 'https://api.github.com/repos/' + repo + '/actions/';
const workflow = 'workflows/daily-qwen25-9020.yml/runs?branch=main&per_page=5';

function workflowRow(run, job) {
  if (job.name === 'select' || job.conclusion === 'skipped') return [];
  // GitHub also returns successful jobs inherited from an earlier attempt.
  if (run.run_attempt > 1 && Date.parse(job.completed_at) < Date.parse(run.run_started_at)) return [];
  const started = job.started_at || run.run_started_at || run.created_at;
  const date = run.display_title?.match(/\[date=(\d{8})\]/)?.[1] ||
    new Date(Date.parse(started) + 8 * 3600000).toISOString().slice(0, 10).replaceAll('-', '');
  const row = {
    id: 'daily-' + [date, job.name, run.id, run.run_attempt].join('-'),
    recipe_id: job.name, date, started_at: started,
    task_url: 'https://github.com/' + repo + '/actions/runs/' + run.id,
    status: 'RUNNING', stage: 'QUEUED', reason: '排队中，等待 Runner 调度'
  };
  if (job.status === 'in_progress') {
    row.stage = 'IN_PROGRESS';
    const step = job.steps?.find(step => step.status === 'in_progress')?.name;
    row.reason = ({
      'Checkout repository': '正在拉取仓库',
      'Evaluate daily with repository recipe': '正在执行模型评测',
      'Publish validated results and task status': '正在发布评测结果',
      'Write task summary': '正在写入任务摘要'
    })[step] || '正在执行';
  } else if (job.status === 'completed') {
    // Only an archive can distinguish success, reuse and missing builds.
    if (job.conclusion === 'success') {
      row.stage = 'PUBLISH';
      row.reason = '执行结束，等待看板同步';
    } else {
      row.status = job.conclusion === 'cancelled' ? 'CANCELLED' : 'FAILED';
      row.stage = 'ACTIONS';
      row.reason = row.status === 'CANCELLED' ? '调度已取消' : '工作流异常结束，请查看日志';
    }
  }
  return [row];
}

export async function workflowJobs(read) {
  const {workflow_runs: runs} = await read(base + workflow, 150);
  const recent = runs.filter(run => run.status !== 'completed' ||
    Date.now() - Date.parse(run.updated_at) < 15 * 60_000);
  const groups = await Promise.all(recent.map(async run => {
    const {jobs} = await read(base + 'runs/' + run.id + '/attempts/' + run.run_attempt + '/jobs', 100);
    return jobs.flatMap(job => workflowRow(run, job));
  }));
  return groups.flat();
}

export function mergeJobs(archived, live) {
  // Archive date can differ from queue date across midnight or a manual backfill.
  const key = job => job.id.replace(/^daily-\d{8}-/, '');
  const published = new Set(archived.map(key));
  return [...archived, ...live.filter(job => !published.has(key(job)))];
}

async function request(url) {
  const response = await fetch(url, {cache: 'no-store', signal: AbortSignal.timeout(4000)});
  if (!response.ok) throw Error('调度状态暂不可用');
  return response;
}

// Reserve more of the browser's anonymous API budget for transitions within a run.
const snapshots = new Map();
async function readPublic(url) {
  const cached = snapshots.get(url);
  if (cached && cached.expires > Date.now()) return cached.data;
  const response = await request(url);
  const data = await response.json();
  const remaining = Number(response.headers.get('x-ratelimit-remaining'));
  const reset = Number(response.headers.get('x-ratelimit-reset')) * 1000;
  const spacing = reset > Date.now() ? (reset - Date.now()) / Math.max(remaining - 2, 1) : 60_000;
  const active = data.workflow_runs?.some(run => run.status !== 'completed');
  // While a matrix is active, spend 3 out of 4 requests on its individual jobs.
  const share = active ? 0.25 : data.jobs ? 0.75 : 1;
  const ttl = Math.min(240_000, Math.max(30_000, spacing / share));
  snapshots.set(url, {data, expires: Date.now() + ttl});
  return data;
}

async function liveJobs() {
  try {
    // Shared edge addresses often exhaust GitHub's unauthenticated IP quota.
    return await workflowJobs(readPublic);
  } catch {
    const response = await request('/api/daily-live');
    const jobs = await response.json();
    if (!Array.isArray(jobs)) throw Error('Invalid response');
    return jobs;
  }
}

// Keep the most recent snapshot on transient errors. A published row always wins.
export function jobLoader(fetchArchive) {
  let live = [];
  let pending;
  async function load() {
    const [response, snapshot] = await Promise.all([fetchArchive(), liveJobs().catch(() => null)]);
    if (!response.ok) throw Error('任务记录不可用');
    if (snapshot) live = snapshot;
    return {jobs: mergeJobs(await response.json(), live), stale: !snapshot};
  }
  return () => pending ??= load().finally(() => { pending = null; });
}

export function statusLabel(job) {
  if (job.status === 'RUNNING' && job.stage === 'QUEUED') return '运行中 · 排队';
  if (job.status === 'RUNNING' && job.stage === 'IN_PROGRESS') return '运行中 · 执行';
  return ({SUCCEEDED:'成功', FAILED:'失败', BLOCKED:'阻塞', SKIPPED:'复用已有结果',
    NO_BUILD:'暂无发布件', CANCELLED:'已取消', RUNNING:'运行中'})[job.status] ?? job.status;
}
