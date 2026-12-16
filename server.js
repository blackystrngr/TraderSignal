const http = require('http'), fs = require('fs'), path = require('path'), crypto = require('crypto');
const PORT = process.env.PORT || 3000;
const PASSWORD = process.env.ADMIN_PASSWORD;
if (!PASSWORD || PASSWORD.length < 8) { console.error('Set ADMIN_PASSWORD (8+ characters).'); process.exit(1); }
const DB = path.join(__dirname, 'data.json');
const db = fs.existsSync(DB) ? JSON.parse(fs.readFileSync(DB)) : { trades: [], favorites: ['BTCUSDT', 'ETHUSDT'] };
const save = () => { fs.writeFileSync(DB + '.tmp', JSON.stringify(db, null, 2)); fs.renameSync(DB + '.tmp', DB); };
const sessions = new Map(), fails = new Map();
const BINANCE = 'https://fapi.binance.com/fapi/v1/';
let symbols = [], loadedAt = 0;

async function getSymbols() {
  if (Date.now() - loadedAt < 3600e3) return symbols;
  try {
    const r = await fetch(BINANCE + 'exchangeInfo', { signal: AbortSignal.timeout(8000) });
    const j = await r.json();
    symbols = j.symbols.filter(s => s.status === 'TRADING').map(s => s.symbol);
    loadedAt = Date.now();
  } catch (e) { console.error('Binance symbol list failed:', e.message); }
  return symbols;
}
async function getPrice(symbol) {
  try {
    const r = await fetch(BINANCE + 'ticker/price?symbol=' + symbol, { signal: AbortSignal.timeout(5000) });
    return (await r.json()).price || null;
  } catch { return null; }
}

const send = (res, code, data, headers = {}) => {
  res.writeHead(code, { 'Content-Type': 'application/json', ...headers });
  res.end(JSON.stringify(data));
};
const token = req => (req.headers.cookie || '').match(/(?:^|; )sid=([a-f0-9]+)/)?.[1];
const isAdmin = req => sessions.get(token(req)) > Date.now();
const body = async req => {
  let s = '';
  for await (const c of req) { s += c; if (s.length > 1e4) throw new Error('Too large'); }
  return JSON.parse(s || '{}');
};
const positive = v => Number.isFinite(Number(v)) && Number(v) > 0;

async function cleanTrade(b, old) {
  const symbol = String(b.symbol || '').toUpperCase().trim();
  const list = await getSymbols();
  if (!/^[A-Z0-9_]{5,30}$/.test(symbol) || (list.length && !list.includes(symbol))) throw new Error('Unknown futures symbol');
  const side = b.side === 'SHORT' ? 'SHORT' : 'LONG';
  const type = b.type === 'LIMIT' ? 'LIMIT' : 'MARKET';
  const tps = String(b.tps || '').split(',').map(s => s.trim()).filter(Boolean);
  const sl = String(b.sl || '').trim();
  if (!tps.length || !tps.every(positive) || !positive(sl)) throw new Error('Enter valid TP and SL prices');
  let entry = String(b.entry || '').trim();
  if (type === 'MARKET') {
    // keep the original market price when editing the same coin
    entry = old && old.type === 'MARKET' && old.symbol === symbol ? old.entry : await getPrice(symbol);
  } else if (!positive(entry)) throw new Error('Enter a valid limit price');
  const ref = Number(entry);
  if (ref) {
    const dir = side === 'LONG' ? 1 : -1;
    if (tps.some(t => (t - ref) * dir <= 0)) throw new Error(`TP is on the wrong side of entry for a ${side}`);
    // on edit, allow SL at break-even or in profit
    if (!old && (ref - sl) * dir <= 0) throw new Error(`SL is on the wrong side of entry for a ${side}`);
  }
  const status = ['OPEN', 'CLOSED', 'CANCELLED'].includes(b.status) ? b.status : 'OPEN';
  return { symbol, side, type, entry, tps, sl, status, note: String(b.note || '').slice(0, 300) };
}

http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://x');
  const route = req.method + ' ' + url.pathname;
  try {
    if (route === 'GET /') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      return res.end(fs.readFileSync(path.join(__dirname, 'public', 'index.html')));
    }
    if (route === 'GET /api/state') return send(res, 200, { admin: isAdmin(req), trades: db.trades, favorites: db.favorites });
    if (route === 'GET /api/symbols') return send(res, 200, await getSymbols());
    if (route === 'POST /api/login') {
      const ip = req.socket.remoteAddress;
      let f = fails.get(ip);
      if (!f || f.until < Date.now()) f = { n: 0, until: Date.now() + 900e3 };
      if (f.n >= 10) return send(res, 429, { error: 'Too many attempts. Try again in 15 minutes.' });
      const hash = s => crypto.createHash('sha256').update(String(s)).digest();
      if (!crypto.timingSafeEqual(hash((await body(req)).password), hash(PASSWORD))) {
        f.n++; fails.set(ip, f);
        return send(res, 401, { error: 'Wrong password' });
      }
      const sid = crypto.randomBytes(32).toString('hex');
      sessions.set(sid, Date.now() + 7 * 864e5);
      const secure = req.headers['x-forwarded-proto'] === 'https' ? '; Secure' : '';
      return send(res, 200, {}, { 'Set-Cookie': `sid=${sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age=604800${secure}` });
    }
    // everything below is admin only
    if (!isAdmin(req)) return send(res, 401, { error: 'Admin login required' });
    if (route === 'POST /api/logout') { sessions.delete(token(req)); return send(res, 200, {}); }
    if (route === 'POST /api/favorites') {
      const { symbol } = await body(req);
      if (!/^[A-Z0-9_]{5,30}$/.test(symbol)) throw new Error('Pick a coin first');
      db.favorites = db.favorites.includes(symbol) ? db.favorites.filter(s => s !== symbol) : [...db.favorites, symbol];
      save(); return send(res, 200, {});
    }
    if (route === 'POST /api/trades') {
      const b = await body(req);
      const old = db.trades.find(t => t.id === b.id);
      if (b.id && !old) throw new Error('Trade not found');
      const trade = await cleanTrade(b, old);
      if (old) Object.assign(old, trade, { updatedAt: Date.now() });
      else db.trades.unshift({ id: crypto.randomUUID(), createdAt: Date.now(), ...trade });
      save(); // future: send or edit the Telegram message here
      return send(res, 200, {});
    }
    if (route === 'DELETE /api/trades') {
      db.trades = db.trades.filter(t => t.id !== url.searchParams.get('id'));
      save(); return send(res, 200, {});
    }
    send(res, 404, { error: 'Not found' });
  } catch (e) { send(res, 400, { error: e.message }); }
}).listen(PORT, () => console.log('Running on http://localhost:' + PORT));
