"""Wires the core services together (used by main.py, the bot and tests)."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .azure_vm import AzureVM
from .claude_reserve import ClaudeCodeReserve
from .config import Settings
from .db import Database
from .executor import Executor
from .manager import AIManager
from .memory import Memory
from .modes import ModeMonitor
from .projects import ProjectBuilder
from .video import VideoBuilder
from .web_agent import WebAgent
from .studio import DeepProject
from .coder import CodeAgent, Sandbox
from .cli_agents import AgyBrain, AntigravityAgent, ClaudeCodeAgent, CodexAgent, CopilotAgent, GPTBrain, Terminal
from .resources import ResourceManager
from .router import ModelRouter, load_registry
from .security import SecurityManager
from .tasks import TaskEngine
from .remote import RemoteRunner
from .workers import WorkerHub


@dataclass
class Services:
    settings: Settings
    db: Database
    tasks: TaskEngine
    security: SecurityManager
    router: ModelRouter
    claude: ClaudeCodeReserve
    resources: ResourceManager
    manager: AIManager
    memory: Memory
    executor: Executor
    modes: ModeMonitor
    started_at: float = field(default_factory=time.time)
    vm: AzureVM | None = None
    projects: ProjectBuilder | None = None
    videos: VideoBuilder | None = None
    codex: CodexAgent | None = None
    claude_agent: ClaudeCodeAgent | None = None
    antigravity: AntigravityAgent | None = None
    copilot: CopilotAgent | None = None
    workers: WorkerHub | None = None
    remote: RemoteRunner | None = None
    gpu: Any = None
    upgrade: Any = None  # UpgradeControl
    bot: Any = None  # the Telegram bot (set in main): approvals delete their messages in both places
    terminal: Any = None  # the agents' terminal (app/cli_agents.Terminal)
    agent_tools: Any = None  # KARA's tools for the agents (app/agent_tools.py; its server starts in main)
    kaggle_llm: Any = None  # the big local model on the Kaggle GPU (app/kaggle_llm.py)
    parallel: Any = None  # how many tasks run at once and the work mode (app/parallel.py)


def merge_handlers(*groups: dict[str, Any]) -> dict[str, Any]:
    """All task handlers in one map. Two parts claiming the same kind of task is a bug (04.12 a GPU "video" took
    over the slideshow films of /video without any error): refuse to start instead of silently picking one."""
    out: dict[str, Any] = {}
    for g in groups:
        for kind, h in g.items():
            if kind in out:
                raise ValueError(f"task kind {kind!r} has two handlers: {out[kind]!r} and {h!r}")
            out[kind] = h
    return out


def build_services(settings: Settings, *, db: Database | None = None, router: ModelRouter | None = None,
                   models_file: str = "data/models.yaml") -> Services:
    db = db or Database(settings.db_path)
    from . import monitor
    monitor.SECRETS[:] = settings.secret_values()  # masked in the model call log the web app shows
    tasks = TaskEngine(db)
    security = SecurityManager(db, settings.owner_telegram_ids)
    own_router = router is None
    router = router or ModelRouter(db, load_registry(models_file, settings),
                                   monthly_budget_usd=settings.monthly_budget_usd)
    claude = ClaudeCodeReserve(db, settings.claude_cli_path, settings.claude_enabled)
    resources = ResourceManager(db, settings.resources_file)
    memory = Memory(db)
    manager = AIManager(router, claude, tasks, memory)
    projects = ProjectBuilder(manager, tasks, settings.data_dir / "projects")
    videos = VideoBuilder(manager, tasks, settings.data_dir / "videos", stock_key=settings.pixabay_api_key)
    web = WebAgent(manager, tasks, settings.data_dir / "web")
    codex = CodexAgent(db, settings.codex_cli_path, settings.codex_enabled)
    antigravity = AntigravityAgent(db, settings.antigravity_cli_path, settings.antigravity_enabled,
                                   settings.antigravity_home)
    copilot = CopilotAgent(db, settings.copilot_cli_path, settings.copilot_enabled,
                           settings.copilot_home or str(settings.data_dir / "copilot-home"))
    manager.brain = GPTBrain(db, codex, settings.data_dir / "brain")
    manager.heavy_brain = AgyBrain(db, antigravity, settings.data_dir / "agy-brain")
    claude_agent = ClaudeCodeAgent(db, settings.claude_cli_path, settings.claude_enabled, claude)
    coder = CodeAgent(manager, tasks, settings.data_dir / "projects",
                      Sandbox(settings.sandbox_url, settings.sandbox_token), projects,
                      agents=[codex, antigravity, copilot, claude_agent])  # ChatGPT first (owner, 05.12), Claude kept in reserve
    # Every model gets a terminal in the isolated sandbox: the CLI agents and brains through an MCP server,
    # the free models in chat through <run>…</run>, the free-model coder through its "run" tool.
    terminal = Terminal(settings.data_dir / "projects", settings.sandbox_url, settings.sandbox_token,
                        settings.data_dir / "terminal")
    for agent in (codex, antigravity, copilot, claude_agent):
        agent.terminal = terminal
    manager.sandbox = coder.sandbox
    projects.agents = coder.agents  # sites, apps, quick games: an agent builds them in its own way first
    deep = DeepProject(manager, tasks, coder, settings.data_dir / "projects")
    from .mega import MegaProject
    mega = MegaProject(manager, tasks, coder, settings.data_dir / "projects", db=db)
    vm = AzureVM.from_settings(settings)
    hub = WorkerHub(db, settings.data_dir / "workers")
    remote = RemoteRunner(manager, tasks, hub, vm, settings.data_dir / "projects")
    from .gpu import CamberGPU, GpuRunner, KaggleGPU
    kaggle = KaggleGPU(settings, db, settings.data_dir / "kaggle", settings.kaggle_cli_path)
    camber = CamberGPU(settings, db, settings.data_dir / "camber", kaggle)  # the second GPU (docs/10-gpu.md)
    gpu = GpuRunner(manager, tasks, hub, kaggle, settings.data_dir / "projects", extra=[camber])
    remote.gpu = gpu  # game pictures from SDXL on the free GPU (app/remote.py)
    from .native_media import NativeMedia
    native = NativeMedia(db, settings.gemini_api_key)  # the models' own generators when better (Lyria, Gemini TTS)
    videos.native = gpu.native = native
    from .kaggle_llm import KaggleLLM
    kaggle_llm = KaggleLLM(hub, db, kaggle)
    router.hub_llm = kaggle_llm  # Qwen 3.5 35B on the Kaggle GPU as a router model (data/models.yaml: kaggle)
    hub.on_gpu_up = kaggle_llm.pending_warm
    from . import owner_requests

    def _camber_plan_on(_s, _req):  # the owner switched on Camber's student plan: try that GPU again at once
        db.set_setting("gpu_rest:camber", 0)
        db.set_setting("camber_tier_blocked", 0)
    owner_requests.ON_ANSWER["camber_plan"] = _camber_plan_on
    from .editor import VideoEditor
    editor = VideoEditor(manager, tasks, settings, settings.data_dir / "projects", gpu=gpu)
    from .upgrade import UpgradeControl
    from .parallel import MAX_SLOTS, Parallel
    upgrade = UpgradeControl(manager, tasks, settings, coder.sandbox, settings.data_dir / "projects", claude=claude)
    upgrade.agents = [a for a in (claude_agent, codex, antigravity, copilot) if a is not None]
    executor = Executor(
        tasks, security, merge_handlers(manager.handlers, upgrade.handlers(), projects.handlers, videos.handlers,
                                        web.handlers, coder.handlers, deep.handlers, mega.handlers, remote.handlers, gpu.handlers(),
                                        editor.handlers()),
        workers=max(settings.max_parallel_tasks, MAX_SLOTS), max_attempts=settings.task_max_attempts,
        retry_base_delay_s=settings.retry_base_delay_s,
    )
    # how many tasks run at once: app/parallel.py decides by the work mode and the situation
    parallel = Parallel(db, router, tasks)
    executor.limit = parallel.limit
    parallel.running_load = executor.load
    from .parallel import is_max
    executor.owner_first = lambda: is_max(db)  # «максимум»: self-improvement never holds the owner's tasks back
    router.spread = lambda: is_max(db)  # «максимум»: parallel parts go to different free models
    from . import cli_agents
    from .parallel import agent_max
    # «максимум»: parallel tasks go to different subscription agents (Codex, Antigravity, Copilot, Claude Code) and
    # to the free models when every agent is full, instead of all waiting on the first agent in the list
    cli_agents.SPREAD_CAP = lambda: agent_max(db) if is_max(db) else None
    if own_router:  # the local model is off until the owner switches it on (06.12.2026); tests bring their own
        router.local_default = False
    async def _web_notify(task):
        if executor.notify:
            await executor.notify(task)
    web.notify = _web_notify
    deep.notify = _web_notify
    mega.notify = _web_notify
    editor.notify = _web_notify
    modes = ModeMonitor(db, security, router, tasks, on_recover=executor.wake)
    svc = Services(settings, db, tasks, security, router, claude, resources, manager, memory, executor, modes,
                    vm=vm, projects=projects, videos=videos,
                    codex=codex, claude_agent=claude_agent, antigravity=antigravity, copilot=copilot, workers=hub, remote=remote, gpu=gpu, upgrade=upgrade,
                    terminal=terminal, kaggle_llm=kaggle_llm, parallel=parallel)
    from . import upgrade as _upgrade_mod

    async def _probe():
        return await _upgrade_mod.probe(svc)
    upgrade.probe = _probe  # the synthetic canary (plan 2.5): live self-checks before and after a change
    # KARA's hands for the agents and the owner: commands on the server, keys into .env (app/host.py),
    # Windows / GPU / live chat tools for the coding agents (app/agent_tools.py)
    from .agent_tools import AgentGpu, AgentTools
    from .host import HostTasks
    from . import reflect
    reflect.ensure(db)
    executor.handlers = merge_handlers(executor.handlers, HostTasks(svc).handlers(), AgentGpu(svc).handlers(),
                                       reflect.Reflection(svc).handlers())
    executor.on_finish = lambda task: reflect.settle(db, task)
    svc.agent_tools = AgentTools(svc, settings.agent_tools_port)
    terminal.bruce = svc.agent_tools.conf()
    from .dispatch import start_work
    from .awareness import system_state
    manager.state = lambda exclude=None: system_state(svc, exclude_task=exclude)
    from .awareness import task_details
    manager.details = lambda text, chat_id, history: task_details(svc, text, chat_id, history)
    from . import bugs
    bugs.init(db)
    executor.on_error = lambda task, err, trace: bugs.record_task(db, task, err, trace)
    executor.on_bug = lambda task, bug_id: bugs.hotfix(svc, task, bug_id)  # fix first, then continue the task
    manager.dispatch = lambda chat_id, kind, text, prio=2, hint=None: start_work(svc, chat_id, kind, text, prio, hint)
    return svc
