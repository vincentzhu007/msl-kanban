import {workflowJobs} from '../../kanban/static/daily-live.mjs';

// Share GitHub's anonymous request budget across visitors at each edge location.
async function readGitHub(url, ttl) {
  const cache = caches.default;
  const cached = await cache.match(url);
  if (cached) return cached.json();
  const response = await fetch(url, {
    headers: {'User-Agent': 'msl-kanban-daily', Accept: 'application/vnd.github+json'},
    signal: AbortSignal.timeout(6000)
  });
  if (!response.ok) throw Error('GitHub Actions unavailable');
  const data = await response.json();
  await cache.put(url, Response.json(data, {headers: {'Cache-Control': 'public, max-age=' + ttl}}));
  return data;
}

export async function onRequestGet() {
  try {
    const jobs = await workflowJobs(readGitHub);
    return Response.json(jobs, {headers: {'Cache-Control': 'no-store'}});
  } catch {
    return Response.json({error: 'Daily status unavailable'}, {status: 503});
  }
}
