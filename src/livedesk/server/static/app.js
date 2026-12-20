// LiveDesk web client (protocol livedesk.v1). Plain ES module, no dependencies.
//
// Security (D-039): everything the server sends can contain text from web pages,
// via the model: element labels, typed text, URLs. It is only ever put into
// the DOM with textContent, never parsed as HTML. The page's CSP allows only
// scripts from this origin. The session cookie is HttpOnly, so this script
// never sees it.

const PROTOCOL = 'livedesk.v1';
const NOISY = new Set(['frame.captured']);  // too frequent for the event log
const LOG_MAX = 300;

const $ = (id) => document.getElementById(id);

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined && text !== null) e.textContent = String(text);
  if (cls) e.className = cls;
  return e;
}

function show(view) {
  for (const v of ['login', 'home', 'session', 'audit']) $('view-' + v).hidden = v !== view;
  $('logout').hidden = view === 'login';
}

function notice(text) {
  const n = $('notice');
  n.textContent = text || '';
  n.hidden = !text;
}

class ApiError extends Error {
  constructor(status, detail) { super(detail); this.status = status; }
}

async function api(method, path, body) {
  const init = { method, credentials: 'same-origin', headers: {} };
  if (method !== 'GET') {  // the server requires JSON bodies on state changes
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body ?? {});
  }
  const r = await fetch(path, init);
  let data = null;
  try { data = await r.json(); } catch { /* empty body */ }
  if (r.status === 401 && path !== '/api/v1/auth/login') { await toLogin(); throw new ApiError(401, 'sign in required'); }
  if (!r.ok) throw new ApiError(r.status, (data && data.detail) || r.statusText);
  return data;
}

// -- sign in -------------------------------------------------------------------------

async function toLogin() {
  closeSession();
  $('who').textContent = '';
  show('login');
  $('login-user').focus();
}

$('login-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  notice('');
  try {
    const me = await api('POST', '/api/v1/auth/login',
      { username: $('login-user').value, password: $('login-pass').value });
    $('login-pass').value = '';
    $('who').textContent = me.username;
    await toHome();
  } catch (err) {
    notice(err.status === 429 ? 'Too many failed sign-ins. Try again later.' : 'Wrong username or password.');
  }
});

$('logout').addEventListener('click', async () => {
  try { await api('POST', '/api/v1/auth/logout'); } finally { await toLogin(); }
});

// -- sessions list ---------------------------------------------------------------------

async function toHome() {
  closeSession();
  show('home');
  const { sessions } = await api('GET', '/api/v1/sessions');
  const rows = sessions.map((s) => {
    const tr = el('tr');
    const status = s.live ? el('span', 'live', 'ok') : el('span', 'ended: ' + (s.end_reason || 'unknown'), 'muted');
    const actions = el('td');
    if (s.live) {
      const open = el('button', 'Open');
      open.addEventListener('click', () => openSession(s.id));
      actions.append(open, ' ');
    }
    const audit = el('button', 'Audit');
    audit.addEventListener('click', () => openAudit(s.id));
    actions.append(audit);
    const statusCell = el('td'); statusCell.append(status);
    tr.append(el('td', new Date(s.created_at).toLocaleString()), el('td', s.surface),
              el('td', s.model), statusCell, actions);
    return tr;
  });
  $('sessions').replaceChildren(...(rows.length ? rows : [emptyRow(5, 'No sessions yet.')]));
}

function emptyRow(cols, text) {
  const tr = el('tr'); const td = el('td', text, 'muted'); td.colSpan = cols; tr.append(td); return tr;
}

$('new-session').addEventListener('click', async () => {
  notice('');
  try {
    const s = await api('POST', '/api/v1/sessions');
    await openSession(s.id);
  } catch (err) {
    if (err.status !== 401) notice(err.message);
  }
});

// -- audit ---------------------------------------------------------------------------

async function openAudit(id) {
  closeSession();
  show('audit');
  const { records } = await api('GET', `/api/v1/sessions/${encodeURIComponent(id)}/audit`);
  const rows = records.map((r) => {
    const { seq, event, prev, hash, session, ...rest } = r;
    const tr = el('tr');
    tr.append(el('td', seq), el('td', event), el('td', JSON.stringify(rest), 'details'));
    return tr;
  });
  $('audit').replaceChildren(...(rows.length ? rows : [emptyRow(3, 'No audit records yet.')]));
}
$('audit-back').addEventListener('click', () => toHome());

// -- live session ----------------------------------------------------------------------

let current = null;  // { id, ws, retries, ended }

function closeSession() {
  if (current && current.ws) { current.ended = true; current.ws.close(1000); }
  current = null;
}

async function openSession(id) {
  closeSession();
  notice('');
  show('session');
  $('log').replaceChildren();
  $('approvals').replaceChildren(el('p', 'none', 'muted empty'));
  $('frame').removeAttribute('src');
  current = { id, ws: null, retries: 0, ended: false };
  connect(current);
}

function send(msg) {
  if (current && current.ws && current.ws.readyState === WebSocket.OPEN) current.ws.send(JSON.stringify(msg));
}

function connect(sess) {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const ws = new WebSocket(`${proto}//${location.host}/api/v1/sessions/${encodeURIComponent(sess.id)}/ws`);
  sess.ws = ws;
  $('conn').textContent = 'connecting…';
  ws.addEventListener('open', () => {
    ws.send(JSON.stringify({ type: 'hello', protocol: PROTOCOL }));
  });
  ws.addEventListener('message', (e) => {
    let msg;
    try { msg = JSON.parse(e.data); } catch { return; }
    onMessage(sess, msg);
  });
  ws.addEventListener('close', (e) => {
    if (sess !== current) return;
    if (e.code === 4401) { toLogin(); return; }
    if (e.code === 4404 || e.code === 4410 || sess.ended) { ended(sess, 'session ended'); return; }
    if (sess.retries >= 5) { $('conn').textContent = 'disconnected'; notice('Lost the connection to the session.'); return; }
    const delay = Math.min(8000, 500 * 2 ** sess.retries++);
    $('conn').textContent = `reconnecting in ${Math.round(delay / 1000)} s…`;
    setTimeout(() => { if (sess === current) connect(sess); }, delay);
  });
}

function ended(sess, why) {
  sess.ended = true;
  $('conn').textContent = why;
  $('safety').replaceChildren(el('b', 'SESSION ENDED', 'muted'));
}

function onMessage(sess, msg) {
  switch (msg.type) {
    case 'welcome': {
      sess.retries = 0;
      $('conn').textContent = 'connected';
      const s = msg.session;
      const badge = $('model-badge');
      badge.textContent = s.model === 'mock' ? 'MOCK: rule-based planner, not AI' : `model: ${s.model} (billed)`;
      badge.className = 'badge ' + (s.model === 'mock' ? 'mock' : 'real');
      $('session-h').textContent = `Session ${s.id.slice(0, 8)} (${s.surface})`;
      send({ type: 'frames', fps: $('live').checked ? 1 : 0 });
      break;
    }
    case 'state': renderState(msg.state); break;
    case 'event': logEvent(msg.event); break;
    case 'frame': $('frame').src = `data:${msg.media_type};base64,${msg.data}`; break;
    case 'gap': logLine(`… ${msg.dropped} event(s) skipped (the connection was slow)`, 'muted'); break;
    case 'error': logLine(`error: ${msg.message}`, 'bad'); break;
    case 'closed': ended(sess, msg.reason || 'session ended'); break;
    default: break;  // ack, pong
  }
}

function logLine(text, cls) {
  const log = $('log');
  const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
  log.append(el('li', text, cls));
  while (log.childElementCount > LOG_MAX) log.firstElementChild.remove();
  if (atBottom) log.scrollTop = log.scrollHeight;
}

function logEvent(ev) {
  if (NOISY.has(ev.kind)) return;
  let data = JSON.stringify(ev.data ?? {});
  if (data.length > 300) data = data.slice(0, 300) + '…';
  const cls = ev.kind.includes('rejected') || ev.kind.includes('failed') || ev.kind.includes('emergency') ? 'bad' : undefined;
  logLine(`${ev.seq} v${ev.intent_version ?? '-'} ${ev.kind} ${data}`, cls);
}

// Approvals are keyed by action_id and only added or removed. They are never
// rebuilt on each state update, so a button is never replaced mid-click.
function renderApprovals(list) {
  const box = $('approvals');
  const want = new Map(list.map((a) => [a.action_id, a]));
  for (const node of [...box.querySelectorAll('[data-action-id]')]) {
    if (!want.has(node.dataset.actionId)) node.remove();
  }
  for (const a of list) {
    if (box.querySelector(`[data-action-id="${CSS.escape(a.action_id)}"]`)) continue;
    const d = el('div', undefined, 'appr');
    d.dataset.actionId = a.action_id;
    d.append(el('p', a.action));
    for (const [label, ok] of [['Approve', true], ['Deny', false]]) {
      const b = el('button', label);
      b.type = 'button';
      b.addEventListener('click', () => send({ type: 'approve', action_id: a.action_id, approved: ok }));
      d.append(b, ' ');
    }
    box.append(d);
  }
  const empty = box.querySelector('.empty');
  if (list.length && empty) empty.remove();
  if (!list.length && !empty) box.append(el('p', 'none', 'muted empty'));
}

function renderState(s) {
  renderApprovals(s.approvals || []);
  const sf = s.safety || {};
  $('safety').replaceChildren(sf.estop_latched ? el('b', 'E-STOP LATCHED', 'bad') : el('span', 'running', 'ok'));
  if (document.activeElement !== $('mode') && sf.mode) $('mode').value = sf.mode;
  const a = s.agent || {}, i = s.intent || {}, x = s.execution || {};
  const rows = [
    ['agent', a.status],
    ['instruction', i.committed_text || '—'],
    ['last proposal', a.last_proposal || '—'],
    ['executed', x.executed], ['rejected', x.rejected],
    ['last rejection', x.last_rejection || '—'],
  ];
  $('state').replaceChildren(...rows.flatMap(([k, v]) => [el('dt', k), el('dd', v ?? '—')]));
}

$('instruct-form').addEventListener('submit', (e) => {
  e.preventDefault();
  const text = $('instruction').value.trim();
  if (!text) return;
  send({ type: 'instruct', text });
  $('instruction').value = '';
});
$('estop').addEventListener('click', () => send({ type: 'estop' }));
$('reset').addEventListener('click', () => send({ type: 'reset' }));
$('mode').addEventListener('change', (e) => send({ type: 'mode', mode: e.target.value }));
$('live').addEventListener('change', (e) => {
  send({ type: 'frames', fps: e.target.checked ? 1 : 0 });
  if (!e.target.checked) $('frame').removeAttribute('src');
});
$('end-session').addEventListener('click', async () => {
  if (!current) return;
  const id = current.id;
  current.ended = true;
  try { await api('DELETE', `/api/v1/sessions/${encodeURIComponent(id)}`); } catch (err) { if (err.status !== 404) notice(err.message); }
  await toHome();
});
$('back').addEventListener('click', () => toHome());

// -- start -------------------------------------------------------------------------------

(async () => {
  try {
    const me = await api('GET', '/api/v1/me');
    $('who').textContent = me.username;
    await toHome();
  } catch { /* toLogin() already shown on 401 */ }
})();
