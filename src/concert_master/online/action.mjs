import { createHmac, timingSafeEqual, scryptSync } from 'node:crypto';
import { readFile } from 'node:fs/promises';

// Your own deployment: set these three in the host's environment (see README).
const REPO = process.env.CM_GITHUB_REPO || 'your-name/concert-master';
const REF = process.env.CM_GITHUB_REF || 'main';
const ORIGIN = process.env.CM_SITE_ORIGIN || 'https://your-site.example';
// Replaced at export time by [site].chatgpt_project_url.
const PROJECT_URL = "https://chatgpt.com/";
const workflows = { season: 'season-check.yml', collection: 'collection-write.yml' };
const uuid = s => typeof s === 'string' && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(s);
const concertId = s => typeof s === 'string' && /^\d{4}-\d{2}-\d{2}-[a-z0-9][a-z0-9-]{1,100}$/.test(s);
const equal = (a, b) => a.length === b.length && timingSafeEqual(a, b);
const sign = (value, env) => createHmac('sha256', env.CM_SESSION_SECRET).update(value).digest('hex');
export function cookieValid(cookie, env, now = Date.now()) {
  const value = (cookie || '').split(';').map(s => s.trim()).find(s => s.startsWith('cm_owner='))?.slice(9);
  if (!value || !env.CM_SESSION_SECRET) return false;
  const [expiry, signature] = value.split('.');
  return /^\d+$/.test(expiry) && Number(expiry) > now && Number(expiry) <= now + 31 * 86400000 &&
    !!signature && equal(Buffer.from(signature), Buffer.from(sign(expiry, env)));
}
export function passwordValid(password, env) {
  if (typeof password !== 'string' || password.length > 256) return false;
  const [salt, hash] = (env.CM_OWNER_HASH || '').split(':');
  if (!salt || !hash || !/^[0-9a-f]{64}$/.test(hash)) return false;
  return equal(scryptSync(password, salt, 32), Buffer.from(hash, 'hex'));
}
// Same states as the visible dots; no second readiness system.
const active = run => ['queued', 'in_progress', 'waiting', 'requested', 'pending'].includes(run.status);
// Best-effort brute-force brake per serverless instance; the 24+ character owner password is the real barrier.
const LOGIN_WINDOW_MS = 15 * 60 * 1000, LOGIN_MAX_FAILURES = 10;
const loginFailures = new Map();
const clientKey = req => String(req.headers['x-forwarded-for'] || '').split(',')[0].trim() || 'unknown';
function loginBlocked(key, now = Date.now()) {
  const recent = (loginFailures.get(key) || []).filter(t => now - t < LOGIN_WINDOW_MS);
  loginFailures.set(key, recent);
  return recent.length >= LOGIN_MAX_FAILURES;
}
const CLEAR_COOKIE = 'cm_owner=; HttpOnly; Secure; SameSite=Strict; Path=/api; Max-Age=0';
const runTitle = (action, requestId) => action === 'collection' ? `collection:${requestId}` : `cm-${action}-${requestId}`;

export function makeHandler({ env = process.env, fetcher = fetch, loadIndex = async () =>
  JSON.parse(await readFile(new URL('../concerts/index.json', import.meta.url), 'utf8')) } = {}) {
  return async function handler(req, res) {
    res.setHeader('Cache-Control', 'no-store');
    const send = (code, body) => res.status(code).json(body);
    const url = new URL(req.url, ORIGIN);
    if (req.method === 'GET' && url.searchParams.get('health') === '1') {
      let archiveAvailable = false;
      try { archiveAvailable = Array.isArray((await loadIndex()).concerts); } catch { /* no path or contents exposed */ }
      return send(200, { archive_available: archiveAvailable,
        configured: !!(env.CM_GITHUB_ACTION_TOKEN && env.CM_SESSION_SECRET && env.CM_OWNER_HASH) });
    }
    if (req.method === 'GET' && url.searchParams.get('session') === 'status')
      return send(200, { authenticated: !!cookieValid(req.headers.cookie, env) });
    if (!env.CM_GITHUB_ACTION_TOKEN || !env.CM_SESSION_SECRET || !env.CM_OWNER_HASH)
      return send(503, { error: '后台接入尚未启用，需要完成一次安全配置' });
    if (req.method === 'POST' && req.headers.origin !== ORIGIN) return send(403, { error: '请求来源无效' });
    if (req.method === 'POST' && !String(req.headers['content-type'] || '').startsWith('application/json'))
      return send(415, { error: '请求格式无效' });
    let body = req.body || {};
    if (typeof body === 'string') {
      if (body.length > 4096) return send(413, { error: '请求过长' });
      try { body = JSON.parse(body); } catch { return send(400, { error: '请求格式无效' }); }
    }
    if (!body || typeof body !== 'object' || Array.isArray(body)) return send(400, { error: '请求格式无效' });
    if (url.searchParams.get('session') === 'logout' && req.method === 'POST') {
      res.setHeader('Set-Cookie', CLEAR_COOKIE);
      return send(200, { authenticated: false });
    }
    if (url.searchParams.get('session') === 'login' && req.method === 'POST') {
      const key = clientKey(req);
      if (loginBlocked(key)) return send(429, { error: '尝试次数过多，请稍后再试' });
      if (!passwordValid(body.password, env)) {
        loginFailures.get(key).push(Date.now());
        return send(403, { error: '访问口令不正确' });
      }
      loginFailures.delete(key);
      const expiry = String(Date.now() + 30 * 86400000);
      res.setHeader('Set-Cookie', `cm_owner=${expiry}.${sign(expiry, env)}; HttpOnly; Secure; SameSite=Strict; Path=/api; Max-Age=2592000`);
      return send(200, { authenticated: true });
    }
    if (!cookieValid(req.headers.cookie, env)) return send(401, { error: '需要你的访问口令' });
    if (req.method === 'GET' && url.searchParams.get('session') === 'discussion') {
      const ids = url.searchParams.getAll('concert_id');
      if (!ids.length || ids.length > 12 || ids.some(id => !concertId(id)) || new Set(ids).size !== ids.length)
        return send(400, { error: '所选音乐会无效' });
      let index;
      try { index = await loadIndex(); } catch { return send(502, { error: '暂时无法读取场次' }); }
      const selected = ids.map(id => (index.concerts || []).find(c => c.id === id));
      if (selected.some(c => !c)) return send(409, { error: '有场次不在当前资料里' });
      const brief = selected.map(c => `${c.date} · ${c.title}`).join('\n');
      const target = new URL(PROJECT_URL);
      target.searchParams.set('q', `【网站自动入口，仅用于资料导航】\n继续聊以下音乐会：\n${brief}\n请自主读取这些场次的曲目背景和已存讨论，以及场次 README 所列全部 article-research 研究补充，再和我自然续聊。\n【你的自然聊天】`);
      res.setHeader('Location', target.href);
      return res.status(302).end();
    }
    const activeSeason = req.method === 'GET' && url.searchParams.get('active') === 'season';
    const action = activeSeason ? 'season' : req.method === 'POST' ? body.action : url.searchParams.get('action');
    const requestId = req.method === 'POST' ? body.request_id : url.searchParams.get('request_id');
    if (!Object.hasOwn(workflows, action) || (!activeSeason && !uuid(requestId))) return send(400, { error: '操作参数无效' });
    const gh = async (path, options = {}) => {
      const response = await fetcher(`https://api.github.com/repos/${REPO}/actions/${path}`, {
        ...options, headers: { Authorization: `Bearer ${env.CM_GITHUB_ACTION_TOKEN}`, Accept: 'application/vnd.github+json',
          'X-GitHub-Api-Version': '2022-11-28', 'Content-Type': 'application/json' }, signal: AbortSignal.timeout(15000) });
      if (!response.ok) throw new Error('upstream');
      return response.status === 204 ? null : response.json();
    };
    try {
      if (req.method === 'POST') {
        const inputs = { request_id: requestId };
        if (action === 'season') {
          const runs = await gh(`workflows/${workflows.season}/runs?event=workflow_dispatch&branch=${encodeURIComponent(REF)}&per_page=100`);
          if (runs.workflow_runs.some(active)) return send(409, { error: '已有一次新乐季检查正在进行，请等它完成。' });
        }
        if (action === 'collection') {
          if (!Array.isArray(body.concert_ids) || !body.concert_ids.length || body.concert_ids.length > 12 ||
              body.concert_ids.some(id => !concertId(id)) || new Set(body.concert_ids).size !== body.concert_ids.length)
            return send(400, { error: '所选音乐会无效' });
          const index = await loadIndex();
          const catalog = new Set((index.concerts || []).map(c => c.id));
          if (body.concert_ids.some(id => !catalog.has(id))) return send(409, { error: '有场次不在当前乐季资料里，请刷新页面后重试' });
          const runs = await gh(`workflows/${workflows.collection}/runs?event=workflow_dispatch&branch=${encodeURIComponent(REF)}&per_page=100`);
          if (runs.workflow_runs.some(active)) return send(409, { error: '已有一篇草稿正在准备，请稍后再试。' });
          inputs.concert_ids = JSON.stringify(body.concert_ids);
        }
        await gh(`workflows/${workflows[action]}/dispatches`, { method: 'POST', body: JSON.stringify({ ref: REF, inputs }) });
        return send(202, { state: 'queued', request_id: requestId });
      }
      if (req.method !== 'GET') return send(405, { error: '操作无效' });
      const runs = await gh(`workflows/${workflows[action]}/runs?event=workflow_dispatch&branch=${encodeURIComponent(REF)}&per_page=100`);
      if (activeSeason) {
        const current = runs.workflow_runs.find(r => active(r) && r.display_title?.startsWith('cm-season-') && uuid(r.display_title.slice(10)));
        return send(200, current ? {state: current.status === 'in_progress' ? 'running' : 'queued', request_id: current.display_title.slice(10)} : {state:'idle'});
      }
      const run = runs.workflow_runs.find(r => r.display_title === runTitle(action, requestId));
      if (run && action === 'collection' && run.status === 'completed' && run.conclusion === 'success') {
        const index = await loadIndex();
        const rows = (index.concerts || []).map(c => [c.writing_progress, ...(c.writing_history || [])].find(p => p && p.request_id === requestId)).filter(Boolean);
        if (!rows.length || !Number.isInteger(rows[0].selected_count) || rows.length !== rows[0].selected_count ||
            rows.some(p => p.selected_count !== rows.length || p.state !== rows[0].state))
          return send(200, { state: 'result_unknown', request_id: requestId, run_id: run.id });
        const state = rows[0].state === 'sent_to_draft_box' ? 'done' : 'result_pending';
        return send(200, { state, request_id: requestId, run_id: run.id });
      }
      return send(200, run ? { state: run.status === 'completed' ? (run.conclusion === 'success' ? 'done' : 'failed') :
        (run.status === 'in_progress' ? 'running' : 'queued'), started_at: run.created_at, run_id: run.id } : { state: 'queued' });
    } catch {
      return send(502, { error: '后台暂时无法连接，请稍后重试' });
    }
  };
}
export default makeHandler();
