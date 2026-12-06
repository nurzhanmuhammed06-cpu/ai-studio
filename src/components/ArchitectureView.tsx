import { useState } from 'react';
import type { StudioState } from '../types.ts';

interface ArchitectureViewProps {
  state: StudioState;
}

export function ArchitectureView({ state }: ArchitectureViewProps) {
  const [subTab, setSubTab] = useState<'modules' | 'integrations' | 'roadmap'>('modules');

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 className="text-base font-semibold text-slate-900">
            Архитектура модульного монолита и дорожная карта
          </h2>
          <p className="text-xs text-slate-500 mt-0.5">
            24 модуля ядра (docs/02-architecture.md) · Integration Matrix · Фазы 0–11 и Acceptance Tests
          </p>
        </div>

        <div className="flex items-center gap-1 p-1 bg-slate-200/70 rounded-md">
          {(
            [
              ['modules', '24 модуля'],
              ['integrations', 'Integration Matrix'],
              ['roadmap', 'Roadmap и тесты'],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setSubTab(key)}
              className={`px-3 py-1.5 text-xs font-medium rounded transition-colors whitespace-nowrap shrink-0 ${
                subTab === key
                  ? 'bg-white text-slate-900 shadow-xs'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {subTab === 'modules' && (
        <section className="bg-white border border-slate-200 rounded-lg overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="border-b border-slate-200 bg-slate-50 text-xs font-medium text-slate-600">
                  <th className="py-2.5 px-4">#</th>
                  <th className="py-2.5 px-4">Компонент</th>
                  <th className="py-2.5 px-4">Модуль в коде</th>
                  <th className="py-2.5 px-4">Фаза</th>
                  <th className="py-2.5 px-4">Статус</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200 text-xs">
                {state.modules.map((mod) => (
                  <tr key={mod.index} className="hover:bg-slate-50/70">
                    <td className="py-2.5 px-4 font-mono text-slate-500 tabular-nums">{mod.index}</td>
                    <td className="py-2.5 px-4 font-medium text-slate-900">{mod.name}</td>
                    <td className="py-2.5 px-4 font-mono text-slate-600">{mod.modulePath}</td>
                    <td className="py-2.5 px-4 text-slate-600 tabular-nums">{mod.phase}</td>
                    <td className="py-2.5 px-4 whitespace-nowrap">
                      <span
                        className={
                          mod.status === 'ready'
                            ? 'text-emerald-700 font-medium'
                            : mod.status === 'partial'
                              ? 'text-amber-700 font-medium'
                              : 'text-slate-500'
                        }
                      >
                        {mod.status === 'ready'
                          ? 'Готово в ядре'
                          : mod.status === 'partial'
                            ? 'Базовая версия'
                            : 'Запланировано'}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {subTab === 'integrations' && (
        <section className="bg-white border border-slate-200 rounded-lg overflow-hidden">
          <div className="px-5 py-3 border-b border-slate-200 text-xs text-slate-600">
            Обозначения: S — Supported · P — Partially · N — Not Supported · RP — Requires Permission · R — Restricted
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="border-b border-slate-200 bg-slate-50 text-xs font-medium text-slate-600">
                  <th className="py-2.5 px-4">Платформа</th>
                  <th className="py-2.5 px-4">Официальный путь</th>
                  <th className="py-2.5 px-3">Чтение</th>
                  <th className="py-2.5 px-3">Поиск</th>
                  <th className="py-2.5 px-3">Отправка</th>
                  <th className="py-2.5 px-3">Фаза</th>
                  <th className="py-2.5 px-4">Ограничения</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200 text-xs">
                {state.integrations.map((row) => (
                  <tr key={row.platform} className="hover:bg-slate-50/70">
                    <td className="py-2.5 px-4 font-medium text-slate-900 whitespace-nowrap">{row.platform}</td>
                    <td className="py-2.5 px-4 text-slate-700">{row.officialPath}</td>
                    <td className="py-2.5 px-3 font-mono text-slate-700">{row.read}</td>
                    <td className="py-2.5 px-3 font-mono text-slate-700">{row.search}</td>
                    <td className="py-2.5 px-3 font-mono text-slate-700">{row.send}</td>
                    <td className="py-2.5 px-3 tabular-nums text-slate-600">{row.phase}</td>
                    <td className="py-2.5 px-4 text-slate-600">{row.constraints}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {subTab === 'roadmap' && (
        <div className="space-y-6">
          <section className="bg-white border border-slate-200 rounded-lg overflow-hidden">
            <div className="px-5 py-4 border-b border-slate-200">
              <h3 className="text-sm font-semibold text-slate-900">План разработки (Phase 0–11)</h3>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-slate-200 bg-slate-50 text-xs font-medium text-slate-600">
                    <th className="py-2.5 px-4">Фаза</th>
                    <th className="py-2.5 px-4">Содержание</th>
                    <th className="py-2.5 px-4">Срок</th>
                    <th className="py-2.5 px-4">Статус</th>
                    <th className="py-2.5 px-4">Блокер</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200 text-xs">
                  {state.roadmap.map((item) => (
                    <tr key={item.phase} className="hover:bg-slate-50/70">
                      <td className="py-3 px-4 font-semibold text-slate-900 whitespace-nowrap">
                        {item.phase} · {item.title}
                      </td>
                      <td className="py-3 px-4 text-slate-600">{item.scope}</td>
                      <td className="py-3 px-4 text-slate-700 whitespace-nowrap tabular-nums">{item.estimate}</td>
                      <td className="py-3 px-4 whitespace-nowrap">
                        <span
                          className={
                            item.status === 'done'
                              ? 'text-emerald-700 font-medium'
                              : item.status === 'in_progress'
                                ? 'text-blue-700 font-medium'
                                : 'text-slate-500'
                          }
                        >
                          {item.status === 'done'
                            ? 'Готово'
                            : item.status === 'in_progress'
                              ? 'В работе'
                              : 'Ожидает'}
                        </span>
                      </td>
                      <td className="py-3 px-4 text-slate-500">{item.blocker}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="bg-white border border-slate-200 rounded-lg overflow-hidden">
            <div className="px-5 py-4 border-b border-slate-200">
              <h3 className="text-sm font-semibold text-slate-900">Acceptance Tests (Раздел 34)</h3>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-slate-200 bg-slate-50 text-xs font-medium text-slate-600">
                    <th className="py-2.5 px-4">ID</th>
                    <th className="py-2.5 px-4">Тест</th>
                    <th className="py-2.5 px-4">Фаза</th>
                    <th className="py-2.5 px-4">Статус</th>
                    <th className="py-2.5 px-4">Примечание</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200 text-xs">
                  {state.acceptanceTests.map((test) => (
                    <tr key={test.id}>
                      <td className="py-2.5 px-4 font-mono text-slate-600">{test.id}</td>
                      <td className="py-2.5 px-4 font-medium text-slate-900">{test.name}</td>
                      <td className="py-2.5 px-4 text-slate-600 tabular-nums">{test.phase}</td>
                      <td className="py-2.5 px-4 whitespace-nowrap">
                        <span
                          className={
                            test.status === 'passed'
                              ? 'text-emerald-700 font-medium'
                              : test.status === 'partial'
                                ? 'text-amber-700 font-medium'
                                : 'text-slate-500'
                          }
                        >
                          {test.status === 'passed'
                            ? 'Пройден'
                            : test.status === 'partial'
                              ? 'Частично'
                              : 'Ожидает деплоя'}
                        </span>
                      </td>
                      <td className="py-2.5 px-4 text-slate-600">{test.notes}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      )}
    </div>
  );
}
