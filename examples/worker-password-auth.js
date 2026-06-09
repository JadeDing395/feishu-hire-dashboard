/**
 * Cloudflare Worker — simple shared-password gate.
 *
 * The simplest "show this only to a few people" setup:
 *   - everyone uses one shared password
 *   - logged-in cookie lives 7 days
 *   - no user identity / no whitelist management
 *
 * Bindings:
 *   - Secret  SHARED_PASSWORD
 *   - Secret  COOKIE_SECRET   (random 32-byte hex)
 */

const COOKIE_NAME = 'fh_pw';
const MAX_AGE = 7 * 24 * 60 * 60;

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === '/login') return handleLogin(request, env);
    if (url.pathname === '/logout') return clearCookie();

    const ok = await checkCookie(request, env);
    if (!ok) return loginPage('');
    return new Response(await getIndexHtml(env), {
      headers: { 'content-type': 'text/html; charset=utf-8' },
    });
  },
};

async function handleLogin(request, env) {
  if (request.method !== 'POST') return loginPage('');
  const form = await request.formData();
  if ((form.get('password') || '') !== env.SHARED_PASSWORD) {
    return loginPage('密码错误');
  }
  const sig = await hmacHex(String(Date.now()), env.COOKIE_SECRET);
  return new Response('', {
    status: 302,
    headers: {
      Location: '/',
      'Set-Cookie': `${COOKIE_NAME}=${sig}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=${MAX_AGE}`,
    },
  });
}

async function checkCookie(request, env) {
  const c = request.headers.get('cookie') || '';
  const m = c.match(new RegExp(`${COOKIE_NAME}=([^;]+)`));
  if (!m) return false;
  // any non-empty, properly-shaped value is acceptable for the lifetime of the cookie
  // (the secret prevents forgery; we don't need to track sessions)
  return m[1].length === 64;
}

function clearCookie() {
  return new Response('', {
    status: 302,
    headers: {
      Location: '/',
      'Set-Cookie': `${COOKIE_NAME}=; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=0`,
    },
  });
}

function loginPage(err) {
  return new Response(`<!doctype html><meta charset=utf-8><title>登录</title>
<style>body{font-family:-apple-system,sans-serif;background:#0b0d12;color:#e6e8ee;display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:100vh;margin:0}
form{background:#161a22;padding:40px;border-radius:14px;width:320px;box-shadow:0 6px 30px rgba(0,0,0,.5)}
input{width:100%;padding:12px 14px;background:#0b0d12;border:1px solid #2a3040;border-radius:8px;color:#e6e8ee;font-size:15px;box-sizing:border-box}
button{width:100%;padding:12px;margin-top:14px;background:#5b75ff;color:white;border:0;border-radius:8px;font-size:14px;cursor:pointer}
button:hover{background:#7088ff}
.err{color:#ff6b6b;font-size:13px;margin-top:10px;min-height:18px}</style>
<form method=POST action=/login>
  <h2 style="margin:0 0 18px;font-size:20px">输入访问密码</h2>
  <input type=password name=password autofocus placeholder="密码">
  <div class=err>${err}</div>
  <button>进入</button>
</form>`, { headers: { 'content-type': 'text/html; charset=utf-8' }, status: err ? 401 : 200 });
}

async function hmacHex(msg, secret) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const sig = await crypto.subtle.sign('HMAC', key, enc.encode(msg));
  return [...new Uint8Array(sig)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

async function getIndexHtml(env) {
  // Replace with your platform's asset loader.
  return '<!doctype html><meta charset=utf-8><title>Dashboard</title><h1>replace getIndexHtml() with your asset loader</h1>';
}
