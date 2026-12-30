import {workflowJobs} from '../../kanban/static/daily-live.mjs';

// Share GitHub's anonymous request budget across visitors at each edge location.
async function readGitHub(url, ttl) {
  const cache = caches.default;
  const key = new Request(url);
  const cached = await cache.match(key);
  if (cached) return cached.json();
  const response = await fetch(url, {
    headers: {'User-Agent': 'msl-kanban-daily', Accept: 'application/vnd.github+json'}
  });
  if (!response.ok) {
    const error = new Error('GitHub Actions unavailable');
    error.githubStatus = response.status;
    error.rateLimited = response.headers.get('x-ratelimit-remaining') === '0';
    throw error;
  }
  const data = await response.json();
  await cache.put(key, Response.json(data, {headers: {'Cache-Control': 'public, max-age=' + ttl}}))
    .catch(() => console.warn('Daily status cache unavailable'));
  return data;
}

export async function onRequestGet() {
  try {
    const jobs = await workflowJobs(readGitHub);
    return Response.json(jobs, {headers: {'Cache-Control': 'no-store'}});
  } catch (error) {
    const {githubStatus, rateLimited} = error;
    return Response.json({error: 'Daily status unavailable', githubStatus, rateLimited},
      {status: 503, headers: {'Cache-Control': 'no-store'}});
  }
}
