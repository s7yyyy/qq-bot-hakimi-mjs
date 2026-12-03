// Lightweight NapCat plugin runtime shim for running NapCat .mjs plugins inside QQ Bot「哈基米」.
import fs from 'node:fs';
import path from 'node:path';
import readline from 'node:readline';
import { pathToFileURL } from 'node:url';

const entryPath = process.argv[2];
const pluginId = process.argv[3] || 'napcat-plugin';
const dataDir = process.argv[4] || path.join(process.cwd(), 'data', 'mjs_plugins', pluginId);
const configFile = process.argv[5] || path.join(dataDir, 'config.json');

if (!entryPath || !fs.existsSync(entryPath)) {
  console.error(`[napcat-shim] Entry file not found: ${entryPath}`);
  process.exit(1);
}

fs.mkdirSync(dataDir, { recursive: true });
fs.mkdirSync(path.dirname(configFile), { recursive: true });

const NAPCAT_HTTP_URL = (process.env.NAPCAT_HTTP_URL || 'http://127.0.0.1:3000').replace(/\/+$/, '');
const NAPCAT_TOKEN = process.env.NAPCAT_TOKEN || '';

const noop = () => {};
const logger = {
  log: (...a) => console.error(`[${pluginId}]`, ...a),
  info: (...a) => console.error(`[${pluginId}][INFO]`, ...a),
  warn: (...a) => console.error(`[${pluginId}][WARN]`, ...a),
  error: (...a) => console.error(`[${pluginId}][ERROR]`, ...a),
  debug: (...a) => {},
};

const NapCatConfig = {
  boolean: (key, label, defaultValue = false, description = '') => ({ type: 'boolean', key, label, default: defaultValue, description }),
  text: (key, label, defaultValue = '', description = '') => ({ type: 'text', key, label, default: defaultValue, description }),
  number: (key, label, defaultValue = 0, description = '') => ({ type: 'number', key, label, default: defaultValue, description }),
  select: (key, label, options = [], defaultValue = '', description = '') => ({ type: 'select', key, label, options, default: defaultValue, description }),
  multiSelect: (key, label, options = [], defaultValue = [], description = '') => ({ type: 'multiSelect', key, label, options, default: defaultValue, description }),
  html: (content) => ({ type: 'html', content }),
  combine: (...items) => items.flat(),
};

const routerStub = new Proxy(
  { getPrefix: () => `/plugin/${pluginId}` },
  {
    get(target, prop) {
      if (prop in target) return target[prop];
      return noop;
    },
  }
);

async function callOneBotAction(action, params = {}) {
  const endpoint = String(action || '').replace(/^\/+/, '');
  if (!endpoint) throw new Error('Empty OneBot action');
  const headers = { 'Content-Type': 'application/json' };
  if (NAPCAT_TOKEN) headers.Authorization = `Bearer ${NAPCAT_TOKEN}`;
  const resp = await fetch(`${NAPCAT_HTTP_URL}/${endpoint}`, {
    method: 'POST',
    headers,
    body: JSON.stringify(params || {}),
    signal: AbortSignal.timeout(25000),
  });
  const text = await resp.text();
  let json;
  try {
    json = JSON.parse(text);
  } catch {
    throw new Error(`Invalid JSON from ${endpoint}: ${text.slice(0, 200)}`);
  }
  if (json && typeof json === 'object' && 'status' in json) {
    if (json.status === 'failed' || (json.retcode !== undefined && json.retcode !== 0)) {
      throw new Error(json.message || json.wording || `Action ${endpoint} failed (${json.retcode})`);
    }
    return json.data !== undefined ? json.data : json;
  }
  return json;
}

const ctx = {
  pluginName: pluginId,
  adapterName: 'onebot11',
  dataPath: dataDir,
  configPath: configFile,
  logger,
  NapCatConfig,
  router: routerStub,
  pluginManager: {
    getPluginPath: () => path.dirname(entryPath),
    getConfigPath: () => path.dirname(configFile),
    getDataPath: () => dataDir,
  },
  actions: {
    call: (action, params) => callOneBotAction(action, params),
  },
};

const mod = await import(pathToFileURL(path.resolve(entryPath)).href);

if (typeof mod.plugin_init === 'function') {
  await mod.plugin_init(ctx);
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on('line', async (line) => {
  const trimmed = line.trim();
  if (!trimmed) return;
  try {
    const msg = JSON.parse(trimmed);
    if (msg.type === 'event' && msg.event && typeof mod.plugin_onmessage === 'function') {
      await mod.plugin_onmessage(ctx, msg.event);
    }
  } catch (err) {
    logger.error('Event dispatch error:', err?.message || err);
  }
});

async function shutdown() {
  try {
    if (typeof mod.plugin_cleanup === 'function') {
      await mod.plugin_cleanup(ctx);
    }
  } catch {}
  process.exit(0);
}

rl.on('close', shutdown);
process.on('SIGINT', shutdown);
process.on('SIGTERM', shutdown);
