# ai-hud-bar

Ultra-slim **Windows AppBar HUD & detail drawer** for local/remote OpenAI-compatible LLMs, GPU/CPU/RAM telemetry, AI subscription quota pacing, and active browser downloads — plus a standalone **multi-endpoint priority failover router**.

> Zero third-party dependencies for the HUD bar (`Python 3.10+` stdlib) and loopback dashboard (`Node.js 20+` built-ins). Only the optional failover router uses `aiohttp`.

## Features

### 1. Windows AppBar HUD Bar (`hud/hud_bar.pyw`)
- Docks to **Top** or **Bottom** as a native Windows AppBar (`SHAppBarMessage`) or runs as a **Free-Drag** floating overlay.
- Aware of left/right vertical Windows taskbars (`SPI_GETWORKAREA` + `SetWindowPos`) and auto-adapts on resolution or monitor changes.
- Global hotkeys:
  - `Ctrl+Alt+B` — show/hide HUD bar (releases AppBar work area when hidden)
  - `Ctrl+Alt+G` — toggle detail drawer (`Esc` hides drawer)
- Displays:
  - Configured OpenAI-compatible LLM endpoints (`available/total` slots or `ON/OFF`) and optional failover router stats
  - NVIDIA GPU VRAM, utilization, temperature, and power (`nvidia-smi`)
  - Host RAM, CPU utilization, and ACPI thermal zone temperature (Win32 PDH)
  - Optional KV cache & decode speed telemetry (`telemetryUrl`)
  - Subscription remaining quotas (5h/weekly), reset countdowns, and daily burn pace
  - Active Chromium downloads (Edge, Chrome, Brave, Whale) and temp files (`.crdownload`, `.part`, `.tmp`, `.!ut`) with `%`, speed, ETA, and completion alert banner

### 2. Loopback Detail Dashboard (`server/server.mjs`)
- Runs strictly on `127.0.0.1` with `Host` and `Origin` validation (403 on forged hosts or cross-origin POSTs).
- Dark/light theme auto-sync (`prefers-color-scheme`), Always-on-Top pin toggle, manual quota refresh.
- Tracks 7-day rolling quota history locally in `%LOCALAPPDATA%\AiHudBar\quota-history.jsonl` to calculate daily budget and pace (`relaxed`, `on-track`, `fast`).

### 3. Generic Priority Failover Router (`router/failover_router.py`)
- Routes OpenAI-compatible `/v1/chat/completions` requests across any **N** ordered backends (e.g., remote multi-slot GPU server → local GPU).
- Per-backend concurrency semaphores and optional `/models` readiness/slot checks (`available_slots <= 0`, `busy`, `loading`, HTTP `408/429/5xx`).
- **Secret & local-pin guard**: requests containing credential patterns or matching `local_pin_pattern` (default `[local]` / `local only`) automatically skip backends where `allow_secrets` is `false`.
- **Pre-stream SSE failover**: skips leading SSE blank/comment lines (`:keep-alive`) before committing response headers, so disconnects before the first token fail over transparently.
- Configurable `sock_read_timeout` (default `600s`) for long prompt prefills.
- Never forwards client `Authorization` headers to backends without an explicit `api_key_env`.

## Architecture

```text
[ Windows AppBar HUD (hud/hud_bar.pyw) ]  <-- Ctrl+Alt+B / Ctrl+Alt+G -->  [ Edge/Chrome --app Drawer ]
                   |                                                                   |
                   +-------------------- http://127.0.0.1:18865 -----------------------+
                                          (server/server.mjs)
                                                   |
         +---------------------------+-------------+-------------+---------------------------+
         |                           |                           |                           |
  nvidia-smi / OS             hud/telemetry.py         OpenAI /v1/models         Quota log/CLI sources
   GPU/RAM/CPU             CPU temp + Downloads       & optional /health          (optional, read-only)

[ OpenAI Client ] -> [ router/failover_router.py (:18194) ] -> Backend 1 (allow_secrets=false)
                                                            -> Backend 2 (allow_secrets=true, local fallback)
```

## Quick Start

### HUD Bar & Detail Dashboard (Windows)
Prerequisites: **Python 3.10+**, **Node.js 20+**, and **Microsoft Edge** or **Google Chrome**.

```powershell
git clone https://github.com/kea9997/ai-hud-bar.git
cd ai-hud-bar
copy config.example.json config.json
# Edit config.json with your endpoints
.\start-hud.cmd
```

Right-click the bar anytime to switch between **Dock Top**, **Dock Bottom**, **Free Drag Overlay**, or **Reset Position**.

### Failover Router (Optional)
```powershell
pip install -r router\requirements.txt
copy router\router.example.json router\router.json
# Edit router\router.json with your backend URLs and model names
python router\failover_router.py --config router\router.json --log-file router.log
```

## Configuration

- **`config.json`** (copied from [`config.example.json`](config.example.json)):
  - `port`: loopback dashboard port (default `18865`)
  - `endpoints`: OpenAI-compatible servers (`baseUrl`, `model`, optional `apiKeyEnv`, optional `telemetryUrl`)
  - `routers`: optional failover router health endpoints (`healthUrl`)
  - `subscriptions`: optional read-only quota sources (`codexSessions`, `antigravityCli`)
  - `telemetry`: toggle `gpu`, `cpuTemp`, `downloads`, and optional custom `downloadsDir`
- **`router/router.json`** (copied from [`router/router.example.json`](router/router.example.json)):
  - `host`, `port`, `sock_read_timeout`, optional `api_key_env`, `local_pin_pattern`
  - `backends`: ordered array of `{ name, base_url, model, max_concurrency, allow_secrets, api_key_env, check_models }`

## Hotkeys

| Hotkey | Action |
|---|---|
| `Ctrl+Alt+B` | Show / hide the HUD bar (releases reserved AppBar area) |
| `Ctrl+Alt+G` | Open / hide the detail drawer |
| `Esc` | Hide the detail drawer when focused |
| Right-click bar | Dock Top / Dock Bottom / Free Drag / Reset Position / Quit |

## Security Model
- Loopback-only bindings (`127.0.0.1`) with strict `Host` and `Origin` header validation.
- Browser download history is opened strictly read-only (`?mode=ro&immutable=1`).
- Codex session usage scans read only the tail of JSONL files for `rate_limits` metadata.
- The failover router skips untrusted backends for credential patterns or local-pin markers and never writes prompt content to logs.

## Running Tests

```powershell
# Telemetry unit tests (Python stdlib)
python -m unittest tests\test_telemetry.py

# Failover router tests (requires aiohttp)
python -m unittest tests\test_router.py

# Server & quota-trend tests (Node.js 20+)
node --test tests\test_server.mjs
```

---

## 한국어 요약

**ai-hud-bar**는 로컬/원격 OpenAI 호환 LLM 서버, GPU/CPU/RAM/온도, AI 구독 남은 한도·일권장 추세, 브라우저 다운로드를 Windows 상단(또는 하단/자유 이동) 한 줄에 띄워 주는 **AppBar HUD 바 + 상세 현황판**과 **멀티 백엔드 우선순위 폴백 라우터**입니다.

- **무의존성 코어**: HUD(`hud/`)는 Python 표준 라이브러리만, 서버(`server/`)는 Node.js 내장 모듈만 사용합니다. 라우터(`router/`)만 `aiohttp`가 필요합니다.
- **작업 표시줄 자동 대응**: 좌측/우측 세로 작업 표시줄 및 해상도 변경 시 `SPI_GETWORKAREA` 기준으로 겹침 없이 자동 정렬합니다.
- **단축키**: `Ctrl+Alt+B`(상태바 토글), `Ctrl+Alt+G`(상세 패널 토글), `Esc`(패널 닫기), 우클릭(상단·하단·자유 이동).
- **보안 설계**: `127.0.0.1` 루프백 전용 + `Host`/`Origin` 검증, 브라우저 `History` 읽기 전용 조회, 민감 정보·`[local]` 키워드 감지 시 `allow_secrets: false` 원격 서버 자동 제외, SSE 스트림 시작 전 투명 폴백.
- **실행**: `config.example.json`을 `config.json`으로 복사해 수정한 뒤 `start-hud.cmd`를 실행합니다.

## License

MIT © 2026 kea9997
