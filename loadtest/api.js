// API load for a seeded load test database, at a fixed request rate. Run from the root:
//   docker compose -f compose.yaml -f loadtest/compose.load.yaml run --rm k6
// Add `-e RATE=5 -e DURATION=20s` after `--rm` to change the defaults of 50 req/s and 30 minutes.
import http from 'k6/http';
import { b64encode } from 'k6/encoding';
import exec from 'k6/execution';

const BASE_URL = 'http://api:8000';
// Match seed.sql. Seeded releases and their versions have ids 1 to RELEASES.
const FEEDS = 10000;
const RELEASES = 1000000;
const NEWEST_SEEDED = Date.parse('2026-01-01T00:00:00Z');
const HISTORY_MS = 100 * 24 * 3600 * 1000;

// Ten slots, so each entry is 10% of requests. The mix is a guess, not measured traffic.
const MIX = [
  'repos',
  'releases',
  'releases',
  'releases_deep',
  'releases_by_repo',
  'release',
  'release',
  'release',
  'versions',
  'version',
];

// A threshold per endpoint also makes k6 print that endpoint's latency.
const perEndpoint = {};
for (const name of MIX) {
  perEndpoint[`http_req_duration{name:${name}}`] = ['p(95)<200'];
}

export const options = {
  scenarios: {
    api: {
      // A fixed arrival rate keeps sending when the API slows down, as real clients would.
      executor: 'constant-arrival-rate',
      rate: Number(__ENV.RATE || 50),
      timeUnit: '1s',
      duration: __ENV.DURATION || '30m',
      preAllocatedVUs: 50,
      maxVUs: 500,
    },
  },
  thresholds: {
    http_req_duration: ['p(95)<200'],
    // Every request should succeed, so this also means no 5xx and no timeouts.
    http_req_failed: ['rate==0'],
    // Requests that were never sent would flatter the numbers.
    dropped_iterations: ['count==0'],
    ...perEndpoint,
  },
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'max'],
};

function path(name, i) {
  // Spread over the data, and the same on every run.
  const id = ((i * 7919) % RELEASES) + 1;
  switch (name) {
    case 'repos':
      return '/repos';
    case 'releases':
      return '/releases';
    case 'releases_deep': {
      // A cursor as the API builds it: a page somewhere in the seeded history.
      const before = new Date(NEWEST_SEEDED - ((i * 7919 * 1000) % HISTORY_MS)).toISOString();
      return `/releases?cursor=${b64encode(`${before}|0`, 'rawurl')}`;
    }
    case 'releases_by_repo':
      return `/releases?repo=loadtest/feed-${((i * 7919) % FEEDS) + 1}`;
    case 'release':
      return `/releases/${id}`;
    case 'versions':
      return `/releases/${id}/versions`;
    case 'version':
      return `/releases/${id}/versions/${id}`;
  }
}

export default function () {
  const i = exec.scenario.iterationInTest;
  const name = MIX[i % MIX.length];
  // The name tag groups URLs that differ only in ids.
  http.get(BASE_URL + path(name, i), { tags: { name }, timeout: '10s' });
}
