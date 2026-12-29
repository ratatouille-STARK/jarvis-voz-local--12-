import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import express, { type Request, type Response, type NextFunction } from 'express';
import {
  AgentState,
  AutonomyManager,
  MemoryStore,
  PermissionsManager,
  SelfManager,
  SessionAuthManager,
  ToolLabStore,
  detectEmergencyStop,
  detectGuardrailTrigger,
} from './server/state.ts';
import {
  analyzeVisionImage,
  buildBrainsSnapshot,
  generateChatReply,
  runBrainsHealthProbe,
} from './server/ai.ts';
import {
  HybridVisionEngine,
  parseAgentDesktopEnvelope,
  type PerceptionLayerId,
  type PerceptionContext,
  type ResolutionRequest,
} from './server/hybrid-vision.ts';

const ROOT_DIR = path.dirname(fileURLToPath(import.meta.url));
const ENV_PATH = path.join(ROOT_DIR, '.env');

if (fs.existsSync(ENV_PATH)) {
  const lines = fs.readFileSync(ENV_PATH, 'utf8').split(/\r?\n/);
  for (const raw of lines) {
    const line = raw.replace(/^\uFEFF/, '').trim();
    if (!line || line.startsWith('#') || !line.includes('=')) continue;
    const eq = line.indexOf('=');
    const key = line.slice(0, eq).replace(/^export\s+/i, '').trim();
    const val = line.slice(eq + 1).trim().replace(/^["']|["']$/g, '');
    if (key && !(key in process.env)) {
      process.env[key] = val;
    }
  }
}

const PORT = Number(process.env.PORT || 3000);
const INDEX_HTML_PATH = path.join(ROOT_DIR, 'public', 'index.html');
const RAW_INDEX_HTML = fs.readFileSync(INDEX_HTML_PATH, 'utf8');

const sessionAuth = new SessionAuthManager();
const permissions = new PermissionsManager();
const memory = new MemoryStore();
const toolLab = new ToolLabStore();
const autonomy = new AutonomyManager();
const state = new AgentState(permissions, memory, toolLab, autonomy);
const selfMgr = new SelfManager(state);
const hybridVision = new HybridVisionEngine();

// Initial startup checkup message mirroring the original desktop agent
const initialEngines = state.buildEngines();
const readyNames = initialEngines.filter((e) => e.status === 'connected').map((e) => e.name);
const missingItems = initialEngines
  .filter((e) => e.status === 'missing_config' || e.status === 'disconnected')
  .map((e) => ({ name: e.name, message: `${e.name}: ${e.detail}` }));
state.addMessage(
  'assistant',
  `Jarvis pronto (modo Web / AI Studio).\nFuncionando: ${readyNames.join(', ') || 'nenhum motor externo ainda'}.\nRecursos nativos do Windows (pyautogui, Tesseract OCR, Chrome local, bandeja e microfone do SO) não estão disponíveis neste ambiente cloud.`,
  'checkup',
  {
    checkupData: {
      title: 'Checkup de inicialização',
      readyItems: readyNames,
      standbyItems: [],
      missingItems,
    },
  }
);

const app = express();
app.disable('x-powered-by');
app.use(express.json({ limit: '10mb' }));

// Security headers compatible with iframe preview environments
app.use((_req: Request, res: Response, next: NextFunction) => {
  res.setHeader('X-Content-Type-Options', 'nosniff');
  res.setHeader('Referrer-Policy', 'no-referrer');
  res.setHeader('Cache-Control', 'no-store');
  next();
});

function requireApiToken(req: Request, res: Response, next: NextFunction) {
  const tokenHeader = req.get('X-Jarvis-Token');
  const authHeader = req.get('Authorization');
  if (!sessionAuth.verifyToken(tokenHeader, authHeader)) {
    res.status(401).json({ ok: false, error: 'Token de sessão ausente ou inválido.' });
    return;
  }
  next();
}

function sendHtml(_req: Request, res: Response) {
  const html = sessionAuth.injectHtmlToken(RAW_INDEX_HTML);
  res.status(200).type('html').send(html);
}

app.get('/', sendHtml);
app.get('/index.html', sendHtml);
app.get('/favicon.ico', (_req: Request, res: Response) => {
  res.status(204).end();
});
app.use(express.static(path.join(ROOT_DIR, 'public'), { index: false }));

app.get('/api/health', (_req: Request, res: Response) => {
  res.json({ ok: true, status: state.status });
});

const DOWNLOAD_ALLOWLIST: Record<string, string> = {
  'jarvis-python-original-visao-hibrida.zip': 'jarvis-python-original-visao-hibrida.zip',
  'jarvis-python-original-visao-hibrida.zip.sha256': 'jarvis-python-original-visao-hibrida.zip.sha256',
  'RELATORIO_VISION_ROUTER.md': 'RELATORIO_VISION_ROUTER.md',
  'RELATORIO_RESTAURACAO_E_VISAO_HIBRIDA.md': 'RELATORIO_RESTAURACAO_E_VISAO_HIBRIDA.md',
  'diagnostico_visao_hibrida_python.json': 'diagnostico_visao_hibrida_python.json',
  'jarvis-visao-hibrida-atualizado.zip': 'jarvis-visao-hibrida-atualizado.zip',
  'jarvis-visao-hibrida-atualizado.zip.sha256': 'jarvis-visao-hibrida-atualizado.zip.sha256',
  'RELATORIO_VALIDACAO.md': 'RELATORIO_VALIDACAO.md',
  'INSTALACAO_WINDOWS_10.md': 'INSTALACAO_WINDOWS_10.md',
  'diagnostico_visao_hibrida.json': 'diagnostico_visao_hibrida.json',
};

app.get('/download/:file', (req: Request, res: Response) => {
  const key = String(req.params.file || '');
  const filename = DOWNLOAD_ALLOWLIST[key];
  if (!filename) {
    res.status(404).json({ ok: false, error: 'Arquivo não encontrado.' });
    return;
  }
  const fullPath = path.join(ROOT_DIR, filename);
  if (!fs.existsSync(fullPath)) {
    res.status(404).json({ ok: false, error: 'Arquivo indisponível no servidor.' });
    return;
  }
  res.download(fullPath, filename, (err) => {
    if (err && !res.headersSent) {
      res.status(500).json({ ok: false, error: 'Falha ao enviar arquivo.' });
    }
  });
});

// Protect all other /api/* endpoints with the ephemeral session token
app.use('/api', requireApiToken);

app.get('/api/state', (req: Request, res: Response) => {
  const sinceRaw = Number(req.query.since ?? 0);
  const since = Number.isFinite(sinceRaw) ? sinceRaw : 0;
  res.json(state.snapshot(since));
});

app.get('/api/self-manage/status', (_req: Request, res: Response) => {
  res.json(selfMgr.statusSnapshot());
});

app.get('/api/brains', (_req: Request, res: Response) => {
  res.json(buildBrainsSnapshot(selfMgr));
});

app.get('/api/diagnostics', (_req: Request, res: Response) => {
  const bs = buildBrainsSnapshot(selfMgr);
  const lines = [
    'DIAGNÓSTICO DOS CÉREBROS E MOTORES (MODO WEB)',
    `• Provedores ativos: ${bs.activeProvidersCount}/${bs.totalProvidersCount}`,
    `• Runtime: Node.js ${process.version}`,
    `• Memórias em sessão: ${memory.count()}`,
    `• Permissões ativas: ${permissions.snapshot().enabledCount}/${permissions.snapshot().totalCount}`,
  ];
  res.json({ ok: true, report: lines.join('\n') });
});

app.get('/api/permissions', (_req: Request, res: Response) => {
  res.json(permissions.snapshot());
});

app.get('/api/security/status', (_req: Request, res: Response) => {
  res.json({ ok: true, security: sessionAuth.statusSnapshot(), coreLoaded: true });
});

app.get('/api/sandbox/status', (_req: Request, res: Response) => {
  res.json({
    ok: true,
    primaryBackend: 'node_vm_sandbox',
    docker: { available: false, detail: 'Execução via VM isolada em memória (Python/Docker indisponíveis no cloud).' },
    defaultLimits: { memoryMb: 256, cpuSeconds: 1, maxProcesses: 1 },
  });
});

app.get('/api/memory/stats', (_req: Request, res: Response) => {
  res.json({ ok: true, ...memory.stats(autonomy.count()) });
});

app.get('/api/memory/search', (req: Request, res: Response) => {
  const q = String(req.query.q ?? '');
  const k = String(req.query.kind ?? '');
  const limit = Number(req.query.limit ?? 25);
  res.json({ ok: true, items: memory.search(q, k, Number.isFinite(limit) ? limit : 25) });
});

app.get('/api/tool-lab/list', (_req: Request, res: Response) => {
  res.json({ ok: true, tools: toolLab.listTools() });
});

app.get('/api/autonomy/tasks', (_req: Request, res: Response) => {
  res.json({ ok: true, tasks: autonomy.listTasks() });
});

app.post('/api/command', (req: Request, res: Response) => {
  const text = String(req.body?.text ?? '').trim();
  if (!text) {
    res.status(400).json({ error: 'Comando vazio' });
    return;
  }

  state.addMessage('user', text);

  if (detectEmergencyStop(text)) {
    state.cancelPendingConfirmation();
    state.setStatus('Online', 'Parada de emergência acionada.');
    state.addMessage('warning', 'Parada de emergência acionada — ação interrompida.', 'security_alert');
    res.json({ ok: true, stopped: true });
    return;
  }

  const lower = text.toLowerCase();
  if (lower.includes('modo desktop')) {
    state.addMessage('assistant', 'O controle de Desktop Windows não está disponível no ambiente web (cloud). Mantendo o modo Navegador/Web.');
    res.json({ ok: true });
    return;
  }
  if (lower.includes('modo navegador')) {
    state.environment = 'browser';
    state.addMessage('assistant', 'Modo Navegador/Web ativo.');
    res.json({ ok: true });
    return;
  }

  // Respond asynchronously so the UI polling picks up status and final reply smoothly
  res.json({ ok: true });

  void (async () => {
    const guardrail = detectGuardrailTrigger(text);
    if (guardrail) {
      if (!permissions.isEnabled(guardrail.permissionKey)) {
        state.addMessage(
          'warning',
          `Ação bloqueada pela aba Permissões (${guardrail.category} está desativada).`,
          'guardrail'
        );
        return;
      }
      const approved = await state.requestConfirmation(
        guardrail.category,
        guardrail.reason,
        'Comando web',
        text
      );
      if (!approved) {
        state.addMessage('warning', `Ação cancelada pelo usuário (${guardrail.category}).`, 'guardrail');
        return;
      }
    }

    state.setStatus('Falando', 'Processando resposta...');
    try {
      const reply = await generateChatReply(text, state, selfMgr);
      memory.recordExperience();
      state.addMessage('assistant', reply.text);
      state.setStatus('Online', `Respondido por ${reply.model}`);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      state.addMessage('warning', msg);
      state.setStatus('Online', 'Aguardando configuração ou próximo comando');
    }
  })();
});

app.post('/api/emergency-stop', (_req: Request, res: Response) => {
  state.cancelPendingConfirmation();
  state.setStatus('Online', 'Parada de emergência acionada.');
  state.addMessage('warning', 'Parada de emergência acionada — ação interrompida.', 'security_alert');
  res.json({ ok: true, stopped: true });
});

app.post('/api/tools/approve', (req: Request, res: Response) => {
  const pid = String(req.body?.proposalId ?? '').trim();
  const chosenTool = String(req.body?.tool ?? '').trim();
  const prop = state.getToolProposal(pid);
  if (!prop || !chosenTool) {
    res.status(404).json({ ok: false, error: 'Proposta não encontrada.' });
    return;
  }
  if (prop.status !== 'pending') {
    res.status(409).json({ ok: false, error: 'Essa proposta já foi decidida.' });
    return;
  }
  state.resolveToolProposal(pid, 'approved');
  state.addMessage('assistant', `Troca aprovada: '${chosenTool}'.`);
  res.json({ ok: true, tool: chosenTool });
});

app.post('/api/tools/keep', (req: Request, res: Response) => {
  const pid = String(req.body?.proposalId ?? '').trim();
  state.resolveToolProposal(pid, 'kept');
  res.json({ ok: true });
});

app.post('/api/review/dismiss', (req: Request, res: Response) => {
  const repId = String(req.body?.reportId ?? '').trim();
  if (repId) state.dismissedReviewIds.add(repId);
  res.json({ ok: true });
});

app.post('/api/code/save', (req: Request, res: Response) => {
  const artId = String(req.body?.artifactId ?? '').trim();
  const artifact = state.getCodeArtifact(artId);
  if (!artifact) {
    res.status(404).json({ ok: false, error: 'Código não encontrado na sessão.' });
    return;
  }
  res.json({
    ok: false,
    error: 'Diálogo nativo de pastas do Windows indisponível no navegador cloud.',
  });
});

app.post('/api/confirm', (req: Request, res: Response) => {
  const cid = String(req.body?.id ?? '');
  const approved = Boolean(req.body?.approved);
  const ok = state.resolveConfirmation(cid, approved);
  res.json({ ok });
});

app.post('/api/mic/toggle', (_req: Request, res: Response) => {
  const micEnabled = state.toggleMic();
  res.json({ micEnabled });
});

app.post('/api/hide', (_req: Request, res: Response) => {
  res.json({ ok: true });
});

app.post('/api/shutdown', (_req: Request, res: Response) => {
  res.json({ ok: false, reason: 'Encerramento via bandeja não se aplica ao servidor web.' });
});

app.post('/api/self-manage/:action', (req: Request, res: Response) => {
  const sub = String(req.params.action || '');
  if (sub === 'audit') {
    const out = selfMgr.runAuditOnly();
    res.json({ ok: true, message: 'Auditoria concluída.', ...out });
    return;
  }
  if (sub === 'run') {
    const out = selfMgr.runFullCycle();
    res.status(out.ok ? 200 : 409).json({
      ...out,
      message: out.ok ? 'Ciclo autônomo concluído.' : String((out as { error?: string }).error || 'Falha no ciclo.'),
    });
    return;
  }
  if (sub === 'backup') {
    const backup = selfMgr.createBackup('manual_ui');
    res.json({ ok: true, backup, message: `Backup ${backup.id} criado em memória.` });
    return;
  }
  if (sub === 'restore') {
    const id = String(req.body?.id ?? '').trim();
    if (!id) {
      res.status(400).json({ ok: false, error: 'Informe o id do backup.' });
      return;
    }
    const out = selfMgr.restoreBackup(id);
    res.status(out.ok ? 200 : 400).json({ ok: out.ok, message: out.message, error: out.ok ? '' : out.message });
    return;
  }
  if (sub === 'test') {
    const tests = selfMgr.runTests() as { approved: number; total: number; partial: number; failed: number };
    res.json({
      ok: true,
      tests,
      message: `Testes: ${tests.approved}/${tests.total} aprovados (${tests.partial} parciais, ${tests.failed} falhas).`,
    });
    return;
  }
  if (sub === 'benchmark') {
    const benchmark = selfMgr.runBenchmark();
    res.json({ ok: true, benchmark, message: 'Benchmark cold vs warm concluído.' });
    return;
  }
  if (sub === 'reconcile') {
    res.json({ ok: true, reconciled: [], message: 'Nenhuma operação incerta pendente nesta sessão.' });
    return;
  }
  if (sub === 'weekly') {
    selfMgr.weeklyMaintEnabled = Boolean(req.body?.enabled ?? true);
    res.json({
      ok: true,
      weeklyMaintEnabled: selfMgr.weeklyMaintEnabled,
      message: `Manutenção semanal ${selfMgr.weeklyMaintEnabled ? 'ativada' : 'desativada'}.`,
    });
    return;
  }
  if (sub === 'open-env') {
    res.json({
      ok: true,
      message: 'No ambiente web, configure GEMINI_API_KEY e OPENROUTER_API_KEY nas variáveis de ambiente do servidor.',
    });
    return;
  }
  if (sub === 'open-folder') {
    res.json({ ok: true, message: 'Explorador de arquivos local indisponível no ambiente cloud.' });
    return;
  }
  res.status(404).json({ ok: false, error: 'Ação desconhecida.' });
});

app.post('/api/brains/test', async (_req: Request, res: Response) => {
  const probe = await runBrainsHealthProbe(selfMgr);
  const okCnt = probe.checks.filter((c) => c.ok).length;
  res.json({
    ok: true,
    checks: probe.checks,
    brains: probe.brains,
    message: `Teste concluído: ${okCnt}/${probe.checks.length} provedor(es) responderam com sucesso.`,
  });
});

app.post('/api/vision/analyze', async (req: Request, res: Response) => {
  const imageBase64 = String(req.body?.imageBase64 ?? '');
  const mimeType = String(req.body?.mimeType ?? 'image/png');
  const prompt = String(req.body?.prompt ?? 'Descreva o que aparece nesta imagem de forma clara e objetiva.').trim();
  const result = await analyzeVisionImage(imageBase64, mimeType, prompt, selfMgr);
  res.status(result.ok ? 200 : 502).json(result);
});

app.post('/api/permissions/set', (req: Request, res: Response) => {
  const key = String(req.body?.key ?? '').trim();
  const enabled = Boolean(req.body?.enabled ?? true);
  const out = permissions.setPermission(key, enabled);
  res.status(out.ok ? 200 : 400).json(out);
});

app.post('/api/permissions/reset', (_req: Request, res: Response) => {
  res.json(permissions.resetDefaults());
});

app.post('/api/memory/add', (req: Request, res: Response) => {
  const content = String(req.body?.content ?? '');
  const kind = String(req.body?.kind ?? 'preferencia');
  const tags = Array.isArray(req.body?.tags) ? req.body.tags.map(String) : [];
  const pinned = Boolean(req.body?.pinned ?? false);
  const out = memory.addMemory(content, kind, tags, 'ui_manual', pinned);
  res.status(out.ok ? 200 : 400).json(out);
});

app.post('/api/memory/pin', (req: Request, res: Response) => {
  const id = Number(req.body?.id);
  if (!Number.isFinite(id)) {
    res.status(400).json({ ok: false, error: 'ID inválido' });
    return;
  }
  const ok = memory.setPinned(id, Boolean(req.body?.pinned ?? true));
  res.status(ok ? 200 : 404).json({ ok });
});

app.post('/api/memory/delete', (req: Request, res: Response) => {
  const id = Number(req.body?.id);
  if (!Number.isFinite(id)) {
    res.status(400).json({ ok: false, error: 'ID inválido' });
    return;
  }
  const ok = memory.deleteMemory(id);
  res.status(ok ? 200 : 404).json({ ok });
});

app.post('/api/tool-lab/propose', (req: Request, res: Response) => {
  const out = toolLab.proposeTool(
    String(req.body?.name ?? ''),
    String(req.body?.description ?? ''),
    String(req.body?.code ?? ''),
    String(req.body?.testCode ?? ''),
    'usuario_ui'
  );
  res.status(out.ok ? 200 : 400).json(out);
});

app.post('/api/tool-lab/:action', (req: Request, res: Response) => {
  const action = String(req.params.action || '');
  const id = String(req.body?.id ?? '').trim();
  if (!id) {
    res.status(400).json({ ok: false, error: 'Informe o id da ferramenta.' });
    return;
  }
  if (action === 'test') {
    const out = toolLab.testTool(id);
    res.status(out.ok ? 200 : 400).json(out);
    return;
  }
  if (action === 'approve') {
    const out = toolLab.approveTool(id);
    res.status(out.ok ? 200 : 400).json(out);
    return;
  }
  if (action === 'reject') {
    const out = toolLab.rejectTool(id, String(req.body?.reason ?? ''));
    res.status(out.ok ? 200 : 400).json(out);
    return;
  }
  if (action === 'revert') {
    const out = toolLab.revertTool(id);
    res.status(out.ok ? 200 : 400).json(out);
    return;
  }
  res.status(404).json({ ok: false, error: 'Ação desconhecida.' });
});

app.post('/api/autonomy/create', (req: Request, res: Response) => {
  const goal = String(req.body?.goal ?? '').trim();
  if (!goal) {
    res.status(400).json({ ok: false, error: 'Objetivo vazio.' });
    return;
  }
  const steps = Array.isArray(req.body?.steps) ? req.body.steps.map(String) : undefined;
  const task = autonomy.createTask(goal, steps);
  res.json({ ok: true, task });
});

app.post('/api/autonomy/pause', (req: Request, res: Response) => {
  const cp = autonomy.pauseTask(String(req.body?.taskId ?? ''));
  res.status(cp ? 200 : 404).json({ ok: Boolean(cp), task: cp });
});

app.post('/api/autonomy/resume', (req: Request, res: Response) => {
  const taskId = String(req.body?.taskId ?? '').trim();
  const cp = autonomy.getTask(taskId);
  if (!cp) {
    res.status(404).json({ ok: false, error: 'Tarefa não encontrada.' });
    return;
  }
  const step = cp.steps[cp.currentStep];
  if (step) {
    state.addMessage('assistant', `Etapa retomada: ${step.title}`);
  }
  res.json({ ok: true, task: cp });
});

// --- Hybrid Vision & agent-desktop UIA layer routes ---
app.get('/api/hybrid-vision/status', (_req: Request, res: Response) => {
  res.json(hybridVision.statusSnapshot());
});

app.get('/api/hybrid-vision/fixture/:id', (req: Request, res: Response) => {
  const id = String(req.params.id || '');
  const fixtures = hybridVision.getScenarioFixtures();
  const fx = fixtures[id];
  if (!fx) {
    res.status(404).json({ ok: false, error: 'Cenário de exemplo não encontrado.' });
    return;
  }
  res.json({ ok: true, fixture: fx });
});

app.post('/api/hybrid-vision/config', (req: Request, res: Response) => {
  const config = hybridVision.updateConfig(req.body || {});
  res.json({ ok: true, config, status: hybridVision.statusSnapshot() });
});

app.post('/api/hybrid-vision/probe', (_req: Request, res: Response) => {
  const probe = hybridVision.probeEnvironment();
  res.json({ ok: true, probe, status: hybridVision.statusSnapshot() });
});

app.post('/api/hybrid-vision/resolve', (req: Request, res: Response) => {
  const body = req.body || {};
  const targetName = String(body.targetName ?? '').trim();
  if (!targetName) {
    res.status(400).json({ ok: false, error: 'Informe o nome semântico do alvo (targetName).' });
    return;
  }
  const context: PerceptionContext = body.context === 'web' ? 'web' : 'desktop';
  let snapshotEnvelope = undefined;
  if (body.snapshotJson !== undefined && body.snapshotJson !== null && String(body.snapshotJson).trim() !== '') {
    const parsed = parseAgentDesktopEnvelope(body.snapshotJson);
    if (parsed.ok === false) {
      res.status(400).json({ ok: false, error: parsed.error });
      return;
    }
    snapshotEnvelope = parsed.envelope;
  }
  const validActions = new Set(['click', 'type', 'set-value', 'toggle', 'close', 'focus', 'press']);
  const action = (validActions.has(String(body.action)) ? String(body.action) : 'click') as ResolutionRequest['action'];
  const simulateLayerFailure = Array.isArray(body.simulateLayerFailure)
    ? body.simulateLayerFailure.map(String) as PerceptionLayerId[]
    : undefined;

  const result = hybridVision.resolveAction({
    context,
    app: String(body.app ?? (context === 'web' ? 'Google Chrome' : 'Notepad')).trim(),
    windowTitle: body.windowTitle ? String(body.windowTitle) : undefined,
    targetName,
    targetRole: body.targetRole ? String(body.targetRole) : undefined,
    action,
    actionValue: body.actionValue !== undefined ? String(body.actionValue) : undefined,
    snapshotEnvelope,
    simulateStaleRefOnce: Boolean(body.simulateStaleRefOnce),
    simulateLayerFailure,
    verifyState: body.verifyState && typeof body.verifyState === 'object' ? body.verifyState : undefined,
    allowCloudFallback: body.allowCloudFallback !== false,
  });
  res.json({ ok: true, result, status: hybridVision.statusSnapshot() });
});

app.post('/api/hybrid-vision/test-suite', (_req: Request, res: Response) => {
  const report = hybridVision.runScenarioSuite();
  res.json({ ok: true, report, status: hybridVision.statusSnapshot() });
});

app.post('/api/hybrid-vision/cache/clear', (_req: Request, res: Response) => {
  const cleared = hybridVision.clearCache();
  res.json({ ok: true, cleared, status: hybridVision.statusSnapshot() });
});

app.post('/api/hybrid-vision/backup', (req: Request, res: Response) => {
  const reason = String(req.body?.reason ?? 'manual_ui').slice(0, 80);
  const backup = hybridVision.createBackup(reason);
  res.json({ ok: true, backup: { id: backup.id, reason: backup.reason, sha256: backup.sha256, createdAt: backup.createdAt }, status: hybridVision.statusSnapshot() });
});

app.post('/api/hybrid-vision/rollback', (req: Request, res: Response) => {
  const id = String(req.body?.id ?? '').trim();
  if (!id) {
    res.status(400).json({ ok: false, error: 'Informe o id do backup.' });
    return;
  }
  const out = hybridVision.rollbackBackup(id);
  res.status(out.ok ? 200 : 400).json({ ...out, status: hybridVision.statusSnapshot() });
});

app.post('/api/hybrid-vision/reset', (_req: Request, res: Response) => {
  const config = hybridVision.resetDefaults();
  res.json({ ok: true, config, status: hybridVision.statusSnapshot() });
});

app.use((err: Error, _req: Request, res: Response, _next: NextFunction) => {
  console.error('[Jarvis Server Error]', err.message);
  res.status(500).json({ ok: false, error: 'Erro interno no servidor.' });
});

const httpServer = app.listen(PORT, () => {
  console.log(`Jarvis web server running at http://localhost:${PORT} (listening on all interfaces, IPv4/IPv6)`);
});

httpServer.on('error', (err: NodeJS.ErrnoException) => {
  console.error('[Jarvis Server Listen Error]', err.message);
  process.exit(1);
});

const shutdown = (signal: string) => {
  console.log(`Received ${signal}, shutting down Jarvis server...`);
  httpServer.close(() => process.exit(0));
  setTimeout(() => process.exit(0), 2000).unref();
};
process.on('SIGTERM', () => shutdown('SIGTERM'));
process.on('SIGINT', () => shutdown('SIGINT'));
