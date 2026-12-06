import { useEffect, useState } from 'react';
import {
  Terminal,
  GitBranch,
  Wallet,
  Layers,
  BookOpen,
  ShieldAlert,
  RotateCcw,
  Menu,
  X,
} from 'lucide-react';
import type {
  ClaudeMode,
  CommandResult,
  Department,
  DocSummary,
  ModelMode,
  Priority,
  ResourceEntry,
  StudioState,
  SystemMode,
} from './types.ts';
import { ConsoleView } from './components/ConsoleView.tsx';
import { RouterView } from './components/RouterView.tsx';
import { ResourcesView } from './components/ResourcesView.tsx';
import { ArchitectureView } from './components/ArchitectureView.tsx';
import { DocsView } from './components/DocsView.tsx';

type NavTab = 'console' | 'router' | 'resources' | 'architecture' | 'docs';

const NAV_ITEMS: Array<{ id: NavTab; label: string; icon: typeof Terminal }> = [
  { id: 'console', label: 'Консоль и задачи', icon: Terminal },
  { id: 'router', label: 'Model Router', icon: GitBranch },
  { id: 'resources', label: 'Ресурсы и бюджет', icon: Wallet },
  { id: 'architecture', label: 'Архитектура и план', icon: Layers },
  { id: 'docs', label: 'Документация', icon: BookOpen },
];

export function App() {
  const [activeTab, setActiveTab] = useState<NavTab>('console');
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [state, setState] = useState<StudioState | null>(null);
  const [docs, setDocs] = useState<DocSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    async function bootstrap() {
      try {
        const [stateRes, docsRes] = await Promise.all([
          fetch('/api/state'),
          fetch('/api/docs'),
        ]);
        if (!stateRes.ok || !docsRes.ok) {
          throw new Error('Сервер вернул ошибку при загрузке состояния.');
        }
        const stateJson = (await stateRes.json()) as StudioState;
        const docsJson = (await docsRes.json()) as { docs: DocSummary[] };
        setState(stateJson);
        setDocs(docsJson.docs);
      } catch (err) {
        setLoadError(err instanceof Error ? err.message : 'Ошибка загрузки');
      } finally {
        setLoading(false);
      }
    }
    bootstrap();
  }, []);

  async function handleRunCommand(command: string): Promise<string> {
    const res = await fetch('/api/command', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ command }),
    });
    const data = (await res.json()) as CommandResult & { error?: string };
    if (!res.ok) {
      if (data.state) setState(data.state);
      throw new Error(data.error || 'Команда отклонена');
    }
    setState(data.state);
    return data.reply;
  }

  async function handleCreateTask(payload: {
    request: string;
    priority: Priority;
    department: Department;
    useClaude: boolean;
  }) {
    const res = await fetch('/api/tasks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = (await res.json()) as { state?: StudioState; error?: string };
    if (!res.ok) {
      if (data.state) setState(data.state);
      throw new Error(data.error || 'Не удалось создать задачу');
    }
    if (data.state) setState(data.state);
  }

  async function handleTaskAction(
    id: number,
    action: 'pause' | 'resume' | 'cancel' | 'claude_approve',
  ) {
    const res = await fetch(`/api/tasks/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action }),
    });
    const data = (await res.json()) as { state?: StudioState; error?: string };
    if (data.state) setState(data.state);
    if (!res.ok) {
      throw new Error(data.error || 'Ошибка обновления задачи');
    }
  }

  async function handleModePatch(patch: {
    systemMode?: SystemMode;
    modelMode?: ModelMode;
    claudeMode?: ClaudeMode;
  }) {
    const res = await fetch('/api/modes', {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    });
    const nextState = (await res.json()) as StudioState;
    setState(nextState);
  }

  async function handleUpdateResource(
    id: string,
    payload: { status?: ResourceEntry['status']; trialExpiresAt?: string | null },
  ) {
    const res = await fetch(`/api/resources/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = (await res.json()) as { state?: StudioState };
    if (data.state) setState(data.state);
  }

  const currentNav = NAV_ITEMS.find((item) => item.id === activeTab)!;

  return (
    <div className="min-h-screen flex bg-slate-50 text-slate-900">
      {/* Desktop Sidebar */}
      <aside className="hidden md:flex md:w-64 md:flex-col md:fixed md:inset-y-0 bg-white border-r border-slate-200">
        <div className="h-14 px-5 flex items-center border-b border-slate-200">
          <span className="text-sm font-bold tracking-tight text-slate-900 whitespace-nowrap">
            Autonomous AI Studio
          </span>
        </div>

        <nav className="flex-1 px-3 py-4 space-y-1">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = activeTab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setActiveTab(item.id)}
                className={`w-full flex items-center gap-2.5 px-3 py-2 rounded-md text-sm font-medium transition-colors whitespace-nowrap ${
                  active
                    ? 'bg-slate-900 text-white'
                    : 'text-slate-600 hover:text-slate-900 hover:bg-slate-100'
                }`}
              >
                <Icon className="w-4 h-4 shrink-0" />
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>

        <div className="p-4 border-t border-slate-200 text-xs text-slate-500 space-y-1">
          <p className="font-medium text-slate-700">Oracle Always Free A1</p>
          <p>2 OCPU · 12 GB RAM · $0/мес</p>
        </div>
      </aside>

      {/* Mobile Drawer */}
      {mobileMenuOpen && (
        <div className="fixed inset-0 z-40 md:hidden flex">
          <div
            className="fixed inset-0 bg-slate-900/40"
            onClick={() => setMobileMenuOpen(false)}
          />
          <aside className="relative w-64 max-w-full bg-white h-full border-r border-slate-200 flex flex-col z-50">
            <div className="h-14 px-4 flex items-center justify-between border-b border-slate-200">
              <span className="text-sm font-bold text-slate-900">Autonomous AI Studio</span>
              <button
                type="button"
                onClick={() => setMobileMenuOpen(false)}
                className="p-1.5 text-slate-500 hover:text-slate-900"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <nav className="flex-1 p-3 space-y-1">
              {NAV_ITEMS.map((item) => {
                const Icon = item.icon;
                const active = activeTab === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => {
                      setActiveTab(item.id);
                      setMobileMenuOpen(false);
                    }}
                    className={`w-full flex items-center gap-2.5 px-3 py-2 rounded-md text-sm font-medium ${
                      active ? 'bg-slate-900 text-white' : 'text-slate-600 hover:bg-slate-100'
                    }`}
                  >
                    <Icon className="w-4 h-4 shrink-0" />
                    <span>{item.label}</span>
                  </button>
                );
              })}
            </nav>
          </aside>
        </div>
      )}

      {/* Main Content */}
      <div className="flex-1 md:pl-64 flex flex-col min-w-0">
        <header className="h-14 bg-white border-b border-slate-200 px-4 lg:px-8 flex items-center justify-between gap-4 sticky top-0 z-20">
          <div className="flex items-center gap-3 min-w-0">
            <button
              type="button"
              onClick={() => setMobileMenuOpen(true)}
              className="md:hidden p-1.5 text-slate-600 hover:text-slate-900"
              aria-label="Открыть меню"
            >
              <Menu className="w-5 h-5" />
            </button>
            <div className="text-sm text-slate-500 truncate">
              <span>Autonomous AI Studio</span>
              <span className="mx-2 text-slate-300">/</span>
              <span className="font-medium text-slate-900">{currentNav.label}</span>
            </div>
          </div>

          {state && (
            <div className="shrink-0">
              {state.systemMode === 'EMERGENCY_STOP' ? (
                <button
                  type="button"
                  onClick={() => handleModePatch({ systemMode: 'FULL_AUTONOMY' })}
                  className="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-medium text-white bg-emerald-700 hover:bg-emerald-800 rounded-md transition-colors whitespace-nowrap shrink-0"
                >
                  <RotateCcw className="w-3.5 h-3.5" />
                  Снять Emergency Stop
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => handleModePatch({ systemMode: 'EMERGENCY_STOP' })}
                  className="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-medium text-white bg-red-600 hover:bg-red-700 rounded-md transition-colors whitespace-nowrap shrink-0"
                >
                  <ShieldAlert className="w-3.5 h-3.5" />
                  Emergency Stop
                </button>
              )}
            </div>
          )}
        </header>

        <main className="flex-1 px-4 lg:px-8 py-6 max-w-7xl w-full mx-auto">
          {loading ? (
            <div className="space-y-4">
              <div className="h-24 bg-slate-200/70 rounded-lg animate-pulse" />
              <div className="h-64 bg-slate-200/70 rounded-lg animate-pulse" />
            </div>
          ) : loadError || !state ? (
            <div className="bg-white border border-red-200 rounded-lg p-6 text-sm text-red-700">
              {loadError || 'Не удалось загрузить состояние системы.'}
            </div>
          ) : (
            <>
              {activeTab === 'console' && (
                <ConsoleView
                  state={state}
                  onRunCommand={handleRunCommand}
                  onCreateTask={handleCreateTask}
                  onTaskAction={handleTaskAction}
                  onSystemModeChange={(systemMode) => handleModePatch({ systemMode })}
                />
              )}
              {activeTab === 'router' && (
                <RouterView
                  state={state}
                  onModelModeChange={(modelMode) => handleModePatch({ modelMode })}
                  onClaudeModeChange={(claudeMode) => handleModePatch({ claudeMode })}
                />
              )}
              {activeTab === 'resources' && (
                <ResourcesView state={state} onUpdateResource={handleUpdateResource} />
              )}
              {activeTab === 'architecture' && <ArchitectureView state={state} />}
              {activeTab === 'docs' && <DocsView docs={docs} />}
            </>
          )}
        </main>
      </div>
    </div>
  );
}
