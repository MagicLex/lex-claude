#!/usr/bin/env node
// CDP endpoint for agents, backed by the lc-browser extension in one Chrome profile.
// The extension drives tabs with chrome.debugger, so Chrome never shows its
// "Allow remote debugging?" dialog and no other profile is reachable.
// agent-browser speaks CDP to this relay; the relay emulates the browser-level
// Target domain and forwards every per-tab command to the extension.
//
//   node relay.mjs <port>
//   GET /status          extension, account, tabs, clients
//   GET /front/<target>  bring that tab forward (only on request; Page.bringToFront is dropped)
import http from 'node:http';
import { randomUUID } from 'node:crypto';
import { WebSocketServer } from 'ws';

const PORT = Number(process.argv[2] || process.env.LC_BROWSER_PORT);
if (!PORT) { console.error('usage: relay.mjs <port>'); process.exit(2); }
const CONTEXT = 'lc-browser';
const log = (...a) => console.log(new Date().toISOString(), ...a);

let ext = null;
let extInfo = {};
let nextExtId = 1;
const extPending = new Map();
const tabs = new Map();        // targetId -> { tabId, url, title }
const sessions = new Map();    // sessionId -> { client, targetId }
const clients = new Set();     // { ws, discover }
const frontAllowed = new Set();

function extCall(cmd, args = {}) {
  return new Promise((resolve, reject) => {
    if (!ext) return reject(new Error('lc-browser extension not connected: open Chrome on its profile'));
    const id = nextExtId++;
    const timer = setTimeout(() => { extPending.delete(id); reject(new Error(`${cmd}: no answer from the extension in 30s`)); }, 30000);
    extPending.set(id, { resolve, reject, timer });
    ext.send(JSON.stringify({ id, cmd, ...args }));
  });
}

const info = (targetId) => {
  const t = tabs.get(targetId);
  const attached = [...sessions.values()].some((s) => s.targetId === targetId);
  return { targetId, type: 'page', title: t?.title ?? '', url: t?.url ?? '', attached, canAccessOpener: false, browserContextId: CONTEXT };
};
const send = (ws, msg) => { if (ws.readyState === 1) ws.send(JSON.stringify(msg)); };
const broadcast = (method, params) => { for (const c of clients) if (c.discover) send(c.ws, { method, params }); };
const targetOfTab = (tabId) => [...tabs].find(([, t]) => t.tabId === tabId)?.[0];

function upsertTab(t) {
  const known = tabs.has(t.targetId);
  tabs.set(t.targetId, { tabId: t.tabId, url: t.url, title: t.title });
  broadcast(known ? 'Target.targetInfoChanged' : 'Target.targetCreated', { targetInfo: info(t.targetId) });
}

function dropTab(targetId) {
  if (!tabs.has(targetId)) return;
  for (const [sid, s] of sessions) {
    if (s.targetId !== targetId) continue;
    sessions.delete(sid);
    send(s.client.ws, { method: 'Target.detachedFromTarget', params: { sessionId: sid, targetId } });
  }
  tabs.delete(targetId);
  frontAllowed.delete(targetId);
  broadcast('Target.targetDestroyed', { targetId });
}

async function releaseIfUnused(targetId) {
  if ([...sessions.values()].some((s) => s.targetId === targetId)) return;
  const t = tabs.get(targetId);
  if (t) await extCall('detach', { tabId: t.tabId }).catch(() => {});
}

// Browser-level methods agent-browser uses; anything else is refused.
async function browserCall(client, method, params) {
  switch (method) {
    case 'Browser.getVersion':
      return { protocolVersion: '1.3', product: extInfo.product ?? 'Chrome', revision: '', userAgent: extInfo.ua ?? '', jsVersion: '' };
    case 'Target.setDiscoverTargets':
      client.discover = !!params.discover;
      if (client.discover) setImmediate(() => { for (const id of tabs.keys()) send(client.ws, { method: 'Target.targetCreated', params: { targetInfo: info(id) } }); });
      return {};
    case 'Target.getTargets':
      return { targetInfos: [...tabs.keys()].map(info) };
    case 'Target.getTargetInfo':
      return { targetInfo: info(params.targetId) };
    case 'Target.createTarget': {
      const t = await extCall('create', { url: params.url || 'about:blank' });
      upsertTab(t);
      return { targetId: t.targetId };
    }
    case 'Target.closeTarget': {
      const t = tabs.get(params.targetId);
      if (!t) throw new Error(`no tab ${params.targetId}`);
      await extCall('close', { tabId: t.tabId });
      dropTab(params.targetId);
      return { success: true };
    }
    case 'Target.attachToTarget': {
      const t = tabs.get(params.targetId);
      if (!t) throw new Error(`no tab ${params.targetId} in the agents' profile`);
      await extCall('attach', { tabId: t.tabId });
      const sessionId = randomUUID().replaceAll('-', '').toUpperCase();
      sessions.set(sessionId, { client, targetId: params.targetId });
      send(client.ws, { method: 'Target.attachedToTarget', params: { sessionId, targetInfo: info(params.targetId), waitingForDebugger: false } });
      return { sessionId };
    }
    case 'Target.detachFromTarget': {
      const s = sessions.get(params.sessionId);
      sessions.delete(params.sessionId);
      if (s) await releaseIfUnused(s.targetId);
      return {};
    }
    case 'Target.setAutoAttach':
    case 'Target.activateTarget':
    case 'Browser.close':
      return {};
    default:
      throw Object.assign(new Error(`${method} is not supported by the lc-browser relay`), { code: -32601 });
  }
}

async function sessionCall(sessionId, method, params) {
  const s = sessions.get(sessionId);
  if (!s) throw new Error(`no session ${sessionId}`);
  if (method === 'Target.setAutoAttach') return {};
  if (method === 'Page.bringToFront' && !frontAllowed.has(s.targetId)) return {};
  return extCall('send', { tabId: tabs.get(s.targetId).tabId, method, params: params ?? {} });
}

function onClient(ws) {
  const client = { ws, discover: false };
  clients.add(client);
  ws.on('message', async (raw) => {
    let msg;
    try { msg = JSON.parse(raw.toString()); } catch { return; }
    const reply = { id: msg.id, ...(msg.sessionId ? { sessionId: msg.sessionId } : {}) };
    try {
      reply.result = msg.sessionId
        ? await sessionCall(msg.sessionId, msg.method, msg.params)
        : await browserCall(client, msg.method, msg.params ?? {});
    } catch (e) {
      reply.error = { code: e.code ?? -32000, message: e.message };
    }
    send(ws, reply);
  });
  ws.on('close', async () => {
    clients.delete(client);
    const left = new Set();
    for (const [sid, s] of sessions) if (s.client === client) { sessions.delete(sid); left.add(s.targetId); }
    for (const id of left) await releaseIfUnused(id);
  });
}

function onExtension(ws) {
  if (ext) ext.close(4000, 'replaced');
  ext = ws;
  const ping = setInterval(() => send(ws, { type: 'ping' }), 20000);
  ws.on('message', (raw) => {
    let m;
    try { m = JSON.parse(raw.toString()); } catch { return; }
    if (m.id !== undefined && extPending.has(m.id)) {
      const p = extPending.get(m.id);
      extPending.delete(m.id);
      clearTimeout(p.timer);
      return m.error ? p.reject(new Error(m.error)) : p.resolve(m.result);
    }
    if (m.type === 'hello') {
      extInfo = { email: m.email, ua: m.ua, product: m.product };
      for (const id of [...tabs.keys()]) if (!m.tabs.some((t) => t.targetId === id)) dropTab(id);
      for (const t of m.tabs) upsertTab(t);
      log(`extension connected: ${m.email || 'profile with no account'}, ${m.tabs.length} tabs`);
    } else if (m.type === 'event') {
      const targetId = targetOfTab(m.tabId);
      for (const [sid, s] of sessions) if (s.targetId === targetId) send(s.client.ws, { method: m.method, params: m.params, sessionId: sid });
    } else if (m.type === 'tab') {
      if (m.event === 'removed') dropTab(targetOfTab(m.tabId));
      else upsertTab(m.tab);
    } else if (m.type === 'detached') {
      const targetId = targetOfTab(m.tabId);
      for (const [sid, s] of sessions) {
        if (s.targetId !== targetId) continue;
        sessions.delete(sid);
        send(s.client.ws, { method: 'Target.detachedFromTarget', params: { sessionId: sid, targetId } });
      }
    }
  });
  ws.on('close', () => {
    clearInterval(ping);
    if (ext !== ws) return;
    ext = null;
    for (const [id, p] of extPending) { clearTimeout(p.timer); p.reject(new Error('lc-browser extension disconnected')); extPending.delete(id); }
    for (const id of [...tabs.keys()]) dropTab(id);
    log('extension disconnected');
  });
}

const server = http.createServer(async (req, res) => {
  const json = (code, body) => { res.writeHead(code, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(body)); };
  const url = new URL(req.url, `http://127.0.0.1:${PORT}`);
  if (url.pathname === '/json/version') {
    return json(200, { Browser: extInfo.product ?? 'Chrome', 'Protocol-Version': '1.3', 'User-Agent': extInfo.ua ?? '',
      webSocketDebuggerUrl: `ws://127.0.0.1:${PORT}/devtools/browser/${CONTEXT}` });
  }
  if (url.pathname === '/json/list' || url.pathname === '/json') {
    return json(200, [...tabs.keys()].map((id) => ({ id, ...info(id) })));
  }
  if (url.pathname === '/status') {
    return json(200, { extension: !!ext, account: extInfo.email ?? null, tabs: tabs.size, clients: clients.size, sessions: sessions.size });
  }
  const front = url.pathname.match(/^\/front\/(.+)$/);
  if (front) {
    const t = tabs.get(front[1]);
    if (!t) return json(404, { error: `no tab ${front[1]}` });
    frontAllowed.add(front[1]);
    try { await extCall('front', { tabId: t.tabId }); return json(200, { ok: true }); } catch (e) { return json(503, { error: e.message }); }
  }
  json(404, { error: 'not found' });
});

const wss = new WebSocketServer({ noServer: true, maxPayload: 256 * 1024 * 1024 });
server.on('upgrade', (req, socket, head) => {
  // Only local pages and tools: a web page could otherwise drive the profile.
  const origin = req.headers.origin ?? '';
  const isExtension = req.url === '/extension';
  if (isExtension ? !origin.startsWith('chrome-extension://') : origin !== '') { socket.destroy(); return; }
  wss.handleUpgrade(req, socket, head, (ws) => (isExtension ? onExtension(ws) : onClient(ws)));
});
server.listen(PORT, '127.0.0.1', () => log(`lc-browser relay on 127.0.0.1:${PORT}`));
