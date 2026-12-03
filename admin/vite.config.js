import { readFileSync } from 'node:fs';
import { parseEnv } from 'node:util';
import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig(({ mode }) => {
  const config = loadEnv(mode, process.cwd(), 'REVVY_');
  let mobile = {};
  try { mobile = parseEnv(readFileSync(new URL('../../inspeccion_app/.env', import.meta.url), 'utf8')); }
  catch (error) { if (error.code !== 'ENOENT') throw error; }
  const appKey = config.REVVY_APP_KEY || mobile.EXPO_PUBLIC_APP_KEY;
  const target = new URL(config.REVVY_API_TARGET || 'http://127.0.0.1:18110');
  const port = Number(config.REVVY_PORT || 5173);
  const origin = config.REVVY_UPSTREAM_ORIGIN || 'http://127.0.0.1:8110';
  if (target.protocol !== 'https:' && !(target.protocol === 'http:' && target.hostname === '127.0.0.1')) {
    throw new Error('Usa una API HTTPS o un túnel SSH local para el panel.');
  }
  const allowed = new Set(['localhost', '127.0.0.1'].map(host => 'http://' + host + ':' + port));
  const guard = {
    name: 'revvy-local-api',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const path = (req.url ?? '').split('?')[0];
        if (!path.startsWith('/api/v1/') && !path.startsWith('/health/')) return next();
        const host = 'http://' + req.headers.host;
        const read = req.method === 'GET' || req.method === 'HEAD';
        if (!allowed.has(host) || ((req.headers.origin || !read) && req.headers.origin !== host) ||
          (req.headers['sec-fetch-site'] && !['same-origin', 'none'].includes(req.headers['sec-fetch-site']))) {
          res.writeHead(403, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
          return res.end(JSON.stringify({ code: 'ORIGIN_NOT_ALLOWED' }));
        }
        if (!appKey && path.startsWith('/api/v1/')) {
          res.writeHead(503, { 'Content-Type': 'application/json' });
          return res.end(JSON.stringify({ code: 'APP_KEY_MISSING' }));
        }
        next();
      });
    },
  };
  const proxy = {
    target: target.origin,
    changeOrigin: true,
    proxyTimeout: 15000,
    configure(server) {
      server.on('proxyReq', (outgoing) => {
        if (appKey) outgoing.setHeader('app-key', appKey);
        if (origin) outgoing.setHeader('origin', origin);
      });
      server.on('proxyRes', (upstream) => {
        const cookies = upstream.headers['set-cookie'];
        if (cookies) upstream.headers['set-cookie'] = cookies.map(cookie =>
          cookie.startsWith('inspeccion_csrf_') ? cookie.replace(/;\s*Path=\/api\/v1\/auth(?=;|$)/i, '; Path=/') : cookie);
        upstream.headers['cache-control'] = 'no-store';
      });
    },
  };
  return { plugins: [react(), guard], server: {
    host: '127.0.0.1', port, strictPort: true,
    proxy: { '^/api/v1/': proxy, '^/health/': proxy },
  } };
});
