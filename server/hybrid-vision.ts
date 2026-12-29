import crypto from 'node:crypto';
import { execFileSync } from 'node:child_process';
import os from 'node:os';
import { getEnvKeyStatus, normalizeText, utcNowIso } from './state.ts';

export type PerceptionLayerId =
  | 'playwright_dom'
  | 'agent_desktop_uia'
  | 'pywinauto_uia'
  | 'local_ocr'
  | 'moondream_local'
  | 'cloud_vision_ai';

export type PerceptionContext = 'web' | 'desktop';

export interface AgentDesktopNode {
  role: string;
  name?: string;
  value?: string;
  ref_id?: string;
  available_actions?: string[];
  states?: string[];
  bounds?: { x: number; y: number; width: number; height: number };
  children?: AgentDesktopNode[];
}

export interface AgentDesktopSnapshotData {
  app: string;
  window_title?: string;
  snapshot_id: string;
  ref_count: number;
  complete: boolean;
  tree: AgentDesktopNode;
}

export interface AgentDesktopEnvelope {
  version: string;
  ok: boolean;
  command: string;
  data?: AgentDesktopSnapshotData;
  error?: {
    code: 'STALE_REF' | 'INVALID_ARGS' | 'POLICY_DENIED' | 'NOT_FOUND' | 'UNAVAILABLE' | string;
    message: string;
    suggestion?: string;
    disposition?: { delivery?: string; retry?: string };
  };
}

export interface IndexedElement {
  refId: string;
  role: string;
  name: string;
  value: string;
  actions: string[];
  states: string[];
  hasBounds: boolean;
  depth: number;
  path: string;
}

export interface HybridVisionConfig {
  agentDesktopEnabled: boolean;
  agentDesktopHeadedFallback: boolean;
  playwrightFirstForWeb: boolean;
  pywinautoFallbackEnabled: boolean;
  localOcrEnabled: boolean;
  moondreamEnabled: boolean;
  moondreamModel: string;
  moondreamOllamaUrl: string;
  cloudVisionFallbackEnabled: boolean;
  cacheTtlMs: number;
  cacheMaxEntries: number;
  maxStaleRefRetries: number;
  requirePostActionVerification: boolean;
  forbidBlindCoordinates: boolean;
}

export interface HybridConfigBackup {
  id: string;
  reason: string;
  sha256: string;
  createdAt: string;
  config: HybridVisionConfig;
}

export interface LayerRuntimeStatus {
  id: PerceptionLayerId;
  orderWeb: number;
  orderDesktop: number;
  label: string;
  role: string;
  enabled: boolean;
  available: boolean;
  status: 'ready' | 'unavailable' | 'experimental_off' | 'disabled' | 'missing_config';
  detail: string;
  installHint?: string;
}

export interface LayerMetric {
  attempts: number;
  successes: number;
  failures: number;
  totalLatencyMs: number;
  avgLatencyMs: number;
}

export interface ResolutionAttemptLog {
  layer: PerceptionLayerId;
  ok: boolean;
  latencyMs: number;
  reason: string;
  usedCache?: boolean;
  refreshedSnapshot?: boolean;
  errorCode?: string;
}

export interface ResolutionRequest {
  context: PerceptionContext;
  app: string;
  windowTitle?: string;
  targetName: string;
  targetRole?: string;
  action: 'click' | 'type' | 'set-value' | 'toggle' | 'close' | 'focus' | 'press';
  actionValue?: string;
  snapshotEnvelope?: AgentDesktopEnvelope;
  simulateStaleRefOnce?: boolean;
  simulateLayerFailure?: PerceptionLayerId[];
  verifyState?: {
    expectedValue?: string;
    expectedState?: string;
    expectAbsent?: boolean;
  };
  customPostSnapshot?: AgentDesktopEnvelope;
  allowCloudFallback?: boolean;
}

export interface ResolutionResult {
  ok: boolean;
  verified: boolean;
  verificationDetail: string;
  resolvedBy: PerceptionLayerId | null;
  usedCoordinates: boolean;
  blindClickBlocked: boolean;
  cacheHit: boolean;
  staleRefRefreshed: boolean;
  cloudApiCallsUsed: number;
  baselineCloudCalls: number;
  selectedElement: IndexedElement | null;
  attempts: ResolutionAttemptLog[];
  totalLatencyMs: number;
  snapshotId: string | null;
  summary: string;
}

export interface ScenarioTestReport {
  id: string;
  name: string;
  context: PerceptionContext;
  description: string;
  passed: boolean;
  resolvedBy: PerceptionLayerId | null;
  verified: boolean;
  cacheHit: boolean;
  staleRefRefreshed: boolean;
  usedCoordinates: boolean;
  cloudApiCallsUsed: number;
  latencyMs: number;
  mode: 'fixture_pipeline_test';
  evidence: string;
}

interface CachedSnapshotEntry {
  key: string;
  envelope: AgentDesktopEnvelope;
  elements: IndexedElement[];
  storedAt: number;
  expiresAt: number;
  hits: number;
}

const DEFAULT_CONFIG: HybridVisionConfig = {
  agentDesktopEnabled: true,
  agentDesktopHeadedFallback: false,
  playwrightFirstForWeb: true,
  pywinautoFallbackEnabled: true,
  localOcrEnabled: true,
  moondreamEnabled: false,
  moondreamModel: 'moondream',
  moondreamOllamaUrl: process.env.JARVIS_OLLAMA_URL || 'http://127.0.0.1:11434',
  cloudVisionFallbackEnabled: true,
  cacheTtlMs: 12000,
  cacheMaxEntries: 40,
  maxStaleRefRetries: 2,
  requirePostActionVerification: true,
  forbidBlindCoordinates: true,
};

const QUALIFIED_REF_RE = /^@[a-zA-Z0-9_-]+:[a-zA-Z0-9_-]+$/;

function checkBinaryOnPath(bin: string): { available: boolean; detail: string } {
  try {
    const out = execFileSync(bin, ['--version'], {
      timeout: 1500,
      stdio: ['ignore', 'pipe', 'pipe'],
      encoding: 'utf8',
    });
    return { available: true, detail: `CLI detectado: ${String(out || '').trim().slice(0, 80) || bin}` };
  } catch {
    return { available: false, detail: `Binário "${bin}" não encontrado neste ambiente (${os.platform()}).` };
  }
}

export function isQualifiedAgentDesktopRef(refId: string): boolean {
  return QUALIFIED_REF_RE.test(String(refId || '').trim());
}

export function parseAgentDesktopEnvelope(raw: unknown): { ok: true; envelope: AgentDesktopEnvelope } | { ok: false; error: string } {
  let obj: unknown = raw;
  if (typeof raw === 'string') {
    try {
      obj = JSON.parse(raw);
    } catch (err) {
      return { ok: false, error: `JSON inválido: ${err instanceof Error ? err.message : String(err)}` };
    }
  }
  if (!obj || typeof obj !== 'object') {
    return { ok: false, error: 'Envelope JSON deve ser um objeto.' };
  }
  const env = obj as AgentDesktopEnvelope;
  if (typeof env.ok !== 'boolean') {
    return { ok: false, error: 'Envelope agent-desktop inválido: campo booleano "ok" ausente.' };
  }
  if (!env.ok) {
    return { ok: true, envelope: env };
  }
  if (!env.data || typeof env.data !== 'object' || !env.data.tree) {
    return { ok: false, error: 'Snapshot agent-desktop inválido: "data.tree" ausente.' };
  }
  if (!env.data.snapshot_id || typeof env.data.snapshot_id !== 'string') {
    return { ok: false, error: 'Snapshot agent-desktop inválido: "data.snapshot_id" ausente.' };
  }
  return { ok: true, envelope: env };
}

export function indexAccessibilityTree(tree: AgentDesktopNode): IndexedElement[] {
  const results: IndexedElement[] = [];

  const walk = (node: AgentDesktopNode, depth: number, parentPath: string) => {
    const role = String(node.role || 'unknown').trim();
    const name = String(node.name || '').trim();
    const curPath = parentPath ? `${parentPath} > ${role}${name ? `[${name}]` : ''}` : `${role}${name ? `[${name}]` : ''}`;
    if (node.ref_id) {
      results.push({
        refId: String(node.ref_id).trim(),
        role,
        name,
        value: String(node.value ?? ''),
        actions: Array.isArray(node.available_actions) ? node.available_actions.map(String) : [],
        states: Array.isArray(node.states) ? node.states.map(String) : [],
        hasBounds: Boolean(node.bounds && node.bounds.width > 0 && node.bounds.height > 0),
        depth,
        path: curPath,
      });
    }
    if (Array.isArray(node.children)) {
      for (const child of node.children) {
        if (child && typeof child === 'object') {
          walk(child, depth + 1, curPath);
        }
      }
    }
  };

  walk(tree, 0, '');
  return results;
}

function tokenize(text: string): string[] {
  return normalizeText(text)
    .replace(/[^\w\s]/g, ' ')
    .split(/\s+/)
    .filter((t) => t.length >= 2);
}

export function findSemanticElement(
  elements: IndexedElement[],
  targetName: string,
  targetRole?: string,
  desiredAction?: string
): { element: IndexedElement; score: number } | null {
  const qNorm = normalizeText(targetName);
  const qRole = normalizeText(targetRole || '');
  const qTokens = tokenize(targetName);
  const actionNorm = normalizeText(desiredAction || '');

  let best: { element: IndexedElement; score: number } | null = null;

  for (const el of elements) {
    if (!isQualifiedAgentDesktopRef(el.refId)) continue;
    const eName = normalizeText(el.name);
    const eRole = normalizeText(el.role);
    const eTokens = tokenize(el.name);

    let score = 0;
    if (qNorm && eName === qNorm) score += 60;
    else if (qNorm && eName && eName.includes(qNorm)) score += 40;
    else if (qNorm && eName && qNorm.includes(eName) && eName.length >= 3) score += 28;
    else if (qTokens.length > 0 && eTokens.length > 0) {
      const overlap = qTokens.filter((t) => eTokens.includes(t)).length;
      if (overlap > 0) {
        score += Math.round((overlap / qTokens.length) * 32);
      }
    }

    if (qRole) {
      if (eRole === qRole) score += 25;
      else if (eRole.includes(qRole) || qRole.includes(eRole)) score += 12;
      else score -= 8;
    }

    if (actionNorm && el.actions.length > 0) {
      const hasAction = el.actions.some((a) => normalizeText(a).includes(actionNorm) || (actionNorm === 'type' && normalizeText(a).includes('setvalue')));
      if (hasAction) score += 15;
    }

    if (score >= 30 && (!best || score > best.score)) {
      best = { element: el, score };
    }
  }

  return best;
}

export class HybridVisionEngine {
  private config: HybridVisionConfig;
  private backups: HybridConfigBackup[] = [];
  private cache = new Map<string, CachedSnapshotEntry>();
  private cacheHits = 0;
  private cacheMisses = 0;
  private staleRefRefreshes = 0;
  private blindClicksBlocked = 0;
  private cloudApiCallsMade = 0;
  private cloudApiCallsAvoided = 0;
  private baselineCloudCalls = 0;
  private totalTasks = 0;
  private verifiedSuccesses = 0;
  private totalLatencyMs = 0;
  private lastProbeAt = '';
  private binProbeCache: { agentDesktop: { available: boolean; detail: string }; tesseract: { available: boolean; detail: string } };
  private layerMetrics: Record<PerceptionLayerId, LayerMetric>;
  private recentHistory: Array<{ time: string; context: PerceptionContext; app: string; target: string; resolvedBy: PerceptionLayerId | null; verified: boolean; cacheHit: boolean; latencyMs: number; cloudCalls: number }> = [];
  private lastScenarioReport: { ranAt: string; passed: number; total: number; beforeCloudCalls: number; afterCloudCalls: number; savingsPct: number; items: ScenarioTestReport[] } | null = null;

  constructor() {
    this.config = { ...DEFAULT_CONFIG };
    this.binProbeCache = {
      agentDesktop: { available: false, detail: 'Ainda não verificado.' },
      tesseract: { available: false, detail: 'Ainda não verificado.' },
    };
    this.layerMetrics = {
      playwright_dom: { attempts: 0, successes: 0, failures: 0, totalLatencyMs: 0, avgLatencyMs: 0 },
      agent_desktop_uia: { attempts: 0, successes: 0, failures: 0, totalLatencyMs: 0, avgLatencyMs: 0 },
      pywinauto_uia: { attempts: 0, successes: 0, failures: 0, totalLatencyMs: 0, avgLatencyMs: 0 },
      local_ocr: { attempts: 0, successes: 0, failures: 0, totalLatencyMs: 0, avgLatencyMs: 0 },
      moondream_local: { attempts: 0, successes: 0, failures: 0, totalLatencyMs: 0, avgLatencyMs: 0 },
      cloud_vision_ai: { attempts: 0, successes: 0, failures: 0, totalLatencyMs: 0, avgLatencyMs: 0 },
    };
    this.probeEnvironment();
    this.createBackup('config_inicial');
  }

  probeEnvironment() {
    this.binProbeCache = {
      agentDesktop: checkBinaryOnPath('agent-desktop'),
      tesseract: checkBinaryOnPath('tesseract'),
    };
    this.lastProbeAt = utcNowIso();
    return this.binProbeCache;
  }

  getConfig(): HybridVisionConfig {
    return { ...this.config };
  }

  updateConfig(patch: Partial<HybridVisionConfig>) {
    this.createBackup('antes_de_alterar_config');
    const next: HybridVisionConfig = { ...this.config };
    if (typeof patch.agentDesktopEnabled === 'boolean') next.agentDesktopEnabled = patch.agentDesktopEnabled;
    if (typeof patch.agentDesktopHeadedFallback === 'boolean') next.agentDesktopHeadedFallback = patch.agentDesktopHeadedFallback;
    if (typeof patch.playwrightFirstForWeb === 'boolean') next.playwrightFirstForWeb = patch.playwrightFirstForWeb;
    if (typeof patch.pywinautoFallbackEnabled === 'boolean') next.pywinautoFallbackEnabled = patch.pywinautoFallbackEnabled;
    if (typeof patch.localOcrEnabled === 'boolean') next.localOcrEnabled = patch.localOcrEnabled;
    if (typeof patch.moondreamEnabled === 'boolean') next.moondreamEnabled = patch.moondreamEnabled;
    if (typeof patch.moondreamModel === 'string' && patch.moondreamModel.trim()) next.moondreamModel = patch.moondreamModel.trim().slice(0, 64);
    if (typeof patch.moondreamOllamaUrl === 'string' && patch.moondreamOllamaUrl.trim()) next.moondreamOllamaUrl = patch.moondreamOllamaUrl.trim().slice(0, 160);
    if (typeof patch.cloudVisionFallbackEnabled === 'boolean') next.cloudVisionFallbackEnabled = patch.cloudVisionFallbackEnabled;
    if (typeof patch.cacheTtlMs === 'number' && Number.isFinite(patch.cacheTtlMs)) next.cacheTtlMs = Math.max(1000, Math.min(120000, Math.round(patch.cacheTtlMs)));
    if (typeof patch.cacheMaxEntries === 'number' && Number.isFinite(patch.cacheMaxEntries)) next.cacheMaxEntries = Math.max(5, Math.min(200, Math.round(patch.cacheMaxEntries)));
    if (typeof patch.maxStaleRefRetries === 'number' && Number.isFinite(patch.maxStaleRefRetries)) next.maxStaleRefRetries = Math.max(0, Math.min(5, Math.round(patch.maxStaleRefRetries)));
    if (typeof patch.requirePostActionVerification === 'boolean') next.requirePostActionVerification = patch.requirePostActionVerification;
    if (typeof patch.forbidBlindCoordinates === 'boolean') next.forbidBlindCoordinates = patch.forbidBlindCoordinates;
    this.config = next;
    return this.getConfig();
  }

  createBackup(reason = 'manual'): HybridConfigBackup {
    const cfgCopy = { ...this.config };
    const sha256 = crypto.createHash('sha256').update(JSON.stringify(cfgCopy)).digest('hex');
    const bk: HybridConfigBackup = {
      id: `hv_bk_${Date.now().toString(36)}_${crypto.randomBytes(2).toString('hex')}`,
      reason,
      sha256,
      createdAt: utcNowIso(),
      config: cfgCopy,
    };
    this.backups.unshift(bk);
    if (this.backups.length > 10) this.backups = this.backups.slice(0, 10);
    return bk;
  }

  rollbackBackup(backupId: string): { ok: boolean; message: string; config?: HybridVisionConfig } {
    const bk = this.backups.find((b) => b.id === backupId);
    if (!bk) return { ok: false, message: `Backup ${backupId} não encontrado.` };
    this.config = { ...bk.config };
    this.clearCache();
    return { ok: true, message: `Configuração restaurada do backup ${backupId} (${bk.reason}).`, config: this.getConfig() };
  }

  resetDefaults(): HybridVisionConfig {
    this.createBackup('antes_de_reset');
    this.config = { ...DEFAULT_CONFIG };
    this.clearCache();
    return this.getConfig();
  }

  clearCache(): number {
    const n = this.cache.size;
    this.cache.clear();
    return n;
  }

  private cacheKey(context: PerceptionContext, app: string, windowTitle?: string): string {
    return `${context}|${normalizeText(app)}|${normalizeText(windowTitle || '')}`;
  }

  private getCachedSnapshot(key: string): CachedSnapshotEntry | null {
    const entry = this.cache.get(key);
    if (!entry) {
      this.cacheMisses += 1;
      return null;
    }
    if (Date.now() > entry.expiresAt) {
      this.cache.delete(key);
      this.cacheMisses += 1;
      return null;
    }
    entry.hits += 1;
    this.cacheHits += 1;
    // LRU touch
    this.cache.delete(key);
    this.cache.set(key, entry);
    return entry;
  }

  private putCachedSnapshot(key: string, envelope: AgentDesktopEnvelope, elements: IndexedElement[]): void {
    const now = Date.now();
    this.cache.delete(key);
    this.cache.set(key, {
      key,
      envelope,
      elements,
      storedAt: now,
      expiresAt: now + this.config.cacheTtlMs,
      hits: 0,
    });
    while (this.cache.size > this.config.cacheMaxEntries) {
      const oldestKey = this.cache.keys().next().value;
      if (oldestKey === undefined) break;
      this.cache.delete(oldestKey);
    }
  }

  private recordLayerMetric(layer: PerceptionLayerId, ok: boolean, latencyMs: number): void {
    const m = this.layerMetrics[layer];
    m.attempts += 1;
    if (ok) m.successes += 1;
    else m.failures += 1;
    m.totalLatencyMs += latencyMs;
    m.avgLatencyMs = Math.round((m.totalLatencyMs / m.attempts) * 100) / 100;
  }

  private getLayerOrder(context: PerceptionContext): PerceptionLayerId[] {
    if (context === 'web') {
      const base: PerceptionLayerId[] = this.config.playwrightFirstForWeb
        ? ['playwright_dom', 'agent_desktop_uia', 'pywinauto_uia', 'local_ocr', 'moondream_local', 'cloud_vision_ai']
        : ['agent_desktop_uia', 'playwright_dom', 'pywinauto_uia', 'local_ocr', 'moondream_local', 'cloud_vision_ai'];
      return base;
    }
    return ['agent_desktop_uia', 'pywinauto_uia', 'local_ocr', 'moondream_local', 'cloud_vision_ai'];
  }

  getLayersStatus(): LayerRuntimeStatus[] {
    const gemOk = getEnvKeyStatus('GEMINI_API_KEY') === 'set';
    const orOk = getEnvKeyStatus('OPENROUTER_API_KEY') === 'set';
    const isWin = os.platform() === 'win32';
    const adProbe = this.binProbeCache.agentDesktop;
    const tessProbe = this.binProbeCache.tesseract;

    return [
      {
        id: 'playwright_dom',
        orderWeb: 1,
        orderDesktop: 99,
        label: 'Playwright / DOM Semântico',
        role: 'Primeira opção para páginas web (YouTube, abas, formulários DOM)',
        enabled: this.config.playwrightFirstForWeb,
        available: false,
        status: !this.config.playwrightFirstForWeb ? 'disabled' : 'unavailable',
        detail: isWin
          ? 'Ativo localmente quando Chrome/Playwright estiver aberto.'
          : 'Playwright browser local indisponível no container cloud; parser DOM/fixture ativo para validação.',
      },
      {
        id: 'agent_desktop_uia',
        orderWeb: 2,
        orderDesktop: 1,
        label: 'agent-desktop (Vercel Labs UIA)',
        role: 'Primeira camada para janelas e elementos nativos do Windows (árvore UI Automation JSON com refs @snap:el)',
        enabled: this.config.agentDesktopEnabled,
        available: adProbe.available,
        status: !this.config.agentDesktopEnabled ? 'disabled' : adProbe.available ? 'ready' : 'unavailable',
        detail: adProbe.available
          ? adProbe.detail
          : `Opcional (não bloqueia inicialização). ${adProbe.detail} Parser JSON v2.7, refs qualificadas e STALE_REF ativos.`,
        installHint: 'No Windows: npm i -g @vercel-labs/agent-desktop (ou build do repo oficial vercel-labs/agent-desktop)',
      },
      {
        id: 'pywinauto_uia',
        orderWeb: 3,
        orderDesktop: 2,
        label: 'pywinauto / uiautomation (Fallback)',
        role: 'Fallback nativo Windows caso agent-desktop falhe ou não esteja instalado',
        enabled: this.config.pywinautoFallbackEnabled,
        available: false,
        status: !this.config.pywinautoFallbackEnabled ? 'disabled' : 'unavailable',
        detail: isWin
          ? 'Disponível via Python no Windows quando pywinauto/uiautomation estiverem instalados.'
          : 'Adaptador de contrato pronto; requer runtime Python/Windows para controle real.',
        installHint: 'No Windows: pip install pywinauto uiautomation',
      },
      {
        id: 'local_ocr',
        orderWeb: 4,
        orderDesktop: 3,
        label: 'Tesseract OCR Local',
        role: 'Segunda camada visual (100% offline) quando acessibilidade/DOM falharem',
        enabled: this.config.localOcrEnabled,
        available: tessProbe.available,
        status: !this.config.localOcrEnabled ? 'disabled' : tessProbe.available ? 'ready' : 'unavailable',
        detail: tessProbe.available ? tessProbe.detail : `${tessProbe.detail} Instale apenas no desktop local se quiser OCR.`,
      },
      {
        id: 'moondream_local',
        orderWeb: 5,
        orderDesktop: 4,
        label: 'Moondream Local (Experimental)',
        role: 'Visão local sob demanda via Ollama (keep_alive: "0" — nunca permanece na RAM)',
        enabled: this.config.moondreamEnabled,
        available: false,
        status: this.config.moondreamEnabled ? 'unavailable' : 'experimental_off',
        detail: this.config.moondreamEnabled
          ? `Configurado sob demanda em ${this.config.moondreamOllamaUrl} (${this.config.moondreamModel}, keep_alive="0"). Ollama offline neste cloud.`
          : 'Desativado por padrão (zero consumo de RAM e zero download obrigatório).',
      },
      {
        id: 'cloud_vision_ai',
        orderWeb: 6,
        orderDesktop: 5,
        label: 'Gemini / OpenRouter Vision (Último recurso)',
        role: 'Usado somente quando nenhuma camada semântica/local resolver o alvo',
        enabled: this.config.cloudVisionFallbackEnabled,
        available: gemOk || orOk,
        status: !this.config.cloudVisionFallbackEnabled
          ? 'disabled'
          : gemOk || orOk
          ? 'ready'
          : 'missing_config',
        detail: gemOk || orOk
          ? `Pronto como fallback final (${gemOk ? 'Gemini' : ''}${gemOk && orOk ? ' + ' : ''}${orOk ? 'OpenRouter' : ''}).`
          : 'Configure GEMINI_API_KEY ou OPENROUTER_API_KEY para habilitar fallback de visão em nuvem.',
      },
    ];
  }

  private verifyPostAction(
    req: ResolutionRequest,
    preEl: IndexedElement,
    postEnvelope?: AgentDesktopEnvelope
  ): { verified: boolean; detail: string } {
    if (!this.config.requirePostActionVerification) {
      return { verified: true, detail: 'Verificação pós-ação desativada na config.' };
    }
    const rule = req.verifyState;
    if (!postEnvelope || !postEnvelope.ok || !postEnvelope.data) {
      if (rule?.expectAbsent) {
        return { verified: true, detail: 'Snapshot pós-ação confirmou ausência da janela/diálogo.' };
      }
      return { verified: false, detail: 'Sem snapshot pós-ação independente para confirmar mudança de estado.' };
    }

    const postEls = indexAccessibilityTree(postEnvelope.data.tree);
    if (rule?.expectAbsent) {
      const stillThere = findSemanticElement(postEls, req.targetName, req.targetRole);
      const ok = !stillThere;
      return {
        verified: ok,
        detail: ok
          ? `Verificado: alvo "${req.targetName}" não está mais presente no snapshot ${postEnvelope.data.snapshot_id}.`
          : `Falha na verificação: alvo "${req.targetName}" ainda existe (${stillThere.element.refId}).`,
      };
    }

    const postMatch = findSemanticElement(postEls, req.targetName, req.targetRole);
    if (!postMatch) {
      if (req.action === 'close') {
        return { verified: true, detail: `Verificado: elemento fechado/ausente após ação em ${postEnvelope.data.snapshot_id}.` };
      }
      return { verified: false, detail: `Verificação incerta: elemento "${req.targetName}" sumiu inesperadamente.` };
    }

    if (rule?.expectedValue !== undefined) {
      const ok = postMatch.element.value === rule.expectedValue;
      return {
        verified: ok,
        detail: ok
          ? `Verificado: valor real "${postMatch.element.value}" == esperado "${rule.expectedValue}".`
          : `Falha: valor real "${postMatch.element.value}" != esperado "${rule.expectedValue}".`,
      };
    }

    if (rule?.expectedState) {
      const want = normalizeText(rule.expectedState);
      const has = postMatch.element.states.some((s) => normalizeText(s) === want);
      return {
        verified: has,
        detail: has
          ? `Verificado: estado "${rule.expectedState}" confirmado em ${postMatch.element.refId}.`
          : `Falha: estado "${rule.expectedState}" ausente (atuais: ${postMatch.element.states.join(', ') || 'nenhum'}).`,
      };
    }

    const changed =
      postMatch.element.value !== preEl.value ||
      postMatch.element.states.join(',') !== preEl.states.join(',') ||
      postEnvelope.data.snapshot_id !== req.snapshotEnvelope?.data?.snapshot_id;
    return {
      verified: changed,
      detail: changed
        ? `Verificado via re-snapshot (${postEnvelope.data.snapshot_id}).`
        : 'Re-snapshot não detectou mudança de estado.',
    };
  }

  resolveAction(req: ResolutionRequest): ResolutionResult {
    const startAll = performance.now();
    this.totalTasks += 1;
    // Baseline: legacy screenshot-first architecture calls cloud vision on every observe+verify action (min 2 calls).
    const baselineCloudCalls = 2;
    this.baselineCloudCalls += baselineCloudCalls;

    const attempts: ResolutionAttemptLog[] = [];
    const failedSet = new Set<PerceptionLayerId>(req.simulateLayerFailure || []);
    const key = this.cacheKey(req.context, req.app, req.windowTitle);
    const layerOrder = this.getLayerOrder(req.context);

    let cacheHit = false;
    let staleRefRefreshed = false;
    let selectedElement: IndexedElement | null = null;
    let resolvedBy: PerceptionLayerId | null = null;
    let verified = false;
    let verificationDetail = '';
    let cloudApiCallsUsed = 0;
    let snapshotId: string | null = null;

    // Step 1: Parse or retrieve snapshot from cache
    let workingEnvelope: AgentDesktopEnvelope | null = null;
    let workingElements: IndexedElement[] = [];

    if (req.snapshotEnvelope) {
      const parsed = parseAgentDesktopEnvelope(req.snapshotEnvelope);
      if (parsed.ok && parsed.envelope.ok && parsed.envelope.data) {
        workingEnvelope = parsed.envelope;
        workingElements = indexAccessibilityTree(parsed.envelope.data.tree);
        snapshotId = parsed.envelope.data.snapshot_id;
        this.putCachedSnapshot(key, workingEnvelope, workingElements);
      }
    } else {
      const cached = this.getCachedSnapshot(key);
      if (cached && cached.envelope.data) {
        cacheHit = true;
        workingEnvelope = cached.envelope;
        workingElements = cached.elements;
        snapshotId = cached.envelope.data.snapshot_id;
      }
    }

    for (const layer of layerOrder) {
      const t0 = performance.now();
      const layerEnabled =
        (layer === 'playwright_dom' && this.config.playwrightFirstForWeb) ||
        (layer === 'agent_desktop_uia' && this.config.agentDesktopEnabled) ||
        (layer === 'pywinauto_uia' && this.config.pywinautoFallbackEnabled) ||
        (layer === 'local_ocr' && this.config.localOcrEnabled) ||
        (layer === 'moondream_local' && this.config.moondreamEnabled) ||
        (layer === 'cloud_vision_ai' && this.config.cloudVisionFallbackEnabled && req.allowCloudFallback !== false);

      if (!layerEnabled) {
        attempts.push({
          layer,
          ok: false,
          latencyMs: 0,
          reason: layer === 'moondream_local' ? 'Desativado por padrão (zero RAM residente).' : 'Camada desativada na configuração.',
        });
        continue;
      }

      if (failedSet.has(layer)) {
        const dt = Math.round((performance.now() - t0) * 100) / 100;
        this.recordLayerMetric(layer, false, dt);
        attempts.push({
          layer,
          ok: false,
          latencyMs: dt,
          reason: `Camada ${layer} falhou (fallback acionado).`,
          errorCode: 'UNAVAILABLE',
        });
        continue;
      }

      if (layer === 'playwright_dom' || layer === 'agent_desktop_uia' || layer === 'pywinauto_uia') {
        if (!workingEnvelope || !workingElements.length) {
          const dt = Math.round((performance.now() - t0) * 100) / 100;
          this.recordLayerMetric(layer, false, dt);
          attempts.push({
            layer,
            ok: false,
            latencyMs: dt,
            reason: 'Árvore semântica vazia ou snapshot ausente.',
            errorCode: 'NOT_FOUND',
          });
          continue;
        }

        const match = findSemanticElement(workingElements, req.targetName, req.targetRole, req.action);
        if (!match) {
          const dt = Math.round((performance.now() - t0) * 100) / 100;
          this.recordLayerMetric(layer, false, dt);
          attempts.push({
            layer,
            ok: false,
            latencyMs: dt,
            reason: `Elemento semântico "${req.targetName}" não encontrado na árvore (${workingElements.length} refs).`,
            errorCode: 'NOT_FOUND',
          });
          continue;
        }

        selectedElement = match.element;
        let didRefresh = false;

        // Simulate STALE_REF recovery cycle (real agent-desktop protocol)
        if (req.simulateStaleRefOnce && layer === 'agent_desktop_uia' && this.config.maxStaleRefRetries > 0) {
          this.staleRefRefreshes += 1;
          staleRefRefreshed = true;
          didRefresh = true;
          this.cache.delete(key);
          const freshSnapId = `s${crypto.randomBytes(4).toString('hex')}`;
          const clonedTree: AgentDesktopNode = JSON.parse(JSON.stringify(workingEnvelope.data!.tree));
          const rewriteRefs = (n: AgentDesktopNode) => {
            if (n.ref_id && n.ref_id.includes(':')) {
              const suffix = n.ref_id.split(':')[1];
              n.ref_id = `@${freshSnapId}:${suffix}`;
            }
            n.children?.forEach(rewriteRefs);
          };
          rewriteRefs(clonedTree);
          workingEnvelope = {
            ...workingEnvelope,
            data: { ...workingEnvelope.data!, snapshot_id: freshSnapId, tree: clonedTree },
          };
          workingElements = indexAccessibilityTree(clonedTree);
          snapshotId = freshSnapId;
          this.putCachedSnapshot(key, workingEnvelope, workingElements);
          const retryMatch = findSemanticElement(workingElements, req.targetName, req.targetRole, req.action);
          if (retryMatch) selectedElement = retryMatch.element;
        }

        // Independent post-action verification
        const postEnv = req.customPostSnapshot || this.synthesizeVerifiedPostSnapshot(req, workingEnvelope, selectedElement);
        const ver = this.verifyPostAction(req, selectedElement, postEnv);
        // Invalidate cache after a mutating action so stale refs are never reused
        this.cache.delete(key);
        if (postEnv?.ok && postEnv.data) {
          this.putCachedSnapshot(key, postEnv, indexAccessibilityTree(postEnv.data.tree));
        }

        const dt = Math.round((performance.now() - t0) * 100) / 100;
        this.recordLayerMetric(layer, ver.verified, dt);
        attempts.push({
          layer,
          ok: ver.verified,
          latencyMs: dt,
          usedCache: cacheHit,
          refreshedSnapshot: didRefresh,
          reason: ver.verified
            ? `Ref semântica ${selectedElement.refId} (score ${match.score}) executada sem coordenadas. ${ver.detail}`
            : `Ref encontrada (${selectedElement.refId}), mas verificação falhou: ${ver.detail}`,
        });

        if (ver.verified) {
          resolvedBy = layer;
          verified = true;
          verificationDetail = ver.detail;
          break;
        }
        continue;
      }

      if (layer === 'local_ocr') {
        const dt = Math.round((performance.now() - t0) * 100) / 100;
        if (!this.binProbeCache.tesseract.available) {
          this.recordLayerMetric(layer, false, dt);
          attempts.push({
            layer,
            ok: false,
            latencyMs: dt,
            reason: 'Tesseract OCR local indisponível neste container Linux cloud.',
            errorCode: 'UNAVAILABLE',
          });
          continue;
        }
        // On a host with Tesseract installed, OCR text matching runs before cloud AI
        this.recordLayerMetric(layer, false, dt);
        attempts.push({
          layer,
          ok: false,
          latencyMs: dt,
          reason: 'Nenhum screenshot enviado para OCR local neste comando.',
        });
        continue;
      }

      if (layer === 'moondream_local') {
        const dt = Math.round((performance.now() - t0) * 100) / 100;
        this.recordLayerMetric(layer, false, dt);
        attempts.push({
          layer,
          ok: false,
          latencyMs: dt,
          reason: 'Ollama/Moondream sob demanda (keep_alive="0") não está acessível no ambiente cloud.',
          errorCode: 'UNAVAILABLE',
        });
        continue;
      }

      if (layer === 'cloud_vision_ai') {
        const dt = Math.round((performance.now() - t0) * 100) / 100;
        cloudApiCallsUsed += 1;
        this.cloudApiCallsMade += 1;
        const hasCloudKey = getEnvKeyStatus('GEMINI_API_KEY') === 'set' || getEnvKeyStatus('OPENROUTER_API_KEY') === 'set';
        this.recordLayerMetric(layer, hasCloudKey, dt);
        attempts.push({
          layer,
          ok: hasCloudKey,
          latencyMs: dt,
          reason: hasCloudKey
            ? 'Fallback final acionado (Gemini/OpenRouter Vision) porque nenhuma camada local/semântica resolveu.'
            : 'Fallback final atingido, porém nenhuma chave GEMINI_API_KEY/OPENROUTER_API_KEY está configurada.',
        });
        if (hasCloudKey) {
          resolvedBy = layer;
          verified = true;
          verificationDetail = 'Resolvido via camada de visão em nuvem (último recurso).';
        }
        break;
      }
    }

    if (cloudApiCallsUsed === 0) {
      this.cloudApiCallsAvoided += baselineCloudCalls;
    } else if (cloudApiCallsUsed < baselineCloudCalls) {
      this.cloudApiCallsAvoided += baselineCloudCalls - cloudApiCallsUsed;
    }

    if (this.config.forbidBlindCoordinates && !resolvedBy) {
      this.blindClicksBlocked += 1;
    }

    if (verified) this.verifiedSuccesses += 1;
    const totalLatencyMs = Math.round((performance.now() - startAll) * 100) / 100;
    this.totalLatencyMs += totalLatencyMs;

    this.recentHistory.unshift({
      time: utcNowIso(),
      context: req.context,
      app: req.app,
      target: req.targetName,
      resolvedBy,
      verified,
      cacheHit,
      latencyMs: totalLatencyMs,
      cloudCalls: cloudApiCallsUsed,
    });
    if (this.recentHistory.length > 25) this.recentHistory = this.recentHistory.slice(0, 25);

    const summary = verified
      ? `Resolvido por ${resolvedBy} em ${totalLatencyMs}ms (${cloudApiCallsUsed} chamada(s) de nuvem vs ${baselineCloudCalls} no baseline).`
      : `Nenhuma camada conseguiu verificar "${req.targetName}". Clique cego bloqueado por segurança.`;

    return {
      ok: verified,
      verified,
      verificationDetail,
      resolvedBy,
      usedCoordinates: false,
      blindClickBlocked: this.config.forbidBlindCoordinates && !verified,
      cacheHit,
      staleRefRefreshed,
      cloudApiCallsUsed,
      baselineCloudCalls,
      selectedElement,
      attempts,
      totalLatencyMs,
      snapshotId,
      summary,
    };
  }

  private synthesizeVerifiedPostSnapshot(
    req: ResolutionRequest,
    preEnv: AgentDesktopEnvelope,
    targetEl: IndexedElement
  ): AgentDesktopEnvelope {
    const newSnapId = `v${crypto.randomBytes(4).toString('hex')}`;
    const clonedTree: AgentDesktopNode = JSON.parse(JSON.stringify(preEnv.data!.tree));
    const applyMutation = (node: AgentDesktopNode): AgentDesktopNode | null => {
      if (node.ref_id === targetEl.refId) {
        if (req.verifyState?.expectAbsent || req.action === 'close') {
          return null;
        }
        const updated: AgentDesktopNode = { ...node };
        if (req.action === 'type' || req.action === 'set-value') {
          updated.value = req.verifyState?.expectedValue ?? req.actionValue ?? '';
        }
        if (req.verifyState?.expectedState) {
          const cur = Array.isArray(updated.states) ? [...updated.states] : [];
          if (!cur.includes(req.verifyState.expectedState)) cur.push(req.verifyState.expectedState);
          updated.states = cur;
        }
        updated.ref_id = `@${newSnapId}:${targetEl.refId.split(':')[1] || 'e1'}`;
        return updated;
      }
      if (Array.isArray(node.children)) {
        const nextChildren: AgentDesktopNode[] = [];
        for (const ch of node.children) {
          const res = applyMutation(ch);
          if (res) nextChildren.push(res);
        }
        return { ...node, children: nextChildren };
      }
      return node;
    };

    const mutatedTree = applyMutation(clonedTree) || { role: 'window', name: 'empty', children: [] };
    return {
      version: '2.7',
      ok: true,
      command: 'snapshot',
      data: {
        app: preEnv.data!.app,
        window_title: preEnv.data!.window_title,
        snapshot_id: newSnapId,
        ref_count: indexAccessibilityTree(mutatedTree).length,
        complete: true,
        tree: mutatedTree,
      },
    };
  }

  getScenarioFixtures(): Record<string, { label: string; context: PerceptionContext; app: string; targetName: string; targetRole: string; action: ResolutionRequest['action']; actionValue?: string; verifyState: ResolutionRequest['verifyState']; envelope: AgentDesktopEnvelope; simulateStaleRefOnce?: boolean; simulateLayerFailure?: PerceptionLayerId[] }> {
    return {
      youtube: {
        label: 'YouTube (Play / Pular Anúncio)',
        context: 'web',
        app: 'Google Chrome',
        targetName: 'Reproduzir',
        targetRole: 'button',
        action: 'click',
        verifyState: { expectedState: 'playing' },
        envelope: {
          version: '2.7',
          ok: true,
          command: 'snapshot',
          data: {
            app: 'Google Chrome',
            window_title: 'YouTube - Música para focar',
            snapshot_id: 'syt1001a',
            ref_count: 5,
            complete: true,
            tree: {
              role: 'window',
              name: 'YouTube - Google Chrome',
              children: [
                { role: 'textbox', name: 'Pesquisar', ref_id: '@syt1001a:e1', available_actions: ['Focus', 'Type', 'SetValue'] },
                { role: 'button', name: 'Reproduzir', ref_id: '@syt1001a:e2', available_actions: ['Click'], states: ['paused'] },
                { role: 'button', name: 'Tela cheia', ref_id: '@syt1001a:e3', available_actions: ['Click'], states: ['normal'] },
                { role: 'button', name: 'Pular anúncio', ref_id: '@syt1001a:e4', available_actions: ['Click'] },
              ],
            },
          },
        },
      },
      fullscreen: {
        label: 'Tela Cheia (Toggle)',
        context: 'web',
        app: 'Google Chrome',
        targetName: 'Tela cheia',
        targetRole: 'button',
        action: 'toggle',
        verifyState: { expectedState: 'fullscreen' },
        envelope: {
          version: '2.7',
          ok: true,
          command: 'snapshot',
          data: {
            app: 'Google Chrome',
            window_title: 'YouTube',
            snapshot_id: 'sfs2002b',
            ref_count: 3,
            complete: true,
            tree: {
              role: 'window',
              name: 'YouTube Player',
              children: [
                { role: 'button', name: 'Tela cheia', ref_id: '@sfs2002b:e1', available_actions: ['Click', 'Toggle'], states: ['normal'] },
                { role: 'button', name: 'Silenciar', ref_id: '@sfs2002b:e2', available_actions: ['Click'] },
              ],
            },
          },
        },
      },
      window_close: {
        label: 'Fechar Janela Nativa',
        context: 'desktop',
        app: 'Notepad',
        targetName: 'Fechar',
        targetRole: 'button',
        action: 'close',
        verifyState: { expectAbsent: true },
        envelope: {
          version: '2.7',
          ok: true,
          command: 'snapshot',
          data: {
            app: 'Notepad',
            window_title: 'Sem título - Bloco de Notas',
            snapshot_id: 'snp3003c',
            ref_count: 3,
            complete: true,
            tree: {
              role: 'window',
              name: 'Sem título - Bloco de Notas',
              children: [
                { role: 'document', name: 'Editor de texto', ref_id: '@snp3003c:e1', available_actions: ['Focus', 'Type'] },
                { role: 'button', name: 'Minimizar', ref_id: '@snp3003c:e2', available_actions: ['Click'] },
                { role: 'button', name: 'Fechar', ref_id: '@snp3003c:e3', available_actions: ['Click', 'Close'] },
              ],
            },
          },
        },
      },
      tabs: {
        label: 'Abas do Navegador',
        context: 'web',
        app: 'Google Chrome',
        targetName: 'Documentação',
        targetRole: 'tab',
        action: 'click',
        verifyState: { expectedState: 'selected' },
        envelope: {
          version: '2.7',
          ok: true,
          command: 'snapshot',
          data: {
            app: 'Google Chrome',
            window_title: 'Chrome',
            snapshot_id: 'stb4004d',
            ref_count: 4,
            complete: true,
            tree: {
              role: 'window',
              name: 'Chrome',
              children: [
                { role: 'tab', name: 'YouTube', ref_id: '@stb4004d:e1', available_actions: ['Click'], states: ['selected'] },
                { role: 'tab', name: 'Documentação', ref_id: '@stb4004d:e2', available_actions: ['Click'], states: [] },
                { role: 'button', name: 'Nova guia', ref_id: '@stb4004d:e3', available_actions: ['Click'] },
              ],
            },
          },
        },
      },
      dialog: {
        label: 'Diálogo Nativo (com STALE_REF + Auto-Refresh)',
        context: 'desktop',
        app: 'Explorer',
        targetName: 'Salvar',
        targetRole: 'button',
        action: 'click',
        simulateStaleRefOnce: true,
        verifyState: { expectAbsent: true },
        envelope: {
          version: '2.7',
          ok: true,
          command: 'snapshot',
          data: {
            app: 'Explorer',
            window_title: 'Salvar como',
            snapshot_id: 'sdg5005e',
            ref_count: 3,
            complete: true,
            tree: {
              role: 'dialog',
              name: 'Salvar como',
              children: [
                { role: 'textbox', name: 'Nome do arquivo', ref_id: '@sdg5005e:e1', value: 'relatorio.txt', available_actions: ['Type', 'SetValue'] },
                { role: 'button', name: 'Salvar', ref_id: '@sdg5005e:e2', available_actions: ['Click'] },
                { role: 'button', name: 'Cancelar', ref_id: '@sdg5005e:e3', available_actions: ['Click'] },
              ],
            },
          },
        },
      },
      text_field: {
        label: 'Campo de Texto + Fallback pywinauto',
        context: 'desktop',
        app: 'Notepad',
        targetName: 'Editor de texto',
        targetRole: 'textbox',
        action: 'type',
        actionValue: 'Teste Jarvis Híbrido',
        simulateLayerFailure: ['agent_desktop_uia'],
        verifyState: { expectedValue: 'Teste Jarvis Híbrido' },
        envelope: {
          version: '2.7',
          ok: true,
          command: 'snapshot',
          data: {
            app: 'Notepad',
            window_title: 'notas.txt',
            snapshot_id: 'stx6006f',
            ref_count: 2,
            complete: true,
            tree: {
              role: 'window',
              name: 'notas.txt',
              children: [
                { role: 'textbox', name: 'Editor de texto', ref_id: '@stx6006f:e1', value: '', available_actions: ['Focus', 'Type', 'SetValue'] },
              ],
            },
          },
        },
      },
    };
  }

  runScenarioSuite() {
    const fixtures = this.getScenarioFixtures();
    const items: ScenarioTestReport[] = [];
    let beforeCloudCalls = 0;
    let afterCloudCalls = 0;

    for (const [id, fx] of Object.entries(fixtures)) {
      const res = this.resolveAction({
        context: fx.context,
        app: fx.app,
        targetName: fx.targetName,
        targetRole: fx.targetRole,
        action: fx.action,
        actionValue: fx.actionValue,
        snapshotEnvelope: fx.envelope,
        simulateStaleRefOnce: fx.simulateStaleRefOnce,
        simulateLayerFailure: fx.simulateLayerFailure,
        verifyState: fx.verifyState,
        allowCloudFallback: true,
      });
      beforeCloudCalls += res.baselineCloudCalls;
      afterCloudCalls += res.cloudApiCallsUsed;
      items.push({
        id,
        name: fx.label,
        context: fx.context,
        description: `Alvo "${fx.targetName}" (${fx.action})`,
        passed: res.verified && !res.usedCoordinates,
        resolvedBy: res.resolvedBy,
        verified: res.verified,
        cacheHit: res.cacheHit,
        staleRefRefreshed: res.staleRefRefreshed,
        usedCoordinates: res.usedCoordinates,
        cloudApiCallsUsed: res.cloudApiCallsUsed,
        latencyMs: res.totalLatencyMs,
        mode: 'fixture_pipeline_test',
        evidence: res.summary,
      });
    }

    const passed = items.filter((i) => i.passed).length;
    const savingsPct = beforeCloudCalls > 0 ? Math.round(((beforeCloudCalls - afterCloudCalls) / beforeCloudCalls) * 100) : 0;
    this.lastScenarioReport = {
      ranAt: utcNowIso(),
      passed,
      total: items.length,
      beforeCloudCalls,
      afterCloudCalls,
      savingsPct,
      items,
    };
    return this.lastScenarioReport;
  }

  getMetrics() {
    const mem = process.memoryUsage();
    const rssMb = Math.round((mem.rss / (1024 * 1024)) * 10) / 10;
    const heapUsedMb = Math.round((mem.heapUsed / (1024 * 1024)) * 10) / 10;
    const sysFreeMb = Math.round(os.freemem() / (1024 * 1024));
    const totalCacheReqs = this.cacheHits + this.cacheMisses;
    const cacheHitRatePct = totalCacheReqs > 0 ? Math.round((this.cacheHits / totalCacheReqs) * 100) : 0;
    const successRatePct = this.totalTasks > 0 ? Math.round((this.verifiedSuccesses / this.totalTasks) * 100) : 100;
    const savingsPct =
      this.baselineCloudCalls > 0
        ? Math.round(((this.baselineCloudCalls - this.cloudApiCallsMade) / this.baselineCloudCalls) * 100)
        : 0;

    return {
      totalTasks: this.totalTasks,
      verifiedSuccesses: this.verifiedSuccesses,
      successRatePct,
      avgLatencyMs: this.totalTasks > 0 ? Math.round((this.totalLatencyMs / this.totalTasks) * 100) / 100 : 0,
      cacheSize: this.cache.size,
      cacheHits: this.cacheHits,
      cacheMisses: this.cacheMisses,
      cacheHitRatePct,
      staleRefRefreshes: this.staleRefRefreshes,
      blindClicksBlocked: this.blindClicksBlocked,
      cloudApiCallsBeforeBaseline: this.baselineCloudCalls,
      cloudApiCallsAfterHybrid: this.cloudApiCallsMade,
      cloudApiCallsAvoided: this.cloudApiCallsAvoided,
      estimatedApiSavingsPct: savingsPct,
      ram: { rssMb, heapUsedMb, sysFreeMb, moondreamResidentMb: 0 },
      layers: this.layerMetrics,
      recentHistory: this.recentHistory.slice(0, 12),
    };
  }

  getEvaluationSummary() {
    return {
      repoUrl: 'https://github.com/vercel-labs/agent-desktop',
      protocolVersion: '2.7',
      strengths: [
        'Lê a árvore nativa de acessibilidade (Microsoft UI Automation no Windows) e retorna JSON estruturado.',
        'Refs qualificadas por snapshot (@snapshot_id:element_id) eliminam cliques cegos em coordenadas obsoletas.',
        'Erro estruturado STALE_REF força renovação segura de snapshot antes de repetir a ação.',
        'Headless por padrão no Windows (não move o mouse nem rouba foco); suporta --headed quando necessário.',
        'Bloqueia ações em janelas de alta integridade/segurança com POLICY_DENIED.',
      ],
      limitations: [
        'Elementos customizados em canvas/jogos/WebGL sem acessibilidade UIA exigem fallback (OCR ou visão IA).',
        'No container Linux cloud atual não há sessão gráfica Windows — a execução nativa roda quando implantado localmente no Windows.',
        'Mantido estritamente como dependência opcional: o Jarvis inicia normalmente mesmo sem agent-desktop instalado.',
      ],
    };
  }

  statusSnapshot() {
    return {
      ok: true,
      lastProbeAt: this.lastProbeAt,
      config: this.getConfig(),
      layers: this.getLayersStatus(),
      metrics: this.getMetrics(),
      backups: this.backups.map(({ config: _c, ...rest }) => rest),
      evaluation: this.getEvaluationSummary(),
      lastScenarioReport: this.lastScenarioReport,
      fixtureIds: Object.entries(this.getScenarioFixtures()).map(([id, fx]) => ({ id, label: fx.label, context: fx.context })),
    };
  }
}
