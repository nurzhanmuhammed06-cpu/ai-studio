import { useState } from 'react';
import type { ResourceEntry, StudioState } from '../types.ts';

interface ResourcesViewProps {
  state: StudioState;
  onUpdateResource: (
    id: string,
    payload: { status?: ResourceEntry['status']; trialExpiresAt?: string | null },
  ) => Promise<void>;
}

export function ResourcesView({ state, onUpdateResource }: ResourcesViewProps) {
  const [editingDateId, setEditingDateId] = useState<string | null>(null);
  const [dateDraft, setDateDraft] = useState('');

  return (
    <div className="space-y-6">
      {/* Budget guardrails */}
      <section className="bg-white border border-slate-200 rounded-lg p-5">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <h2 className="text-base font-semibold text-slate-900">Бюджетные ограничения (app/config.py)</h2>
            <p className="text-xs text-slate-500 mt-0.5">
              Цель Phase 1–3: $0/мес. Любой платный вызов блокируется до явного подтверждения владельца.
            </p>
          </div>
          <div className="flex items-center gap-6 text-sm tabular-nums">
            <div>
              <p className="text-xs text-slate-500">Месячный лимит</p>
              <p className="font-mono font-semibold text-slate-900">${state.monthlyBudgetUsd.toFixed(2)}</p>
            </div>
            <div>
              <p className="text-xs text-slate-500">Лимит на задачу</p>
              <p className="font-mono font-semibold text-slate-900">${state.perTaskBudgetUsd.toFixed(2)}</p>
            </div>
            <div>
              <p className="text-xs text-slate-500">Пороги алертов</p>
              <p className="font-mono font-semibold text-slate-900">50% · 80% · 100%</p>
            </div>
          </div>
        </div>
      </section>

      {/* Resource Registry + Trial Manager */}
      <section className="bg-white border border-slate-200 rounded-lg overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-200">
          <h2 className="text-base font-semibold text-slate-900">Resource Registry и Trial Manager</h2>
          <p className="text-xs text-slate-500 mt-0.5">
            Ни один ресурс не считается активным без подтверждения пользователя. Уведомления по триалам: за 7 дней, 3 дня и 24 часа.
          </p>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50 text-xs font-medium text-slate-600">
                <th className="py-2.5 px-4">Ресурс</th>
                <th className="py-2.5 px-4">Категория</th>
                <th className="py-2.5 px-4">Лимиты</th>
                <th className="py-2.5 px-4">Срок / Триал</th>
                <th className="py-2.5 px-4">Статус</th>
                <th className="py-2.5 px-4 text-right">Подтверждение</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200 text-xs">
              {state.resources.map((res) => (
                <tr key={res.id} className="hover:bg-slate-50/70">
                  <td className="py-3 px-4 align-top">
                    <p className="font-semibold text-slate-900 text-sm">{res.name}</p>
                    <p className="text-slate-500 mt-0.5">
                      Карта: {res.cardRequired} · Риск оплаты: {res.paidRisk}
                    </p>
                  </td>
                  <td className="py-3 px-4 text-slate-700 align-top whitespace-nowrap">{res.category}</td>
                  <td className="py-3 px-4 text-slate-700 align-top">{res.limits}</td>
                  <td className="py-3 px-4 align-top">
                    <p className="text-slate-800">{res.term}</p>
                    {res.trialExpiresAt ? (
                      <p className="font-mono text-amber-700 mt-0.5">Истекает: {res.trialExpiresAt}</p>
                    ) : (
                      <p className="text-slate-400 mt-0.5">Проверка: {res.nextCheck}</p>
                    )}
                    {editingDateId === res.id && (
                      <div className="mt-2 flex items-center gap-1.5">
                        <input
                          type="date"
                          value={dateDraft}
                          onChange={(e) => setDateDraft(e.target.value)}
                          className="px-2 py-1 text-xs border border-slate-300 rounded"
                        />
                        <button
                          type="button"
                          onClick={async () => {
                            await onUpdateResource(res.id, {
                              status: 'active',
                              trialExpiresAt: dateDraft || null,
                            });
                            setEditingDateId(null);
                          }}
                          className="px-2 py-1 text-xs font-medium bg-slate-900 text-white rounded"
                        >
                          OK
                        </button>
                      </div>
                    )}
                  </td>
                  <td className="py-3 px-4 align-top whitespace-nowrap">
                    <span
                      className={`font-medium ${
                        res.status === 'active'
                          ? 'text-emerald-700'
                          : res.status === 'deferred'
                            ? 'text-amber-700'
                            : 'text-slate-500'
                      }`}
                    >
                      {res.status === 'active'
                        ? 'Подтверждён'
                        : res.status === 'deferred'
                          ? 'Отложен'
                          : 'Не подтверждён'}
                    </span>
                  </td>
                  <td className="py-3 px-4 text-right align-top whitespace-nowrap space-x-1.5">
                    {res.status !== 'active' ? (
                      <button
                        type="button"
                        onClick={() => onUpdateResource(res.id, { status: 'active' })}
                        className="px-2.5 py-1 text-xs font-medium text-white bg-blue-600 hover:bg-blue-700 rounded"
                      >
                        Подтвердить
                      </button>
                    ) : (
                      <button
                        type="button"
                        onClick={() => onUpdateResource(res.id, { status: 'unconfirmed' })}
                        className="px-2.5 py-1 text-xs font-medium text-slate-700 bg-slate-100 hover:bg-slate-200 rounded"
                      >
                        Сбросить
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => {
                        setEditingDateId(editingDateId === res.id ? null : res.id);
                        setDateDraft(res.trialExpiresAt ?? '');
                      }}
                      className="px-2.5 py-1 text-xs font-medium text-slate-700 border border-slate-200 hover:bg-slate-50 rounded"
                    >
                      Срок триала
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* Account Registry */}
      <section className="bg-white border border-slate-200 rounded-lg overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-200">
          <h2 className="text-base font-semibold text-slate-900">Реестр аккаунтов (Account Registry)</h2>
          <p className="text-xs text-slate-500 mt-0.5">
            Секреты хранятся только в .env на сервере с правами chmod 600, не в git и не в памяти агента
          </p>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="border-b border-slate-200 bg-slate-50 text-xs font-medium text-slate-600">
                <th className="py-2.5 px-4">Провайдер</th>
                <th className="py-2.5 px-4">Авторизация</th>
                <th className="py-2.5 px-4">Статус</th>
                <th className="py-2.5 px-4">Действие владельца</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200 text-xs">
              {state.accounts.map((acc) => (
                <tr key={acc.id}>
                  <td className="py-3 px-4 font-medium text-slate-900 whitespace-nowrap">
                    {acc.provider}
                  </td>
                  <td className="py-3 px-4 font-mono text-slate-600">{acc.authMethod}</td>
                  <td className="py-3 px-4 whitespace-nowrap">
                    <span
                      className={
                        acc.status === 'verified'
                          ? 'text-emerald-700 font-medium'
                          : acc.status === 'claimed_unverified'
                            ? 'text-amber-700 font-medium'
                            : 'text-slate-500'
                      }
                    >
                      {acc.status === 'verified'
                        ? 'Подтверждён'
                        : acc.status === 'claimed_unverified'
                          ? 'Заявлено, не проверено'
                          : 'Не настроен'}
                    </span>
                  </td>
                  <td className="py-3 px-4 text-slate-600">{acc.ownerAction}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
