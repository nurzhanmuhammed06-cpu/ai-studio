import { useState, type FormEvent } from 'react';
import { Send, Pause, Play, X, Check } from 'lucide-react';
import type { Department, Priority, StudioState, StudioTask, SystemMode } from '../types.ts';

interface ConsoleViewProps {
  state: StudioState;
  onRunCommand: (command: string) => Promise<string>;
  onCreateTask: (payload: {
    request: string;
    priority: Priority;
    department: Department;
    useClaude: boolean;
  }) => Promise<void>;
  onTaskAction: (id: number, action: 'pause' | 'resume' | 'cancel' | 'claude_approve') => Promise<void>;
  onSystemModeChange: (mode: SystemMode) => Promise<void>;
}

const DEPARTMENTS: Department[] = [
  'Core',
  'Education',
  'GameDev',
  'Freelance',
  'YouTube',
  'Life',
  'Finance',
  'Wellbeing',
  'Decisions',
];

const QUICK_COMMANDS = ['/status', '/health', '/tasks', '/budget', '/resources', '/help'];

function statusLabel(status: StudioTask['status']): { text: string; tone: string } {
  switch (status) {
    case 'completed':
      return { text: 'Выполнено', tone: 'text-emerald-700' };
    case 'running':
      return { text: 'В работе', tone: 'text-blue-700' };
    case 'pending':
      return { text: 'В очереди', tone: 'text-slate-600' };
    case 'paused':
      return { text: 'Пауза', tone: 'text-amber-700' };
    case 'awaiting_approval':
      return { text: 'Ждёт /claude_approve', tone: 'text-amber-700' };
    case 'cancelled':
      return { text: 'Отменено', tone: 'text-red-700' };
  }
}

export function ConsoleView({
  state,
  onRunCommand,
  onCreateTask,
  onTaskAction,
  onSystemModeChange,
}: ConsoleViewProps) {
  const [commandInput, setCommandInput] = useState('');
  const [commandHistory, setCommandHistory] = useState<Array<{ input: string; reply: string }>>([
    {
      input: '/status',
      reply: `Система: ${state.systemMode} | Роутер: ${state.modelMode} | Claude: ${state.claudeMode} | Бюджет: $${state.spentUsd.toFixed(2)} / $${state.monthlyBudgetUsd.toFixed(2)}.`,
    },
  ]);
  const [taskRequest, setTaskRequest] = useState('');
  const [priority, setPriority] = useState<Priority>('P2');
  const [department, setDepartment] = useState<Department>('Core');
  const [useClaude, setUseClaude] = useState(false);
  const [filterStatus, setFilterStatus] = useState<'all' | 'active' | 'completed'>('all');
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  async function handleCommandSubmit(e: FormEvent) {
    e.preventDefault();
    const trimmed = commandInput.trim();
    if (!trimmed) return;
    setErrorMsg(null);
    setSubmitting(true);
    try {
      const reply = await onRunCommand(trimmed);
      setCommandHistory((prev) => [{ input: trimmed, reply }, ...prev].slice(0, 8));
      setCommandInput('');
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Ошибка команды');
    } finally {
      setSubmitting(false);
    }
  }

  async function handleTaskSubmit(e: FormEvent) {
    e.preventDefault();
    if (!taskRequest.trim()) return;
    setErrorMsg(null);
    setSubmitting(true);
    try {
      await onCreateTask({ request: taskRequest.trim(), priority, department, useClaude });
      setTaskRequest('');
      setUseClaude(false);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Не удалось создать задачу');
    } finally {
      setSubmitting(false);
    }
  }

  const filteredTasks = state.tasks.filter((task) => {
    if (filterStatus === 'active') {
      return (
        task.status === 'running' ||
        task.status === 'pending' ||
        task.status === 'awaiting_approval' ||
        task.status === 'paused'
      );
    }
    if (filterStatus === 'completed') {
      return task.status === 'completed' || task.status === 'cancelled';
    }
    return true;
  });

  const activeCount = state.tasks.filter(
    (t) => t.status === 'running' || t.status === 'pending' || t.status === 'awaiting_approval',
  ).length;
  const readyProviders = state.providers.filter((p) => p.status === 'ready').length;

  return (
    <div className="space-y-6">
      {/* KPI summary strip */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="bg-white border border-slate-200 rounded-lg p-4">
          <p className="text-xs font-medium text-slate-500">Режим системы</p>
          <p
            className={`mt-1.5 text-base font-semibold tracking-tight ${
              state.systemMode === 'EMERGENCY_STOP'
                ? 'text-red-700'
                : state.systemMode === 'SAFE_MODE'
                  ? 'text-amber-700'
                  : 'text-slate-900'
            }`}
          >
            {state.systemMode}
          </p>
          <p className="mt-1 text-xs text-slate-500">Owner whitelist · {state.ownerWhitelistCount} ID</p>
        </div>

        <div className="bg-white border border-slate-200 rounded-lg p-4">
          <p className="text-xs font-medium text-slate-500">Очередь задач</p>
          <p className="mt-1.5 text-base font-semibold text-slate-900 tabular-nums">
            {activeCount} активных · {state.tasks.length} всего
          </p>
          <p className="mt-1 text-xs text-slate-500">Приоритеты P0–P3 · SQLite checkpoints</p>
        </div>

        <div className="bg-white border border-slate-200 rounded-lg p-4">
          <p className="text-xs font-medium text-slate-500">Model Router</p>
          <p className="mt-1.5 text-base font-semibold text-slate-900">{state.modelMode}</p>
          <p className="mt-1 text-xs text-slate-500 tabular-nums">
            {readyProviders}/{state.providers.length} бесплатных провайдеров готовы
          </p>
        </div>

        <div className="bg-white border border-slate-200 rounded-lg p-4">
          <p className="text-xs font-medium text-slate-500">Месячный бюджет</p>
          <p className="mt-1.5 text-base font-semibold text-emerald-700 tabular-nums font-mono">
            ${state.spentUsd.toFixed(2)} / ${state.monthlyBudgetUsd.toFixed(2)}
          </p>
          <p className="mt-1 text-xs text-slate-500">Платные вызовы заблокированы</p>
        </div>
      </div>

      {errorMsg && (
        <div className="bg-red-50 border border-red-200 text-red-800 rounded-lg px-4 py-3 text-sm">
          {errorMsg}
        </div>
      )}

      {/* Command Terminal + Task Creation */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 items-start">
        <section className="bg-white border border-slate-200 rounded-lg p-5 space-y-4">
          <div className="flex items-center justify-between gap-4">
            <div>
              <h2 className="text-base font-semibold text-slate-900">Telegram Control Center</h2>
              <p className="text-xs text-slate-500 mt-0.5">
                Команды MVP (/status, /model_mode, /claude_approve) или произвольный запрос
              </p>
            </div>
            <div className="flex items-center gap-1 bg-slate-100 p-1 rounded-md">
              {(['FULL_AUTONOMY', 'SAFE_MODE', 'MAINTENANCE'] as SystemMode[]).map((mode) => (
                <button
                  key={mode}
                  type="button"
                  onClick={() => onSystemModeChange(mode)}
                  className={`px-2 py-1 text-xs font-medium rounded transition-colors whitespace-nowrap shrink-0 ${
                    state.systemMode === mode
                      ? 'bg-white text-slate-900 shadow-xs'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  {mode === 'FULL_AUTONOMY' ? 'Auto' : mode === 'SAFE_MODE' ? 'Safe' : 'Maint'}
                </button>
              ))}
            </div>
          </div>

          <form onSubmit={handleCommandSubmit} className="flex gap-2">
            <input
              type="text"
              value={commandInput}
              onChange={(e) => setCommandInput(e.target.value)}
              placeholder="Введите /status, /claude_approve 102 или текст задачи..."
              className="flex-1 min-w-0 px-3 py-2 text-sm font-mono bg-slate-50 border border-slate-200 rounded-md focus:outline-none focus:ring-2 focus:ring-blue-600 focus:bg-white"
            />
            <button
              type="submit"
              disabled={submitting}
              className="inline-flex items-center gap-1.5 px-4 py-2 text-sm font-medium text-white bg-slate-900 rounded-md hover:bg-slate-800 disabled:opacity-50 whitespace-nowrap shrink-0"
            >
              <Send className="w-3.5 h-3.5" />
              Выполнить
            </button>
          </form>

          <div className="flex flex-wrap gap-1.5">
            {QUICK_COMMANDS.map((cmd) => (
              <button
                key={cmd}
                type="button"
                onClick={async () => {
                  setErrorMsg(null);
                  const reply = await onRunCommand(cmd);
                  setCommandHistory((prev) => [{ input: cmd, reply }, ...prev].slice(0, 8));
                }}
                className="px-2.5 py-1 text-xs font-mono text-slate-700 bg-slate-100 hover:bg-slate-200 rounded transition-colors whitespace-nowrap shrink-0"
              >
                {cmd}
              </button>
            ))}
          </div>

          <div className="border-t border-slate-200 pt-3 space-y-2.5 max-h-56 overflow-y-auto">
            {commandHistory.map((item, idx) => (
              <div key={`${item.input}-${idx}`} className="text-xs space-y-1">
                <p className="font-mono font-medium text-slate-900">&gt; {item.input}</p>
                <p className="text-slate-600 whitespace-pre-line leading-relaxed">{item.reply}</p>
              </div>
            ))}
          </div>
        </section>

        <section className="bg-white border border-slate-200 rounded-lg p-5 space-y-4">
          <div>
            <h2 className="text-base font-semibold text-slate-900">Постановка задачи в Task Engine</h2>
            <p className="text-xs text-slate-500 mt-0.5">
              Автоматический выбор модели с учётом приватности, режима роутера и Claude Code Reserve
            </p>
          </div>

          <form onSubmit={handleTaskSubmit} className="space-y-3">
            <textarea
              rows={3}
              value={taskRequest}
              onChange={(e) => setTaskRequest(e.target.value)}
              placeholder="Например: разобрать PDF-выписку Kaspi за ноябрь или составить план подготовки к экзамену"
              className="w-full px-3 py-2 text-sm bg-slate-50 border border-slate-200 rounded-md focus:outline-none focus:ring-2 focus:ring-blue-600 focus:bg-white"
            />

            <div className="grid grid-cols-2 gap-3">
              <label className="block space-y-1">
                <span className="text-xs font-medium text-slate-600">Отдел</span>
                <select
                  value={department}
                  onChange={(e) => setDepartment(e.target.value as Department)}
                  className="w-full px-2.5 py-2 text-sm bg-white border border-slate-200 rounded-md focus:outline-none focus:ring-2 focus:ring-blue-600"
                >
                  {DEPARTMENTS.map((dept) => (
                    <option key={dept} value={dept}>
                      {dept}
                    </option>
                  ))}
                </select>
              </label>

              <label className="block space-y-1">
                <span className="text-xs font-medium text-slate-600">Приоритет</span>
                <select
                  value={priority}
                  onChange={(e) => setPriority(e.target.value as Priority)}
                  className="w-full px-2.5 py-2 text-sm bg-white border border-slate-200 rounded-md focus:outline-none focus:ring-2 focus:ring-blue-600"
                >
                  <option value="P0">P0 · Критический</option>
                  <option value="P1">P1 · Высокий</option>
                  <option value="P2">P2 · Обычный</option>
                  <option value="P3">P3 · Фоновый</option>
                </select>
              </label>
            </div>

            <div className="flex items-center justify-between gap-4 pt-1">
              <label className="inline-flex items-center gap-2 text-xs text-slate-700 cursor-pointer">
                <input
                  type="checkbox"
                  checked={useClaude}
                  onChange={(e) => setUseClaude(e.target.checked)}
                  className="rounded border-slate-300 text-blue-600 focus:ring-blue-600"
                />
                Запросить Claude Code (claude -p)
              </label>

              <button
                type="submit"
                disabled={submitting || !taskRequest.trim()}
                className="px-4 py-2 text-sm font-medium text-white bg-blue-600 rounded-md hover:bg-blue-700 disabled:opacity-50 whitespace-nowrap shrink-0"
              >
                Добавить задачу
              </button>
            </div>
          </form>
        </section>
      </div>

      {/* Task Queue Table */}
      <section className="bg-white border border-slate-200 rounded-lg overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-4 px-5 py-4 border-b border-slate-200">
          <div>
            <h2 className="text-base font-semibold text-slate-900">Очередь Task Engine</h2>
            <p className="text-xs text-slate-500 mt-0.5">
              Состояние задач, маршрутизация провайдеров и подтверждения Claude Code
            </p>
          </div>
          <div className="flex items-center gap-1 p-1 bg-slate-100 rounded-md">
            {(
              [
                ['all', 'Все'],
                ['active', 'Активные'],
                ['completed', 'Завершённые'],
              ] as const
            ).map(([key, label]) => (
              <button
                key={key}
                type="button"
                onClick={() => setFilterStatus(key)}
                className={`px-3 py-1 text-xs font-medium rounded transition-colors whitespace-nowrap shrink-0 ${
                  filterStatus === key
                    ? 'bg-white text-slate-900 shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50 text-xs font-medium text-slate-600">
                <th className="py-2.5 px-4">ID</th>
                <th className="py-2.5 px-4">Задача и результат</th>
                <th className="py-2.5 px-4">Отдел</th>
                <th className="py-2.5 px-4">Провайдер / модель</th>
                <th className="py-2.5 px-4">Статус</th>
                <th className="py-2.5 px-4 text-right">Действия</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200 text-sm">
              {filteredTasks.length === 0 ? (
                <tr>
                  <td colSpan={6} className="py-8 text-center text-sm text-slate-500">
                    Задач в выбранном фильтре пока нет.
                  </td>
                </tr>
              ) : (
                filteredTasks.map((task) => {
                  const st = statusLabel(task.status);
                  return (
                    <tr key={task.id} className="hover:bg-slate-50/70">
                      <td className="py-3 px-4 font-mono text-xs text-slate-700 tabular-nums align-top whitespace-nowrap">
                        #{task.id} · {task.priority}
                      </td>
                      <td className="py-3 px-4 align-top max-w-md">
                        <p className="font-medium text-slate-900 leading-snug">{task.request}</p>
                        {task.result && (
                          <p className="mt-1 text-xs text-slate-600 leading-relaxed">{task.result}</p>
                        )}
                        <p className="mt-1 text-xs text-slate-400">
                          {task.checkpoint.step}
                          {task.sensitive ? ' · Изолировано (приватные данные)' : ''}
                        </p>
                      </td>
                      <td className="py-3 px-4 text-xs text-slate-700 align-top whitespace-nowrap">
                        {task.department}
                      </td>
                      <td className="py-3 px-4 text-xs text-slate-700 align-top">
                        <p className="font-medium text-slate-800">{task.provider}</p>
                        <p className="font-mono text-slate-500">{task.model}</p>
                      </td>
                      <td className={`py-3 px-4 text-xs font-medium align-top whitespace-nowrap ${st.tone}`}>
                        {st.text}
                      </td>
                      <td className="py-3 px-4 text-right align-top whitespace-nowrap">
                        <div className="inline-flex items-center gap-1">
                          {task.status === 'awaiting_approval' && (
                            <button
                              type="button"
                              title="Подтвердить /claude_approve"
                              onClick={() => onTaskAction(task.id, 'claude_approve')}
                              className="inline-flex items-center gap-1 px-2.5 py-1 text-xs font-medium text-white bg-blue-600 hover:bg-blue-700 rounded"
                            >
                              <Check className="w-3.5 h-3.5" />
                              Одобрить
                            </button>
                          )}
                          {(task.status === 'running' || task.status === 'pending') && (
                            <button
                              type="button"
                              title="Приостановить"
                              onClick={() => onTaskAction(task.id, 'pause')}
                              className="p-1.5 text-slate-600 hover:text-slate-900 hover:bg-slate-100 rounded"
                            >
                              <Pause className="w-3.5 h-3.5" />
                            </button>
                          )}
                          {task.status === 'paused' && (
                            <button
                              type="button"
                              title="Возобновить"
                              onClick={() => onTaskAction(task.id, 'resume')}
                              className="p-1.5 text-slate-600 hover:text-slate-900 hover:bg-slate-100 rounded"
                            >
                              <Play className="w-3.5 h-3.5" />
                            </button>
                          )}
                          {task.status !== 'completed' && task.status !== 'cancelled' && (
                            <button
                              type="button"
                              title="Отменить"
                              onClick={() => onTaskAction(task.id, 'cancel')}
                              className="p-1.5 text-slate-500 hover:text-red-700 hover:bg-red-50 rounded"
                            >
                              <X className="w-3.5 h-3.5" />
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Security Audit Log */}
      <section className="bg-white border border-slate-200 rounded-lg overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-200">
          <h2 className="text-base font-semibold text-slate-900">Журнал аудита (Security Manager)</h2>
          <p className="text-xs text-slate-500 mt-0.5">
            Каждое действие с побочным эффектом фиксируется с уровнем прав READ–ADMIN
          </p>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50 text-xs font-medium text-slate-600">
                <th className="py-2 px-4">Время</th>
                <th className="py-2 px-4">Инициатор</th>
                <th className="py-2 px-4">Событие</th>
                <th className="py-2 px-4">Право</th>
                <th className="py-2 px-4">Результат</th>
                <th className="py-2 px-4">Детали</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200 text-xs">
              {state.auditLog.slice(0, 12).map((entry) => (
                <tr key={entry.id}>
                  <td className="py-2.5 px-4 font-mono text-slate-500 tabular-nums whitespace-nowrap">
                    {new Date(entry.timestamp).toLocaleTimeString('ru-RU')}
                  </td>
                  <td className="py-2.5 px-4 text-slate-800 whitespace-nowrap">{entry.actor}</td>
                  <td className="py-2.5 px-4 font-mono text-slate-700 whitespace-nowrap">{entry.action}</td>
                  <td className="py-2.5 px-4 font-mono text-slate-600 whitespace-nowrap">{entry.permission}</td>
                  <td
                    className={`py-2.5 px-4 font-medium whitespace-nowrap ${
                      entry.outcome === 'blocked'
                        ? 'text-red-700'
                        : entry.outcome === 'queued'
                          ? 'text-amber-700'
                          : 'text-emerald-700'
                    }`}
                  >
                    {entry.outcome === 'blocked'
                      ? 'Заблокировано'
                      : entry.outcome === 'queued'
                        ? 'Ожидает'
                        : 'Разрешено'}
                  </td>
                  <td className="py-2.5 px-4 text-slate-600">{entry.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
