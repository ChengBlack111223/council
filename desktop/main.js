'use strict';

const {
  app,
  BrowserWindow,
  Menu,
  Notification,
  Tray,
  dialog,
  ipcMain,
  nativeImage,
  nativeTheme,
  screen,
  shell,
} = require('electron');
const { execFileSync, spawn, spawnSync } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');

const APP_USER_MODEL_ID = 'ai.council.desktop';
const MIN_WIDTH = 1024;
const MIN_HEIGHT = 680;
const DEFAULT_WIDTH = 1380;
const DEFAULT_HEIGHT = 860;
const BACKEND_START_TIMEOUT_MS = 25000;
const HEALTH_POLL_TIMEOUT_MS = 10000;
const SHUTDOWN_HTTP_TIMEOUT_MS = 3000;
const SHUTDOWN_EXIT_WAIT_MS = 1500;
const MAX_LOG_BYTES = 5 * 1024 * 1024;

// Support isolated test/dev profiles cleanly via env var.
if (process.env.COUNCIL_ELECTRON_USER_DATA) {
  try {
    app.setPath('userData', process.env.COUNCIL_ELECTRON_USER_DATA);
  } catch {
    // Ignore if unavailable before ready.
  }
}

function getCouncilHome() {
  return process.env.COUNCIL_HOME
    ? path.resolve(process.env.COUNCIL_HOME)
    : path.join(os.homedir(), '.council');
}

function ensureCouncilHome() {
  const dir = getCouncilHome();
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

function getLogPath() {
  return path.join(getCouncilHome(), 'desktop-backend.log');
}

function getWindowStatePath() {
  return path.join(getCouncilHome(), 'desktop-window.json');
}

function getIconPath(kind = 'auto') {
  let assetsDir = path.join(__dirname, 'assets');
  if (app.isPackaged) {
    const unpackedAssets = assetsDir.replace(/app\.asar([\\/])/i, 'app.asar.unpacked$1');
    if (fs.existsSync(unpackedAssets)) assetsDir = unpackedAssets;
  }
  const ico = path.join(assetsDir, 'icon.ico');
  const png = path.join(assetsDir, 'icon.png');
  if (kind === 'ico' && fs.existsSync(ico)) return ico;
  if (kind === 'png' && fs.existsSync(png)) return png;
  if (process.platform === 'win32' && fs.existsSync(ico)) return ico;
  if (fs.existsSync(png)) return png;
  return ico;
}

function appendLog(message) {
  try {
    ensureCouncilHome();
    const logFile = getLogPath();
    try {
      const st = fs.statSync(logFile);
      if (st.size > MAX_LOG_BYTES) {
        const rotated = `${logFile}.1`;
        if (fs.existsSync(rotated)) fs.unlinkSync(rotated);
        fs.renameSync(logFile, rotated);
      }
    } catch {
      // File may not exist yet.
    }
    const line = `[${new Date().toISOString()}] ${String(message).replace(/\r?\n$/, '')}\n`;
    fs.appendFileSync(logFile, line, 'utf8');
  } catch {
    // Logging must never crash the desktop shell.
  }
}

function isHttpUrl(rawUrl) {
  if (typeof rawUrl !== 'string' || !rawUrl.trim()) return false;
  try {
    const parsed = new URL(rawUrl);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:';
  } catch {
    return false;
  }
}

function isSameBackendOrigin(rawUrl, expectedOrigin) {
  if (!rawUrl || !expectedOrigin) return false;
  try {
    return new URL(rawUrl).origin === expectedOrigin;
  } catch {
    return false;
  }
}

function isProcessAlive(pid) {
  if (!pid || !Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return Boolean(err && err.code === 'EPERM');
  }
}

function detectPython() {
  const candidates = [];
  if (process.env.COUNCIL_PYTHON && process.env.COUNCIL_PYTHON.trim()) {
    candidates.push({ command: process.env.COUNCIL_PYTHON.trim(), args: [], explicit: true });
  }
  candidates.push(
    { command: 'python', args: [] },
    { command: 'py', args: ['-3'] },
    { command: 'python3', args: [] },
    { command: 'pythonw', args: [] },
  );

  const probeCode =
    'import sys; ok = sys.version_info >= (3, 10); print(f"{sys.version_info[0]}.{sys.version_info[1]}"); raise SystemExit(0 if ok else 2)';

  for (const cand of candidates) {
    try {
      const res = spawnSync(cand.command, [...cand.args, '-c', probeCode], {
        windowsHide: true,
        timeout: 4000,
        encoding: 'utf8',
        stdio: ['ignore', 'pipe', 'pipe'],
      });
      if (res.error) continue;
      if (res.status === 0) {
        const version = String(res.stdout || '').trim();
        if (cand.command.toLowerCase().includes('pythonw') || /^3\.\d+$/.test(version)) {
          appendLog(`Selected Python: ${cand.command} ${cand.args.join(' ')} (v${version || 'unknown'})`);
          return { command: cand.command, args: cand.args, version };
        }
      }
      if (cand.explicit) {
        throw new Error(
          `COUNCIL_PYTHON (${cand.command}) is not a valid Python 3.10+ interpreter (exit=${res.status}, stderr=${String(res.stderr || '').trim()})`,
        );
      }
    } catch (err) {
      if (cand.explicit) throw err;
    }
  }

  throw new Error(
    '未找到可用的 Python 3.10+ 解释器。请安装 Python 并加入 PATH，或设置环境变量 COUNCIL_PYTHON。',
  );
}

function resolveBackendPaths() {
  if (app.isPackaged) {
    const scriptsRoot = path.join(process.resourcesPath, 'council-scripts');
    return {
      cliScript: path.join(scriptsRoot, 'council_server', 'cli.py'),
      distDir: path.join(scriptsRoot, 'watch', 'dist'),
      cwd: scriptsRoot,
    };
  }
  const repoRoot = path.resolve(__dirname, '..');
  const scriptsRoot = path.join(repoRoot, 'skills', 'council', 'scripts');
  const customCli = process.env.COUNCIL_BACKEND_CLI ? path.resolve(process.env.COUNCIL_BACKEND_CLI) : null;
  const customDist = process.env.COUNCIL_DIST_DIR ? path.resolve(process.env.COUNCIL_DIST_DIR) : null;
  return {
    cliScript: customCli || path.join(scriptsRoot, 'council_server', 'cli.py'),
    distDir: customDist || path.join(scriptsRoot, 'watch', 'dist'),
    cwd: customCli ? path.dirname(customCli) : repoRoot,
  };
}

function loadWindowState() {
  const defaults = { width: DEFAULT_WIDTH, height: DEFAULT_HEIGHT, isMaximized: false };
  try {
    const raw = fs.readFileSync(getWindowStatePath(), 'utf8');
    const saved = JSON.parse(raw);
    if (!saved || typeof saved !== 'object') return defaults;

    const width = Number.isFinite(saved.width) ? Math.max(MIN_WIDTH, Math.round(saved.width)) : DEFAULT_WIDTH;
    const height = Number.isFinite(saved.height) ? Math.max(MIN_HEIGHT, Math.round(saved.height)) : DEFAULT_HEIGHT;
    const isMaximized = Boolean(saved.isMaximized);

    if (Number.isFinite(saved.x) && Number.isFinite(saved.y)) {
      const candidate = { x: Math.round(saved.x), y: Math.round(saved.y), width, height };
      const displays = screen.getAllDisplays();
      const visible = displays.some((d) => {
        const area = d.workArea;
        const overlapX = Math.min(candidate.x + candidate.width, area.x + area.width) - Math.max(candidate.x, area.x);
        const overlapY = Math.min(candidate.y + candidate.height, area.y + area.height) - Math.max(candidate.y, area.y);
        return overlapX >= 100 && overlapY >= 80;
      });
      if (visible) return { ...candidate, isMaximized };
    }
    return { width, height, isMaximized };
  } catch {
    return defaults;
  }
}

function saveWindowState(win) {
  if (!win || win.isDestroyed()) return;
  try {
    ensureCouncilHome();
    const isMaximized = win.isMaximized();
    const bounds = isMaximized ? win.getNormalBounds() : win.getBounds();
    const payload = {
      x: Math.round(bounds.x),
      y: Math.round(bounds.y),
      width: Math.max(MIN_WIDTH, Math.round(bounds.width)),
      height: Math.max(MIN_HEIGHT, Math.round(bounds.height)),
      isMaximized,
    };
    const target = getWindowStatePath();
    const tmp = `${target}.${process.pid}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(payload, null, 2), 'utf8');
    fs.renameSync(tmp, target);
  } catch {
    // Non-fatal.
  }
}

function httpGetJson(url, headers = {}, timeoutMs = 2000) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, { headers, timeout: timeoutMs }, (res) => {
      let body = '';
      res.setEncoding('utf8');
      res.on('data', (chunk) => {
        body += chunk;
        if (body.length > 256 * 1024) {
          req.destroy(new Error('Health response too large'));
        }
      });
      res.on('end', () => {
        if (res.statusCode !== 200) {
          return reject(new Error(`HTTP ${res.statusCode}: ${body.slice(0, 200)}`));
        }
        try {
          resolve(JSON.parse(body));
        } catch (err) {
          reject(new Error(`Invalid JSON from health endpoint: ${err.message}`));
        }
      });
    });
    req.on('timeout', () => req.destroy(new Error('Health check timed out')));
    req.on('error', reject);
  });
}

function httpPostShutdown(baseUrl, authToken, timeoutMs = SHUTDOWN_HTTP_TIMEOUT_MS) {
  return new Promise((resolve) => {
    let target;
    try {
      target = new URL('/api/v2/shutdown', baseUrl);
    } catch {
      return resolve(false);
    }
    const req = http.request(
      {
        hostname: target.hostname,
        port: target.port,
        path: target.pathname,
        method: 'POST',
        headers: {
          'X-Council-Token': authToken,
          'Content-Length': '0',
        },
        timeout: timeoutMs,
      },
      (res) => {
        res.resume();
        res.on('end', () => resolve(res.statusCode >= 200 && res.statusCode < 500));
      },
    );
    req.on('timeout', () => {
      req.destroy();
      resolve(false);
    });
    req.on('error', () => resolve(false));
    req.end();
  });
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitForHealth(baseUrl, authToken, timeoutMs = HEALTH_POLL_TIMEOUT_MS) {
  const deadline = Date.now() + timeoutMs;
  let lastErr = null;
  while (Date.now() < deadline) {
    if (isQuitting) throw new Error('Application quitting');
    if (backendExited) throw new Error('Backend process exited before becoming healthy');
    try {
      const data = await httpGetJson(
        `${baseUrl}/api/v2/health`,
        { 'X-Council-Token': authToken },
        2000,
      );
      if (data && data.ok === true) {
        return data;
      }
      lastErr = new Error(`Unexpected health payload: ${JSON.stringify(data).slice(0, 200)}`);
    } catch (err) {
      lastErr = err;
    }
    await sleep(150);
  }
  throw new Error(`健康检查超时 (${timeoutMs}ms): ${lastErr ? lastErr.message : 'unknown error'}`);
}

function sanitizeFilename(rawName, fallback = 'council-export.md') {
  if (typeof rawName !== 'string') return fallback;
  let name = path.basename(rawName.trim());
  name = name.replace(/[<>:"/\\|?*\x00-\x1f]/g, '_').replace(/[. ]+$/g, '').trim();
  if (!name || name === '.' || name === '..') return fallback;
  const parsed = path.parse(name);
  const stem = (parsed.name || '').trim();
  if (!stem || /^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/i.test(stem)) {
    name = `_${name}`;
  }
  if (name.length > 180) {
    const ext = parsed.ext.slice(0, 20);
    const maxStem = Math.max(1, 180 - ext.length);
    name = `${path.parse(name).name.slice(0, maxStem)}${ext}`;
  }
  return name || fallback;
}

function normalizeSaveFilters(rawFilters) {
  if (!Array.isArray(rawFilters)) return null;
  const out = [];
  for (const item of rawFilters) {
    if (!item || typeof item !== 'object') continue;
    const name = typeof item.name === 'string' && item.name.trim() ? item.name.trim().slice(0, 64) : '';
    if (!name || !Array.isArray(item.extensions)) continue;
    const extensions = item.extensions
      .filter((ext) => typeof ext === 'string')
      .map((ext) => ext.trim().replace(/^\.+/, '').replace(/[^a-zA-Z0-9*_-]/g, ''))
      .filter(Boolean)
      .slice(0, 20);
    if (extensions.length > 0) {
      out.push({ name, extensions });
    }
  }
  return out.length > 0 ? out : null;
}

function buildSplashDataUrl(isDark = nativeTheme.shouldUseDarkColors) {
  const palette = isDark
    ? {
        bg: '#111113',
        border: '#27272a',
        title: '#f4f4f5',
        sub: '#a1a1aa',
        barBg: '#27272a',
        barFg: '#f4f4f5',
      }
    : {
        bg: '#ffffff',
        border: '#e4e4e7',
        title: '#18181b',
        sub: '#71717a',
        barBg: '#f4f4f5',
        barFg: '#18181b',
      };

  const html = `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<title>Council</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 100%; height: 100%; overflow: hidden;
    background: ${palette.bg}; color: ${palette.title};
    font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
    user-select: none; -webkit-app-region: drag;
  }
  .card {
    width: 100%; height: 100%;
    display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 16px;
    border: 1px solid ${palette.border};
    border-radius: 14px;
    background: ${palette.bg};
  }
  .title { font-size: 20px; font-weight: 600; letter-spacing: 0.2px; color: ${palette.title}; }
  .sub { font-size: 12.5px; color: ${palette.sub}; }
  .bar { width: 176px; height: 2.5px; border-radius: 99px; background: ${palette.barBg}; overflow: hidden; }
  .bar > span {
    display: block; width: 40%; height: 100%; border-radius: 99px;
    background: ${palette.barFg};
    animation: slide 1.2s ease-in-out infinite;
  }
  @keyframes slide {
    0% { transform: translateX(-100%); }
    100% { transform: translateX(255%); }
  }
</style>
</head>
<body>
  <div class="card">
    <svg width="60" height="60" viewBox="0 0 256 256" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
      <defs>
        <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stop-color="#18181b"/>
          <stop offset="100%" stop-color="#0f0f12"/>
        </linearGradient>
        <radialGradient id="satin" cx="30%" cy="20%" r="65%">
          <stop offset="0%" stop-color="#ffffff" stop-opacity="0.06"/>
          <stop offset="55%" stop-color="#ffffff" stop-opacity="0.015"/>
          <stop offset="100%" stop-color="#000000" stop-opacity="0"/>
        </radialGradient>
        <radialGradient id="keystone-glow" cx="50%" cy="50%" r="50%">
          <stop offset="0%" stop-color="#14b8a6" stop-opacity="0.24"/>
          <stop offset="60%" stop-color="#14b8a6" stop-opacity="0.06"/>
          <stop offset="100%" stop-color="#14b8a6" stop-opacity="0"/>
        </radialGradient>
      </defs>
      <rect x="10" y="10" width="236" height="236" rx="56" fill="url(#bg)"/>
      <rect x="10" y="10" width="236" height="236" rx="56" fill="url(#satin)"/>
      <circle cx="194" cy="128" r="36" fill="url(#keystone-glow)"/>
      <rect x="11.00" y="11.00" width="234.00" height="234.00" rx="55.00"
            fill="none" stroke="#ffffff" stroke-opacity="0.10" stroke-width="1.5"/>
      <path d="M 152.72 189.19 A 66 66 0 1 1 152.72 66.81"
            fill="none" stroke="#fafafa" stroke-width="20" stroke-linecap="round"/>
      <circle cx="182.06" cy="90.14" r="10.5" fill="#f4f4f5"/>
      <circle cx="194" cy="128" r="13.0" fill="#14b8a6"/>
      <circle cx="182.06" cy="165.86" r="10.5" fill="#a1a1aa"/>
    </svg>
    <div class="title">Council</div>
    <div class="bar"><span></span></div>
    <div class="sub">正在启动本地多智能体服务…</div>
  </div>
</body>
</html>`;
  return `data:text/html;charset=utf-8,${encodeURIComponent(html)}`;
}

let mainWindow = null;
let splashWindow = null;
let tray = null;
let backendProc = null;
let backendPid = null;
let backendExited = false;
let apiBase = '';
let token = crypto.randomBytes(24).toString('base64url');
let isQuitting = false;
let shutdownCompleted = false;
let shutdownPromise = null;
let saveBoundsTimer = null;

function forceKillBackendSync() {
  const pid = backendPid;
  if (!pid || backendExited) return;
  if (!isProcessAlive(pid)) return;
  try {
    if (process.platform === 'win32') {
      execFileSync('taskkill', ['/PID', String(pid), '/T', '/F'], {
        windowsHide: true,
        timeout: 5000,
        stdio: 'ignore',
      });
    } else {
      try {
        process.kill(-pid, 'SIGKILL');
      } catch {
        process.kill(pid, 'SIGKILL');
      }
    }
    appendLog(`Force-killed backend PID ${pid}`);
  } catch {
    // Process may have exited between check and kill.
  }
}

async function shutdownBackend() {
  if (shutdownPromise) return shutdownPromise;
  shutdownPromise = (async () => {
    isQuitting = true;
    if (saveBoundsTimer) {
      clearTimeout(saveBoundsTimer);
      saveBoundsTimer = null;
    }
    if (mainWindow && !mainWindow.isDestroyed()) {
      saveWindowState(mainWindow);
    }

    const pid = backendPid;
    if (pid && !backendExited && apiBase && token) {
      appendLog(`Requesting graceful shutdown for PID ${pid} at ${apiBase}`);
      await httpPostShutdown(apiBase, token, SHUTDOWN_HTTP_TIMEOUT_MS);

      const waitDeadline = Date.now() + SHUTDOWN_EXIT_WAIT_MS;
      while (!backendExited && isProcessAlive(pid) && Date.now() < waitDeadline) {
        await sleep(100);
      }
    }

    if (pid && !backendExited && isProcessAlive(pid)) {
      if (process.platform === 'win32') {
        appendLog(`Backend PID ${pid} still alive; running taskkill /T /F`);
        forceKillBackendSync();
      } else {
        appendLog(`Backend PID ${pid} still alive; sending SIGTERM`);
        try {
          process.kill(pid, 'SIGTERM');
        } catch {
          // Ignore.
        }
        await sleep(500);
        if (!backendExited && isProcessAlive(pid)) {
          forceKillBackendSync();
        }
      }
    }

    if (backendProc) {
      backendProc.removeAllListeners();
      backendProc = null;
    }
    backendPid = null;

    if (tray) {
      tray.destroy();
      tray = null;
    }
    shutdownCompleted = true;
  })();
  return shutdownPromise;
}

function focusMainWindow() {
  const target = mainWindow && !mainWindow.isDestroyed() ? mainWindow : splashWindow;
  if (!target || target.isDestroyed()) return;
  if (target.isMinimized()) target.restore();
  if (!target.isVisible()) target.show();
  target.focus();
}

function openDataDirectory() {
  try {
    const dir = ensureCouncilHome();
    shell.openPath(dir);
  } catch (err) {
    appendLog(`Failed to open data directory: ${err.message}`);
  }
}

function startBackend() {
  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = (fn, value) => {
      if (settled) return;
      settled = true;
      clearTimeout(startTimer);
      fn(value);
    };

    let py;
    let paths;
    try {
      py = detectPython();
      paths = resolveBackendPaths();
    } catch (err) {
      return finish(reject, err);
    }

    if (!fs.existsSync(paths.cliScript)) {
      return finish(reject, new Error(`后端入口文件不存在: ${paths.cliScript}`));
    }

    const args = [
      ...py.args,
      paths.cliScript,
      '--port',
      '0',
      '--token',
      token,
      '--parent-pid',
      String(process.pid),
      '--no-open',
    ];

    if (fs.existsSync(path.join(paths.distDir, 'index.html'))) {
      args.push('--dist', paths.distDir);
    } else {
      appendLog(`Warning: built SPA not found at ${paths.distDir}; starting backend without --dist`);
    }

    appendLog(`Spawning backend: ${py.command} ${args.join(' ')} (cwd=${paths.cwd})`);

    backendExited = false;
    const child = spawn(py.command, args, {
      cwd: paths.cwd,
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
      env: {
        ...process.env,
        COUNCIL_DESKTOP: '1',
        PYTHONUNBUFFERED: '1',
        PYTHONUTF8: '1',
        PYTHONIOENCODING: 'utf-8',
      },
    });

    backendProc = child;
    backendPid = child.pid || null;

    let stdoutBuffer = '';
    let stderrTail = '';

    const startTimer = setTimeout(() => {
      finish(
        reject,
        new Error(
          `后端启动超时 (${BACKEND_START_TIMEOUT_MS}ms)。请查看日志: ${getLogPath()}\n${stderrTail.slice(-600)}`,
        ),
      );
    }, BACKEND_START_TIMEOUT_MS);

    child.on('error', (err) => {
      appendLog(`Backend spawn error: ${err.message}`);
      finish(reject, new Error(`无法启动 Python 后端: ${err.message}`));
    });

    child.stdout.setEncoding('utf8');
    child.stdout.on('data', (chunk) => {
      stdoutBuffer += chunk;
      let idx;
      while ((idx = stdoutBuffer.indexOf('\n')) >= 0) {
        const line = stdoutBuffer.slice(0, idx).trim();
        stdoutBuffer = stdoutBuffer.slice(idx + 1);
        if (!line) continue;
        if (!settled) {
          try {
            const payload = JSON.parse(line);
            if (
              payload &&
              payload.ok === true &&
              Number.isInteger(payload.port) &&
              payload.port > 0 &&
              payload.port <= 65535
            ) {
              const resolvedBase = `http://127.0.0.1:${payload.port}`;
              appendLog(`Backend announced ready on ${resolvedBase} (pid=${payload.pid || backendPid})`);
              finish(resolve, { port: payload.port, apiBase: resolvedBase });
              continue;
            }
          } catch {
            // Log non-JSON startup chatter without failing immediately.
          }
        }
        appendLog(`[backend stdout] ${line}`);
      }
    });

    child.stderr.setEncoding('utf8');
    child.stderr.on('data', (chunk) => {
      const text = String(chunk);
      stderrTail = (stderrTail + text).slice(-4000);
      for (const line of text.split(/\r?\n/)) {
        if (line.trim()) appendLog(`[backend stderr] ${line}`);
      }
    });

    child.on('exit', (code, signal) => {
      backendExited = true;
      appendLog(`Backend exited (code=${code}, signal=${signal})`);
      if (!settled) {
        finish(
          reject,
          new Error(
            `后端进程异常退出 (code=${code}, signal=${signal || 'none'})。请查看日志: ${getLogPath()}\n${stderrTail.slice(-600)}`,
          ),
        );
      } else if (!isQuitting) {
        dialog.showErrorBox(
          'Council 后端已退出',
          `本地后端服务意外停止 (code=${code})。\n详细信息已写入日志：\n${getLogPath()}`,
        );
        app.quit();
      }
    });
  });
}

function createSplashWindow() {
  const isDark = nativeTheme.shouldUseDarkColors;
  splashWindow = new BrowserWindow({
    width: 380,
    height: 250,
    frame: false,
    resizable: false,
    maximizable: false,
    minimizable: false,
    center: true,
    show: false,
    backgroundColor: isDark ? '#111113' : '#ffffff',
    icon: getIconPath(),
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
    },
  });
  splashWindow.on('closed', () => {
    splashWindow = null;
    if (!mainWindow && !isQuitting) {
      app.quit();
    }
  });
  splashWindow.once('ready-to-show', () => {
    if (splashWindow && !splashWindow.isDestroyed()) {
      splashWindow.show();
    }
  });
  splashWindow.loadURL(buildSplashDataUrl(isDark));
}

function buildAppMenu() {
  const template = [
    {
      label: '文件',
      submenu: [
        { label: '打开数据目录', click: openDataDirectory },
        { type: 'separator' },
        { label: '退出 Council', accelerator: 'CmdOrCtrl+Q', click: () => app.quit() },
      ],
    },
    {
      label: '编辑',
      submenu: [
        { role: 'undo', label: '撤销' },
        { role: 'redo', label: '重做' },
        { type: 'separator' },
        { role: 'cut', label: '剪切' },
        { role: 'copy', label: '复制' },
        { role: 'paste', label: '粘贴' },
        { role: 'selectAll', label: '全选' },
      ],
    },
    {
      label: '视图',
      submenu: [
        { role: 'reload', label: '重新加载', accelerator: 'CmdOrCtrl+R' },
        { role: 'forceReload', label: '强制重新加载', accelerator: 'CmdOrCtrl+Shift+R' },
        {
          label: '开发者工具',
          accelerator: 'CmdOrCtrl+Shift+I',
          click: () => {
            if (mainWindow && !mainWindow.isDestroyed()) {
              mainWindow.webContents.toggleDevTools();
            }
          },
        },
        { type: 'separator' },
        { role: 'resetZoom', label: '实际大小' },
        { role: 'zoomIn', label: '放大' },
        { role: 'zoomOut', label: '缩小' },
        { type: 'separator' },
        { role: 'togglefullscreen', label: '切换全屏' },
      ],
    },
    {
      label: '窗口',
      submenu: [
        { role: 'minimize', label: '最小化' },
        { role: 'close', label: '关闭窗口' },
      ],
    },
    {
      label: '帮助',
      submenu: [
        {
          label: '查看后端日志',
          click: () => {
            const logFile = getLogPath();
            if (fs.existsSync(logFile)) {
              shell.showItemInFolder(logFile);
            } else {
              openDataDirectory();
            }
          },
        },
        { type: 'separator' },
        {
          label: '关于 Council',
          click: () => {
            dialog.showMessageBox(mainWindow || undefined, {
              type: 'info',
              title: '关于 Council',
              message: `Council Desktop v${app.getVersion()}`,
              detail: '本地多智能体协作桌面端\n关闭窗口将同步退出本地后台服务。',
              buttons: ['确定'],
            });
          },
        },
      ],
    },
  ];
  return Menu.buildFromTemplate(template);
}

function createTray() {
  if (tray) return;
  const iconPath = getIconPath('auto');
  let icon = nativeImage.createFromPath(iconPath);
  if (icon.isEmpty()) {
    const fallback = getIconPath('png');
    icon = nativeImage.createFromPath(fallback);
  }
  if (!icon.isEmpty() && process.platform !== 'win32') {
    icon = icon.resize({ width: 18, height: 18 });
  }
  tray = new Tray(icon);
  tray.setToolTip('Council — 多智能体协作');
  const contextMenu = Menu.buildFromTemplate([
    { label: '打开 Council', click: focusMainWindow },
    { label: '打开数据目录', click: openDataDirectory },
    { type: 'separator' },
    { label: '退出', click: () => app.quit() },
  ]);
  tray.setContextMenu(contextMenu);
  tray.on('click', focusMainWindow);
  tray.on('double-click', focusMainWindow);
}

function createMainWindow() {
  const state = loadWindowState();
  const isDark = nativeTheme.shouldUseDarkColors;
  const bootstrapArg = Buffer.from(JSON.stringify({ apiBase, token }), 'utf8').toString('base64url');

  const winOptions = {
    width: state.width,
    height: state.height,
    minWidth: MIN_WIDTH,
    minHeight: MIN_HEIGHT,
    title: 'Council',
    show: false,
    autoHideMenuBar: true,
    backgroundColor: isDark ? '#111113' : '#ffffff',
    icon: getIconPath(),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
      spellcheck: false,
      additionalArguments: [`--council-bootstrap=${bootstrapArg}`],
    },
  };
  if (Number.isFinite(state.x) && Number.isFinite(state.y)) {
    winOptions.x = state.x;
    winOptions.y = state.y;
  }

  mainWindow = new BrowserWindow(winOptions);

  const scheduleSave = () => {
    if (saveBoundsTimer) clearTimeout(saveBoundsTimer);
    saveBoundsTimer = setTimeout(() => saveWindowState(mainWindow), 350);
  };
  mainWindow.on('resize', scheduleSave);
  mainWindow.on('move', scheduleSave);
  mainWindow.on('maximize', scheduleSave);
  mainWindow.on('unmaximize', scheduleSave);
  mainWindow.on('focus', () => {
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.flashFrame(false);
  });
  mainWindow.on('close', () => saveWindowState(mainWindow));
  mainWindow.on('closed', () => {
    mainWindow = null;
  });

  // Restrict navigation and popup windows safely.
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (isHttpUrl(url)) {
      shell.openExternal(url);
    }
    return { action: 'deny' };
  });

  mainWindow.webContents.on('will-navigate', (event, url) => {
    if (!isSameBackendOrigin(url, apiBase)) {
      event.preventDefault();
      if (isHttpUrl(url)) {
        shell.openExternal(url);
      }
    }
  });

  mainWindow.webContents.on('will-redirect', (event, url) => {
    if (!isSameBackendOrigin(url, apiBase)) {
      event.preventDefault();
      if (isHttpUrl(url)) {
        shell.openExternal(url);
      }
    }
  });

  let revealed = false;
  const revealWindow = () => {
    if (revealed || !mainWindow || mainWindow.isDestroyed()) return;
    revealed = true;
    if (state.isMaximized) {
      mainWindow.maximize();
    }
    mainWindow.show();
    mainWindow.focus();
    if (splashWindow && !splashWindow.isDestroyed()) {
      splashWindow.close();
      splashWindow = null;
    }
  };

  mainWindow.once('ready-to-show', revealWindow);
  const revealFallback = setTimeout(revealWindow, 5000);
  mainWindow.once('show', () => clearTimeout(revealFallback));

  // Explicit shortcut backup for DevTools even when menu bar is auto-hidden.
  mainWindow.webContents.on('before-input-event', (event, input) => {
    if (
      input.type === 'keyDown' &&
      input.control &&
      input.shift &&
      String(input.key).toLowerCase() === 'i'
    ) {
      mainWindow.webContents.toggleDevTools();
      event.preventDefault();
    }
  });

  mainWindow.loadURL(`${apiBase}/`).catch((err) => {
    appendLog(`Failed to load ${apiBase}/: ${err.message}`);
    dialog.showErrorBox('Council 加载失败', `无法加载本地界面 ${apiBase}/:\n${err.message}`);
    app.quit();
  });
}

function assertTrustedIpcSender(event) {
  const senderUrl = event && event.senderFrame ? event.senderFrame.url : '';
  if (!isSameBackendOrigin(senderUrl, apiBase)) {
    throw new Error('Unauthorized IPC sender origin');
  }
}

function registerIpcHandlers() {
  ipcMain.on('council:get-bootstrap', (event) => {
    const senderUrl = event && event.senderFrame ? event.senderFrame.url : '';
    if (isSameBackendOrigin(senderUrl, apiBase)) {
      event.returnValue = { apiBase, token };
    } else {
      event.returnValue = { apiBase: '', token: '' };
    }
  });

  ipcMain.handle('council:pick-directory', async (event) => {
    assertTrustedIpcSender(event);
    const result = await dialog.showOpenDialog(mainWindow || undefined, {
      title: '选择工作区目录',
      properties: ['openDirectory', 'createDirectory'],
    });
    if (result.canceled || !result.filePaths || result.filePaths.length === 0) {
      return null;
    }
    return result.filePaths[0];
  });

  ipcMain.handle('council:pick-files', async (event) => {
    assertTrustedIpcSender(event);
    const result = await dialog.showOpenDialog(mainWindow || undefined, {
      title: '选择附加文件',
      properties: ['openFile', 'multiSelections'],
    });
    return result.canceled ? [] : (result.filePaths || []);
  });

  ipcMain.handle('council:save-text-file', async (event, payload) => {
    assertTrustedIpcSender(event);
    if (!payload || typeof payload !== 'object') {
      throw new Error('Invalid save payload');
    }
    const { defaultName, content, filters } = payload;
    if (typeof content !== 'string') {
      throw new Error('Invalid file content');
    }
    const safeDefaultName = sanitizeFilename(defaultName, 'council-export.md');
    const validFilters = normalizeSaveFilters(filters);
    const result = await dialog.showSaveDialog(mainWindow || undefined, {
      title: '导出文件',
      defaultPath: safeDefaultName,
      filters: validFilters || [
        { name: 'Markdown', extensions: ['md'] },
        { name: 'All Files', extensions: ['*'] },
      ],
    });
    if (result.canceled || !result.filePath) {
      return { saved: false };
    }
    const targetPath = result.filePath;
    const tmpPath = `${targetPath}.${process.pid}.${Date.now()}.tmp`;
    try {
      fs.writeFileSync(tmpPath, content, 'utf8');
      fs.renameSync(tmpPath, targetPath);
    } catch (err) {
      try {
        if (fs.existsSync(tmpPath)) fs.unlinkSync(tmpPath);
      } catch {
        // Ignore cleanup failure.
      }
      throw err;
    }
    return { saved: true, path: targetPath };
  });

  ipcMain.handle('council:open-path', async (event, targetPath) => {
    assertTrustedIpcSender(event);
    if (typeof targetPath !== 'string' || !targetPath.trim()) {
      throw new Error('Invalid path');
    }
    const resolved = path.resolve(targetPath.trim());
    if (!fs.existsSync(resolved)) {
      throw new Error(`路径不存在: ${resolved}`);
    }
    const stat = fs.statSync(resolved);
    if (stat.isDirectory()) {
      const errMsg = await shell.openPath(resolved);
      if (errMsg) throw new Error(errMsg);
    } else {
      // Reveal files in Explorer instead of executing them.
      shell.showItemInFolder(resolved);
    }
  });

  ipcMain.handle('council:open-external', async (event, url) => {
    assertTrustedIpcSender(event);
    if (!isHttpUrl(url)) {
      throw new Error('Only http:// and https:// URLs are allowed');
    }
    await shell.openExternal(new URL(url).href);
  });

  ipcMain.handle('council:notify', async (event, title, body, meta) => {
    assertTrustedIpcSender(event);
    const safeTitle = String(title || 'Council').slice(0, 120);
    const safeBody = String(body || '').slice(0, 400);
    const roomId =
      meta && typeof meta === 'object' && typeof meta.roomId === 'string'
        ? meta.roomId.trim().slice(0, 128)
        : '';
    const seq =
      meta &&
      typeof meta === 'object' &&
      typeof meta.seq === 'number' &&
      Number.isInteger(meta.seq) &&
      meta.seq > 0
        ? meta.seq
        : null;
    if (
      mainWindow &&
      !mainWindow.isDestroyed() &&
      (!mainWindow.isFocused() || mainWindow.isMinimized())
    ) {
      mainWindow.flashFrame(true);
    }
    if (!Notification.isSupported()) return;
    const notification = new Notification({
      title: safeTitle,
      body: safeBody,
      icon: getIconPath('png'),
    });
    notification.on('click', () => {
      focusMainWindow();
      if (roomId && mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send('council:focus-room', { roomId, seq });
      }
    });
    notification.show();
  });

  ipcMain.handle('council:get-version', async (event) => {
    assertTrustedIpcSender(event);
    return app.getVersion();
  });
}

function handleTerminationSignal(signal) {
  appendLog(`Received ${signal}; shutting down cleanly`);
  shutdownBackend().finally(() => {
    process.exit(0);
  });
}

process.on('SIGINT', () => handleTerminationSignal('SIGINT'));
process.on('SIGTERM', () => handleTerminationSignal('SIGTERM'));
process.on('exit', () => {
  if (!shutdownCompleted) {
    forceKillBackendSync();
  }
});

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    focusMainWindow();
  });

  app.on('window-all-closed', () => {
    // Closing the main window quits cleanly on Windows/Linux (zero lingering backend processes).
    app.quit();
  });

  app.on('before-quit', (event) => {
    if (!shutdownCompleted) {
      event.preventDefault();
      shutdownBackend().finally(() => {
        app.quit();
      });
    }
  });

  app.whenReady().then(async () => {
    if (process.platform === 'win32') {
      app.setAppUserModelId(APP_USER_MODEL_ID);
    }

    Menu.setApplicationMenu(buildAppMenu());
    registerIpcHandlers();
    createSplashWindow();

    try {
      const started = await startBackend();
      apiBase = started.apiBase;

      const health = await waitForHealth(apiBase, token, HEALTH_POLL_TIMEOUT_MS);
      appendLog(`Health check passed: ${JSON.stringify(health)}`);

      if (isQuitting) return;
      createTray();
      createMainWindow();
    } catch (err) {
      const message = err && err.message ? err.message : String(err);
      appendLog(`Startup failed: ${message}`);
      if (splashWindow && !splashWindow.isDestroyed()) {
        splashWindow.close();
        splashWindow = null;
      }
      if (!isQuitting) {
        dialog.showErrorBox('Council 启动失败', message);
      }
      await shutdownBackend();
      app.quit();
    }
  });
}
