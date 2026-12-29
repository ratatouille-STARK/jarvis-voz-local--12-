import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const ROOT_DIR = path.resolve(SCRIPT_DIR, '..');
const ENV_PATH = path.join(ROOT_DIR, '.env');

if (fs.existsSync(ENV_PATH)) {
  for (const raw of fs.readFileSync(ENV_PATH, 'utf8').split(/\r?\n/)) {
    const line = raw.replace(/^\uFEFF/, '').trim();
    if (!line || line.startsWith('#') || !line.includes('=')) continue;
    const eq = line.indexOf('=');
    const key = line.slice(0, eq).replace(/^export\s+/i, '').trim();
    const val = line.slice(eq + 1).trim().replace(/^["']|["']$/g, '');
    if (key && !(key in process.env)) process.env[key] = val;
  }
}

function tryExec(bin, args = ['--version'], timeout = 3000) {
  try {
    const out = execFileSync(bin, args, {
      timeout,
      stdio: ['ignore', 'pipe', 'pipe'],
      encoding: 'utf8',
    });
    return { available: true, output: String(out || '').trim().split(/\r?\n/)[0].slice(0, 120) };
  } catch (err) {
    return { available: false, output: err?.code === 'ENOENT' ? 'não instalado' : String(err?.message || err).slice(0, 120) };
  }
}

function checkKeyStatus(name) {
  const raw = String(process.env[name] || '').trim();
  if (!raw) return { status: 'missing', available: false, detail: 'ausente' };
  const placeholders = new Set([
    'MY_GEMINI_API_KEY',
    'SUA_CHAVE_AQUI',
    'SUA_CHAVE_OPENROUTER',
    'YOUR_API_KEY',
    'YOUR_GEMINI_API_KEY',
    'YOUR_OPENROUTER_API_KEY',
  ]);
  if (placeholders.has(raw.toUpperCase())) return { status: 'placeholder', available: false, detail: 'valor placeholder' };
  return { status: 'set', available: true, detail: `configurada (${raw.length} chars; valor ocultado)` };
}

async function checkOllama(ollamaUrl) {
  const clean = String(ollamaUrl || 'http://127.0.0.1:11434').replace(/\/+$/, '');
  try {
    const resp = await fetch(`${clean}/api/tags`, { signal: AbortSignal.timeout(2000) });
    if (!resp.ok) return { available: false, moondreamInstalled: false, detail: `HTTP ${resp.status} em ${clean}`, models: [] };
    const data = await resp.json();
    const models = Array.isArray(data?.models) ? data.models.map((m) => String(m?.name || '')) : [];
    const hasMoondream = models.some((m) => m.toLowerCase().includes('moondream'));
    return {
      available: true,
      moondreamInstalled: hasMoondream,
      detail: `${models.length} modelo(s) em ${clean}`,
      models,
    };
  } catch {
    return { available: false, moondreamInstalled: false, detail: `Ollama não detectado em ${clean}`, models: [] };
  }
}

function checkPythonModules() {
  const pyBins = os.platform() === 'win32' ? ['python', 'py'] : ['python3', 'python'];
  let activePy = null;
  let pyVer = '';
  for (const bin of pyBins) {
    const res = tryExec(bin, ['--version']);
    if (res.available) {
      activePy = bin;
      pyVer = res.output;
      break;
    }
  }
  if (!activePy) {
    return { python: { available: false, detail: 'Python não encontrado' }, modules: {} };
  }
  const modules = {};
  for (const mod of ['playwright', 'pywinauto', 'uiautomation', 'pytesseract', 'PIL', 'pyautogui']) {
    const res = tryExec(activePy, ['-c', `import ${mod}; print(getattr(${mod}, '__version__', 'ok'))`]);
    modules[mod] = { available: res.available, detail: res.output };
  }
  return { python: { available: true, detail: `${activePy} (${pyVer})` }, modules };
}

async function main() {
  const startedAt = new Date().toISOString();
  const isWindows = os.platform() === 'win32';
  const ollamaUrl = process.env.JARVIS_OLLAMA_URL || 'http://127.0.0.1:11434';

  const agentDesktop = tryExec('agent-desktop', ['--version']);
  const tesseract = tryExec('tesseract', ['--version']);
  const nodePw = tryExec('node', ['-e', "require('playwright'); console.log('ok')"]);
  const pyInfo = checkPythonModules();
  const ollama = await checkOllama(ollamaUrl);
  const geminiKey = checkKeyStatus('GEMINI_API_KEY');
  const openrouterKey = checkKeyStatus('OPENROUTER_API_KEY');

  const report = {
    generatedAt: startedAt,
    environment: {
      platform: os.platform(),
      osType: os.type(),
      osRelease: os.release(),
      arch: os.arch(),
      isRealWindows: isWindows,
      nodeVersion: process.version,
      cpuCores: os.cpus().length,
      ramTotalMb: Math.round(os.totalmem() / (1024 * 1024)),
      ramFreeMb: Math.round(os.freemem() / (1024 * 1024)),
      python: pyInfo.python,
    },
    layers: {
      agent_desktop: {
        optional: true,
        available: agentDesktop.available,
        detail: agentDesktop.output,
        windowsRecommended: isWindows && !agentDesktop.available ? 'npm i -g @vercel-labs/agent-desktop' : undefined,
      },
      playwright: {
        optional: true,
        available: Boolean(nodePw.available || pyInfo.modules.playwright?.available),
        nodeAvailable: nodePw.available,
        pythonAvailable: Boolean(pyInfo.modules.playwright?.available),
        detail: nodePw.available
          ? 'Playwright Node.js disponível'
          : pyInfo.modules.playwright?.available
          ? `Playwright Python (${pyInfo.modules.playwright.detail})`
          : 'não instalado',
      },
      pywinauto_uiautomation: {
        optional: true,
        available: Boolean(pyInfo.modules.pywinauto?.available || pyInfo.modules.uiautomation?.available),
        pywinauto: pyInfo.modules.pywinauto || { available: false, detail: 'Python ausente' },
        uiautomation: pyInfo.modules.uiautomation || { available: false, detail: 'Python ausente' },
      },
      tesseract_ocr: {
        optional: true,
        available: tesseract.available,
        detail: tesseract.output,
      },
      ollama_moondream: {
        optional: true,
        experimentalOnDemand: true,
        ollamaAvailable: ollama.available,
        moondreamInstalled: ollama.moondreamInstalled,
        detail: ollama.detail,
        models: ollama.models,
      },
      cloud_apis: {
        gemini: geminiKey,
        openrouter: openrouterKey,
      },
    },
    note: isWindows
      ? 'Executado em Windows real.'
      : 'Executado em ambiente NÃO-Windows (Linux). Testes nativos de UI Automation/Windows não são validados aqui.',
  };

  console.log('=== DIAGNÓSTICO DE VISÃO HÍBRIDA DO JARVIS ===');
  console.log(`Data: ${startedAt}`);
  console.log(`SO: ${os.type()} ${os.release()} (${os.arch()}) | Windows real: ${isWindows ? 'SIM' : 'NÃO'}`);
  console.log(`Node: ${process.version} | Python: ${pyInfo.python.detail}`);
  console.log(`CPUs: ${report.environment.cpuCores} | RAM livre: ${report.environment.ramFreeMb}/${report.environment.ramTotalMb} MB`);
  console.log('----------------------------------------------');
  console.log(`[1] agent-desktop (UIA)   : ${agentDesktop.available ? 'DISPONÍVEL' : 'AUSENTE'} — ${agentDesktop.output}`);
  console.log(`[2] Playwright (Web DOM)  : ${report.layers.playwright.available ? 'DISPONÍVEL' : 'AUSENTE'} — ${report.layers.playwright.detail}`);
  console.log(`[3] pywinauto             : ${report.layers.pywinauto_uiautomation.pywinauto.available ? 'DISPONÍVEL' : 'AUSENTE'} — ${report.layers.pywinauto_uiautomation.pywinauto.detail}`);
  console.log(`[3] uiautomation          : ${report.layers.pywinauto_uiautomation.uiautomation.available ? 'DISPONÍVEL' : 'AUSENTE'} — ${report.layers.pywinauto_uiautomation.uiautomation.detail}`);
  console.log(`[4] Tesseract OCR         : ${tesseract.available ? 'DISPONÍVEL' : 'AUSENTE'} — ${tesseract.output}`);
  console.log(`[5] Ollama / Moondream    : ${ollama.available ? (ollama.moondreamInstalled ? 'DISPONÍVEL (moondream instalado)' : 'Ollama online (moondream ausente)') : 'AUSENTE'} — ${ollama.detail}`);
  console.log(`[6] API Gemini            : ${geminiKey.available ? 'CONFIGURADA' : 'AUSENTE'} — ${geminiKey.detail}`);
  console.log(`[6] API OpenRouter        : ${openrouterKey.available ? 'CONFIGURADA' : 'AUSENTE'} — ${openrouterKey.detail}`);
  console.log('----------------------------------------------');
  console.log(report.note);

  const outPath = path.join(ROOT_DIR, 'diagnostico_visao_hibrida.json');
  fs.writeFileSync(outPath, JSON.stringify(report, null, 2), 'utf8');
  console.log(`Relatório salvo em: ${outPath}`);
}

main().catch((err) => {
  console.error('Erro no diagnóstico:', err);
  process.exit(1);
});
