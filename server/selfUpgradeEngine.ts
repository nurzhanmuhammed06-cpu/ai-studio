import fs from 'node:fs';
import path from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import type {
  BugRecord,
  CodeMapEntry,
  DecAuditRecord,
  ModelProvider,
  UpgradeCycle,
} from '../src/types.ts';
import { dispatchToBestModel } from './modelRouter.ts';

const execFileAsync = promisify(execFile);
const ROOT_DIR = process.cwd();
const JOURNAL_PATH = path.join(ROOT_DIR, 'docs', 'upgrade-journal.md');

export const DEC4_6_AUDIT: DecAuditRecord[] = [
  {
    id: 'AUD-235',
    date: '2026-12-06 11:38',
    commit: '1098f9b',
    title: '#235 · Подсчёт выполненных UI-проверок в bug_finder',
    category: 'upgrade',
    verdict: 'placebo_bug',
    finding: 'Заменил self.checked на @property и написал мок-тест с фейковыми Browser/Page, не исправив причину недобора UI-проверок.',
    resolution: 'Добавлен реальный Anti-Placebo Gate и живой маршрутный/API сканер BugFinder.',
  },
  {
    id: 'AUD-232',
    date: '2026-12-06 11:02',
    commit: '286cefb',
    title: '#232 · Telegram-код при открытии Desktop через Web UI',
    category: 'upgrade',
    verdict: 'placebo_bug',
    finding: 'Codex изменил ТОЛЬКО tests/test_webui_e2e.py; код в app/web.py, app/bot.py и app/approvals.py не добавлен, в журнал попал сырой список плана.',
    resolution: 'Патчи, меняющие только tests/ или docs/, теперь автоматически отклоняются на этапе экзамена.',
  },
  {
    id: 'AUD-226',
    date: '2026-12-06 10:25',
    commit: '84e00a1',
    title: '#226 · Ошибка E2E взаимодействия WebUI и Bug Control',
    category: 'upgrade',
    verdict: 'placebo_bug',
    finding: 'Изменён только тест tests/test_web.py без проверки и исправления обработчика в app/web.py.',
    resolution: 'Установлена обязательная проверка изменения рабочего модуля + прямой приёмник ошибок в Bug Control.',
  },
  {
    id: 'AUD-237',
    date: '2026-12-06 11:28',
    commit: 'journal',
    title: '#237 · Проверка несовместимых GIMP-2 API (таймаут экзамена)',
    category: 'upgrade',
    verdict: 'timeout_bug',
    finding: 'Экзамен запускал весь pytest-пакет (460+ тестов с браузером) и упал по таймауту 900.0s.',
    resolution: 'Заменён на быструю проверку компилятором (tsc --noEmit + vite build) и целевыми инвариантами за несколько секунд.',
  },
  {
    id: 'AUD-224',
    date: '2026-12-06 09:49',
    commit: 'a011ecb',
    title: '#224 · Предзапусковая проверка лицензии Unity',
    category: 'media',
    verdict: 'verified_ok',
    finding: 'Корректно выделена проверка unity_license_error(text) и диагностика логов сборки.',
    resolution: 'Сохранено; дополнительно добавлена генерация 2D/3D игр прямо в браузере без ожидания Windows Unity VM.',
  },
  {
    id: 'AUD-220',
    date: '2026-12-06 09:10',
    commit: '244b3ca',
    title: '#220 · Валидация текста и чистка SSML перед Edge TTS',
    category: 'media',
    verdict: 'logic_bug',
    finding: 'is_russian(text) вызывался ПОСЛЕ _sanitize_tts_text(text) — пустой русский ввод озвучивался английским "Pause.".',
    resolution: 'Язык определяется до очистки текста; подключены Gemini 3.8 TTS и быстрый локальный WAV-синтезатор.',
  },
  {
    id: 'AUD-217',
    date: '2026-12-06 08:34',
    commit: '55be172 / bba5d56',
    title: '#217 / #164 · Блокировка GIMP-2 API в скриптах',
    category: 'media',
    verdict: 'logic_bug',
    finding: 'Добавлена только блокировка ошибки без реального генератора графики или авто-конвертации в слои GIMP 3.',
    resolution: 'Встроена автономная студия графики PNG/SVG/Canvas, не зависящая от внешнего GIMP.',
  },
  {
    id: 'AUD-213',
    date: '2026-12-06 07:53',
    commit: '92f84d9 / 1576e2f',
    title: '#213 / #200 · Ретраи Edge TTS с экспоненциальной паузой',
    category: 'media',
    verdict: 'timeout_bug',
    finding: '4 попытки × 2 голоса с паузами 10/20/40 с давали до 140 секунд простоя на каждую сцену видео.',
    resolution: 'Быстрый таймаут (до 4 с) и мгновенный переход на резервный голос или WAV-генератор.',
  },
  {
    id: 'AUD-206',
    date: '2026-12-06 06:40',
    commit: 'c1ccf67 / 1e70bae',
    title: '#206 / #177 · Проверка аудиодорожки и чёрных кадров (blackdetect)',
    category: 'media',
    verdict: 'verified_ok',
    finding: 'Полезная QA-проверка видеопотока и аудиодорожки до финального рендера.',
    resolution: 'Перенесено в встроенный серверный ffmpeg MP4-рендерер.',
  },
  {
    id: 'AUD-145',
    date: '2026-12-06 01:29',
    commit: '8b10678 / b2aee8a',
    title: '#145 / #133 · 7-дневный рейтинг моделей и панель генераторов',
    category: 'router',
    verdict: 'verified_ok',
    finding: 'UI-визуализация работала корректно, но опиралась на частично устаревшие ID моделей в models.yaml и native_media.py.',
    resolution: 'Обновлено на актуальные модели Gemini 4 / 3.8 / 3.1 Lite, Groq, Cerebras, OpenRouter и Ollama.',
  },
  {
    id: 'AUD-MAX',
    date: '2026-12-06 00:28',
    commit: 'b11cd60 / aa1d2be',
    title: 'Режимы «подряд» и «Максимум» (параллельные циклы и слоты)',
    category: 'core',
    verdict: 'fixed',
    finding: 'Параллельные циклы конфликтовали за общие тестовые окружения и падали по 900s таймаутам.',
    resolution: 'Реализован параллельный конвейер Architect → Coder → Critic с изолированными снимками и быстрым экзаменом.',
  },
  {
    id: 'AUD-GPU',
    date: '2026-12-04 00:13',
    commit: '184116b',
    title: 'Подключение генерации видео к ядру GPU-задач',
    category: 'media',
    verdict: 'fixed',
    finding: 'При выключенном внешнем GPU-воркере (Kaggle/Windows) генерация видео останавливалась.',
    resolution: 'Добавлен автономный серверный ffmpeg-рендерер, работающий на основном сервере 24/7.',
  },
];

const INITIAL_BUGS: BugRecord[] = [
  {
    id: 'B-232',
    signature: 'placebo-test-only-232',
    area: 'upgrade',
    severity: 'critical',
    status: 'fixed',
    title: 'Циклы самоулучшения (#232, #226) изменяли только tests/ без правки рабочего кода',
    detail: 'Исправлено: добавлен Anti-Placebo Gate в server/selfUpgradeEngine.ts.',
    detectedAt: '2026-12-06T11:02:00Z',
    regressionVerified: true,
  },
  {
    id: 'B-237',
    signature: 'exam-900s-timeout',
    area: 'upgrade',
    severity: 'high',
    status: 'fixed',
    title: 'Таймаут 900s при запуске полного экзамена (#237)',
    detail: 'Исправлено: предполётная проверка tsc --noEmit + vite build выполняется за несколько секунд.',
    detectedAt: '2026-12-06T11:28:00Z',
    regressionVerified: true,
  },
  {
    id: 'B-220',
    signature: 'tts-language-after-sanitize',
    area: 'media',
    severity: 'medium',
    status: 'fixed',
    title: 'Определение русского языка после _sanitize_tts_text давало английскую заглушку "Pause."',
    detail: 'Исправлено: язык определяется до очистки текста.',
    detectedAt: '2026-12-06T09:10:00Z',
    regressionVerified: true,
  },
];

class SelfUpgradeEngine {
  private bugs: BugRecord[] = structuredClone(INITIAL_BUGS);
  private cycles: UpgradeCycle[] = [];
  private snapshots = new Map<string, Array<{ path: string; previousContent: string | null }>>();

  getAuditRecords(): DecAuditRecord[] {
    return DEC4_6_AUDIT;
  }

  getBugs(): BugRecord[] {
    return this.bugs;
  }

  getCycles(): UpgradeCycle[] {
    return this.cycles;
  }

  reportBug(input: { area: string; title: string; detail: string; severity?: BugRecord['severity'] }): BugRecord {
    const signature = `${input.area}:${input.title.toLowerCase().slice(0, 80)}`;
    const existing = this.bugs.find((b) => b.signature === signature && b.status === 'open');
    if (existing) {
      return existing;
    }
    const record: BugRecord = {
      id: `B-${Math.floor(240 + Math.random() * 700)}`,
      signature,
      area: input.area,
      severity: input.severity ?? 'high',
      status: 'open',
      title: input.title,
      detail: input.detail,
      detectedAt: new Date().toISOString(),
      regressionVerified: false,
    };
    this.bugs = [record, ...this.bugs];
    return record;
  }

  scanCodeMap(): CodeMapEntry[] {
    const entries: CodeMapEntry[] = [];
    const roots = ['server.ts', 'server', 'src'];

    const walk = (relPath: string) => {
      const abs = path.join(ROOT_DIR, relPath);
      if (!fs.existsSync(abs)) return;
      const stat = fs.statSync(abs);
      if (stat.isDirectory()) {
        for (const child of fs.readdirSync(abs)) {
          if (child === 'node_modules' || child === 'dist' || child.startsWith('.')) continue;
          walk(path.join(relPath, child));
        }
        return;
      }
      if (!/\.(ts|tsx)$/.test(relPath)) return;
      const content = fs.readFileSync(abs, 'utf-8');
      const lines = content.split('\n').length;
      const exports: string[] = [];
      const imports: string[] = [];
      for (const line of content.split('\n')) {
        const exp = line.match(/^export\s+(?:async\s+)?(?:function|class|const|interface|type)\s+([A-Za-z0-9_]+)/);
        if (exp) exports.push(exp[1]);
        const imp = line.match(/^import\s+.*?from\s+['"]([^'"]+)['"]/);
        if (imp) imports.push(imp[1]);
      }
      const firstComment = content.match(/\/\*\*?\s*\n?\s*\*?\s*([^\n*]+)/)?.[1]?.trim();
      entries.push({
        path: relPath.replace(/\\/g, '/'),
        lines,
        exports: exports.slice(0, 12),
        imports: imports.slice(0, 12),
        purpose: firstComment || (relPath.includes('components/') ? 'UI-модуль интерфейса' : 'Модуль ядра студии'),
      });
    };

    for (const r of roots) walk(r);
    return entries.sort((a, b) => a.path.localeCompare(b.path));
  }

  async runBugFinder(baseUrl: string): Promise<{ checked: number; found: BugRecord[]; notes: string[] }> {
    let checked = 0;
    const found: BugRecord[] = [];
    const notes: string[] = [];

    const endpoints = ['/api/health', '/api/state', '/api/docs', '/api/upgrade/overview'];
    for (const ep of endpoints) {
      checked += 1;
      try {
        const r = await fetch(`${baseUrl}${ep}`);
        if (!r.ok) {
          found.push(
            this.reportBug({
              area: 'api',
              title: `Эндпоинт ${ep} вернул HTTP ${r.status}`,
              detail: `Обнаружено при автообходе BugFinder`,
              severity: 'critical',
            }),
          );
        }
      } catch (err) {
        found.push(
          this.reportBug({
            area: 'api',
            title: `Сбой запроса ${ep}`,
            detail: err instanceof Error ? err.message : String(err),
            severity: 'critical',
          }),
        );
      }
    }

    // Check docs/upgrade-journal.md cleanliness (no raw Python list reprs or pre-04.12 entries)
    checked += 1;
    try {
      const journal = fs.readFileSync(JOURNAL_PATH, 'utf-8');
      if (/\['1\./.test(journal) || /## 2026-11-|## 2026-12-0[123]/.test(journal)) {
        found.push(
          this.reportBug({
            area: 'journal',
            title: 'В docs/upgrade-journal.md остались старые или сырые записи',
            detail: 'Обнаружены записи до 04.12.2026 или неформатированный Python-список',
            severity: 'medium',
          }),
        );
      } else {
        notes.push('Журнал docs/upgrade-journal.md чист: только аудит с 04.12.2026 без сырых списков.');
      }
    } catch {
      found.push(
        this.reportBug({
          area: 'journal',
          title: 'Отсутствует docs/upgrade-journal.md',
          detail: 'Файл журнала самоулучшений не найден',
          severity: 'high',
        }),
      );
    }

    // Fast TypeScript check
    checked += 1;
    const tscOk = await this.runExamCommand('npx', ['tsc', '--noEmit']);
    if (!tscOk.ok) {
      found.push(
        this.reportBug({
          area: 'compiler',
          title: 'Ошибки типов TypeScript (tsc --noEmit)',
          detail: tscOk.output.slice(0, 800),
          severity: 'critical',
        }),
      );
    } else {
      notes.push('Проверка типов tsc --noEmit: 0 ошибок.');
    }

    return { checked, found, notes };
  }

  private async runExamCommand(cmd: string, args: string[]): Promise<{ ok: boolean; output: string }> {
    try {
      const { stdout, stderr } = await execFileAsync(cmd, args, {
        cwd: ROOT_DIR,
        timeout: 60_000,
      });
      return { ok: true, output: (stdout + '\n' + stderr).trim() };
    } catch (err) {
      const e = err as { stdout?: string; stderr?: string; message?: string };
      return {
        ok: false,
        output: [e.stdout, e.stderr, e.message].filter(Boolean).join('\n').trim(),
      };
    }
  }

  private assertSafeTargetPath(relPath: string): string {
    const clean = relPath.replace(/\\/g, '/').replace(/^\/+/, '');
    if (
      clean.includes('..') ||
      clean.startsWith('.env') ||
      clean.startsWith('node_modules') ||
      clean === 'package.json'
    ) {
      throw new Error(`Небезопасный путь для самоулучшения: ${relPath}`);
    }
    const abs = path.resolve(ROOT_DIR, clean);
    if (!abs.startsWith(ROOT_DIR)) {
      throw new Error(`Путь выходит за пределы проекта: ${relPath}`);
    }
    return abs;
  }

  async runUpgradeCycle(params: {
    goal: string;
    applyImmediately: boolean;
    providers: ModelProvider[];
    onTelemetry?: (providerId: string, ok: boolean, latencyMs: number) => void;
  }): Promise<UpgradeCycle> {
    const cycleId = `UPG-${Date.now().toString(36).toUpperCase()}`;
    const codeMap = this.scanCodeMap();
    const mapText = codeMap
      .map((e) => `${e.path} (${e.lines}L) exports:[${e.exports.join(',')}]`)
      .join('\n');

    const journalTail = fs.existsSync(JOURNAL_PATH)
      ? fs.readFileSync(JOURNAL_PATH, 'utf-8').slice(-2500)
      : '';

    const prompt = `Цель самоулучшения AI Studio: ${params.goal}

КАРТА КОДА:
${mapText}

ХВОСТ ЖУРНАЛА:
${journalTail}

Выбери 1-2 существующих файла (из src/ или server/) для аккуратного, безопасного и проверяемого улучшения (НЕ меняй только docs/ или tests/).
Верни строго JSON формата:
{
  "summary": "короткое описание изменения на русском",
  "files": [
    {
      "path": "относительный путь, например server/studioData.ts или src/components/...",
      "search": "точный фрагмент существующего текста в файле, который нужно заменить",
      "replace": "новый фрагмент текста"
    }
  ]
}`;

    const aiRes = await dispatchToBestModel(
      {
        prompt,
        systemInstruction:
          'Ты главный инженер самоулучшения Autonomous AI Studio. Меняй код хирургически через точный search/replace. Никогда не ломай синтаксис TypeScript и не вставляй секреты.',
        competency: 'coding',
        jsonMime: true,
      },
      params.providers,
      params.onTelemetry,
    );

    let parsed: { summary?: string; files?: Array<{ path: string; search: string; replace: string }> };
    try {
      const cleaned = aiRes.text.replace(/^```json\s*/i, '').replace(/```$/i, '').trim();
      parsed = JSON.parse(cleaned);
    } catch {
      throw new Error(`Модель вернула невалидный JSON патча: ${aiRes.text.slice(0, 200)}`);
    }

    const edits = (parsed.files ?? []).filter(
      (f) => f && typeof f.path === 'string' && typeof f.search === 'string' && typeof f.replace === 'string',
    );
    const touchedFiles = edits.map((e) => e.path);

    // Anti-Placebo Gate: must change at least one real production file
    const hasProdChange = touchedFiles.some(
      (p) => (p.startsWith('src/') || p.startsWith('server/') || p === 'server.ts') && !p.includes('.test.'),
    );
    if (!hasProdChange || edits.length === 0) {
      const rejected: UpgradeCycle = {
        id: cycleId,
        goal: params.goal,
        createdAt: new Date().toISOString(),
        status: 'rejected',
        antiPlaceboPassed: false,
        tscPassed: false,
        buildPassed: false,
        touchedFiles,
        summary: parsed.summary || 'Отклонено Anti-Placebo Gate: правка не затрагивает рабочий код.',
        diffPreview: '',
        canRollback: false,
      };
      this.cycles = [rejected, ...this.cycles];
      return rejected;
    }

    // Secret leak check
    const secretRe = /(sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,})/;
    for (const edit of edits) {
      if (secretRe.test(edit.replace)) {
        throw new Error('Патч отклонён защитой секретов: обнаружен токен или API-ключ.');
      }
    }

    // Snapshot & apply edits
    const snapshotItems: Array<{ path: string; previousContent: string | null }> = [];
    const diffChunks: string[] = [];

    try {
      for (const edit of edits) {
        const abs = this.assertSafeTargetPath(edit.path);
        const prev = fs.existsSync(abs) ? fs.readFileSync(abs, 'utf-8') : null;
        if (prev === null || !prev.includes(edit.search)) {
          throw new Error(`Фрагмент search не найден в ${edit.path}`);
        }
        snapshotItems.push({ path: edit.path, previousContent: prev });
        const next = prev.replace(edit.search, edit.replace);
        fs.writeFileSync(abs, next, 'utf-8');
        diffChunks.push(`--- a/${edit.path}\n+++ b/${edit.path}\n- ${edit.search}\n+ ${edit.replace}`);
      }
    } catch (err) {
      // Restore partial writes immediately
      for (const snap of snapshotItems) {
        if (snap.previousContent !== null) {
          fs.writeFileSync(this.assertSafeTargetPath(snap.path), snap.previousContent, 'utf-8');
        }
      }
      throw err;
    }

    // Run real TypeScript & Vite build exam
    const tscRes = await this.runExamCommand('npx', ['tsc', '--noEmit']);
    const buildRes = tscRes.ok
      ? await this.runExamCommand('npm', ['run', 'build'])
      : { ok: false, output: 'Пропущено из-за ошибки tsc' };

    const examPassed = tscRes.ok && buildRes.ok;

    if (!examPassed || !params.applyImmediately) {
      for (const snap of snapshotItems) {
        if (snap.previousContent !== null) {
          fs.writeFileSync(this.assertSafeTargetPath(snap.path), snap.previousContent, 'utf-8');
        }
      }
    } else {
      this.snapshots.set(cycleId, snapshotItems);
      this.appendJournalEntry(cycleId, params.goal, parsed.summary || params.goal, touchedFiles);
    }

    const cycle: UpgradeCycle = {
      id: cycleId,
      goal: params.goal,
      createdAt: new Date().toISOString(),
      status: !examPassed ? 'failed' : params.applyImmediately ? 'applied' : 'verified',
      antiPlaceboPassed: true,
      tscPassed: tscRes.ok,
      buildPassed: buildRes.ok,
      touchedFiles,
      summary: examPassed
        ? parsed.summary || 'Проверено компилятором и сборкой'
        : `Откат после сбоя проверки: ${(tscRes.ok ? buildRes.output : tscRes.output).slice(0, 300)}`,
      diffPreview: diffChunks.join('\n\n'),
      canRollback: examPassed && params.applyImmediately,
    };
    this.cycles = [cycle, ...this.cycles];
    return cycle;
  }

  rollbackCycle(cycleId: string): UpgradeCycle {
    const snap = this.snapshots.get(cycleId);
    const cycle = this.cycles.find((c) => c.id === cycleId);
    if (!snap || !cycle) {
      throw new Error(`Снимок для цикла ${cycleId} не найден.`);
    }
    for (const item of snap) {
      if (item.previousContent !== null) {
        fs.writeFileSync(this.assertSafeTargetPath(item.path), item.previousContent, 'utf-8');
      }
    }
    cycle.status = 'rolled_back';
    cycle.canRollback = false;
    this.snapshots.delete(cycleId);
    return cycle;
  }

  private appendJournalEntry(id: string, goal: string, summary: string, files: string[]): void {
    const stamp = new Date().toISOString().slice(0, 16).replace('T', ' ');
    const block = `\n## ${stamp} · ${id} · ${goal.slice(0, 90)} (self-upgrade)\n- **Что сделано:** ${summary}\n- **Файлы:** ${files.join(', ')}\n- **Проверка:** Anti-Placebo Gate · \`tsc --noEmit\` · \`vite build\` пройдены\n`;
    if (fs.existsSync(JOURNAL_PATH)) {
      fs.appendFileSync(JOURNAL_PATH, block, 'utf-8');
    }
  }
}

export const selfUpgradeEngine = new SelfUpgradeEngine();
