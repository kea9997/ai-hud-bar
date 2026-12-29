/**
 * Generic loopback backend core for AI HUD Bar.
 * Pure Node.js 20+ built-ins — zero third-party packages.
 */
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import https from 'node:https';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const SERVER_DIR = path.dirname(fileURLToPath(import.meta.url));
export const REPO_ROOT = path.resolve(SERVER_DIR, '..');
export const PUBLIC_DIR = path.join(SERVER_DIR, 'public');
export const TELEMETRY_SCRIPT = path.join(REPO_ROOT, 'hud', 'telemetry.py');
export const DATA_DIR = path.join(
  process.env.LOCALAPPDATA || path.join(os.homedir(), '.local', 'share'),
  'AiHudBar'
);
const QUOTA_HISTORY_FILE = path.join(DATA_DIR, 'quota-history.jsonl');

export const STATIC = {
  '/styles.css': ['styles.css', 'text/css; charset=utf-8'],
  '/app.js': ['app.js', 'application/javascript; charset=utf-8'],
};

const DEFAULT_CONFIG = {
  port: 18865,
  title: 'AI HUD Dashboard',
  barTitle: 'AI HUD Bar',
  endpoints: [],
  routers: [],
  subscriptions: {
    codexSessions: { enabled: true, dir: '' },
    antigravityCli: { enabled: false, command: 'agy' },
    customCommands: [],
  },
  telemetry: {
    gpu: true,
    cpuTemp: true,
    downloads: true,
    downloadsDir: '',
  },
};

export function loadConfig(configPath) {
  let target = configPath || process.env.AI_HUD_CONFIG || '';
  if (!target) {
    const localCfg = path.join(REPO_ROOT, 'config.json');
    const exampleCfg = path.join(REPO_ROOT, 'config.example.json');
    target = fs.existsSync(localCfg) ? localCfg : exampleCfg;
  }
  try {
    if (!target || !fs.existsSync(target)) return { ...DEFAULT_CONFIG };
    const raw = fs.readFileSync(target, 'utf8').replace(/^\uFEFF/, '');
    const parsed = JSON.parse(raw);
    return {
      ...DEFAULT_CONFIG,
      ...parsed,
      subscriptions: { ...DEFAULT_CONFIG.subscriptions, ...(parsed.subscriptions || {}) },
      telemetry: { ...DEFAULT_CONFIG.telemetry, ...(parsed.telemetry || {}) },
      endpoints: Array.isArray(parsed.endpoints) ? parsed.endpoints : [],
      routers: Array.isArray(parsed.routers) ? parsed.routers : [],
    };
  } catch {
    return { ...DEFAULT_CONFIG };
  }
}

function findPythonExe() {
  const override = (process.env.AI_HUD_PYTHON || '').trim();
  if (override && fs.existsSync(override)) return override;
  const winPy = path.join(process.env.LOCALAPPDATA || '', 'Programs', 'Python', 'Python313', 'python.exe');
  if (fs.existsSync(winPy)) return winPy;
  return process.platform === 'win32' ? 'python' : 'python3';
}

function parseIsoMs(val) {
  if (!val || typeof val !== 'string') return null;
  const ms = Date.parse(val);
  return Number.isFinite(ms) ? ms : null;
}

function fetchJsonUrl(urlStr, { timeout = 1500, headers = {} } = {}) {
  return new Promise((resolve) => {
    let parsed;
    try {
      parsed = new URL(urlStr);
    } catch {
      return resolve({ ok: false, status: null, data: null });
    }
    const mod = parsed.protocol === 'https:' ? https : http;
    const req = mod.request(parsed, { method: 'GET', timeout, headers }, (res) => {
      if (res.statusCode !== 200) {
        res.resume();
        return resolve({ ok: false, status: res.statusCode, data: null });
      }
      let raw = '';
      res.setEncoding('utf8');
      res.on('data', (chunk) => {
        if (raw.length < 512 * 1024) raw += chunk;
      });
      res.on('end', () => {
        try {
          resolve({ ok: true, status: 200, data: JSON.parse(raw) });
        } catch {
          resolve({ ok: false, status: 200, data: null });
        }
      });
    });
    req.on('timeout', () => {
      req.destroy();
      resolve({ ok: false, status: null, data: null });
    });
    req.on('error', () => resolve({ ok: false, status: null, data: null }));
    req.end();
  });
}

function probeNvidiaSmi() {
  return new Promise((resolve) => {
    execFile(
      'nvidia-smi',
      [
        '--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu,power.draw,power.limit',
        '--format=csv,noheader,nounits',
      ],
      { windowsHide: true, timeout: 1500 },
      (err, stdout) => {
        if (err || !stdout) {
          return resolve({ ok: false, name: '', usedMb: 0, totalMb: 0, util: 0, tempC: null, powerW: null, powerLimitW: null });
        }
        const line = stdout.trim().split(/\r?\n/)[0] || '';
        const parts = line.split(',').map((s) => s.trim());
        if (parts.length < 4) {
          return resolve({ ok: false, name: '', usedMb: 0, totalMb: 0, util: 0, tempC: null, powerW: null, powerLimitW: null });
        }
        const numOrNull = (v) => {
          const n = Number(v);
          return Number.isFinite(n) ? n : null;
        };
        resolve({
          ok: true,
          name: parts[0],
          usedMb: Number(parts[1]) || 0,
          totalMb: Number(parts[2]) || 0,
          util: Number(parts[3]) || 0,
          tempC: numOrNull(parts[4]),
          powerW: numOrNull(parts[5]),
          powerLimitW: numOrNull(parts[6]),
        });
      }
    );
  });
}

let prevCpuTotals = null;
function sampleHostStats() {
  const totalMb = Math.round(os.totalmem() / (1024 * 1024));
  const freeMb = Math.round(os.freemem() / (1024 * 1024));
  const usedMb = Math.max(0, totalMb - freeMb);
  const cpus = os.cpus() || [];
  let idle = 0;
  let total = 0;
  for (const c of cpus) {
    idle += c.times.idle;
    total += c.times.user + c.times.nice + c.times.sys + c.times.idle + c.times.irq;
  }
  let cpuPct = null;
  if (prevCpuTotals && total > prevCpuTotals.total) {
    const dtTotal = total - prevCpuTotals.total;
    const dtIdle = idle - prevCpuTotals.idle;
    cpuPct = Math.max(0, Math.min(100, Math.round(((dtTotal - dtIdle) / dtTotal) * 100)));
  }
  prevCpuTotals = { idle, total };
  return {
    ramUsedMb: usedMb,
    ramTotalMb: totalMb,
    ramPct: totalMb > 0 ? Math.round((usedMb / totalMb) * 1000) / 10 : 0,
    cpuPct,
  };
}

async function probeEndpoint(ep) {
  const base = String(ep.baseUrl || '').replace(/\/+$/, '');
  if (!base) {
    return { id: ep.id, label: ep.label || ep.id, online: false, modelsCount: 0, availableSlots: null, totalSlots: null, busy: false };
  }
  const headers = {};
  if (ep.apiKeyEnv && process.env[ep.apiKeyEnv]) {
    headers.Authorization = `Bearer ${process.env[ep.apiKeyEnv]}`;
  }
  const res = await fetchJsonUrl(`${base}/models`, { timeout: 1500, headers });
  if (!res.ok) {
    return {
      id: ep.id,
      label: ep.label || ep.id,
      online: res.status === 401 || res.status === 403,
      modelsCount: 0,
      availableSlots: null,
      totalSlots: null,
      busy: false,
      httpStatus: res.status,
    };
  }
  const items = Array.isArray(res.data?.data) ? res.data.data : [];
  const match = ep.model ? items.find((m) => m?.id === ep.model) : items[0];
  const totalSlots = match && Number.isFinite(Number(match.total_slots)) ? Number(match.total_slots) : null;
  const availableSlots = match && Number.isFinite(Number(match.available_slots)) ? Number(match.available_slots) : null;
  const busy = Boolean(match && (match.busy === true || (availableSlots !== null && availableSlots <= 0)));
  return {
    id: ep.id,
    label: ep.label || ep.id,
    online: true,
    modelsCount: items.length,
    availableSlots,
    totalSlots,
    busy,
    httpStatus: 200,
  };
}

async function probeOptionalTelemetry(endpoints) {
  const target = endpoints.find((e) => e.enabled && e.telemetryUrl);
  if (!target) return null;
  const res = await fetchJsonUrl(target.telemetryUrl, { timeout: 1000 });
  if (!res.ok || !res.data || typeof res.data !== 'object') return null;
  const d = res.data;
  const cum = d.cumulative || null;
  const cacheHitPct =
    cum && cum.prompt > 0 ? Math.min(100, Math.round((Number(cum.cached || 0) / cum.prompt) * 100)) : 0;
  return {
    state: d.engine?.state || null,
    loaded: Boolean(d.engine?.loaded),
    ctx: Number(d.engine?.ctx) || 0,
    cachedTokens: Number(d.engine?.cached_tokens) || 0,
    ctxUsedPct: Number(d.engine?.ctx_used_pct) || 0,
    idleRemainingS: d.engine?.idle_remaining_s ?? null,
    cumulative: cum
      ? {
          count: Number(cum.count) || 0,
          decodeTokS: Number(cum.decode_tok_s) || 0,
          prefillTokS: Number(cum.prefill_tok_s) || 0,
          avgTtftS: Number(cum.avg_ttft_s) || 0,
          cacheHitPct,
        }
      : null,
  };
}

async function probeRouter(r) {
  const res = await fetchJsonUrl(r.healthUrl, { timeout: 500 });
  if (!res.ok || !res.data) {
    return { id: r.id, label: r.label || r.id, online: false, last: null, completed: 0, failovers: 0 };
  }
  return {
    id: r.id,
    label: r.label || r.id,
    online: true,
    last: res.data.last ?? null,
    completed: Number(res.data.completed) || 0,
    failovers: Number(res.data.failovers) || 0,
  };
}

const dlPrevMap = new Map();
function probeTelemetryScript(telCfg) {
  return new Promise((resolve) => {
    if (!telCfg.cpuTemp && !telCfg.downloads) {
      return resolve({ cpuTempC: null, downloads: [] });
    }
    const args = ['-X', 'utf8', TELEMETRY_SCRIPT];
    if (!telCfg.cpuTemp) args.push('--no-cpu-temp');
    if (!telCfg.downloads) args.push('--no-downloads');
    if (telCfg.downloadsDir) args.push('--downloads-dir', String(telCfg.downloadsDir));
    execFile(findPythonExe(), args, { windowsHide: true, timeout: 2500 }, (err, stdout) => {
      if (err || !stdout) return resolve({ cpuTempC: null, downloads: [] });
      try {
        const d = JSON.parse(String(stdout).trim());
        const nowTs = Date.now();
        const rawList = Array.isArray(d?.downloads) ? d.downloads : [];
        const activeKeys = new Set();
        const enriched = rawList.map((item) => {
          const key = String(item?.key || item?.name || '');
          activeKeys.add(key);
          const recv = Math.max(0, Number(item?.receivedBytes) || 0);
          const total = item?.totalBytes != null && Number(item.totalBytes) > 0 ? Number(item.totalBytes) : null;
          const prev = dlPrevMap.get(key);
          let speedBps = 0;
          if (prev && nowTs > prev.ts && recv >= prev.bytes) {
            const dt = (nowTs - prev.ts) / 1000;
            const rawSpd = dt > 0.2 ? (recv - prev.bytes) / dt : prev.speedBps || 0;
            speedBps = prev.speedBps > 0 ? Math.round(prev.speedBps * 0.4 + rawSpd * 0.6) : Math.round(rawSpd);
          }
          dlPrevMap.set(key, { bytes: recv, ts: nowTs, speedBps });
          const pct = total ? Math.max(0, Math.min(100, Math.round((recv / total) * 1000) / 10)) : null;
          const etaSec = total && speedBps > 1024 ? Math.max(0, Math.round((total - recv) / speedBps)) : null;
          return {
            key,
            name: String(item?.name || 'Download'),
            source: String(item?.source || 'File'),
            receivedBytes: recv,
            totalBytes: total,
            pct,
            speedBps,
            etaSec,
          };
        });
        for (const k of dlPrevMap.keys()) {
          if (!activeKeys.has(k)) dlPrevMap.delete(k);
        }
        const cpuTempC = d?.cpuTempC != null && Number.isFinite(Number(d.cpuTempC)) ? Number(d.cpuTempC) : null;
        resolve({ cpuTempC, downloads: enriched });
      } catch {
        resolve({ cpuTempC: null, downloads: [] });
      }
    });
  });
}

function collectRecentJsonl(dir, out, depth = 0) {
  if (depth > 4) return;
  let entries;
  try {
    entries = fs.readdirSync(dir, { withFileTypes: true });
  } catch {
    return;
  }
  for (const ent of entries) {
    const full = path.join(dir, ent.name);
    if (ent.isDirectory()) collectRecentJsonl(full, out, depth + 1);
    else if (ent.isFile() && ent.name.endsWith('.jsonl')) {
      try {
        const st = fs.statSync(full);
        out.push({ path: full, size: st.size, mtimeMs: st.mtimeMs });
      } catch {
        // Ignore unreadable file
      }
    }
  }
}

function readTailUtf8(filePath, size, maxBytes = 256 * 1024) {
  const len = Math.min(size, maxBytes);
  const start = Math.max(0, size - len);
  const fd = fs.openSync(filePath, 'r');
  try {
    const buf = Buffer.alloc(len);
    fs.readSync(fd, buf, 0, len, start);
    return buf.toString('utf8');
  } finally {
    fs.closeSync(fd);
  }
}

function windowLabelFromMinutes(min) {
  const m = Number(min);
  if (!Number.isFinite(m) || m <= 0) return 'Quota';
  if (m <= 360) return '5h';
  if (m === 1440) return '1d';
  if (m === 10080) return 'Week';
  return `${Math.round(m / 1440)}d`;
}

function readCodexUsage(cfg) {
  const sessionsDir = cfg?.dir ? String(cfg.dir) : path.join(os.homedir(), '.codex', 'sessions');
  const files = [];
  collectRecentJsonl(sessionsDir, files);
  if (!files.length) {
    return { id: 'codex', label: 'Codex', badge: '', ok: false, live: false, recordedAtMs: null, error: 'No session logs', buckets: [] };
  }
  files.sort((a, b) => b.mtimeMs - a.mtimeMs);
  for (const f of files.slice(0, 12)) {
    try {
      const lines = readTailUtf8(f.path, f.size).split(/\r?\n/);
      for (let i = lines.length - 1; i >= 0; i--) {
        const line = lines[i];
        if (!line || !line.includes('"rate_limits"')) continue;
        let obj;
        try {
          obj = JSON.parse(line);
        } catch {
          continue;
        }
        const rl = obj?.payload?.rate_limits || obj?.rate_limits;
        if (!rl?.primary) continue;
        const buckets = [];
        for (const w of [rl.primary, rl.secondary]) {
          if (!w || typeof w !== 'object') continue;
          const usedPct = Math.max(0, Math.min(100, Math.round(Number(w.used_percent) || 0)));
          const resetAtMs = Number.isFinite(Number(w.resets_at)) ? Number(w.resets_at) * 1000 : null;
          buckets.push({
            label: windowLabelFromMinutes(w.window_minutes),
            usedPct,
            remainingPct: Math.max(0, 100 - usedPct),
            resetAtMs,
          });
        }
        return {
          id: 'codex',
          label: 'Codex',
          badge: rl.plan_type ? String(rl.plan_type) : '',
          ok: true,
          live: false,
          recordedAtMs: parseIsoMs(obj?.timestamp) || Math.round(f.mtimeMs),
          error: '',
          buckets,
        };
      }
    } catch {
      // Try next file
    }
  }
  return { id: 'codex', label: 'Codex', badge: '', ok: false, live: false, recordedAtMs: null, error: 'No rate limit entry', buckets: [] };
}

function fetchAntigravityUsage(cfg) {
  const cmd = String(cfg?.command || 'agy').trim();
  return new Promise((resolve) => {
    execFile(cmd, ['usage', '--json'], { windowsHide: true, timeout: 15000, maxBuffer: 512 * 1024 }, (err, stdout) => {
      if (err || !stdout) {
        return resolve([{ id: 'agy-gemini', label: 'Gemini', badge: 'Antigravity', ok: false, live: true, error: 'Query failed', buckets: [] }]);
      }
      try {
        const parsed = JSON.parse(String(stdout).trim());
        const groups = Array.isArray(parsed?.command?.data?.groups) ? parsed.command.data.groups : [];
        const items = groups.map((g) => {
          const name = String(g?.name || 'Quota');
          const buckets = (Array.isArray(g?.buckets) ? g.buckets : []).map((b) => {
            const win = String(b?.window || '');
            const remFrac = Math.max(0, Math.min(1, Number(b?.remaining_fraction ?? 1)));
            const remainingPct = Math.round(remFrac * 100);
            return {
              label: win === '5h' ? '5h' : win === 'weekly' ? 'Week' : win,
              usedPct: Math.max(0, Math.min(100, 100 - remainingPct)),
              remainingPct,
              resetAtMs: parseIsoMs(b?.reset_time),
            };
          });
          return {
            id: `agy-${name.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`,
            label: /gemini/i.test(name) ? 'Gemini' : name,
            badge: 'Antigravity',
            ok: true,
            live: true,
            error: '',
            buckets,
          };
        });
        resolve(items);
      } catch {
        resolve([{ id: 'agy-gemini', label: 'Gemini', badge: 'Antigravity', ok: false, live: true, error: 'Parse failed', buckets: [] }]);
      }
    });
  });
}

function readQuotaHistory(nowMs = Date.now()) {
  try {
    if (!fs.existsSync(QUOTA_HISTORY_FILE)) return [];
    const cutoff = nowMs - 7 * 86400000;
    const rows = [];
    for (const ln of fs.readFileSync(QUOTA_HISTORY_FILE, 'utf8').split(/\r?\n/)) {
      if (!ln.trim()) continue;
      try {
        const obj = JSON.parse(ln);
        if (obj && Number.isFinite(Number(obj.ts)) && Number(obj.ts) >= cutoff) rows.push(obj);
      } catch {
        // Ignore malformed line
      }
    }
    return rows;
  } catch {
    return [];
  }
}

function recordQuotaHistory(items, nowMs = Date.now()) {
  const entry = { ts: nowMs, used: {} };
  for (const item of items || []) {
    if (!item?.ok || !Array.isArray(item.buckets) || !item.buckets.length) continue;
    const bucket = item.buckets.find((b) => b.label === 'Week') || item.buckets[0];
    entry.used[item.id] = Number(bucket.usedPct) || 0;
  }
  const rows = readQuotaHistory(nowMs);
  const prev = rows.length ? rows[rows.length - 1] : null;
  const changed =
    !prev ||
    nowMs - prev.ts >= 10 * 60 * 1000 ||
    Object.entries(entry.used).some(([k, v]) => prev.used?.[k] == null || Math.abs(v - prev.used[k]) >= 1);
  if (!changed) return rows;
  rows.push(entry);
  const trimmed = rows.slice(-1500);
  try {
    fs.mkdirSync(DATA_DIR, { recursive: true });
    if (trimmed.length > 1200 || !prev) {
      const tmp = `${QUOTA_HISTORY_FILE}.tmp`;
      fs.writeFileSync(tmp, trimmed.map((r) => JSON.stringify(r)).join('\n') + '\n', { mode: 0o600 });
      fs.renameSync(tmp, QUOTA_HISTORY_FILE);
    } else {
      fs.appendFileSync(QUOTA_HISTORY_FILE, JSON.stringify(entry) + '\n', { mode: 0o600 });
    }
  } catch {
    // Non-fatal
  }
  return trimmed;
}

export function computeTrends(items, history, nowMs = Date.now()) {
  const localDayStart = new Date(nowMs);
  localDayStart.setHours(0, 0, 0, 0);
  const startMs = localDayStart.getTime();
  return (items || []).map((item) => {
    if (!item?.ok || !Array.isArray(item.buckets) || !item.buckets.length) return item;
    const bucket = item.buckets.find((b) => b.label === 'Week') || item.buckets[0];
    const expired = !item.live && bucket.resetAtMs && bucket.resetAtMs <= nowMs;
    const remPct = expired
      ? 100
      : Math.max(0, Math.min(100, Math.round(bucket.remainingPct ?? 100 - (Number(bucket.usedPct) || 0))));
    const resetMs = Number(bucket.resetAtMs) || 0;
    const remainingDays = resetMs > nowMs ? Math.max(0.25, (resetMs - nowMs) / 86400000) : null;
    const dailyBudgetPct = remainingDays !== null ? Math.min(100, Math.round(remPct / remainingDays)) : null;

    const today = (history || []).filter(
      (r) => Number(r.ts) >= startMs && Number.isFinite(Number(r.used?.[item.id]))
    );
    let usedTodayPct = 0;
    if (today.length >= 2) {
      for (let i = 1; i < today.length; i++) {
        const diff = Number(today[i].used[item.id]) - Number(today[i - 1].used[item.id]);
        if (diff > 0) usedTodayPct += diff;
      }
      usedTodayPct = Math.round(usedTodayPct);
    }
    let pace = 'measuring';
    if (today.length >= 2 && dailyBudgetPct !== null) {
      if (usedTodayPct <= dailyBudgetPct * 0.85) pace = 'relaxed';
      else if (usedTodayPct <= dailyBudgetPct * 1.15) pace = 'on-track';
      else pace = 'fast';
    }
    return {
      ...item,
      trend: {
        bucketLabel: bucket.label || '',
        dailyBudgetPct,
        usedTodayPct,
        pace,
        samples: today.length,
        remainingDays: remainingDays !== null ? Math.round(remainingDays * 10) / 10 : null,
      },
    };
  });
}

let sysCache = {
  at: 0,
  inFlight: false,
  gpu: { ok: false, name: '', usedMb: 0, totalMb: 0, util: 0, tempC: null, powerW: null, powerLimitW: null },
  host: { ramUsedMb: 0, ramTotalMb: 0, ramPct: 0, cpuPct: null },
  endpoints: [],
  routers: [],
  llmTelemetry: null,
  telemetry: { at: 0, inFlight: false, cpuTempC: null, downloads: [] },
};

let subsCache = { at: 0, inFlight: false, items: [] };
let subsPromise = null;

function refreshSubscriptions(config) {
  if (subsPromise) return subsPromise;
  subsCache.inFlight = true;
  const tasks = [];
  if (config.subscriptions?.antigravityCli?.enabled) {
    tasks.push(fetchAntigravityUsage(config.subscriptions.antigravityCli));
  }
  if (config.subscriptions?.codexSessions?.enabled) {
    tasks.push(Promise.resolve([readCodexUsage(config.subscriptions.codexSessions)]));
  }
  subsPromise = Promise.all(tasks)
    .then((nested) => {
      const nowMs = Date.now();
      const rawItems = nested.flat().filter(Boolean);
      const history = recordQuotaHistory(rawItems, nowMs);
      const items = computeTrends(rawItems, history, nowMs);
      subsCache = { at: nowMs, inFlight: false, items };
      return subsCache;
    })
    .catch(() => {
      subsCache = { ...subsCache, inFlight: false };
      return subsCache;
    })
    .finally(() => {
      subsPromise = null;
    });
  return subsPromise;
}

export function triggerSystemRefresh(config) {
  const now = Date.now();
  if (!sysCache.inFlight && now - sysCache.at >= 3000) {
    sysCache.inFlight = true;
    const enabledEps = (config.endpoints || []).filter((e) => e && e.enabled !== false);
    const enabledRouters = (config.routers || []).filter((r) => r && r.enabled);
    Promise.all([
      config.telemetry?.gpu === false
        ? Promise.resolve({ ok: false, name: '', usedMb: 0, totalMb: 0, util: 0, tempC: null, powerW: null, powerLimitW: null })
        : probeNvidiaSmi(),
      Promise.all(enabledEps.map(probeEndpoint)),
      Promise.all(enabledRouters.map(probeRouter)),
      probeOptionalTelemetry(enabledEps),
    ])
      .then(([gpu, endpoints, routers, llmTelemetry]) => {
        sysCache = {
          ...sysCache,
          at: Date.now(),
          inFlight: false,
          gpu,
          host: sampleHostStats(),
          endpoints,
          routers,
          llmTelemetry,
        };
      })
      .catch(() => {
        sysCache.inFlight = false;
      });
  }
  if (!sysCache.telemetry.inFlight && now - sysCache.telemetry.at >= 4000) {
    sysCache.telemetry.inFlight = true;
    probeTelemetryScript(config.telemetry || {})
      .then((res) => {
        sysCache.telemetry = { ...res, at: Date.now(), inFlight: false };
      })
      .catch(() => {
        sysCache.telemetry = { ...sysCache.telemetry, inFlight: false };
      });
  }
  if (!subsCache.inFlight && now - subsCache.at >= 60 * 1000) {
    refreshSubscriptions(config);
  }
}

export function getStatusPayload(config = loadConfig()) {
  triggerSystemRefresh(config);
  return {
    now: Date.now(),
    title: config.title || 'AI HUD Dashboard',
    gpu: sysCache.gpu,
    host: {
      ...(sysCache.host?.ramTotalMb ? sysCache.host : sampleHostStats()),
      cpuTempC: sysCache.telemetry?.cpuTempC ?? null,
    },
    endpoints: sysCache.endpoints,
    routers: sysCache.routers,
    llmTelemetry: sysCache.llmTelemetry,
    downloads: Array.isArray(sysCache.telemetry?.downloads) ? sysCache.telemetry.downloads : [],
    subscriptions: { at: subsCache.at, items: subsCache.items },
  };
}

export async function getSubscriptionsPayload(config = loadConfig()) {
  const s = await refreshSubscriptions(config);
  return { at: s.at, items: s.items };
}
