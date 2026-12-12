'use strict';
const $ = s => document.querySelector(s);
const messages = $('#messages'), timeline = $('#timeline'), draft = $('#draft');
let owner = document.body.dataset.owner;
let channel = '#general', peers = [], reactions = {}, totals = {}, busy = false, loading = false, chosen = '';
let generation = 0;
const emojis = ['👀', '👍', '🔧', '✅', '⏳', '❓'];
const error = text => { $('#error').textContent = text; $('#error').hidden = !text; };
const bottom = () => { timeline.scrollTop = timeline.scrollHeight; $('#new').hidden = true; };
const nearBottom = () => timeline.scrollHeight - timeline.scrollTop - timeline.clientHeight < 120;
const ids = () => [...messages.children].map(node => node.id);
const color = name => { let n = 0; for (const c of name) n = (n * 31 + c.charCodeAt(0)) >>> 0; return `hsl(${n % 360} 65% 72%)`; };

async function api(path, body) {
  const opts = body ? {method:'POST', headers:{'Content-Type':'application/json','X-Room':'1'}, body:JSON.stringify(body)} : {};
  const response = await fetch(path, {...opts, signal:AbortSignal.timeout(15000)});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'Room request failed.');
  return data;
}
function mentionText(node, text) {
  node.replaceChildren();
  for (const part of text.split(/(@[A-Za-z0-9_-]+)/g)) {
    if (part.startsWith('@')) { const span = document.createElement('span'); span.className = 'mention'; span.textContent = part; node.append(span); }
    else node.append(document.createTextNode(part));
  }
}
function decorate(node) {
  node.querySelector('.nick').style.color = color(node.dataset.nick);
  mentionText(node.querySelector('p'), node.querySelector('p').textContent);
}
function make(row) {
  const node = document.createElement('article'); node.className = 'message' + (row.nick === owner ? ' own' : ''); node.id = row.id; node.dataset.nick = row.nick;
  const header = document.createElement('header'), nick = document.createElement('button'), time = document.createElement('time'), react = document.createElement('button');
  nick.className = 'nick'; nick.dataset.mention = row.nick; nick.textContent = row.nick;
  time.textContent = new Date(row.time * 1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'});
  react.className = 'react'; react.dataset.react = row.id; react.textContent = '＋'; react.setAttribute('aria-label','React to message');
  const reply = document.createElement('button'); reply.className = 'reply'; reply.dataset.reply = row.id; reply.textContent = '↩'; reply.setAttribute('aria-label','Reply to message');
  header.append(nick,time,reply,react); const p = document.createElement('p'); p.textContent = row.text;
  const r = document.createElement('div'); r.className = 'reactions'; node.append(header,p,r); decorate(node); return node;
}
function drawReactions() {
  for (const node of messages.children) {
    const area = node.querySelector('.reactions'); area.replaceChildren();
    for (const [emoji, group] of Object.entries(reactions[node.id] || {})) {
      const button = document.createElement('button'); button.className = group.mine ? 'mine' : ''; button.textContent = `${emoji} ${group.names.length}${totals[node.id] ? '/' + totals[node.id] : ''}`;
      button.title = group.names.join(', '); button.onclick = () => react(node.id, emoji, group.mine); area.append(button);
    }
    if (area.children.length) { const details = document.createElement('button'); details.className='details'; details.textContent='Who'; details.onclick=()=>{ $('#reaction-detail p').textContent=Object.entries(reactions[node.id]).map(([e,g])=>e+' '+g.names.join(', ')).join('\n'); $('#reaction-detail').showModal(); }; area.append(details); }
  }
}
async function refresh(reset = false, before = '') {
  if (loading) return;
  loading = true; const version = generation, stay = nearBottom(), oldHeight = timeline.scrollHeight;
  try {
    const last = ids().at(-1);
    let path = '/api/state?channel=' + encodeURIComponent(channel);
    if (before) path += '&before=' + before.slice(1);
    else if (!reset && last) path += '&after=' + last.slice(1);
    const data = await api(path);
    if (version !== generation) return;
    if (reset) messages.replaceChildren();
    const fresh = data.messages.filter(row => !document.getElementById(row.id)).map(make);
    if (before) messages.prepend(...fresh); else messages.append(...fresh);
    owner = data.owner;
    for (const node of messages.children) node.classList.toggle("own", node.dataset.nick === owner);
    peers = data.peers; reactions = data.reactions; totals = data.totals; drawReactions();
    const select = $('#channel'), previous = select.value;
    select.replaceChildren(...data.channels.map(name => { const o = document.createElement('option'); o.value=o.textContent=name; return o; })); select.value=channel;
    $('#status').textContent = `Live · ${peers.length} in room`;
    if (before) timeline.scrollTop += timeline.scrollHeight - oldHeight;
    else if (stay || reset) bottom();
    else if (fresh.length) $('#new').hidden = false;
    $('#older').disabled = !!before && data.messages.length < 60;
  } catch (e) { $('#status').textContent = 'Reconnecting…'; if (reset) error(e.message); }
  finally { loading = false; }
}
async function react(event, emoji, remove = false) {
  try { await api('/api/react',{event,emoji,remove}); $('#picker').close(); await refresh(); }
  catch(e) { error(e.message); }
}
function insertMention(name) {
  const pos=draft.selectionStart, left=draft.value.slice(0,pos), right=draft.value.slice(pos);
  const next=left.replace(/@[^\s]*$/, '') + '@'+name+' ';
  draft.value=next+right; draft.focus(); draft.setSelectionRange(next.length,next.length); changed();
}
function changed() {
  localStorage.setItem('draft:'+channel,draft.value); draft.style.height='auto'; draft.style.height=Math.min(140,draft.scrollHeight)+'px';
  const match=draft.value.slice(0,draft.selectionStart).match(/(?:^|\s)@([^\s]*)$/), box=$('#suggestions'); box.replaceChildren();
  if(match){ const query=match[1].toLowerCase(); const names=[...new Set(['all','leads','memory',...peers.map(p=>p.nick)])].filter(n=>n.toLowerCase().includes(query)).slice(0,12); for(const name of names){const b=document.createElement('button'); b.type='button'; b.textContent='@'+name; b.onmousedown=e=>e.preventDefault(); b.onclick=()=>insertMention(name); box.append(b);} }
  box.hidden=!box.children.length;
}
$('#compose').onsubmit = async event => {
  event.preventDefault(); if(busy || !draft.value.trim()) return;
  busy=true; $('#send').disabled=true; error(''); const text=draft.value, destination=channel;
  try { await api('/api/send',{channel:destination,text}); localStorage.removeItem('draft:'+destination); if(channel===destination && draft.value===text){draft.value=''; changed();} await refresh(); bottom(); }
  catch(e){ error(e.name==='TimeoutError' || e instanceof TypeError ? 'Delivery uncertain. Check the room before sending again.' : e.message); }
  finally{busy=false; $('#send').disabled=false;}
};
$('#channel').onchange = async () => { channel=$('#channel').value; generation++; while(loading) await new Promise(r=>setTimeout(r,50)); draft.value=localStorage.getItem('draft:'+channel)||''; changed(); $('#older').disabled=false; await refresh(true); };
$('#older').onclick=()=>refresh(false,ids()[0]); $('#new').onclick=bottom;
$('#people').onclick=()=>{const list=$('.agent-list'); list.replaceChildren(); for(const peer of [...peers].sort((a,b)=>a.nick.localeCompare(b.nick))){const b=document.createElement('button'); b.textContent=peer.nick; b.style.color=color(peer.nick);const small=document.createElement('small');for(const text of peer.pills||[]){const pill=document.createElement('span');pill.className='pill';pill.textContent=text;small.append(pill);}b.append(small);b.onclick=()=>{$('#agents').close();insertMention(peer.nick);};list.append(b);}$('#agents').showModal();};
messages.onclick=event=>{const nick=event.target.closest('[data-mention]'), react=event.target.closest('[data-react]'), reply=event.target.closest('[data-reply]');if(reply){const row=reply.closest('article'), pos=draft.selectionStart, prefix='@'+row.dataset.nick+' ['+row.id+'] ';draft.value=draft.value.slice(0,pos)+prefix+draft.value.slice(pos);draft.focus();draft.setSelectionRange(pos+prefix.length,pos+prefix.length);changed();}if(nick)insertMention(nick.dataset.mention);if(react){chosen=react.dataset.react;$('#picker').showModal();}};
for(const emoji of emojis){const button=document.createElement('button');button.textContent=emoji;button.onclick=()=>react(chosen,emoji,!!reactions[chosen]?.[emoji]?.mine);$('.emoji-list').append(button);}
for(const button of document.querySelectorAll('.close'))button.onclick=()=>button.closest('dialog').close();
draft.oninput=changed; draft.onkeyup=changed;
timeline.onscroll=()=>{if(nearBottom())$('#new').hidden=true;};
for(const node of messages.children) decorate(node);
draft.value=localStorage.getItem('draft:'+channel)||''; changed(); bottom(); refresh();
setInterval(()=>{if(!document.hidden)refresh();},2000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
