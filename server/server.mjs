/**
 * Loopback-only HTTP server for AI HUD Bar detail drawer.
 * Validates Host and Origin headers on every request.
 */
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import {
  PUBLIC_DIR,
  REPO_ROOT,
  STATIC,
  loadConfig,
  getStatusPayload,
  getSubscriptionsPayload,
} from './core.mjs';

const HELPER_SCRIPT = path.join(REPO_ROOT, 'hud', 'window_helper.py');

const PRELOAD_JS = `(() => {
  const darkVars = {
    '--background': '#111318',
    '--card': '#181b22',
    '--muted': 'rgba(255, 255, 255, 0.06)',
    '--foreground': '#e8edf5',
    '--muted-foreground': '#9aa4b2',
    '--border': 'rgba(255, 255, 255, 0.1)',
    '--primary': '#60a5fa',
    '--ok': '#3fb950',
    '--warn': '#d29922',
    '--err': '#f85149',
  };
  const lightVars = {
    '--background': '#f7f7f8',
    '--card': '#ffffff',
    '--muted': 'rgba(127, 127, 127, 0.08)',
    '--foreground': '#1d1f21',
    '--muted-foreground': '#646c75',
    '--border': 'rgba(127, 127, 127, 0.2)',
    '--primary': '#2563eb',
    '--ok': '#1a7f37',
    '--warn': '#9a6700',
    '--err': '#cf222e',
  };
  const applyTheme = (isDark) => {
    const vars = isDark ? darkVars : lightVars;
    for (const [k, v] of Object.entries(vars)) {
      document.documentElement.style.setProperty(k, v);
    }
    document.documentElement.style.colorScheme = isDark ? 'dark' : 'light';
  };
  const mq = window.matchMedia('(prefers-color-scheme: dark)');
  applyTheme(mq.matches);
  if (typeof mq.addEventListener === 'function') {
    mq.addEventListener('change', (e) => applyTheme(e.matches));
  }
})();
`;

function sendJson(res, statusCode, payload) {
  res.writeHead(statusCode, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
  });
  res.end(JSON.stringify(payload));
}

function sendText(res, statusCode, contentType, body) {
  res.writeHead(statusCode, {
    'Content-Type': contentType,
    'Cache-Control': 'no-store',
  });
  res.end(body);
}

function runWindowAction(action, title) {
  return new Promise((resolve) => {
    const py = process.platform === 'win32' ? 'python' : 'python3';
    execFile(
      py,
      ['-X', 'utf8', HELPER_SCRIPT, action],
      { windowsHide: true, timeout: 4000, env: { ...process.env, AI_HUD_TITLE: title } },
      (err, stdout) => {
        if (err || !stdout) {
          return resolve({ ok: false, found: false, topmost: false, error: err ? err.message : 'no output' });
        }
        try {
          resolve(JSON.parse(String(stdout).trim()));
        } catch {
          resolve({ ok: false, found: false, topmost: false, error: 'invalid json' });
        }
      }
    );
  });
}

function allowedHostSet(port) {
  const s = new Set(['127.0.0.1', 'localhost', '[::1]']);
  if (port) {
    s.add(`127.0.0.1:${port}`);
    s.add(`localhost:${port}`);
    s.add(`[::1]:${port}`);
  }
  return s;
}

function isAllowedHost(hostHeader, port) {
  if (!hostHeader) return false;
  const normalized = String(hostHeader).toLowerCase().trim();
  if (allowedHostSet(port).has(normalized)) return true;
  // Also allow loopback host headers when bound to ephemeral port 0 in tests
  return /^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$/.test(normalized);
}

function isAllowedOrigin(originHeader, port) {
  if (!originHeader) return true;
  try {
    const u = new URL(originHeader);
    return isAllowedHost(u.host, port);
  } catch {
    return false;
  }
}

export function createServer(options = {}) {
  const config = options.config || loadConfig(options.configPath);
  const port = options.port !== undefined ? Number(options.port) : Number(process.env.AI_HUD_PORT || config.port || 18865);
  const title = String(process.env.AI_HUD_TITLE || config.title || 'AI HUD Dashboard');

  const server = http.createServer(async (req, res) => {
    const activePort = server.address()?.port || port;
    if (!isAllowedHost(req.headers.host, activePort)) {
      return sendText(res, 403, 'text/plain; charset=utf-8', 'Forbidden');
    }
    const method = req.method || 'GET';
    const url = new URL(req.url || '/', `http://127.0.0.1:${activePort}`);
    const pathname = url.pathname;

    try {
      if (method === 'GET' && pathname === '/healthz') {
        return sendJson(res, 200, { ok: true, app: 'ai-hud-bar', pid: process.pid });
      }
      if (method === 'GET' && pathname === '/') {
        const html = fs.readFileSync(path.join(PUBLIC_DIR, 'index.html'), 'utf8').replaceAll('{{TITLE}}', title);
        return sendText(res, 200, 'text/html; charset=utf-8', html);
      }
      if (method === 'GET' && pathname === '/preload.js') {
        return sendText(res, 200, 'application/javascript; charset=utf-8', PRELOAD_JS);
      }
      if (method === 'GET' && Object.hasOwn(STATIC, pathname)) {
        const [file, contentType] = STATIC[pathname];
        return sendText(res, 200, contentType, fs.readFileSync(path.join(PUBLIC_DIR, file), 'utf8'));
      }
      if (method === 'GET' && pathname === '/api/status') {
        return sendJson(res, 200, getStatusPayload(config));
      }
      if (method === 'GET' && pathname === '/api/subscriptions') {
        return sendJson(res, 200, await getSubscriptionsPayload(config));
      }
      if (method === 'GET' && pathname === '/api/topmost') {
        return sendJson(res, 200, await runWindowAction('status', title));
      }
      if (method === 'POST' && pathname === '/api/topmost') {
        if (!isAllowedOrigin(req.headers.origin, activePort)) {
          return sendText(res, 403, 'text/plain; charset=utf-8', 'Forbidden');
        }
        return sendJson(res, 200, await runWindowAction('toggle', title));
      }
      if (method === 'POST' && pathname === '/api/hide') {
        if (!isAllowedOrigin(req.headers.origin, activePort)) {
          return sendText(res, 403, 'text/plain; charset=utf-8', 'Forbidden');
        }
        return sendJson(res, 200, await runWindowAction('hide', title));
      }
      return sendText(res, 404, 'text/plain; charset=utf-8', 'Not Found');
    } catch {
      return sendJson(res, 500, { ok: false, error: 'internal error' });
    }
  });

  return server;
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  const config = loadConfig();
  const port = Number(process.env.AI_HUD_PORT || config.port || 18865);
  const server = createServer({ config, port });
  server.on('error', (err) => {
    if (err && err.code === 'EADDRINUSE') process.exit(0);
    process.exit(1);
  });
  server.listen(port, '127.0.0.1');
}
