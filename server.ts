import { spawn, type ChildProcess } from 'child_process';
import http from 'http';
import express from 'express';

const PYTHON_PORT = Number(process.env.PYTHON_PORT || 5050);
const PORT = 3000;

let pyProc: ChildProcess | null = null;

function startPython(): void {
  if (pyProc) return;
  pyProc = spawn('python3', ['app.py'], {
    env: {
      ...process.env,
      PORT: String(PYTHON_PORT),
      HOST: '127.0.0.1',
      TRUSTED_PROXY_HOPS: process.env.TRUSTED_PROXY_HOPS || '1',
    },
    stdio: 'inherit',
  });
  pyProc.on('exit', (code) => {
    console.error(`Python backend exited with code ${code}`);
    pyProc = null;
  });
}

function stopPython(): void {
  if (pyProc) {
    pyProc.kill('SIGTERM');
    pyProc = null;
  }
}

process.on('SIGTERM', () => {
  stopPython();
  process.exit(0);
});
process.on('SIGINT', () => {
  stopPython();
  process.exit(0);
});

startPython();

const app = express();
app.set('trust proxy', true);

app.use((req, res) => {
  const proxyReq = http.request(
    {
      hostname: '127.0.0.1',
      port: PYTHON_PORT,
      path: req.originalUrl,
      method: req.method,
      headers: {
        ...req.headers,
        host: req.headers.host || `localhost:${PORT}`,
        'x-forwarded-proto': req.protocol || 'https',
        'x-forwarded-for': req.ip || '127.0.0.1',
      },
    },
    (proxyRes) => {
      res.writeHead(proxyRes.statusCode || 502, proxyRes.headers);
      proxyRes.pipe(res);
    },
  );

  proxyReq.on('error', () => {
    if (!res.headersSent) {
      res.status(503).send('Starting Python backend, please refresh in a moment...');
    }
  });

  req.pipe(proxyReq);
});

app.listen(PORT, '0.0.0.0', () => {
  console.log(`MRS X SMS gateway listening on http://0.0.0.0:${PORT} -> Python :${PYTHON_PORT}`);
});
