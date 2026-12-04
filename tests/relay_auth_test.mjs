// Tests the FusedCloud email-code service in the Cloudflare relay (relay/cloudflare/src/index.js /auth/*) with fake Google/Resend APIs.
// Run: node tests/relay_auth_test.mjs   (Node 22+, uses node:sqlite)
import { DatabaseSync } from 'node:sqlite';
import crypto from 'node:crypto';
const mod = await import(new URL('../relay/cloudflare/src/index.js', import.meta.url));
const db = new DatabaseSync(':memory:');
const sql = { exec(q, ...a) { const st = db.prepare(q); if (/^\s*(select)/i.test(q)) { const rows = st.all(...a); return { toArray: () => rows }; } st.run(...a); return { toArray: () => [] }; } };
const sa = { project_id: 'p1', client_email: 'sa@p1.iam', private_key_id: 'kid', private_key: crypto.generateKeyPairSync('rsa', { modulusLength: 2048 }).privateKey.export({ type: 'pkcs8', format: 'pem' }) };
const env = { FCM_SERVICE_ACCOUNT: JSON.stringify(sa), FIREBASE_WEB_CONFIG: JSON.stringify({ apiKey: 'AK' }), RESEND_API_KEY: 'rk' };
const hub = new mod.Hub({ storage: { sql } }, env);
let mail = null; const users = { 'old@x.com': { localId: 'u-old', email: 'old@x.com' } }; let created = null;
globalThis.fetch = async (u, o = {}) => {
  const b = o.body && typeof o.body === 'string' && o.body.startsWith('{') ? JSON.parse(o.body) : {};
  const J = (x, s = 200) => new Response(JSON.stringify(x), { status: s });
  if (u.startsWith('https://oauth2.googleapis.com/token')) return J({ access_token: 'AT', expires_in: 3600 });
  if (u.includes('/accounts:lookup?key=')) return J(b.idToken === 'good' ? { users: [users['old@x.com']] } : {});
  if (u.endsWith('/projects/p1/accounts:lookup')) return J({ users: b.email.filter(e => users[e]).map(e => users[e]) });
  if (u.endsWith('/projects/p1/accounts')) { created = b; return J({ localId: 'u-new' }); }
  if (u.endsWith('/accounts:update')) return J({});
  if (u === 'https://api.resend.com/emails') { mail = b; return J({ id: 'm1' }); }
  throw new Error('unexpected ' + u);
};
const call = async (path, body) => { const r = await hub.fetch(new Request('https://relay/auth/' + path, { method: 'POST', body: JSON.stringify(body) })); return [r.status, await r.json()]; };
const code = () => /(\d{6})/.exec(mail.subject)[1];
const ok = (n, c) => console.log((c ? 'PASS ' : 'FAIL ') + n);
let r = await call('send', { purpose: 'register', email: 'old@x.com' }); ok('register with existing email refused', r[0] === 409);
r = await call('send', { purpose: 'register', email: 'New@X.com' }); ok('register sends a code', r[0] === 200 && mail.to[0] === 'new@x.com');
r = await call('send', { purpose: 'register', email: 'new@x.com' }); ok('second code within 45 s refused', r[0] === 429);
const c1 = code();
r = await call('verify', { email: 'new@x.com', code: '000000' === c1 ? '111111' : '000000', password: 'secret123', username: 'neo' }); ok('wrong code refused', r[0] === 400);
r = await call('verify', { email: 'new@x.com', code: c1, password: 'secret123', username: 'neo', first: 'Neo', last: 'Anderson' });
const tok = r[1].token || ''; const claims = JSON.parse(Buffer.from(tok.split('.')[1] || 'e30', 'base64url'));
ok('right code creates a verified account and returns a sign-in token', r[0] === 200 && created && created.emailVerified === true && created.password === 'secret123' && created.displayName === 'Neo Anderson' && claims.uid === 'u-new' && claims.aud.includes('IdentityToolkit'));
r = await call('verify', { email: 'new@x.com', code: c1 }); ok('code cannot be used twice', r[0] === 400);
r = await call('send', { purpose: 'login', idToken: 'bad' }); ok('login code needs a valid password sign-in', r[0] === 401);
r = await call('send', { purpose: 'login', idToken: 'good' }); ok('login sends a code to the account email', r[0] === 200 && mail.to[0] === 'old@x.com');
const c2 = code();
for (let i = 0; i < 5; i++) await call('verify', { email: 'old@x.com', code: c2 === '000000' ? '111111' : '000000' });
r = await call('verify', { email: 'old@x.com', code: c2 }); ok('5 wrong tries lock the code', r[0] === 429);
r = await call('exists', { email: 'old@x.com' }); ok('existing email is reported', r[0] === 200 && r[1].exists === true);
r = await call('exists', { email: 'nobody@x.com' }); ok('unknown email is reported as new', r[0] === 200 && r[1].exists === false);
const r2 = await hub.fetch(new Request('https://relay/auth/send', { method: 'OPTIONS' })); ok('CORS preflight for the app', r2.headers.get('Access-Control-Allow-Origin') === '*');
