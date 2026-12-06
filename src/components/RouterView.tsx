import type { ClaudeMode, ModelMode, StudioState } from '../types.ts';

interface RouterViewProps {
  state: StudioState;
  onModelModeChange: (mode: ModelMode) => Promise<void>;
  onClaudeModeChange: (mode: ClaudeMode) => Promise<void>;
}

const MODEL_MODES: Array<{ id: ModelMode; label: string; desc: string }> = [
  { id: 'QUALITY_FIRST', label: 'QUALITY_FIRST', desc: 'Приоритет лучшей доступной бесплатной модели с fallback' },
  { id: 'BALANCED', label: 'BALANCED', desc: 'Равномерное распределение RPD по провайдерам' },
  { id: 'COST_OPTIMIZED', label: 'COST_OPTIMIZED', desc: 'Максимальная экономия дневных лимитов, минимум токенов' },
  { id: 'LOCAL_FIRST', label: 'LOCAL_FIRST', desc: 'Сначала локальный Ollama на Oracle A1, облако как fallback' },
  { id: 'CLOUD_FIRST', label: 'CLOUD_FIRST', desc: 'Сначала быстрые облачные API, локальная модель в конце' },
];

const CLAUDE_MODES: Array<{ id: ClaudeMode; label: string; desc: string }> = [
  { id: 'RESERVE', label: 'RESERVE', desc: 'По умолчанию: запуск claude -p только для P0 или после /claude_approve' },
  { id: 'BALANCED', label: 'BALANCED', desc: 'Разрешено для сложных задач разработки и ревью' },
  { id: 'UNRESTRICTED', label: 'UNRESTRICTED', desc: 'Свободный доступ в пределах лимита подписки Claude Pro' },
];

export function RouterView({ state, onModelModeChange, onClaudeModeChange }: RouterViewProps) {
  return (
    <div className="space-y-6">
      {/* Mode selectors */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <section className="bg-white border border-slate-200 rounded-lg p-5 space-y-4">
          <div>
            <h2 className="text-base font-semibold text-slate-900">Режим Model Router</h2>
            <p className="text-xs text-slate-500 mt-0.5">
              Один OpenAI-совместимый адаптер с автоматическим fallback и учётом RPM/RPD
            </p>
          </div>
          <div className="space-y-2">
            {MODEL_MODES.map((m) => {
              const active = state.modelMode === m.id;
              return (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => onModelModeChange(m.id)}
                  className={`w-full text-left px-3.5 py-2.5 rounded-md border transition-colors ${
                    active
                      ? 'border-blue-600 bg-blue-50/60'
                      : 'border-slate-200 hover:bg-slate-50'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-xs font-semibold text-slate-900">{m.label}</span>
                    <span className={`text-xs font-medium ${active ? 'text-blue-700' : 'text-slate-400'}`}>
                      {active ? 'Активен' : 'Выбрать'}
                    </span>
                  </div>
                  <p className="text-xs text-slate-600 mt-1">{m.desc}</p>
                </button>
              );
            })}
          </div>
        </section>

        <section className="bg-white border border-slate-200 rounded-lg p-5 space-y-4">
          <div>
            <h2 className="text-base font-semibold text-slate-900">Claude Code Reserve</h2>
            <p className="text-xs text-slate-500 mt-0.5">
              Официальный CLI (claude -p) в пределах подписки Claude Pro без платных API-ключей
            </p>
          </div>
          <div className="space-y-2">
            {CLAUDE_MODES.map((m) => {
              const active = state.claudeMode === m.id;
              return (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => onClaudeModeChange(m.id)}
                  className={`w-full text-left px-3.5 py-2.5 rounded-md border transition-colors ${
                    active
                      ? 'border-blue-600 bg-blue-50/60'
                      : 'border-slate-200 hover:bg-slate-50'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-xs font-semibold text-slate-900">{m.label}</span>
                    <span className={`text-xs font-medium ${active ? 'text-blue-700' : 'text-slate-400'}`}>
                      {active ? 'Активен' : 'Выбрать'}
                    </span>
                  </div>
                  <p className="text-xs text-slate-600 mt-1">{m.desc}</p>
                </button>
              );
            })}
          </div>

          <div className="border-t border-slate-200 pt-3 text-xs text-slate-600 leading-relaxed">
            Правило приватности (docs/01 · §4, §12): чувствительные данные (финансы, личные переписки,
            психологическая поддержка) автоматически исключаются из маршрутизации к провайдерам, которые
            обучаются на промптах.
          </div>
        </section>
      </div>

      {/* Providers table */}
      <section className="bg-white border border-slate-200 rounded-lg overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-200">
          <h2 className="text-base font-semibold text-slate-900">Реестр бесплатных AI-провайдеров</h2>
          <p className="text-xs text-slate-500 mt-0.5">
            Лимиты бесплатных тарифов из отчёта Phase 0 (подлежат периодической сверке Resource Manager)
          </p>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50 text-xs font-medium text-slate-600">
                <th className="py-2.5 px-4">Провайдер</th>
                <th className="py-2.5 px-4">Модели</th>
                <th className="py-2.5 px-4">Лимиты RPM / RPD</th>
                <th className="py-2.5 px-4 text-right">Использовано</th>
                <th className="py-2.5 px-4">Обучение на данных</th>
                <th className="py-2.5 px-4">Статус</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200 text-xs">
              {state.providers.map((p) => (
                <tr key={p.id} className="hover:bg-slate-50/70">
                  <td className="py-3 px-4 align-top">
                    <p className="font-semibold text-slate-900 text-sm">{p.name}</p>
                    <p className="text-slate-500 mt-0.5">{p.notes}</p>
                  </td>
                  <td className="py-3 px-4 font-mono text-slate-700 align-top">
                    {p.models.join(', ')}
                  </td>
                  <td className="py-3 px-4 text-slate-700 tabular-nums align-top whitespace-nowrap">
                    {p.local ? 'Без RPM' : `${p.rpmLimit} RPM`} · {p.rpdLimit}
                  </td>
                  <td className="py-3 px-4 text-right font-mono tabular-nums text-slate-800 align-top whitespace-nowrap">
                    {p.rpdUsed} запр.
                  </td>
                  <td className="py-3 px-4 align-top whitespace-nowrap">
                    <span className={p.trainsOnPrompts ? 'text-amber-700 font-medium' : 'text-emerald-700 font-medium'}>
                      {p.trainsOnPrompts ? 'Да (блок для приватного)' : 'Нет'}
                    </span>
                  </td>
                  <td className="py-3 px-4 align-top whitespace-nowrap">
                    <span
                      className={
                        p.status === 'ready'
                          ? 'text-emerald-700 font-medium'
                          : p.status === 'rate_limited'
                            ? 'text-red-700 font-medium'
                            : 'text-slate-500'
                      }
                    >
                      {p.status === 'ready'
                        ? 'Готов'
                        : p.status === 'rate_limited'
                          ? 'Лимит исчерпан'
                          : 'Нужен ключ'}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
