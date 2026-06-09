/**
 * Cloudflare Worker — Feishu OAuth gate + admin whitelist UI.
 *
 * Routes:
 *   GET  /                    — if logged in & in whitelist → serve INDEX_HTML; else redirect to /auth/login
 *   GET  /auth/login          — redirect to Feishu authorize URL
 *   GET  /auth/callback?code  — exchange code → user info → set cookie → redirect /
 *   GET  /admin               — admin-only HTML page to view/edit whitelist (textarea)
 *   POST /admin/whitelist     — admin-only API to save whitelist (JSON body)
 *   GET  /logout              — clear cookie
 *
 * Required bindings:
 *   - KV namespace named WHITELIST_KV
 *   - Secret  FEISHU_APP_ID
 *   - Secret  FEISHU_APP_SECRET
 *   - Secret  COOKIE_SECRET   (random 32-byte hex, used to sign cookies)
 *   - Var     ADMIN_EMAILS    (comma-separated list of bootstrap admin emails)
 *
 * Static asset: INDEX_HTML must be made available — either bundled via wrangler
 * `[assets]` config, or pasted directly into a const, or fetched from a sibling
 * Worker / R2. Replace `getIndexHtml()` below with whatever your platform supports.
 */

const FEISHU_AUTHORIZE = 'https://open.feishu.cn/open-apis/authen/v1/authorize';
const FEISHU_USER_TOKEN = 'https://open.feishu.cn/open-apis/authen/v2/oauth/token';
const FEISHU_USER_INFO = 'https://open.feishu.cn/open-apis/authen/v1/user_info';

const COOKIE_NAME = 'fh_session';
const COOKIE_MAX_AGE = 7 * 24 * 60 * 60; // 7 days

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const path = url.pathname;

    if (path === '/auth/login')      return redirectToFeishu(url, env);
    if (path === '/auth/callback')   return handleCallback(url, env);
    if (path === '/logout')          return clearCookieAndRedirect(url);
    if (path === '/admin')           return handleAdminPage(request, env);
    if (path === '/admin/whitelist') return handleAdminApi(request, env);

    // everything else (the dashboard itself) — gated
    return handleProtectedRoute(request, env, ctx);
  },
};

// ---------- gate ----------

async function handleProtectedRoute(request, env, ctx) {
  const session = await readSession(request, env);
  if (!session) return redirectTo('/auth/login');

  const whitelist = await getWhitelist(env);
  if (!whitelist.includes(session.email.toLowerCase())) {
    return new Response(forbiddenHtml(session.email), {
      status: 403,
      headers: { 'content-type': 'text/html; charset=utf-8' },
    });
  }

  return new Response(await getIndexHtml(env), {
    headers: { 'content-type': 'text/html; charset=utf-8' },
  });
}

// ---------- OAuth ----------

function redirectToFeishu(url, env) {
  const redirectUri = `${url.origin}/auth/callback`;
  const params = new URLSearchParams({
    app_id: env.FEISHU_APP_ID,
    redirect_uri: redirectUri,
    response_type: 'code',
    state: 'login',
    scope: 'contact:user.base:readonly',
  });
  return Response.redirect(`${FEISHU_AUTHORIZE}?${params}`, 302);
}

async function handleCallback(url, env) {
  const code = url.searchParams.get('code');
  if (!code) return new Response('missing code', { status: 400 });

  // Exchange code for user_access_token
  const tokenResp = await fetch(FEISHU_USER_TOKEN, {
    method: 'POST',
    headers: { 'content-type': 'application/json; charset=utf-8' },
    body: JSON.stringify({
      grant_type: 'authorization_code',
      client_id: env.FEISHU_APP_ID,
      client_secret: env.FEISHU_APP_SECRET,
      code,
      redirect_uri: `${url.origin}/auth/callback`,
    }),
  }).then((r) => r.json());

  if (!tokenResp.access_token) {
    return new Response(`token exchange failed: ${JSON.stringify(tokenResp)}`, { status: 500 });
  }

  // Fetch user info
  const userResp = await fetch(FEISHU_USER_INFO, {
    headers: { Authorization: `Bearer ${tokenResp.access_token}` },
  }).then((r) => r.json());

  const data = userResp.data || {};
  const email = (data.enterprise_email || data.email || '').toLowerCase();
  const name = data.name || '';
  if (!email) {
    return new Response('cannot determine your email; ask admin to grant scope', { status: 403 });
  }

  const session = { email, name, ts: Date.now() };
  const cookieValue = await signSession(session, env.COOKIE_SECRET);

  return new Response('', {
    status: 302,
    headers: {
      Location: '/',
      'Set-Cookie': `${COOKIE_NAME}=${cookieValue}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=${COOKIE_MAX_AGE}`,
    },
  });
}

function clearCookieAndRedirect() {
  return new Response('', {
    status: 302,
    headers: {
      Location: '/',
      'Set-Cookie': `${COOKIE_NAME}=; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=0`,
    },
  });
}

// ---------- admin ----------

async function handleAdminPage(request, env) {
  const session = await readSession(request, env);
  if (!session) return redirectTo('/auth/login');
  if (!isAdmin(session.email, env)) {
    return new Response('admin only', { status: 403 });
  }

  const whitelist = await getWhitelist(env);
  return new Response(adminHtml(session.email, whitelist), {
    headers: { 'content-type': 'text/html; charset=utf-8' },
  });
}

async function handleAdminApi(request, env) {
  const session = await readSession(request, env);
  if (!session) return new Response('unauth', { status: 401 });
  if (!isAdmin(session.email, env)) return new Response('admin only', { status: 403 });

  if (request.method !== 'POST') return new Response('use POST', { status: 405 });

  const body = await request.json();
  if (!Array.isArray(body.emails)) return new Response('emails must be array', { status: 400 });
  const cleaned = body.emails
    .map((e) => String(e || '').trim().toLowerCase())
    .filter((e) => e && e.includes('@'));

  await env.WHITELIST_KV.put('emails', JSON.stringify(cleaned));
  return new Response(JSON.stringify({ ok: true, count: cleaned.length }), {
    headers: { 'content-type': 'application/json' },
  });
}

function isAdmin(email, env) {
  const admins = (env.ADMIN_EMAILS || '').split(',').map((s) => s.trim().toLowerCase()).filter(Boolean);
  return admins.includes(email.toLowerCase());
}

async function getWhitelist(env) {
  const raw = await env.WHITELIST_KV.get('emails');
  let list = raw ? JSON.parse(raw) : [];
  // bootstrap admins are always whitelisted
  const admins = (env.ADMIN_EMAILS || '').split(',').map((s) => s.trim().toLowerCase()).filter(Boolean);
  for (const a of admins) if (!list.includes(a)) list.push(a);
  return list;
}

// ---------- session signing ----------

async function signSession(payload, secret) {
  const json = JSON.stringify(payload);
  const sig = await hmacHex(json, secret);
  return btoa(json) + '.' + sig;
}

async function readSession(request, env) {
  const cookie = request.headers.get('cookie') || '';
  const m = cookie.match(new RegExp(`${COOKIE_NAME}=([^;]+)`));
  if (!m) return null;
  const [b64, sig] = m[1].split('.');
  if (!b64 || !sig) return null;
  let json;
  try { json = atob(b64); } catch { return null; }
  const expected = await hmacHex(json, env.COOKIE_SECRET);
  if (expected !== sig) return null;
  try { return JSON.parse(json); } catch { return null; }
}

async function hmacHex(message, secret) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey(
    'raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']
  );
  const sig = await crypto.subtle.sign('HMAC', key, enc.encode(message));
  return [...new Uint8Array(sig)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

// ---------- helpers ----------

function redirectTo(path) {
  return new Response('', { status: 302, headers: { Location: path } });
}

function forbiddenHtml(email) {
  return `<!doctype html><meta charset=utf-8><title>无权访问</title>
<style>body{font-family:-apple-system,sans-serif;background:#0b0d12;color:#e6e8ee;display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:100vh;margin:0;text-align:center}
h1{font-size:48px;margin:0 0 12px;color:#ff6b6b}p{opacity:.7;line-height:1.7}code{background:#222;padding:2px 6px;border-radius:4px}
a{color:#7c9bff;text-decoration:none}</style>
<h1>403</h1>
<p>账号 <code>${email}</code> 不在白名单内。<br>请联系管理员添加,或 <a href="/logout">换个账号</a>。</p>`;
}

function adminHtml(adminEmail, emails) {
  const text = emails.join('\n');
  return `<!doctype html><meta charset=utf-8><title>白名单管理</title>
<style>body{font-family:-apple-system,sans-serif;background:#0b0d12;color:#e6e8ee;margin:0;padding:40px;max-width:760px;margin:0 auto}
h1{font-size:28px;margin:0 0 8px}p{opacity:.6;line-height:1.6}textarea{width:100%;height:340px;background:#161a22;color:#e6e8ee;border:1px solid #2a3040;border-radius:8px;padding:14px;font:14px ui-monospace,monospace;box-sizing:border-box}
button{background:#5b75ff;color:white;border:0;border-radius:8px;padding:10px 22px;font-size:14px;cursor:pointer;margin-top:14px}button:hover{background:#7088ff}
.status{margin-top:14px;font-size:13px;min-height:20px}.ok{color:#4ade80}.err{color:#ff6b6b}
a{color:#7c9bff;text-decoration:none}</style>
<h1>白名单管理</h1>
<p>登录身份:<b>${adminEmail}</b> · 一行一个邮箱 · 改完点保存即时生效 · 你自己作为管理员永远在白名单内,不用再写。</p>
<textarea id=t>${text}</textarea>
<button onclick=save()>保存</button>
<div class=status id=s></div>
<p style="margin-top:30px"><a href="/">← 回看板</a> · <a href="/logout">退出登录</a></p>
<script>
async function save(){
  const lines=document.getElementById('t').value.split('\\n').map(s=>s.trim()).filter(Boolean);
  const r=await fetch('/admin/whitelist',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({emails:lines})});
  const j=await r.json();const s=document.getElementById('s');
  if(j.ok){s.className='status ok';s.textContent='✅ 已保存,共 '+j.count+' 个白名单';}
  else{s.className='status err';s.textContent='❌ 保存失败';}
}
</script>`;
}

async function getIndexHtml(env) {
  // Replace this with however your platform serves the HTML.
  // E.g. with wrangler [assets] binding, fetch from env.ASSETS:
  //   return await env.ASSETS.fetch(new Request('https://x/index.html')).then(r => r.text());
  return '<!doctype html><meta charset=utf-8><title>Dashboard</title><h1>replace getIndexHtml() with your asset loader</h1>';
}
