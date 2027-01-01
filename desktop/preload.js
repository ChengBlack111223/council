'use strict';

const { contextBridge, ipcRenderer, webUtils } = require('electron');

function readBootstrap() {
  const prefix = '--council-bootstrap=';
  for (const arg of process.argv || []) {
    if (typeof arg === 'string' && arg.startsWith(prefix)) {
      try {
        const raw = Buffer.from(arg.slice(prefix.length), 'base64url').toString('utf8');
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed.apiBase === 'string' && typeof parsed.token === 'string') {
          return { apiBase: parsed.apiBase, token: parsed.token };
        }
      } catch {
        // Fall through to sync IPC fallback.
      }
    }
  }
  try {
    const syncData = ipcRenderer.sendSync('council:get-bootstrap');
    if (syncData && typeof syncData.apiBase === 'string' && typeof syncData.token === 'string') {
      return { apiBase: syncData.apiBase, token: syncData.token };
    }
  } catch {
    // Ignore if unavailable.
  }
  return { apiBase: '', token: '' };
}

const bootstrap = readBootstrap();
const currentOrigin = (() => {
  try {
    return window.location.origin;
  } catch {
    return '';
  }
})();

const isTrustedOrigin = Boolean(bootstrap.apiBase) && currentOrigin === bootstrap.apiBase;

const api = Object.freeze({
  isDesktop: true,
  token: isTrustedOrigin ? bootstrap.token : '',
  apiBase: isTrustedOrigin ? bootstrap.apiBase : '',
  pickDirectory: () => ipcRenderer.invoke('council:pick-directory'),
  pickFiles: () => ipcRenderer.invoke('council:pick-files'),
  saveTextFile: (defaultName, content, filters) =>
    ipcRenderer.invoke('council:save-text-file', { defaultName, content, filters }),
  getPathForFile: (file) => {
    try {
      return webUtils.getPathForFile(file) || '';
    } catch {
      return '';
    }
  },
  openPathInExplorer: (targetPath) => ipcRenderer.invoke('council:open-path', targetPath),
  openExternal: (url) => ipcRenderer.invoke('council:open-external', url),
  notify: (title, body, meta) => ipcRenderer.invoke('council:notify', title, body, meta),
  onFocusRoom: (cb) => {
    if (!isTrustedOrigin || typeof cb !== 'function') return () => {};
    const listener = (_event, payload) => {
      if (payload && typeof payload === 'object') cb(payload);
    };
    ipcRenderer.on('council:focus-room', listener);
    return () => {
      ipcRenderer.removeListener('council:focus-room', listener);
    };
  },
  getVersion: () => ipcRenderer.invoke('council:get-version'),
});

contextBridge.exposeInMainWorld('councilDesktop', api);
