(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) =>
    String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');

  function fmtBytes(n) {
    const v = Number(n) || 0;
    if (v >= 1073741824) return `${(v / 1073741824).toFixed(2)}GB`;
    if (v >= 1048576) return `${(v / 1048576).toFixed(1)}MB`;
    if (v >= 1024) return `${(v / 1024).toFixed(0)}KB`;
    return `${v}B`;
  }

  function fmtEta(sec) {
    if (sec == null || !Number.isFinite(sec)) return '';
    const s = Math.max(0, Math.round(sec));
    if (s < 60) return `${s}s`;
    const m = Math.floor(s / 60);
    if (m < 60) return `${m}m${String(s % 60).padStart(2, '0')}s`;
    return `${Math.floor(m / 60)}h${m % 60}m`;
  }

  function fmtCountdown(resetAtMs, nowMs) {
    if (!resetAtMs) return '';
    const diff = resetAtMs - nowMs;
    if (diff <= 0) return 'reset';
    const mins = Math.floor(diff / 60000);
    if (mins < 60) return `reset in ${Math.max(1, mins)}m`;
    const hrs = Math.floor(mins / 60);
    if (hrs < 48) return `reset in ${hrs}h`;
    return `reset in ${Math.floor(hrs / 24)}d`;
  }

  function renderEndpoints(endpoints, routers) {
    const all = [...(endpoints || []), ...(routers || []).map((r) => ({ ...r, isRouter: true }))];
    $('ep-count').textContent = String(all.length);
    if (!all.length) {
      $('ep-list').innerHTML = '<div class="empty-row muted">No enabled endpoints in config.json.</div>';
      return;
    }
    $('ep-list').innerHTML = all
      .map((item) => {
        if (item.isRouter) {
          const cls = item.online ? 'pill-ok' : 'pill-off';
          const txt = item.online
            ? `last ${esc(item.last || '-')} · ${item.completed || 0} req`
            : 'offline';
          return `<div class="ep-row"><span class="ep-name">[Router] ${esc(item.label)}</span><span class="pill ${cls}">${txt}</span></div>`;
        }
        const cls = !item.online ? 'pill-off' : item.busy ? 'pill-warn' : 'pill-ok';
        const txt = !item.online
          ? 'offline'
          : item.availableSlots != null && item.totalSlots != null
            ? `${item.availableSlots}/${item.totalSlots} slots`
            : `online (${item.modelsCount || 0} models)`;
        return `<div class="ep-row"><span class="ep-name">${esc(item.label)}</span><span class="pill ${cls}">${txt}</span></div>`;
      })
      .join('');
  }

  function renderDownloads(list) {
    const card = $('dl-card');
    if (!Array.isArray(list) || !list.length) {
      card.classList.add('hidden');
      $('dl-list').innerHTML = '';
      return;
    }
    card.classList.remove('hidden');
    $('dl-count').textContent = String(list.length);
    $('dl-list').innerHTML = list
      .map((d) => {
        const pct = d.pct != null ? Math.round(d.pct) : null;
        const spd = d.speedBps > 0 ? `${fmtBytes(d.speedBps)}/s` : 'measuring';
        const eta = d.etaSec != null ? ` · ETA ${fmtEta(d.etaSec)}` : '';
        const sizeTxt = d.totalBytes ? `${fmtBytes(d.receivedBytes)}/${fmtBytes(d.totalBytes)}` : fmtBytes(d.receivedBytes);
        const bar = pct != null ? `<div class="meter-track"><div class="meter-fill hot" style="width:${pct}%"></div></div>` : '';
        return `
          <div class="dl-item">
            <div class="dl-head">
              <span class="dl-name">[${esc(d.source)}] ${esc(d.name)}</span>
              <span class="mono muted">${pct != null ? `${pct}% · ` : ''}${esc(spd)}${esc(eta)}</span>
            </div>
            ${bar}
            <span class="mono muted">${esc(sizeTxt)}</span>
          </div>
        `;
      })
      .join('');
  }

  function renderSubscriptions(subs, nowMs) {
    const items = subs?.items || [];
    $('subs-updated').textContent = subs?.at ? new Date(subs.at).toLocaleTimeString() : '-';
    if (!items.length) {
      $('subs-list').innerHTML = '<div class="empty-row muted">No active subscription quota sources.</div>';
      return;
    }
    $('subs-list').innerHTML = items
      .map((it) => {
        const badge = it.badge ? `<span class="sub-badge">${esc(it.badge)}</span>` : '';
        if (!it.ok || !it.buckets?.length) {
          return `<div class="sub-item"><div class="sub-head"><span class="sub-name">${esc(it.label)} ${badge}</span><span class="mono muted">${esc(it.error || 'unavailable')}</span></div></div>`;
        }
        const bars = it.buckets
          .map((b) => {
            const rem = Math.max(0, Math.min(100, Math.round(b.remainingPct ?? 100 - (b.usedPct || 0))));
            const cls = rem <= 10 ? 'err' : rem <= 30 ? 'warn' : '';
            const cd = b.resetAtMs ? fmtCountdown(b.resetAtMs, nowMs) : '';
            return `
              <div>
                <div class="sub-bar-top"><span>${esc(b.label)}</span><span class="mono sub-pct ${cls}">${rem}%</span></div>
                <div class="meter-track"><div class="sub-bar-fill ${cls}" style="width:${rem}%"></div></div>
                ${cd ? `<span class="mono muted">${esc(cd)}</span>` : ''}
              </div>
            `;
          })
          .join('');
        const tr = it.trend;
        const trendHtml =
          tr && tr.dailyBudgetPct != null
            ? `<div class="sub-trend mono">Budget ${tr.dailyBudgetPct}%/day · today -${tr.usedTodayPct}% · <span class="pace-${esc(tr.pace)}">${esc(tr.pace)}</span></div>`
            : '';
        return `
          <div class="sub-item">
            <div class="sub-head"><span class="sub-name">${esc(it.label)} ${badge}</span></div>
            <div class="sub-bars">${bars}</div>
            ${trendHtml}
          </div>
        `;
      })
      .join('');
  }

  function render(data) {
    $('updated-at').textContent = new Date(data.now || Date.now()).toLocaleTimeString();
    $('live-badge').className = 'live-badge';
    $('live-text').textContent = 'Live';

    const gpu = data.gpu || {};
    $('gpu-name').textContent = gpu.ok ? gpu.name : 'No NVIDIA GPU';
    if (gpu.ok && gpu.totalMb > 0) {
      const pct = Math.min(100, Math.round((gpu.usedMb / gpu.totalMb) * 100));
      $('vram-fill').style.width = `${pct}%`;
      $('vram-fill').className = `meter-fill ${gpu.util >= 20 ? 'hot' : pct >= 75 ? 'warm' : ''}`;
      const temp = gpu.tempC != null ? ` · ${Math.round(gpu.tempC)}°C` : '';
      const pwr = gpu.powerW != null ? ` · ${Math.round(gpu.powerW)}W` : '';
      $('vram-text').textContent = `VRAM ${(gpu.usedMb / 1024).toFixed(1)}/${(gpu.totalMb / 1024).toFixed(1)}G · ${gpu.util}%${temp}${pwr}`;
    } else {
      $('vram-fill').style.width = '0%';
      $('vram-text').textContent = 'VRAM -';
    }

    const host = data.host || {};
    if (host.ramTotalMb > 0) {
      const pct = Math.min(100, Math.round(host.ramPct || (host.ramUsedMb / host.ramTotalMb) * 100));
      $('ram-fill').style.width = `${pct}%`;
      $('ram-fill').className = `meter-fill ram ${pct >= 85 ? 'warm' : ''}`;
      const cpu = host.cpuPct != null ? ` · CPU ${Math.round(host.cpuPct)}%` : '';
      const cpuT = host.cpuTempC != null ? ` ${Math.round(host.cpuTempC)}°C` : '';
      $('ram-text').textContent = `RAM ${(host.ramUsedMb / 1024).toFixed(1)}/${(host.ramTotalMb / 1024).toFixed(0)}G${cpu}${cpuT}`;
    }

    const kv = data.llmTelemetry;
    if (kv) {
      const cum = kv.cumulative || {};
      const parts = [`KV ${Number(kv.ctxUsedPct || 0).toFixed(1)}%`];
      if (cum.count > 0) {
        parts.push(`${Math.round(cum.decodeTokS || 0)} tok/s`, `cache ${cum.cacheHitPct || 0}%`);
      }
      $('kv-row').textContent = parts.join(' · ');
      $('kv-row').classList.remove('hidden');
    } else {
      $('kv-row').classList.add('hidden');
    }

    renderEndpoints(data.endpoints, data.routers);
    renderDownloads(data.downloads);
    renderSubscriptions(data.subscriptions, data.now || Date.now());
  }

  let timer = null;
  async function poll() {
    try {
      const res = await fetch('/api/status', { cache: 'no-store' });
      if (!res.ok) throw new Error('status failed');
      render(await res.json());
    } catch {
      $('live-badge').className = 'live-badge offline';
      $('live-text').textContent = 'Retrying';
    } finally {
      clearTimeout(timer);
      timer = setTimeout(poll, document.hidden ? 10000 : 2500);
    }
  }

  $('subs-refresh-btn').addEventListener('click', async () => {
    const btn = $('subs-refresh-btn');
    btn.disabled = true;
    try {
      const r = await fetch('/api/subscriptions', { cache: 'no-store' });
      if (r.ok) renderSubscriptions(await r.json(), Date.now());
    } finally {
      btn.disabled = false;
    }
  });

  const pinBtn = $('topmost-btn');
  const setPin = (on) => {
    pinBtn.classList.toggle('active', Boolean(on));
    pinBtn.textContent = on ? 'Pinned' : 'Pin';
  };
  fetch('/api/topmost', { cache: 'no-store' })
    .then((r) => (r.ok ? r.json() : null))
    .then((d) => d && setPin(d.topmost))
    .catch(() => {});
  pinBtn.addEventListener('click', async () => {
    const r = await fetch('/api/topmost', { method: 'POST', cache: 'no-store' });
    if (r.ok) {
      const d = await r.json();
      setPin(d.topmost);
    }
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      fetch('/api/hide', { method: 'POST', cache: 'no-store' }).catch(() => {});
    }
  });

  poll();
})();
