import fs from 'node:fs';
import path from 'node:path';
import express from 'express';
import { studioEngine } from './server/studioEngine.ts';
import type {
  ClaudeMode,
  Department,
  DocSummary,
  ModelMode,
  Priority,
  SystemMode,
} from './src/types.ts';

const ROOT_DIR = process.cwd();

const ALLOWED_DOCS: Array<{ slug: string; relPath: string; title: string; summary: string }> = [
  {
    slug: 'readme',
    relPath: 'README.md',
    title: 'Обзор проекта (README)',
    summary: 'Введение в Autonomous AI Studio, сводка Phase 0 и ключевые архитектурные решения.',
  },
  {
    slug: '01-research-report',
    relPath: 'docs/01-research-report.md',
    title: '01 · Research Report',
    summary: 'Анализ 16 направлений: OpenClaw, бесплатные облака, Claude Code, LLM-провайдеры, каналы и безопасность.',
  },
  {
    slug: '02-architecture',
    relPath: 'docs/02-architecture.md',
    title: '02 · Архитектура',
    summary: 'Модульный монолит, диаграмма компонентов, 24 модуля, SQLite-модель и Integration Matrix.',
  },
  {
    slug: '03-infrastructure-and-costs',
    relPath: 'docs/03-infrastructure-and-costs.md',
    title: '03 · Инфраструктура и расходы',
    summary: 'Сравнение Oracle Always Free A1, GCP, Azure for Students и оценка бюджета $0/мес.',
  },
  {
    slug: '04-resources-and-accounts',
    relPath: 'docs/04-resources-and-accounts.md',
    title: '04 · Ресурсы и аккаунты',
    summary: 'Account Registry, Resource Registry и правила работы Trial Manager.',
  },
  {
    slug: '05-security-plan',
    relPath: 'docs/05-security-plan.md',
    title: '05 · Security Plan',
    summary: 'Матрица угроз, уровни прав READ–ADMIN, действия с подтверждением и режимы защиты.',
  },
  {
    slug: '06-roadmap',
    relPath: 'docs/06-roadmap.md',
    title: '06 · План разработки',
    summary: 'Дорожная карта Phase 0–11, спецификация первого MVP-прототипа и Acceptance Tests.',
  },
  {
    slug: '07-constraints-and-risks',
    relPath: 'docs/07-constraints-and-risks.md',
    title: '07 · Ограничения и риски',
    summary: 'Жёсткие ограничения платформ (WhatsApp, Kaspi, Oracle, Claude Pro) и план митигации.',
  },
];

function loadRepositoryDocs(): DocSummary[] {
  return ALLOWED_DOCS.map((doc) => {
    const absPath = path.resolve(ROOT_DIR, doc.relPath);
    let content = '';
    try {
      content = fs.readFileSync(absPath, 'utf-8');
    } catch {
      content = `# ${doc.title}\n\nФайл \`${doc.relPath}\` не найден.`;
    }
    return {
      slug: doc.slug,
      filename: doc.relPath,
      title: doc.title,
      summary: doc.summary,
      content,
    };
  });
}

async function startServer() {
  const app = express();
  app.use(express.json({ limit: '1mb' }));

  app.get('/api/health', (_req, res) => {
    const state = studioEngine.getState();
    res.json({
      status: 'ok',
      systemMode: state.systemMode,
      modelMode: state.modelMode,
      claudeMode: state.claudeMode,
      activeTasks: state.tasks.filter((t) => t.status === 'running' || t.status === 'pending').length,
      startedAt: state.startedAt,
    });
  });

  app.get('/api/state', (_req, res) => {
    res.json(studioEngine.getState());
  });

  app.get('/api/docs', (_req, res) => {
    res.json({ docs: loadRepositoryDocs() });
  });

  app.post('/api/command', (req, res) => {
    const command = typeof req.body?.command === 'string' ? req.body.command : '';
    try {
      const result = studioEngine.runCommand(command);
      res.json(result);
    } catch (err) {
      res.status(400).json({
        error: err instanceof Error ? err.message : 'Ошибка выполнения команды',
        state: studioEngine.getState(),
      });
    }
  });

  app.post('/api/tasks', (req, res) => {
    const request = typeof req.body?.request === 'string' ? req.body.request.trim() : '';
    if (!request) {
      res.status(400).json({ error: 'Текст задачи не может быть пустым.' });
      return;
    }

    const priority = req.body?.priority as Priority | undefined;
    const department = req.body?.department as Department | undefined;
    const useClaude = Boolean(req.body?.useClaude);

    try {
      const created = studioEngine.createTask({ request, priority, department, useClaude });
      res.status(201).json({ task: created.task, state: studioEngine.getState() });
    } catch (err) {
      res.status(409).json({
        error: err instanceof Error ? err.message : 'Задача заблокирована политикой безопасности',
        state: studioEngine.getState(),
      });
    }
  });

  app.patch('/api/tasks/:id', (req, res) => {
    const taskId = Number(req.params.id);
    const action = req.body?.action as 'pause' | 'resume' | 'cancel' | 'claude_approve' | undefined;

    if (!Number.isFinite(taskId) || !action) {
      res.status(400).json({ error: 'Требуется корректный ID задачи и действие.' });
      return;
    }

    try {
      const task = studioEngine.updateTaskAction(taskId, action);
      res.json({ task, state: studioEngine.getState() });
    } catch (err) {
      res.status(400).json({
        error: err instanceof Error ? err.message : 'Не удалось обновить задачу',
        state: studioEngine.getState(),
      });
    }
  });

  app.patch('/api/modes', (req, res) => {
    const systemMode = req.body?.systemMode as SystemMode | undefined;
    const modelMode = req.body?.modelMode as ModelMode | undefined;
    const claudeMode = req.body?.claudeMode as ClaudeMode | undefined;

    const state = studioEngine.setModes({ systemMode, modelMode, claudeMode });
    res.json(state);
  });

  app.patch('/api/resources/:id', (req, res) => {
    const resourceId = req.params.id;
    const status = req.body?.status as 'unconfirmed' | 'active' | 'deferred' | undefined;
    const trialExpiresAt = req.body?.trialExpiresAt as string | null | undefined;

    try {
      const resource = studioEngine.updateResourceStatus(resourceId, { status, trialExpiresAt });
      res.json({ resource, state: studioEngine.getState() });
    } catch (err) {
      res.status(404).json({
        error: err instanceof Error ? err.message : 'Ресурс не найден',
      });
    }
  });

  const isProd = process.env.NODE_ENV === 'production';
  if (!isProd) {
    const { createServer: createViteServer } = await import('vite');
    const vite = await createViteServer({
      server: { middlewareMode: true },
      appType: 'spa',
    });
    app.use(vite.middlewares);
  } else {
    const distDir = path.resolve(ROOT_DIR, 'dist');
    app.use(express.static(distDir));
    app.get('/{*path}', (_req, res) => {
      res.sendFile(path.join(distDir, 'index.html'));
    });
  }

  const port = Number(process.env.PORT) || 3000;
  app.listen(port, '0.0.0.0', () => {
    console.log(`Autonomous AI Studio listening on http://0.0.0.0:${port}`);
  });
}

startServer().catch((err) => {
  console.error('Failed to start server:', err);
  process.exit(1);
});
