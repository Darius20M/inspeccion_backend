import { createReadStream } from 'node:fs';
import { stat } from 'node:fs/promises';
import { createServer, request } from 'node:http';
import { request as requestTls } from 'node:https';
import { extname, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const port = Number(process.env.PORT || 18112);
const target = new URL(process.env.REVVY_API_TARGET || 'http://127.0.0.1:18110');
const upstreamOrigin = process.env.REVVY_UPSTREAM_ORIGIN || 'http://127.0.0.1:8110';
const appKey = process.env.REVVY_APP_KEY;
const privateGatewayKey = process.env.PRIVATE_ADMIN_GATEWAY_KEY;
if (!appKey) throw new Error('Falta REVVY_APP_KEY.');
if (!['http:', 'https:'].includes(target.protocol)) throw new Error('Destino de API inválido.');

const assets = fileURLToPath(new URL('./dist/', import.meta.url));
const types = { '.html':'text/html; charset=utf-8', '.css':'text/css; charset=utf-8',
  '.js':'text/javascript; charset=utf-8', '.svg':'image/svg+xml', '.png':'image/png', '.ico':'image/x-icon' };
const hosts = new Set(['127.0.0.1:' + port, 'localhost:' + port]);
const headers = {
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'no-referrer',
  'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; font-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
};

function issue(res, status, code) {
  if (res.headersSent) return res.destroy();
  res.writeHead(status, { ...headers, 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
  res.end(JSON.stringify({ code }));
}

function proxy(req, res, path) {
  const allowed = ['accept', 'authorization', 'content-type', 'content-length', 'cookie', 'x-csrf-token'];
  const forwarded = { 'app-key': appKey, origin: upstreamOrigin };
  if (privateGatewayKey) forwarded['x-revvy-admin-gateway'] = privateGatewayKey;
  for (const key of allowed) if (req.headers[key]) forwarded[key] = req.headers[key];
  const connect = target.protocol === 'https:' ? requestTls : request;
  const outgoing = connect(new URL(path, target.origin), { method: req.method, headers: forwarded, timeout: 15000 }, upstream => {
    const result = { ...headers, 'Cache-Control': 'no-store' };
    for (const key of ['content-type', 'retry-after', 'www-authenticate']) {
      if (upstream.headers[key]) result[key] = upstream.headers[key];
    }
    if (upstream.headers['set-cookie']) {
      result['set-cookie'] = upstream.headers['set-cookie'].map(cookie => cookie.startsWith('inspeccion_csrf_')
        ? cookie.replace(/;\s*Path=\/api\/v1\/auth(?=;|$)/i, '; Path=/') : cookie);
    }
    res.writeHead(upstream.statusCode || 502, result);
    upstream.pipe(res);
  });
  outgoing.on('timeout', () => outgoing.destroy());
  outgoing.on('error', () => issue(res, 502, 'API_UNAVAILABLE'));
  res.on('close', () => { if (!res.writableFinished) outgoing.destroy(); });
  req.pipe(outgoing);
}

async function handle(req, res) {
  const host = req.headers.host;
  if (!hosts.has(host)) return issue(res, 403, 'ORIGIN_NOT_ALLOWED');
  const url = new URL(req.url, 'http://' + host);
  if (url.host !== host) return issue(res, 400, 'INVALID_URL');
  const read = req.method === 'GET' || req.method === 'HEAD';
  if (url.pathname.startsWith('/api/v1/') || url.pathname.startsWith('/health/')) {
    const site = req.headers['sec-fetch-site'];
    if (((req.headers.origin || !read) && req.headers.origin !== url.origin) ||
        (site && !['same-origin', 'none'].includes(site))) return issue(res, 403, 'ORIGIN_NOT_ALLOWED');
    return proxy(req, res, url.pathname + url.search);
  }
  if (!read) return issue(res, 405, 'METHOD_NOT_ALLOWED');
  const filename = resolve(assets, '.' + (url.pathname === '/' ? '/index.html' : decodeURIComponent(url.pathname)));
  if (!filename.startsWith(resolve(assets) + sep) || !types[extname(filename)]) return issue(res, 404, 'NOT_FOUND');
  const file = await stat(filename).catch(() => null);
  if (!file?.isFile()) return issue(res, 404, 'NOT_FOUND');
  res.writeHead(200, { ...headers, 'Content-Type': types[extname(filename)], 'Content-Length': file.size,
    'Cache-Control': url.pathname.startsWith('/assets/') ? 'public, max-age=31536000, immutable' : 'no-store' });
  if (req.method === 'HEAD') return res.end();
  const stream = createReadStream(filename);
  stream.on('error', () => res.destroy());
  stream.pipe(res);
}

createServer((req, res) => { void handle(req, res).catch(() => issue(res, 400, 'INVALID_REQUEST')); })
  .listen(port, process.env.BIND || '127.0.0.1', () => console.log('CHEQUEALO admin listo en el puerto ' + port));
