// Connects this profile to the lc-browser relay (lex-claude browser/relay.mjs) and
// runs its commands with chrome.debugger and chrome.tabs. Agents see only the tabs
// in "agents" tab groups: the ones they open (in the background) and any tab the
// user drags into the group. Every other tab of the profile stays out of reach.
import { PORT } from './config.js';

let ws = null;
const attached = new Set();
const seen = new Set();
const send = (m) => ws?.readyState === WebSocket.OPEN && ws.send(JSON.stringify(m));

const GROUP = 'agents';

async function agentTabIds() {
  const groups = await chrome.tabGroups.query({ title: GROUP });
  const tabs = (await Promise.all(groups.map((g) => chrome.tabs.query({ groupId: g.id })))).flat();
  return new Set(tabs.map((t) => t.id));
}

async function pages() {
  const [targets, mine] = await Promise.all([chrome.debugger.getTargets(), agentTabIds()]);
  return targets.filter((t) => t.type === 'page' && mine.has(t.tabId))
    .map((t) => ({ tabId: t.tabId, targetId: t.id, url: t.url, title: t.title }));
}

async function page(tabId) {
  for (let i = 0; i < 20; i++) {
    const p = (await pages()).find((t) => t.tabId === tabId);
    if (p) return p;
    await new Promise((r) => setTimeout(r, 100));
  }
  throw new Error(`tab ${tabId} has no debugger target`);
}

async function intoGroup(tab) {
  const [g] = await chrome.tabGroups.query({ title: GROUP, windowId: tab.windowId });
  const groupId = await chrome.tabs.group({ tabIds: [tab.id], ...(g ? { groupId: g.id } : { createProperties: { windowId: tab.windowId } }) });
  if (!g) await chrome.tabGroups.update(groupId, { title: GROUP, color: 'grey', collapsed: true });
}

async function create(url) {
  // A new window would take the screen: with none open, agents get an error instead.
  if (!(await chrome.windows.getAll({ windowTypes: ['normal'] })).length) {
    throw new Error('no Chrome window open in this profile: ask Lex to open one');
  }
  const tab = await chrome.tabs.create({ url, active: false });
  await intoGroup(tab);
  await loaded(tab.id);
  return page(tab.id);
}

// Chrome holds a new tab for a debugger that auto-attaches; here the page loads
// before the agent attaches, so the agent would read it half loaded. Answer once it is done.
function loaded(tabId) {
  return new Promise((resolve) => {
    const done = () => { chrome.tabs.onUpdated.removeListener(watch); clearTimeout(timer); resolve(); };
    const watch = (id, change) => { if (id === tabId && change.status === 'complete') done(); };
    const timer = setTimeout(done, 30000);
    chrome.tabs.onUpdated.addListener(watch);
    chrome.tabs.get(tabId).then((t) => { if (t.status === 'complete') done(); }).catch(done);
  });
}

const handlers = {
  tabs: () => pages(),
  create: ({ url }) => create(url),
  close: ({ tabId }) => chrome.tabs.remove(tabId),
  attach: async ({ tabId }) => {
    if (attached.has(tabId)) return;
    await chrome.debugger.attach({ tabId }, '1.3');
    attached.add(tabId);
  },
  detach: async ({ tabId }) => {
    if (!attached.delete(tabId)) return;
    await chrome.debugger.detach({ tabId }).catch(() => {});
  },
  send: ({ tabId, method, params }) => chrome.debugger.sendCommand({ tabId }, method, params),
  front: async ({ tabId }) => {
    const tab = await chrome.tabs.update(tabId, { active: true });
    await chrome.windows.update(tab.windowId, { focused: true });
  },
};

function connect() {
  if (ws && ws.readyState <= WebSocket.OPEN) return;
  ws = new WebSocket(`ws://127.0.0.1:${PORT}/extension`);
  ws.onopen = async () => {
    const who = await chrome.identity.getProfileUserInfo({ accountStatus: 'ANY' });
    const product = navigator.userAgent.match(/Chrome\/[\d.]+/)?.[0] ?? 'Chrome';
    const tabs = await pages();
    for (const t of tabs) seen.add(t.tabId);
    send({ type: 'hello', email: who.email, ua: navigator.userAgent, product, tabs });
  };
  ws.onmessage = async (e) => {
    const m = JSON.parse(e.data);
    if (m.type === 'ping') return send({ type: 'pong' });
    try {
      send({ id: m.id, result: (await handlers[m.cmd](m)) ?? {} });
    } catch (err) {
      send({ id: m.id, error: String(err?.message ?? err) });
    }
  };
  ws.onclose = () => {
    ws = null;
    for (const tabId of attached) chrome.debugger.detach({ tabId }).catch(() => {});
    attached.clear();
  };
}

chrome.debugger.onEvent.addListener((src, method, params) => {
  if (src.tabId !== undefined) send({ type: 'event', tabId: src.tabId, method, params });
});
chrome.debugger.onDetach.addListener((src) => {
  attached.delete(src.tabId);
  send({ type: 'detached', tabId: src.tabId });
});
// A tab joins or leaves the agents' view when it moves in or out of the group.
chrome.tabs.onUpdated.addListener(async (tabId, change) => {
  if (!change.url && !change.title && change.groupId === undefined) return;
  const p = (await pages()).find((t) => t.tabId === tabId);
  if (p) { seen.add(tabId); send({ type: 'tab', event: 'updated', tab: p }); }
  else if (seen.delete(tabId)) {
    if (attached.delete(tabId)) await chrome.debugger.detach({ tabId }).catch(() => {});
    send({ type: 'tab', event: 'removed', tabId });
  }
});
chrome.tabs.onRemoved.addListener((tabId) => { seen.delete(tabId); send({ type: 'tab', event: 'removed', tabId }); });
// A popup or link opened by an agent tab stays with the agents.
chrome.tabs.onCreated.addListener(async (tab) => {
  if (tab.openerTabId !== undefined && (await agentTabIds()).has(tab.openerTabId)) await intoGroup(tab).catch(() => {});
});

// The relay may start after Chrome: retry every 30 s, the shortest alarm period.
chrome.alarms.create('connect', { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(connect);
connect();
