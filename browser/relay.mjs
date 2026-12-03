#!/usr/bin/env node
// CDP endpoint for agents, backed by the lc-browser extension in Chrome profiles.
// The extension drives tabs with chrome.debugger, so Chrome never shows its
// "Allow remote debugging?" dialog, and a profile without it is out of reach.
// agent-browser speaks CDP to this relay; the relay emulates the browser-level
// Target domain and forwards every per-tab command to the extension.
// Each profile with the extension is one browser, keyed by its account:
// ws://127.0.0.1:<port>/devtools/browser/<account>. Any other path gets the
// default: the account in ./default (lc browser default <account>), else the
// profile that connected first.
//
//   node relay.mjs <port>
//   GET /status          profiles (account, tabs), default, clients
//   GET /front/<target>  bring that tab forward (only on request; Page.bringToFront is dropped)
import fs from 'node:fs';
import http from 'node:http';
import { randomUUID } from 'node:crypto';
import { WebSocketServer } from 'ws';

const PORT = Number(process.argv[2] || process.env.LC_BROWSER_PORT);
if (!PORT) { console.error('usage: relay.mjs <port>'); process.exit(2); }
const CONTEXT = 'lc-browser';
const log = (...a) => console.log(new Date().toISOString(), ...a);

const exts = new Map();        // profile key (account) -> { ws, info, pending }, in connect order
let nextExtId = 1;
const tabs = new Map();        // targetId -> { tabId, url, title, profile }
const sessions = new Map();    // sessionId -> { client, targetId }
const clients = new Set();     // { ws, discover, profile }
const frontAllowed = new Set();
const attaching = new Map();   // targetId -> attach promise: chrome.debugger.attach refuses a second attach
const opener = new Map();      // targetId -> client that created the tab

const DEFAULT_FILE = new URL('./default', import.meta.url);
// A set default that is not connected stays the answer: agents get an error, not another account.
function defaultProfile() {
  try { return fs.readFileSync(DEFAULT_FILE, 'utf8').trim() || exts.keys().next().value; } catch { return exts.keys().next().value; }
}
const profileOf = (client) => client.wanted || defaultProfile();

function extCall(profile, cmd, args = {}) {
  return new Promise((resolve, reject) => {
    const ext = exts.get(profile);
    if (!ext) return reject(new Error(`lc-browser extension not connected for ${profile || 'any profile'}: open Chrome on that profile (lc browser)`));
    const id = nextExtId++;
    const timer = setTimeout(() => { ext.pending.delete(id); reject(new Error(`${cmd}: no answer from the extension in 30s`)); }, 30000);
    ext.pending.set(id, { resolve, reject, timer });
    ext.ws.send(JSON.stringify({ id, cmd, ...args }));
  });
}

const info = (targetId) => {
  const t = tabs.get(targetId);
  const attached = [...sessions.values()].some((s) => s.targetId === targetId);
  return { targetId, type: 'page', title: t?.title ?? '', url: t?.url ?? '', attached, canAccessOpener: false, browserContextId: CONTEXT };
};
const send = (ws, msg) => { if (ws.readyState === 1) ws.send(JSON.stringify(msg)); };
const broadcast = (profile, method, params) => { for (const c of clients) if (c.discover && profileOf(c) === profile) send(c.ws, { method, params }); };
const targetOfTab = (profile, tabId) => [...tabs].find(([, t]) => t.profile === profile && t.tabId === tabId)?.[0];
const tabsOf = (profile) => [...tabs].filter(([, t]) => t.profile === profile).map(([id]) => id);

function upsertTab(profile, t) {
  const known = tabs.has(t.targetId);
  tabs.set(t.targetId, { tabId: t.tabId, url: t.url, title: t.title, profile });
  broadcast(profile, known ? 'Target.targetInfoChanged' : 'Target.targetCreated', { targetInfo: info(t.targetId) });
}

function dropTab(targetId) {
  const t = tabs.get(targetId);
  if (!t) return;
  for (const [sid, s] of sessions) {
    if (s.targetId !== targetId) continue;
    sessions.delete(sid);
    send(s.client.ws, { method: 'Target.detachedFromTarget', params: { sessionId: sid, targetId } });
  }
  tabs.delete(targetId);
  frontAllowed.delete(targetId);
  attaching.delete(targetId);
  opener.delete(targetId);
  broadcast(t.profile, 'Target.targetDestroyed', { targetId });
}

async function releaseIfUnused(targetId) {
  if ([...sessions.values()].some((s) => s.targetId === targetId)) return;
  const t = tabs.get(targetId);
  attaching.delete(targetId);
  if (t) await extCall(t.profile, 'detach', { tabId: t.tabId }).catch(() => {});
}

// A pinned agent-browser session opens its own about:blank tab on attach; agents
// then load pages with `tab new <url>`. Once one of a client's tabs leaves
// about:blank, or the client goes, close that client's blanks. Other sessions
// attach to every tab they discover but never bind to one, so they lose nothing.
async function closeUnusedBlanks(client, keep) {
  for (const [id, c] of opener) {
    const t = tabs.get(id);
    if (c !== client || id === keep || t?.url !== 'about:blank') continue;
    log(`closing unused blank tab ${id} of ${t.profile}`);
    await extCall(t.profile, 'close', { tabId: t.tabId }).catch(() => {});
    dropTab(id);
  }
}

// Browser-level methods agent-browser uses; anything else is refused.
async function browserCall(client, method, params) {
  const profile = profileOf(client);
  const mine = (targetId) => {
    const t = tabs.get(targetId);
    if (!t || t.profile !== profile) throw new Error(`no tab ${targetId} in the agents' tabs of ${profile}`);
    return t;
  };
  switch (method) {
    case 'Browser.getVersion': {
      const i = exts.get(profile)?.info ?? {};
      return { protocolVersion: '1.3', product: i.product ?? 'Chrome', revision: '', userAgent: i.ua ?? '', jsVersion: '' };
    }
    case 'Target.setDiscoverTargets':
      client.discover = !!params.discover;
      if (client.discover) setImmediate(() => { for (const id of tabsOf(profile)) send(client.ws, { method: 'Target.targetCreated', params: { targetInfo: info(id) } }); });
      return {};
    case 'Target.getTargets':
      return { targetInfos: tabsOf(profile).map(info) };
    case 'Target.getTargetInfo':
      return { targetInfo: info(params.targetId) };
    case 'Target.createTarget': {
      const t = await extCall(profile, 'create', { url: params.url || 'about:blank' });
      upsertTab(profile, t);
      opener.set(t.targetId, client);
      if (params.url && params.url !== 'about:blank') await closeUnusedBlanks(client, t.targetId);
      return { targetId: t.targetId };
    }
    case 'Target.closeTarget': {
      const t = mine(params.targetId);
      await extCall(profile, 'close', { tabId: t.tabId });
      dropTab(params.targetId);
      return { success: true };
    }
    case 'Target.attachToTarget': {
      const t = mine(params.targetId);
      if (!attaching.has(params.targetId)) {
        attaching.set(params.targetId, extCall(profile, 'attach', { tabId: t.tabId })
          .catch((e) => { attaching.delete(params.targetId); throw e; }));
      }
      await attaching.get(params.targetId);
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
  const t = tabs.get(s.targetId);
  return extCall(t.profile, 'send', { tabId: t.tabId, method, params: params ?? {} });
}

function onClient(ws, path) {
  // /devtools/browser/<account> picks a profile; anything else follows the default.
  const m = path.match(/^\/devtools\/browser\/([^/?]+)/);
  const wanted = m ? decodeURIComponent(m[1]) : '';
  const client = { ws, discover: false, wanted: wanted === CONTEXT ? '' : wanted };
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
    await closeUnusedBlanks(client);
  });
}

function onExtension(ws) {
  let profile = null;
  const ping = setInterval(() => send(ws, { type: 'ping' }), 20000);
  ws.on('message', (raw) => {
    let m;
    try { m = JSON.parse(raw.toString()); } catch { return; }
    const ext = profile && exts.get(profile);
    if (m.id !== undefined && ext?.pending.has(m.id)) {
      const p = ext.pending.get(m.id);
      ext.pending.delete(m.id);
      clearTimeout(p.timer);
      return m.error ? p.reject(new Error(m.error)) : p.resolve(m.result);
    }
    if (m.type === 'hello') {
      // A profile signed in to no account has no stable name: key it per connection.
      profile = m.email || `no-account-${randomUUID().slice(0, 8)}`;
      const old = exts.get(profile);
      if (old && old.ws !== ws) old.ws.close(4000, 'replaced by a new connection of the same profile');
      exts.set(profile, { ws, info: { ua: m.ua, product: m.product }, pending: old?.pending ?? new Map() });
      for (const id of tabsOf(profile)) if (!m.tabs.some((t) => t.targetId === id)) dropTab(id);
      for (const t of m.tabs) upsertTab(profile, t);
      log(`extension connected: ${profile}, ${m.tabs.length} tabs`);
      return;
    }
    if (!profile) return;
    if (m.type === 'event') {
      const targetId = targetOfTab(profile, m.tabId);
      for (const [sid, s] of sessions) if (s.targetId === targetId) send(s.client.ws, { method: m.method, params: m.params, sessionId: sid });
    } else if (m.type === 'tab') {
      if (m.event === 'removed') return dropTab(targetOfTab(profile, m.tabId));
      upsertTab(profile, m.tab);
      const c = opener.get(m.tab.targetId);
      if (c && m.tab.url !== 'about:blank') closeUnusedBlanks(c, m.tab.targetId);
    } else if (m.type === 'detached') {
      const targetId = targetOfTab(profile, m.tabId);
      attaching.delete(targetId);
      for (const [sid, s] of sessions) {
        if (s.targetId !== targetId) continue;
        sessions.delete(sid);
        send(s.client.ws, { method: 'Target.detachedFromTarget', params: { sessionId: sid, targetId } });
      }
    }
  });
  ws.on('close', () => {
    clearInterval(ping);
    const ext = profile && exts.get(profile);
    if (!ext || ext.ws !== ws) return;
    exts.delete(profile);
    for (const [id, p] of ext.pending) { clearTimeout(p.timer); p.reject(new Error('lc-browser extension disconnected')); ext.pending.delete(id); }
    for (const id of tabsOf(profile)) dropTab(id);
    log(`extension disconnected: ${profile}`);
  });
}

const server = http.createServer(async (req, res) => {
  const json = (code, body) => { res.writeHead(code, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(body)); };
  const url = new URL(req.url, `http://127.0.0.1:${PORT}`);
  if (url.pathname === '/json/version') {
    const i = exts.get(defaultProfile())?.info ?? {};
    return json(200, { Browser: i.product ?? 'Chrome', 'Protocol-Version': '1.3', 'User-Agent': i.ua ?? '',
      webSocketDebuggerUrl: `ws://127.0.0.1:${PORT}/devtools/browser/${CONTEXT}` });
  }
  if (url.pathname === '/json/list' || url.pathname === '/json') {
    return json(200, [...tabs].map(([id, t]) => ({ id, profile: t.profile, ...info(id) })));
  }
  if (url.pathname === '/status') {
    return json(200, {
      default: defaultProfile() ?? null,
      profiles: [...exts.keys()].map((account) => ({ account, tabs: tabsOf(account).length,
        ws: `ws://127.0.0.1:${PORT}/devtools/browser/${encodeURIComponent(account)}` })),
      clients: clients.size, sessions: sessions.size,
    });
  }
  const front = url.pathname.match(/^\/front\/(.+)$/);
  if (front) {
    const t = tabs.get(front[1]);
    if (!t) return json(404, { error: `no tab ${front[1]}` });
    frontAllowed.add(front[1]);
    try { await extCall(t.profile, 'front', { tabId: t.tabId }); return json(200, { ok: true }); } catch (e) { return json(503, { error: e.message }); }
  }
  json(404, { error: 'not found' });
});

const wss = new WebSocketServer({ noServer: true, maxPayload: 256 * 1024 * 1024 });
server.on('upgrade', (req, socket, head) => {
  // Only local pages and tools: a web page could otherwise drive the profile.
  const origin = req.headers.origin ?? '';
  const isExtension = req.url === '/extension';
  if (isExtension ? !origin.startsWith('chrome-extension://') : origin !== '') { socket.destroy(); return; }
  wss.handleUpgrade(req, socket, head, (ws) => (isExtension ? onExtension(ws) : onClient(ws, req.url)));
});
server.listen(PORT, '127.0.0.1', () => log(`lc-browser relay on 127.0.0.1:${PORT}`));
