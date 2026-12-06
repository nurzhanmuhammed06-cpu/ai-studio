import {
  ARCHITECTURE_MODULES,
  INITIAL_ACCOUNTS,
  INITIAL_PROVIDERS,
  INITIAL_RESOURCES,
  INTEGRATION_MATRIX,
  ROADMAP_PHASES,
  ACCEPTANCE_TESTS,
} from './studioData.ts';
import type {
  AuditEntry,
  ClaudeMode,
  CommandResult,
  Department,
  ModelMode,
  ModelProvider,
  PermissionLevel,
  Priority,
  StudioState,
  StudioTask,
  SystemMode,
} from '../src/types.ts';

function cloneInitialState(): StudioState {
  const now = new Date().toISOString();
  return {
    systemMode: 'FULL_AUTONOMY',
    modelMode: 'QUALITY_FIRST',
    claudeMode: 'RESERVE',
    monthlyBudgetUsd: 0,
    perTaskBudgetUsd: 0,
    spentUsd: 0,
    ownerWhitelistCount: 1,
    startedAt: now,
    tasks: [
      {
        id: 101,
        request: 'Проверить лимиты Oracle Always Free A1 и составить чек-лист деплоя',
        department: 'Core',
        priority: 'P1',
        status: 'completed',
        provider: 'Google AI Studio (Gemini API)',
        model: 'gemini-2.5-flash',
        sensitive: false,
        requiresClaudeApproval: false,
        attempts: 1,
        costUsd: 0,
        result: 'Подготовлен чек-лист: VM.Standard.A1.Flex (2 OCPU / 12 GB, Ubuntu 24.04 ARM), Docker Compose, ufw + Tailscale.',
        error: null,
        checkpoint: {
          step: 'QA проверено',
          fallbackChain: ['Google AI Studio (Gemini API)'],
        },
        createdAt: new Date(Date.now() - 3600_000 * 3).toISOString(),
        updatedAt: new Date(Date.now() - 3600_000 * 2.9).toISOString(),
      },
      {
        id: 102,
        request: 'Разобрать структуру архитектуры модульного монолита в app/manager.py (Claude Code)',
        department: 'Core',
        priority: 'P0',
        status: 'awaiting_approval',
        provider: 'Claude Code CLI',
        model: 'claude -p',
        sensitive: false,
        requiresClaudeApproval: true,
        attempts: 1,
        costUsd: 0,
        result: null,
        error: null,
        checkpoint: {
          step: 'Ожидает /claude_approve 102 (режим RESERVE)',
          fallbackChain: ['Claude Code CLI'],
        },
        createdAt: new Date(Date.now() - 3600_000 * 1.5).toISOString(),
        updatedAt: new Date(Date.now() - 3600_000 * 1.5).toISOString(),
      },
      {
        id: 103,
        request: 'Сформировать учебный план по конспекту (режим TUTOR)',
        department: 'Education',
        priority: 'P2',
        status: 'running',
        provider: 'Groq',
        model: 'llama-3.3-70b-versatile',
        sensitive: false,
        requiresClaudeApproval: false,
        attempts: 1,
        costUsd: 0,
        result: null,
        error: null,
        checkpoint: {
          step: 'Извлечение ключевых тем и контрольных вопросов',
          fallbackChain: ['Groq', 'Cerebras', 'Ollama (Локально на Oracle A1)'],
        },
        createdAt: new Date(Date.now() - 600_000).toISOString(),
        updatedAt: new Date(Date.now() - 300_000).toISOString(),
      },
    ],
    auditLog: [
      {
        id: 'aud-1',
        timestamp: new Date(Date.now() - 3600_000 * 3).toISOString(),
        actor: 'Owner (Whitelist)',
        action: 'TASK_CREATE #101',
        permission: 'WRITE',
        outcome: 'allowed',
        detail: 'Создана задача P1 в отделе Core через Model Router (QUALITY_FIRST)',
      },
      {
        id: 'aud-2',
        timestamp: new Date(Date.now() - 3600_000 * 1.5).toISOString(),
        actor: 'Claude Code Reserve',
        action: 'CLAUDE_GATE #102',
        permission: 'EXECUTE',
        outcome: 'queued',
        detail: 'Запуск claude -p удержан политикой RESERVE — требуется /claude_approve 102',
      },
      {
        id: 'aud-3',
        timestamp: new Date(Date.now() - 1800_000).toISOString(),
        actor: 'Security Manager',
        action: 'PRIVACY_ROUTE_CHECK',
        permission: 'READ',
        outcome: 'allowed',
        detail: 'Бюджет зафиксирован на $0.00/мес; чувствительные разделы изолированы от обучающих API',
      },
    ],
    providers: structuredClone(INITIAL_PROVIDERS),
    resources: structuredClone(INITIAL_RESOURCES),
    accounts: structuredClone(INITIAL_ACCOUNTS),
    modules: structuredClone(ARCHITECTURE_MODULES),
    integrations: structuredClone(INTEGRATION_MATRIX),
    roadmap: structuredClone(ROADMAP_PHASES),
    acceptanceTests: structuredClone(ACCEPTANCE_TESTS),
  };
}

class StudioEngine {
  private state: StudioState;
  private nextTaskId = 104;

  constructor() {
    this.state = cloneInitialState();
  }

  getState(): StudioState {
    return this.state;
  }

  private logAudit(
    actor: string,
    action: string,
    permission: PermissionLevel,
    outcome: 'allowed' | 'blocked' | 'queued',
    detail: string,
  ): void {
    const entry: AuditEntry = {
      id: `aud-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      timestamp: new Date().toISOString(),
      actor,
      action,
      permission,
      outcome,
      detail,
    };
    this.state.auditLog = [entry, ...this.state.auditLog].slice(0, 60);
  }

  private detectDepartment(text: string): Department {
    const lower = text.toLowerCase();
    if (/финанс|бюджет|kaspi|halyk|выписк|расход|доход/.test(lower)) return 'Finance';
    if (/учёб|универ|экзам|конспект|курс|лаб|домаш|tutor|exam/.test(lower)) return 'Education';
    if (/unity|gamedev|игр|c#|gdd|шейдер/.test(lower)) return 'GameDev';
    if (/фриланс|заказ|клиент|отклик|crm/.test(lower)) return 'Freelance';
    if (/youtube|видео|сценари|контент|reddit/.test(lower)) return 'YouTube';
    if (/календар|план дня|привыч|напомин/.test(lower)) return 'Life';
    if (/стресс|поддерж|тревог|настроен|устал|психолог/.test(lower)) return 'Wellbeing';
    if (/решен|выбор|стратег/.test(lower)) return 'Decisions';
    return 'Core';
  }

  private isSensitiveRequest(text: string, department: Department): boolean {
    if (department === 'Finance' || department === 'Wellbeing') return true;
    return /парол|токен|kaspi|выписк|личный|кризис|здоров|otp|секрет/.test(text.toLowerCase());
  }

  private selectProvider(sensitive: boolean): { provider: ModelProvider; fallbackChain: string[] } {
    const available = this.state.providers.filter((p) => {
      if (sensitive && p.trainsOnPrompts) return false;
      return p.status !== 'rate_limited';
    });

    const ordered = [...available].sort((a, b) => {
      switch (this.state.modelMode) {
        case 'LOCAL_FIRST':
          return Number(b.local) - Number(a.local);
        case 'CLOUD_FIRST':
          return Number(a.local) - Number(b.local);
        case 'COST_OPTIMIZED':
          return b.rpmLimit - a.rpmLimit;
        case 'BALANCED':
          return a.rpdUsed - b.rpdUsed;
        case 'QUALITY_FIRST':
        default: {
          const rank = (id: string) =>
            ['gemini', 'groq', 'cerebras', 'openrouter', 'github-models', 'mistral', 'ollama'].indexOf(id);
          return rank(a.id) - rank(b.id);
        }
      }
    });

    const chosen = ordered[0] ?? this.state.providers.find((p) => p.id === 'ollama')!;
    const fallbackChain = ordered.slice(0, 3).map((p) => p.name);
    if (!fallbackChain.includes('Ollama (Локально на Oracle A1)')) {
      fallbackChain.push('Ollama (Локально на Oracle A1)');
    }
    return { provider: chosen, fallbackChain };
  }

  setModes(params: {
    systemMode?: SystemMode;
    modelMode?: ModelMode;
    claudeMode?: ClaudeMode;
  }): StudioState {
    if (params.systemMode && params.systemMode !== this.state.systemMode) {
      const prev = this.state.systemMode;
      this.state.systemMode = params.systemMode;
      if (params.systemMode === 'EMERGENCY_STOP') {
        this.state.tasks = this.state.tasks.map((t) =>
          t.status === 'running' || t.status === 'pending'
            ? {
                ...t,
                status: 'paused',
                updatedAt: new Date().toISOString(),
                checkpoint: { ...t.checkpoint, step: 'Остановлено через EMERGENCY_STOP' },
              }
            : t,
        );
      }
      this.logAudit(
        'Owner (Console)',
        `SYSTEM_MODE -> ${params.systemMode}`,
        'ADMIN',
        'allowed',
        `Режим системы изменён: ${prev} → ${params.systemMode}`,
      );
    }

    if (params.modelMode && params.modelMode !== this.state.modelMode) {
      const prev = this.state.modelMode;
      this.state.modelMode = params.modelMode;
      this.logAudit(
        'Owner (Console)',
        `MODEL_MODE -> ${params.modelMode}`,
        'WRITE',
        'allowed',
        `Режим Model Router изменён: ${prev} → ${params.modelMode}`,
      );
    }

    if (params.claudeMode && params.claudeMode !== this.state.claudeMode) {
      const prev = this.state.claudeMode;
      this.state.claudeMode = params.claudeMode;
      this.logAudit(
        'Owner (Console)',
        `CLAUDE_MODE -> ${params.claudeMode}`,
        'WRITE',
        'allowed',
        `Режим Claude Code Reserve изменён: ${prev} → ${params.claudeMode}`,
      );
    }

    return this.state;
  }

  createTask(params: {
    request: string;
    priority?: Priority;
    department?: Department;
    useClaude?: boolean;
  }): { task: StudioTask; blockedReason?: string } {
    const trimmed = params.request.trim();
    const department = params.department ?? this.detectDepartment(trimmed);
    const priority = params.priority ?? 'P2';
    const sensitive = this.isSensitiveRequest(trimmed, department);
    const wantsClaude =
      Boolean(params.useClaude) || /claude|код-ревью|рефактор|архитектур/i.test(trimmed);

    if (this.state.systemMode === 'EMERGENCY_STOP') {
      this.logAudit(
        'Security Manager',
        'TASK_BLOCKED_EMERGENCY',
        'EXECUTE',
        'blocked',
        `Отклонена задача «${trimmed.slice(0, 60)}» — активен EMERGENCY_STOP`,
      );
      throw new Error('Система в режиме EMERGENCY_STOP. Выполните /resume для снятия блокировки.');
    }

    if (this.state.systemMode === 'MAINTENANCE') {
      this.logAudit(
        'Security Manager',
        'TASK_BLOCKED_MAINTENANCE',
        'EXECUTE',
        'blocked',
        `Задача «${trimmed.slice(0, 60)}» не принята — режим MAINTENANCE`,
      );
      throw new Error('Система в режиме MAINTENANCE — новые задачи временно не принимаются.');
    }

    const now = new Date().toISOString();
    const id = this.nextTaskId++;

    const requiresApproval =
      wantsClaude && this.state.claudeMode === 'RESERVE' && priority !== 'P0';

    if (wantsClaude && this.state.claudeMode !== 'RESERVE') {
      const task: StudioTask = {
        id,
        request: trimmed,
        department,
        priority,
        status: this.state.systemMode === 'SAFE_MODE' ? 'paused' : 'completed',
        provider: 'Claude Code CLI',
        model: 'claude -p',
        sensitive,
        requiresClaudeApproval: false,
        attempts: 1,
        costUsd: 0,
        result:
          this.state.systemMode === 'SAFE_MODE'
            ? null
            : `Выполнено через Claude Code CLI (режим ${this.state.claudeMode}) в пределах подписки Pro.`,
        error: null,
        checkpoint: {
          step:
            this.state.systemMode === 'SAFE_MODE'
              ? 'Черновик удержан в SAFE_MODE'
              : 'Завершено без платных API-кредитов',
          fallbackChain: ['Claude Code CLI', 'Groq', 'Ollama (Локально на Oracle A1)'],
        },
        createdAt: now,
        updatedAt: now,
      };
      this.state.tasks = [task, ...this.state.tasks];
      this.logAudit(
        'Claude Code Reserve',
        `TASK_CLAUDE #${id}`,
        'EXECUTE',
        'allowed',
        `Задача #${id} (${department}) маршрутизирована на claude -p`,
      );
      return { task };
    }

    if (requiresApproval) {
      const task: StudioTask = {
        id,
        request: trimmed,
        department,
        priority,
        status: 'awaiting_approval',
        provider: 'Claude Code CLI',
        model: 'claude -p',
        sensitive,
        requiresClaudeApproval: true,
        attempts: 0,
        costUsd: 0,
        result: null,
        error: null,
        checkpoint: {
          step: `Ожидает подтверждения /claude_approve ${id} (режим RESERVE)`,
          fallbackChain: ['Claude Code CLI', 'OpenRouter (:free)', 'Ollama (Локально на Oracle A1)'],
        },
        createdAt: now,
        updatedAt: now,
      };
      this.state.tasks = [task, ...this.state.tasks];
      this.logAudit(
        'Claude Code Reserve',
        `CLAUDE_APPROVAL_REQUIRED #${id}`,
        'EXECUTE',
        'queued',
        `Задача #${id} ожидает /claude_approve ${id}`,
      );
      return { task };
    }

    const { provider, fallbackChain } = this.selectProvider(sensitive);
    provider.rpmUsed += 1;
    provider.rpdUsed += 1;

    const isSafeMode = this.state.systemMode === 'SAFE_MODE';
    const isWellbeingCrisis =
      department === 'Wellbeing' && /кризис|суицид|не хочу жить|помогите срочно/i.test(trimmed);

    let resultText = isSafeMode
      ? `Подготовлен черновик плана (SAFE_MODE — только чтение и черновики). Отдел: ${department}.`
      : `Маршрутизация через ${provider.name} (${provider.models[0]}). ${
          sensitive
            ? 'Чувствительные данные изолированы — выбран провайдер без обучения на промптах.'
            : 'Задача выполнена в рамках бесплатного лимита ($0.00).'
        }`;

    if (isWellbeingCrisis) {
      resultText =
        'Если вам сейчас тяжело или небезопасно: в Казахстане круглосуточная линия доверия 150, экстренные службы 112. Система работает как поддерживающий компаньон и не заменяет специалиста.';
    }

    const task: StudioTask = {
      id,
      request: trimmed,
      department,
      priority,
      status: isSafeMode ? 'paused' : 'completed',
      provider: provider.name,
      model: provider.models[0],
      sensitive,
      requiresClaudeApproval: false,
      attempts: 1,
      costUsd: 0,
      result: resultText,
      error: null,
      checkpoint: {
        step: isSafeMode ? 'Черновик в SAFE_MODE' : 'Выполнено и записано в SQLite',
        fallbackChain,
      },
      createdAt: now,
      updatedAt: now,
    };

    this.state.tasks = [task, ...this.state.tasks];
    this.logAudit(
      'Model Router',
      `TASK_EXEC #${id}`,
      isSafeMode ? 'READ' : 'WRITE',
      'allowed',
      `#${id} [${priority}/${department}] → ${provider.name} (${provider.models[0]}), стоимость $0.00`,
    );
    return { task };
  }

  updateTaskAction(
    taskId: number,
    action: 'pause' | 'resume' | 'cancel' | 'claude_approve',
  ): StudioTask {
    const idx = this.state.tasks.findIndex((t) => t.id === taskId);
    if (idx === -1) {
      throw new Error(`Задача #${taskId} не найдена.`);
    }

    const task = this.state.tasks[idx];
    const now = new Date().toISOString();

    if (action === 'pause') {
      task.status = 'paused';
      task.checkpoint.step = 'Приостановлено пользователем';
      task.updatedAt = now;
      this.logAudit('Owner', `TASK_PAUSE #${taskId}`, 'WRITE', 'allowed', 'Задача приостановлена');
    } else if (action === 'resume') {
      if (this.state.systemMode === 'EMERGENCY_STOP') {
        throw new Error('Невозможно возобновить задачу при активном EMERGENCY_STOP.');
      }
      task.status = 'running';
      task.checkpoint.step = 'Возобновлено в очереди исполнения';
      task.updatedAt = now;
      this.logAudit('Owner', `TASK_RESUME #${taskId}`, 'EXECUTE', 'allowed', 'Задача возвращена в очередь');
    } else if (action === 'cancel') {
      task.status = 'cancelled';
      task.checkpoint.step = 'Отменено пользователем';
      task.updatedAt = now;
      this.logAudit('Owner', `TASK_CANCEL #${taskId}`, 'DELETE', 'allowed', 'Задача отменена');
    } else if (action === 'claude_approve') {
      if (this.state.systemMode === 'EMERGENCY_STOP') {
        throw new Error('Отклонено: активен EMERGENCY_STOP.');
      }
      task.status = 'completed';
      task.requiresClaudeApproval = false;
      task.attempts += 1;
      task.result = 'Одобрено владельцем (/claude_approve): выполнено через официальный CLI claude -p в лимитах Claude Pro.';
      task.checkpoint.step = 'Подтверждено и выполнено';
      task.updatedAt = now;
      this.logAudit(
        'Owner (Claude Reserve)',
        `CLAUDE_APPROVE #${taskId}`,
        'EXECUTE',
        'allowed',
        `Владелец подтвердил запуск claude -p для задачи #${taskId}`,
      );
    }

    return task;
  }

  updateResourceStatus(
    resourceId: string,
    payload: { status?: 'unconfirmed' | 'active' | 'deferred'; trialExpiresAt?: string | null },
  ) {
    const resource = this.state.resources.find((r) => r.id === resourceId);
    if (!resource) {
      throw new Error(`Ресурс ${resourceId} не найден.`);
    }
    if (payload.status) {
      resource.status = payload.status;
    }
    if (payload.trialExpiresAt !== undefined) {
      resource.trialExpiresAt = payload.trialExpiresAt;
    }
    this.logAudit(
      'Resource Manager',
      `RESOURCE_UPDATE ${resource.name}`,
      'WRITE',
      'allowed',
      `Статус: ${resource.status}${resource.trialExpiresAt ? `, истекает ${resource.trialExpiresAt}` : ''}`,
    );
    return resource;
  }

  runCommand(rawInput: string): CommandResult {
    const input = rawInput.trim();
    if (!input) {
      return { reply: 'Введите команду (например, /help) или текст задачи.', state: this.state };
    }

    if (!input.startsWith('/')) {
      const { task } = this.createTask({ request: input });
      return {
        reply: `Задача #${task.id} принята (${task.department}, ${task.priority}). Статус: ${task.status}. Модель: ${task.provider} · ${task.model}.`,
        task,
        state: this.state,
      };
    }

    const [cmdRaw, ...args] = input.split(/\s+/);
    const cmd = cmdRaw.toLowerCase();
    const arg = args.join(' ').trim();

    switch (cmd) {
      case '/start':
      case '/help':
        return {
          reply:
            'Доступные команды MVP (docs/06-roadmap.md): /status, /health, /tasks, /cancel <id>, /pause <id>, /resume_task <id>, /stop, /resume, /emergency_stop, /model_mode <QUALITY_FIRST|BALANCED|COST_OPTIMIZED|LOCAL_FIRST|CLOUD_FIRST>, /claude_status, /claude_reserve, /claude_balanced, /claude_unrestricted, /claude_approve <id>, /resources, /trials, /budget. Любой текст без / создаёт задачу.',
          state: this.state,
        };

      case '/status':
        return {
          reply: `Система: ${this.state.systemMode} | Роутер: ${this.state.modelMode} | Claude: ${this.state.claudeMode} | Задач: ${this.state.tasks.length} | Бюджет: $${this.state.spentUsd.toFixed(2)} / $${this.state.monthlyBudgetUsd.toFixed(2)}.`,
          state: this.state,
        };

      case '/health':
        return {
          reply: `Healthcheck OK · Ядро активно с ${new Date(this.state.startedAt).toLocaleTimeString('ru-RU')} · Готовых провайдеров: ${this.state.providers.filter((p) => p.status === 'ready').length}/${this.state.providers.length}.`,
          state: this.state,
        };

      case '/tasks': {
        const lines = this.state.tasks
          .slice(0, 6)
          .map((t) => `#${t.id} [${t.priority}] ${t.status} · ${t.request.slice(0, 48)}`);
        return { reply: lines.join('\n') || 'Очередь задач пуста.', state: this.state };
      }

      case '/emergency_stop':
        this.setModes({ systemMode: 'EMERGENCY_STOP' });
        return {
          reply: 'EMERGENCY_STOP активирован: все активные задачи приостановлены, новые действия заблокированы. Для снятия введите /resume.',
          state: this.state,
        };

      case '/stop':
        this.setModes({ systemMode: 'SAFE_MODE' });
        return {
          reply: 'Переключено в SAFE_MODE (только чтение и черновики).',
          state: this.state,
        };

      case '/resume':
        this.setModes({ systemMode: 'FULL_AUTONOMY' });
        return {
          reply: 'Система возвращена в режим FULL_AUTONOMY.',
          state: this.state,
        };

      case '/model_mode': {
        const valid: ModelMode[] = [
          'QUALITY_FIRST',
          'BALANCED',
          'COST_OPTIMIZED',
          'LOCAL_FIRST',
          'CLOUD_FIRST',
        ];
        const next = arg.toUpperCase() as ModelMode;
        if (!valid.includes(next)) {
          return {
            reply: `Укажите режим: ${valid.join(', ')}`,
            state: this.state,
          };
        }
        this.setModes({ modelMode: next });
        return { reply: `Model Router переключён в ${next}.`, state: this.state };
      }

      case '/claude_status':
        return {
          reply: `Claude Code Reserve: режим ${this.state.claudeMode}. Ожидают /claude_approve: ${this.state.tasks.filter((t) => t.status === 'awaiting_approval').length}.`,
          state: this.state,
        };

      case '/claude_reserve':
        this.setModes({ claudeMode: 'RESERVE' });
        return { reply: 'Claude Code переключён в режим RESERVE (только критичные задачи или по /claude_approve).', state: this.state };

      case '/claude_balanced':
        this.setModes({ claudeMode: 'BALANCED' });
        return { reply: 'Claude Code переключён в режим BALANCED.', state: this.state };

      case '/claude_unrestricted':
        this.setModes({ claudeMode: 'UNRESTRICTED' });
        return { reply: 'Claude Code переключён в режим UNRESTRICTED (в пределах лимита подписки Pro).', state: this.state };

      case '/claude_approve': {
        const id = Number(arg);
        if (!Number.isFinite(id)) return { reply: 'Укажите ID задачи: /claude_approve 102', state: this.state };
        const task = this.updateTaskAction(id, 'claude_approve');
        return { reply: `Задача #${task.id} подтверждена и выполнена.`, task, state: this.state };
      }

      case '/pause': {
        const id = Number(arg);
        if (!Number.isFinite(id)) return { reply: 'Укажите ID задачи: /pause 103', state: this.state };
        const task = this.updateTaskAction(id, 'pause');
        return { reply: `Задача #${task.id} приостановлена.`, task, state: this.state };
      }

      case '/resume_task': {
        const id = Number(arg);
        if (!Number.isFinite(id)) return { reply: 'Укажите ID задачи: /resume_task 103', state: this.state };
        const task = this.updateTaskAction(id, 'resume');
        return { reply: `Задача #${task.id} возвращена в работу.`, task, state: this.state };
      }

      case '/cancel': {
        const id = Number(arg);
        if (!Number.isFinite(id)) return { reply: 'Укажите ID задачи: /cancel 103', state: this.state };
        const task = this.updateTaskAction(id, 'cancel');
        return { reply: `Задача #${task.id} отменена.`, task, state: this.state };
      }

      case '/resources': {
        const active = this.state.resources.filter((r) => r.status === 'active').length;
        return {
          reply: `Ресурсов в реестре: ${this.state.resources.length} (подтверждено активных: ${active}). Неподтверждённые ресурсы не считаются доступными.`,
          state: this.state,
        };
      }

      case '/trials': {
        const withDates = this.state.resources.filter((r) => r.trialExpiresAt);
        return {
          reply:
            withDates.length > 0
              ? `Активные триалы: ${withDates.map((r) => `${r.name} (до ${r.trialExpiresAt})`).join('; ')}. Напоминания за 7 дн, 3 дн и 24 ч.`
              : 'Даты триалов ещё не активированы (GCP $300 и Azure $100 ожидают подтверждения).',
          state: this.state,
        };
      }

      case '/budget':
        return {
          reply: `Месячный бюджет: $${this.state.monthlyBudgetUsd.toFixed(2)} | Лимит на задачу: $${this.state.perTaskBudgetUsd.toFixed(2)} | Израсходовано: $${this.state.spentUsd.toFixed(2)}. Любой платный вызов требует подтверждения.`,
          state: this.state,
        };

      default:
        return {
          reply: `Неизвестная команда ${cmd}. Введите /help для списка команд.`,
          state: this.state,
        };
    }
  }
}

export const studioEngine = new StudioEngine();
