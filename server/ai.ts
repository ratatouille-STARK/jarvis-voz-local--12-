import { GoogleGenAI } from '@google/genai';
import { getEnvKeyStatus, isPlaceholderKey, type AgentState, type SelfManager } from './state.ts';

const OPENROUTER_API_URL = 'https://openrouter.ai/api/v1/chat/completions';
const DEFAULT_GEMINI_MODEL = process.env.JARVIS_MODEL || 'gemini-2.5-flash';
const VISION_GEMINI_MODELS = [DEFAULT_GEMINI_MODEL, 'gemini-2.5-flash-lite'];
const DEFAULT_OR_PRIMARY = process.env.JARVIS_CODE_PRIMARY_MODEL || 'nvidia/nemotron-3-ultra-550b-a55b:free';
const DEFAULT_OR_FALLBACK = process.env.JARVIS_REVIEW_FALLBACK_MODEL || 'qwen/qwen3-coder:free';
const VISION_OR_MODELS = ['meta-llama/llama-3.2-11b-vision-instruct:free'];

function createGeminiClient(): GoogleGenAI | null {
  const key = String(process.env.GEMINI_API_KEY || '').trim();
  if (isPlaceholderKey(key)) return null;
  return new GoogleGenAI({ apiKey: key });
}

export function buildBrainsSnapshot(selfMgr: SelfManager) {
  const gemSt = getEnvKeyStatus('GEMINI_API_KEY');
  const orSt = getEnvKeyStatus('OPENROUTER_API_KEY');
  const now = Date.now();

  const rowState = (mid: string, envSt: 'set' | 'placeholder' | 'missing', isOllama = false) => {
    if (isOllama) {
      return { state: 'offline', label: 'Offline', detail: 'Ollama local não disponível no ambiente cloud.' };
    }
    if (envSt === 'missing') {
      return { state: 'missing', label: 'Chave ausente', detail: 'Defina a chave nas variáveis de ambiente.' };
    }
    if (envSt === 'placeholder') {
      return { state: 'missing', label: 'Placeholder', detail: 'Valor de exemplo detectado.' };
    }
    const h = selfMgr.modelHealth.get(mid);
    if (h?.authFailed) {
      return { state: 'error', label: 'Chave inválida (401/403)', detail: h.lastError || 'Provedor rejeitou a chave.' };
    }
    const cd = h?.cooldownUntil ? Math.max(0, Math.round((h.cooldownUntil - now) / 1000)) : 0;
    if (cd > 0) {
      return { state: 'cooldown', label: `Cooldown (${cd}s)`, detail: h?.lastError || 'Pausa temporária após 429.' };
    }
    if (h?.lastLatencyMs) {
      return { state: 'ok', label: `Ativo (${Math.round(h.lastLatencyMs)}ms)`, detail: 'Validado nesta sessão.' };
    }
    if (h?.lastError) {
      return { state: 'error', label: 'Alerta', detail: h.lastError };
    }
    return { state: 'ready', label: 'Pronto (auto)', detail: 'Chave configurada — failover automático ativo.' };
  };

  const gemModels = Array.from(new Set([DEFAULT_GEMINI_MODEL, ...VISION_GEMINI_MODELS]));
  const orModels = Array.from(new Set([DEFAULT_OR_PRIMARY, DEFAULT_OR_FALLBACK]));

  const textModels = [
    ...gemModels.map((gm, idx) => ({
      id: `gemini:${gm}`,
      provider: 'Google Gemini',
      model: gm,
      role: idx === 0 ? 'Principal' : 'Reserva',
      ...rowState(`gemini:${gm}`, gemSt),
    })),
    ...orModels.map((om, idx) => ({
      id: `openrouter:${om}`,
      provider: 'OpenRouter',
      model: om,
      role: idx === 0 ? 'Principal grátis' : 'Fallback grátis',
      ...rowState(`openrouter:${om}`, orSt),
    })),
  ];

  const visionModels = [
    ...gemModels.map((gm, idx) => ({
      id: `gemini:${gm}`,
      provider: 'Google Gemini Vision',
      model: gm,
      role: idx === 0 ? 'Principal' : 'Reserva',
      ...rowState(`gemini:${gm}`, gemSt),
    })),
    ...VISION_OR_MODELS.map((om) => ({
      id: `openrouter:${om}`,
      provider: 'OpenRouter Vision',
      model: om,
      role: 'Fallback grátis',
      ...rowState(`openrouter:${om}`, orSt),
    })),
    {
      id: 'ollama:llava',
      provider: 'Ollama Local Vision',
      model: 'llava / qwen2.5-vl',
      role: 'Offline (opcional)',
      ...rowState('ollama:llava', 'missing', true),
    },
  ];

  const providers = [
    {
      id: 'gemini',
      name: 'Google Gemini (Texto + Visão)',
      envStatus: gemSt,
      ready: gemSt === 'set',
      stateLabel: gemSt === 'set' ? 'Ativo' : gemSt === 'placeholder' ? 'Placeholder' : 'Faltando configurar',
      detail: gemSt === 'set' ? 'Chave GEMINI_API_KEY detectada no servidor.' : 'Configure GEMINI_API_KEY nas variáveis de ambiente.',
    },
    {
      id: 'openrouter',
      name: 'OpenRouter (Texto + Visão Fallback)',
      envStatus: orSt,
      ready: orSt === 'set',
      stateLabel: orSt === 'set' ? 'Ativo' : orSt === 'placeholder' ? 'Placeholder' : 'Faltando configurar',
      detail: orSt === 'set' ? 'Chave OPENROUTER_API_KEY detectada no servidor.' : 'Opcional — failover gratuito quando Gemini atingir limite.',
    },
    {
      id: 'ollama',
      name: 'Ollama Local (Offline)',
      envStatus: 'missing',
      ready: false,
      stateLabel: 'Offline (opcional)',
      detail: 'Ollama local não está disponível no ambiente cloud.',
    },
  ];

  return {
    providers,
    activeProvidersCount: providers.filter((p) => p.ready).length,
    totalProvidersCount: providers.length,
    textModels,
    visionModels,
  };
}

export async function runBrainsHealthProbe(selfMgr: SelfManager) {
  const checks: Array<{ provider: string; ok: boolean; httpCode: number; durationMs: number; reason: string }> = [];

  const gemKey = String(process.env.GEMINI_API_KEY || '').trim();
  if (!isPlaceholderKey(gemKey)) {
    const t0 = performance.now();
    try {
      const resp = await fetch(`https://generativelanguage.googleapis.com/v1beta/models?key=${encodeURIComponent(gemKey)}`, {
        method: 'GET',
        signal: AbortSignal.timeout(8000),
      });
      const ms = Math.round((performance.now() - t0) * 10) / 10;
      const ok = resp.ok;
      for (const gm of Array.from(new Set([DEFAULT_GEMINI_MODEL, ...VISION_GEMINI_MODELS]))) {
        selfMgr.modelHealth.set(`gemini:${gm}`, ok ? { lastLatencyMs: ms } : { lastError: `HTTP ${resp.status}`, authFailed: resp.status === 401 || resp.status === 403 });
      }
      checks.push({ provider: 'gemini', ok, httpCode: resp.status, durationMs: ms, reason: ok ? 'OK' : `HTTP ${resp.status}` });
    } catch (err) {
      const ms = Math.round((performance.now() - t0) * 10) / 10;
      checks.push({ provider: 'gemini', ok: false, httpCode: 0, durationMs: ms, reason: String(err instanceof Error ? err.message : err).slice(0, 120) });
    }
  }

  const orKey = String(process.env.OPENROUTER_API_KEY || '').trim();
  if (!isPlaceholderKey(orKey)) {
    const t0 = performance.now();
    try {
      const resp = await fetch('https://openrouter.ai/api/v1/auth/key', {
        method: 'GET',
        headers: { Authorization: `Bearer ${orKey}` },
        signal: AbortSignal.timeout(8000),
      });
      const ms = Math.round((performance.now() - t0) * 10) / 10;
      checks.push({ provider: 'openrouter', ok: resp.ok, httpCode: resp.status, durationMs: ms, reason: resp.ok ? 'OK' : `HTTP ${resp.status}` });
    } catch (err) {
      const ms = Math.round((performance.now() - t0) * 10) / 10;
      checks.push({ provider: 'openrouter', ok: false, httpCode: 0, durationMs: ms, reason: String(err instanceof Error ? err.message : err).slice(0, 120) });
    }
  }

  return { checks, brains: buildBrainsSnapshot(selfMgr) };
}

async function callOpenRouter(modelId: string, systemText: string, userText: string): Promise<string> {
  const apiKey = String(process.env.OPENROUTER_API_KEY || '').trim();
  if (isPlaceholderKey(apiKey)) {
    throw new Error('OPENROUTER_API_KEY ausente.');
  }
  const resp = await fetch(OPENROUTER_API_URL, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${apiKey}`,
      'Content-Type': 'application/json',
      'X-Title': 'Jarvis Web Agent',
    },
    body: JSON.stringify({
      model: modelId,
      temperature: 0.3,
      max_tokens: 1200,
      messages: [
        { role: 'system', content: systemText },
        { role: 'user', content: userText },
      ],
    }),
    signal: AbortSignal.timeout(30_000),
  });
  if (!resp.ok) {
    throw new Error(`OpenRouter HTTP ${resp.status}`);
  }
  const data = (await resp.json()) as { choices?: Array<{ message?: { content?: string } }> };
  const text = String(data?.choices?.[0]?.message?.content || '').trim();
  if (!text) throw new Error('Resposta vazia do OpenRouter.');
  return text;
}

export async function generateChatReply(userText: string, state: AgentState, selfMgr: SelfManager): Promise<{ text: string; model: string }> {
  const recent = state.messages
    .filter((m) => m.role === 'user' || m.role === 'assistant')
    .slice(-8)
    .map((m) => `${m.role === 'user' ? 'Usuário' : 'Jarvis'}: ${m.text}`)
    .join('\n');

  const systemText = [
    'Você é o Jarvis, um assistente pessoal em português brasileiro, objetivo e claro.',
    'Você está rodando no modo web (AI Studio): controle físico do Windows (pyautogui, Tesseract OCR local, Chrome local, bandeja e áudio do sistema) não está disponível neste ambiente.',
    'Se o usuário pedir uma ação local do Windows, explique com transparência essa limitação e ofereça a alternativa web (explicação, plano, código ou pesquisa textual).',
    'Nunca invente que abriu aplicativos ou clicou na tela.',
  ].join(' ');

  const prompt = recent ? `Histórico recente:\n${recent}\n\nPedido atual:\n${userText}` : userText;

  const ai = createGeminiClient();
  if (ai) {
    const t0 = performance.now();
    try {
      const resp = await ai.models.generateContent({
        model: DEFAULT_GEMINI_MODEL,
        contents: prompt,
        config: { systemInstruction: systemText },
      });
      const text = String(resp.text || '').trim();
      if (text) {
        const ms = performance.now() - t0;
        selfMgr.modelHealth.set(`gemini:${DEFAULT_GEMINI_MODEL}`, { lastLatencyMs: ms });
        state.apiStatus = 'ready';
        state.apiDetail = `Respondendo via ${DEFAULT_GEMINI_MODEL} (${Math.round(ms)}ms).`;
        return { text, model: `gemini:${DEFAULT_GEMINI_MODEL}` };
      }
    } catch (err) {
      const msg = String(err instanceof Error ? err.message : err);
      if (msg.includes('429') || msg.toLowerCase().includes('quota') || msg.toLowerCase().includes('rate')) {
        state.setRateLimit(30);
      }
      selfMgr.modelHealth.set(`gemini:${DEFAULT_GEMINI_MODEL}`, { lastError: msg.slice(0, 140) });
    }
  }

  if (getEnvKeyStatus('OPENROUTER_API_KEY') === 'set') {
    for (const modelId of [DEFAULT_OR_PRIMARY, DEFAULT_OR_FALLBACK]) {
      const t0 = performance.now();
      try {
        const text = await callOpenRouter(modelId, systemText, prompt);
        const ms = performance.now() - t0;
        selfMgr.modelHealth.set(`openrouter:${modelId}`, { lastLatencyMs: ms });
        return { text, model: `openrouter:${modelId}` };
      } catch (err) {
        selfMgr.modelHealth.set(`openrouter:${modelId}`, { lastError: String(err instanceof Error ? err.message : err).slice(0, 140) });
      }
    }
  }

  throw new Error(
    'Nenhuma chave de IA está configurada ou os provedores falharam. Configure GEMINI_API_KEY ou OPENROUTER_API_KEY no ambiente para receber respostas de IA.'
  );
}

export async function analyzeVisionImage(
  imageBase64: string,
  mimeType: string,
  prompt: string,
  selfMgr: SelfManager
): Promise<{ ok: boolean; text?: string; model?: string; error?: string }> {
  const cleanB64 = String(imageBase64 || '').replace(/^data:[^;]+;base64,/, '').trim();
  if (!cleanB64) {
    return { ok: false, error: 'Imagem ausente ou inválida.' };
  }
  const ai = createGeminiClient();
  if (!ai) {
    return { ok: false, error: 'Configure GEMINI_API_KEY no servidor para analisar imagens.' };
  }
  const t0 = performance.now();
  try {
    const resp = await ai.models.generateContent({
      model: DEFAULT_GEMINI_MODEL,
      contents: [
        {
          inlineData: {
            mimeType: mimeType || 'image/png',
            data: cleanB64,
          },
        },
        { text: prompt || 'Descreva o que aparece nesta imagem de forma clara e objetiva.' },
      ],
    });
    const text = String(resp.text || '').trim();
    const ms = performance.now() - t0;
    selfMgr.modelHealth.set(`gemini:${DEFAULT_GEMINI_MODEL}`, { lastLatencyMs: ms });
    return { ok: true, text, model: `gemini:${DEFAULT_GEMINI_MODEL}` };
  } catch (err) {
    const msg = String(err instanceof Error ? err.message : err);
    selfMgr.modelHealth.set(`gemini:${DEFAULT_GEMINI_MODEL}`, { lastError: msg.slice(0, 140) });
    return { ok: false, error: msg.slice(0, 200) };
  }
}
