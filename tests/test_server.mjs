import { test } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { loadConfig, computeTrends } from '../server/core.mjs';
import { createServer } from '../server/server.mjs';

function httpRequest({ port, path, method = 'GET', headers = {} }) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: '127.0.0.1', port, path, method, headers }, (res) => {
      let body = '';
      res.setEncoding('utf8');
      res.on('data', (c) => (body += c));
      res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body }));
    });
    req.on('error', reject);
    req.end();
  });
}

test('loadConfig loads example defaults cleanly', () => {
  const cfg = loadConfig();
  assert.equal(typeof cfg.port, 'number');
  assert.ok(Array.isArray(cfg.endpoints));
  assert.ok(Array.isArray(cfg.routers));
});

test('computeTrends calculates daily budget and pace correctly', () => {
  const now = Date.now();
  const fiveDaysMs = 5 * 86400000;
  const items = [
    {
      id: 'codex',
      label: 'Codex',
      ok: true,
      live: true,
      buckets: [{ label: 'Week', usedPct: 50, remainingPct: 50, resetAtMs: now + fiveDaysMs }],
    },
  ];
  const dayStart = new Date(now);
  dayStart.setHours(0, 0, 0, 0);
  const history = [
    { ts: dayStart.getTime() + 1000, used: { codex: 35 } },
    { ts: dayStart.getTime() + 5000, used: { codex: 50 } },
  ];
  const [out] = computeTrends(items, history, now);
  assert.equal(out.trend.dailyBudgetPct, 10);
  assert.equal(out.trend.usedTodayPct, 15);
  assert.equal(out.trend.pace, 'fast');
});

test('server serves loopback routes and enforces Host and Origin checks', async (t) => {
  const cfg = {
    port: 0,
    title: 'Test HUD',
    endpoints: [],
    routers: [],
    subscriptions: { codexSessions: { enabled: false }, antigravityCli: { enabled: false } },
    telemetry: { gpu: false, cpuTemp: false, downloads: false },
  };
  const server = createServer({ config: cfg, port: 0 });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise((resolve) => server.close(resolve)));
  const port = server.address().port;

  const health = await httpRequest({ port, path: '/healthz' });
  assert.equal(health.status, 200);
  assert.equal(JSON.parse(health.body).ok, true);

  const status = await httpRequest({ port, path: '/api/status' });
  assert.equal(status.status, 200);
  const parsed = JSON.parse(status.body);
  assert.equal(parsed.title, 'Test HUD');
  assert.ok(parsed.host.ramTotalMb > 0);

  const badHost = await httpRequest({ port, path: '/healthz', headers: { Host: 'evil.example.com' } });
  assert.equal(badHost.status, 403);

  const badOrigin = await httpRequest({
    port,
    path: '/api/hide',
    method: 'POST',
    headers: { Origin: 'https://evil.example.com' },
  });
  assert.equal(badOrigin.status, 403);
});
