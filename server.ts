import express from 'express';
import { spawn, type ChildProcess } from 'child_process';
import fs from 'fs';
import path from 'path';
import { Readable } from 'stream';
import type { ReadableStream as WebReadableStream } from 'stream/web';
import { fileURLToPath } from 'url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const PYTHON_PORT = Number(process.env.PYTHON_ENGINE_PORT || 8001);
const PYTHON_URL = `http://127.0.0.1:${PYTHON_PORT}`;
const PORT = Number(process.env.PORT || 3000);

let pythonProc: ChildProcess | null = null;
let isShuttingDown = false;

function startPythonEngine(): void {
  if (isShuttingDown) return;
  const engineScript = path.join(__dirname, 'backend', 'engine.py');
  pythonProc = spawn('python3', [engineScript], {
    env: { ...process.env, PYTHON_ENGINE_PORT: String(PYTHON_PORT) },
    stdio: 'inherit',
  });

  pythonProc.on('exit', (code, signal) => {
    if (!isShuttingDown && code !== 0 && signal !== 'SIGTERM' && signal !== 'SIGINT') {
      console.error(`Python engine exited unexpectedly (${code || signal}), restarting in 1s...`);
      setTimeout(startPythonEngine, 1000);
    }
  });
}

async function waitForPythonHealth(timeoutMs = 15000): Promise<void> {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const res = await fetch(`${PYTHON_URL}/api/health`);
      if (res.ok) return;
    } catch {
      // retry
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error('Python backend engine failed to start in time');
}

async function main() {
  startPythonEngine();
  await waitForPythonHealth();

  const cleanup = () => {
    if (isShuttingDown) return;
    isShuttingDown = true;
    const proc = pythonProc;
    if (proc && !proc.killed && proc.exitCode === null) {
      let finished = false;
      const done = () => {
        if (!finished) {
          finished = true;
          process.exit(0);
        }
      };
      proc.once('exit', done);
      proc.kill('SIGTERM');
      setTimeout(done, 1500);
    } else {
      process.exit(0);
    }
  };
  process.on('SIGINT', cleanup);
  process.on('SIGTERM', cleanup);

  const app = express();
  app.disable('x-powered-by');
  app.set('trust proxy', 1);

  app.use((_req, res, next) => {
    res.setHeader('X-Content-Type-Options', 'nosniff');
    res.setHeader('Referrer-Policy', 'strict-origin-when-cross-origin');
    next();
  });

  app.use('/api', express.raw({ type: '*/*', limit: '5mb' }), async (req, res) => {
    const targetUrl = `${PYTHON_URL}${req.originalUrl}`;
    const headers: Record<string, string> = {};
    if (req.headers.authorization) headers['authorization'] = String(req.headers.authorization);
    if (req.headers['content-type']) headers['content-type'] = String(req.headers['content-type']);
    if (req.headers.cookie) headers['cookie'] = String(req.headers.cookie);
    if (req.headers['x-requested-with']) headers['x-requested-with'] = String(req.headers['x-requested-with']);
    if (req.headers['x-forwarded-proto']) headers['x-forwarded-proto'] = String(req.headers['x-forwarded-proto']);
    const fwdHost = req.headers['x-forwarded-host'] || req.headers.host;
    if (fwdHost) headers['x-forwarded-host'] = String(fwdHost);
    if (req.headers.origin) headers['origin'] = String(req.headers.origin);
    if (req.headers.referer) headers['referer'] = String(req.headers.referer);
    if (req.headers['sec-fetch-site']) headers['sec-fetch-site'] = String(req.headers['sec-fetch-site']);

    const controller = new AbortController();
    res.on('close', () => {
      if (!res.writableEnded) {
        controller.abort();
      }
    });

    try {
      const hasBody = !['GET', 'HEAD'].includes(req.method.toUpperCase()) && Buffer.isBuffer(req.body) && req.body.length > 0;
      const upstream = await fetch(targetUrl, {
        method: req.method,
        headers,
        body: hasBody ? req.body : undefined,
        signal: controller.signal,
      });

      const setCookie = upstream.headers.get('set-cookie');
      if (setCookie) {
        res.setHeader('Set-Cookie', setCookie);
      }

      const contentType = upstream.headers.get('content-type') || 'application/json';
      if (contentType.includes('text/event-stream') && upstream.body) {
        res.status(upstream.status);
        res.setHeader('Content-Type', 'text/event-stream; charset=utf-8');
        res.setHeader('Cache-Control', 'no-cache, no-transform');
        res.setHeader('Connection', 'keep-alive');
        res.setHeader('X-Accel-Buffering', 'no');
        res.flushHeaders();
        const nodeStream = Readable.fromWeb(upstream.body as unknown as WebReadableStream);
        nodeStream.on('error', () => {
          if (!res.writableEnded) res.end();
        });
        nodeStream.pipe(res);
        return;
      }

      const buf = Buffer.from(await upstream.arrayBuffer());
      const contentDisposition = upstream.headers.get('content-disposition');
      if (contentDisposition) {
        res.setHeader('Content-Disposition', contentDisposition);
      }
      res.status(upstream.status).setHeader('Content-Type', contentType).send(buf);
    } catch (err) {
      if (controller.signal.aborted) return;
      res.status(502).json({ error: err instanceof Error ? err.message : 'Python engine proxy error' });
    }
  });

  const isProd = process.env.NODE_ENV === 'production' && fs.existsSync(path.join(__dirname, 'dist', 'index.html'));

  if (isProd) {
    const distDir = path.join(__dirname, 'dist');
    app.use(
      '/assets',
      express.static(path.join(distDir, 'assets'), {
        maxAge: '1y',
        immutable: true,
      })
    );
    app.use(express.static(distDir, { index: false }));
    app.get('*', (_req, res) => {
      res.setHeader('Cache-Control', 'no-cache');
      res.sendFile(path.join(distDir, 'index.html'));
    });
  } else {
    const { createServer: createViteServer } = await import('vite');
    const vite = await createViteServer({
      server: { middlewareMode: true },
      appType: 'spa',
    });
    app.use(vite.middlewares);
  }

  app.listen(PORT, '0.0.0.0', () => {
    console.log(`GammaDesk server listening on http://0.0.0.0:${PORT}`);
  });
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
