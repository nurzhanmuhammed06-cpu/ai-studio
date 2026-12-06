import { generateGeminiText, hasGeminiKey } from './geminiClient.ts';
import type { ModelMode, ModelProvider } from '../src/types.ts';

export type Competency = 'coding' | 'reasoning' | 'fast' | 'research' | 'writing';

export interface DispatchRequest {
  prompt: string;
  systemInstruction?: string;
  competency?: Competency;
  mode?: ModelMode;
  sensitive?: boolean;
  jsonMime?: boolean;
  useSearch?: boolean;
  timeoutMs?: number;
}

export interface DispatchResult {
  text: string;
  providerId: string;
  providerName: string;
  model: string;
  latencyMs: number;
  fallbackUsed: boolean;
  groundingUrls: Array<{ title: string; uri: string }>;
}

interface OpenAICompatProvider {
  id: string;
  name: string;
  baseUrl: string;
  apiKeyEnv: string;
  defaultModel: string;
  trainsOnPrompts: boolean;
  local: boolean;
}

const OPENAI_COMPAT_PROVIDERS: OpenAICompatProvider[] = [
  {
    id: 'groq',
    name: 'Groq',
    baseUrl: 'https://api.groq.com/openai/v1',
    apiKeyEnv: 'GROQ_API_KEY',
    defaultModel: 'qwen/qwen3-32b',
    trainsOnPrompts: false,
    local: false,
  },
  {
    id: 'cerebras',
    name: 'Cerebras',
    baseUrl: 'https://api.cerebras.ai/v1',
    apiKeyEnv: 'CEREBRAS_API_KEY',
    defaultModel: 'qwen-3-32b',
    trainsOnPrompts: false,
    local: false,
  },
  {
    id: 'openrouter',
    name: 'OpenRouter (:free)',
    baseUrl: 'https://openrouter.ai/api/v1',
    apiKeyEnv: 'OPENROUTER_API_KEY',
    defaultModel: 'qwen/qwen3-coder:free',
    trainsOnPrompts: false,
    local: false,
  },
  {
    id: 'ollama',
    name: 'Ollama (Локально)',
    baseUrl: process.env.OLLAMA_BASE_URL || 'http://127.0.0.1:11434/v1',
    apiKeyEnv: 'OLLAMA_API_KEY',
    defaultModel: process.env.OLLAMA_MODEL || 'qwen3.5:9b',
    trainsOnPrompts: false,
    local: true,
  },
];

async function callOpenAICompat(
  cfg: OpenAICompatProvider,
  req: DispatchRequest,
  timeoutMs: number,
): Promise<string> {
  const key = process.env[cfg.apiKeyEnv]?.trim() || (cfg.local ? 'ollama' : '');
  if (!key) {
    throw new Error(`${cfg.name}: не задан ${cfg.apiKeyEnv}`);
  }
  if (cfg.local && !process.env.OLLAMA_BASE_URL?.trim()) {
    throw new Error('Локальный сервер Ollama не настроен (OLLAMA_BASE_URL)');
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const messages = [
      ...(req.systemInstruction ? [{ role: 'system', content: req.systemInstruction }] : []),
      { role: 'user', content: req.prompt },
    ];
    const response = await fetch(`${cfg.baseUrl.replace(/\/$/, '')}/chat/completions`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${key}`,
      },
      body: JSON.stringify({
        model: cfg.defaultModel,
        messages,
        ...(req.jsonMime ? { response_format: { type: 'json_object' } } : {}),
      }),
      signal: controller.signal,
    });
    if (!response.ok) {
      const body = await response.text();
      throw new Error(`${cfg.name} HTTP ${response.status}: ${body.slice(0, 180)}`);
    }
    const json = (await response.json()) as {
      choices?: Array<{ message?: { content?: string } }>;
    };
    const content = json.choices?.[0]?.message?.content?.trim();
    if (!content) {
      throw new Error(`${cfg.name}: пустой ответ модели`);
    }
    return content;
  } finally {
    clearTimeout(timer);
  }
}

export function getConfiguredProvidersInfo() {
  return {
    gemini: hasGeminiKey(),
    groq: Boolean(process.env.GROQ_API_KEY?.trim()),
    cerebras: Boolean(process.env.CEREBRAS_API_KEY?.trim()),
    openrouter: Boolean(process.env.OPENROUTER_API_KEY?.trim()),
    ollama: Boolean(process.env.OLLAMA_BASE_URL?.trim()),
  };
}

export function rankProviders(
  providers: ModelProvider[],
  mode: ModelMode,
  competency: Competency,
  sensitive: boolean,
): ModelProvider[] {
  const candidates = providers.filter((p) => {
    if (sensitive && p.trainsOnPrompts) return false;
    return p.status !== 'rate_limited';
  });

  return [...candidates].sort((a, b) => {
    if (mode === 'LOCAL_FIRST' && a.local !== b.local) return a.local ? -1 : 1;
    if (mode === 'CLOUD_FIRST' && a.local !== b.local) return a.local ? 1 : -1;
    if (mode === 'BALANCED') {
      return a.rpdUsed - b.rpdUsed || b.successRate7d - a.successRate7d;
    }
    if (mode === 'COST_OPTIMIZED') {
      return b.rpmLimit - a.rpmLimit || a.avgLatencyMs - b.avgLatencyMs;
    }
    // QUALITY_FIRST: competency match + 7d success rate
    const aHas = a.competencies.includes(competency) ? 1 : 0;
    const bHas = b.competencies.includes(competency) ? 1 : 0;
    if (aHas !== bHas) return bHas - aHas;
    return b.successRate7d - a.successRate7d;
  });
}

export async function dispatchToBestModel(
  req: DispatchRequest,
  providers: ModelProvider[],
  onTelemetry?: (providerId: string, ok: boolean, latencyMs: number) => void,
): Promise<DispatchResult> {
  const mode = req.mode ?? 'QUALITY_FIRST';
  const competency = req.competency ?? 'reasoning';
  const sensitive = Boolean(req.sensitive);
  const timeoutMs = req.timeoutMs ?? (competency === 'fast' ? 18_000 : 60_000);

  const ordered = rankProviders(providers, mode, competency, sensitive);
  const errors: string[] = [];
  let fallbackUsed = false;

  for (const candidate of ordered) {
    const t0 = Date.now();
    if (candidate.id === 'gemini') {
      if (!hasGeminiKey()) {
        errors.push('Gemini: GEMINI_API_KEY не настроен');
        continue;
      }
      try {
        const model =
          competency === 'fast' ? 'gemini-3.1-flash-lite' : 'gemini-4-hydrogen';
        const thinking =
          model === 'gemini-4-hydrogen'
            ? competency === 'coding' || competency === 'reasoning'
              ? 'high'
              : 'low'
            : undefined;
        const res = await generateGeminiText({
          prompt: req.prompt,
          systemInstruction: req.systemInstruction,
          model,
          thinking,
          jsonMime: req.jsonMime,
          useSearch: req.useSearch,
        });
        const latencyMs = Date.now() - t0;
        onTelemetry?.(candidate.id, true, latencyMs);
        return {
          text: res.text,
          providerId: candidate.id,
          providerName: candidate.name,
          model: res.model,
          latencyMs,
          fallbackUsed,
          groundingUrls: res.groundingUrls,
        };
      } catch (err) {
        const latencyMs = Date.now() - t0;
        onTelemetry?.(candidate.id, false, latencyMs);
        errors.push(`Gemini: ${err instanceof Error ? err.message : String(err)}`);
        fallbackUsed = true;
        continue;
      }
    }

    const compat = OPENAI_COMPAT_PROVIDERS.find((p) => p.id === candidate.id);
    if (!compat) continue;
    const hasEnv = Boolean(process.env[compat.apiKeyEnv]?.trim()) || (compat.local && Boolean(process.env.OLLAMA_BASE_URL?.trim()));
    if (!hasEnv) {
      errors.push(`${compat.name}: ключ не задан`);
      continue;
    }
    try {
      const text = await callOpenAICompat(compat, req, timeoutMs);
      const latencyMs = Date.now() - t0;
      onTelemetry?.(candidate.id, true, latencyMs);
      return {
        text,
        providerId: compat.id,
        providerName: compat.name,
        model: compat.defaultModel,
        latencyMs,
        fallbackUsed,
        groundingUrls: [],
      };
    } catch (err) {
      const latencyMs = Date.now() - t0;
      onTelemetry?.(candidate.id, false, latencyMs);
      errors.push(err instanceof Error ? err.message : String(err));
      fallbackUsed = true;
    }
  }

  throw new Error(
    `Нет доступной настроенной AI-модели для запроса (${errors.slice(0, 3).join('; ')}). Добавьте GEMINI_API_KEY в Settings > Secrets.`,
  );
}

/**
 * Parallel Mixture-of-Agents pipeline:
 * Splits a complex task into concurrent Architect + Analyst tracks, then synthesizes with a Critic pass.
 */
export async function runParallelPipeline(
  prompt: string,
  providers: ModelProvider[],
  mode: ModelMode,
  onTelemetry?: (providerId: string, ok: boolean, latencyMs: number) => void,
): Promise<{
  architecturePlan: string;
  implementationDraft: string;
  criticVerdict: string;
  modelsUsed: string[];
  totalLatencyMs: number;
}> {
  const t0 = Date.now();
  const [archRes, implRes] = await Promise.all([
    dispatchToBestModel(
      {
        prompt: `Составь краткий архитектурный план и edge-cases для задачи:\n${prompt}`,
        systemInstruction: 'Ты главный архитектор. Отвечай ёмко и по существу на русском.',
        competency: 'reasoning',
        mode,
      },
      providers,
      onTelemetry,
    ),
    dispatchToBestModel(
      {
        prompt: `Подготовь детальное решение / реализацию для задачи:\n${prompt}`,
        systemInstruction: 'Ты senior-инженер уровня Claude Code / Codex. Давай готовое, проверяемое решение.',
        competency: 'coding',
        mode,
      },
      providers,
      onTelemetry,
    ),
  ]);

  const criticRes = await dispatchToBestModel(
    {
      prompt: `Проверь решение по архитектурному плану и исправь потенциальные ошибки.\n\nПЛАН:\n${archRes.text}\n\nРЕШЕНИЕ:\n${implRes.text}`,
      systemInstruction: 'Ты строгий ревьюер качества и безопасности. Выдай финальное проверенное резюме.',
      competency: 'reasoning',
      mode,
    },
    providers,
    onTelemetry,
  );

  return {
    architecturePlan: archRes.text,
    implementationDraft: implRes.text,
    criticVerdict: criticRes.text,
    modelsUsed: Array.from(new Set([archRes.model, implRes.model, criticRes.model])),
    totalLatencyMs: Date.now() - t0,
  };
}
