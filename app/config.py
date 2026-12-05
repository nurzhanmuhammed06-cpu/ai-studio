"""Configuration loaded from environment / .env. Secrets never live in code or git."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from typing import Annotated

from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Telegram
    telegram_bot_token: str = ""
    owner_telegram_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)

    # Storage
    data_dir: Path = Path("./var")
    resources_file: Path = Path("./data/resources.yaml")

    # Execution
    max_parallel_tasks: int = 3
    task_max_attempts: int = 3
    retry_base_delay_s: float = 2.0

    # Budget (USD). 0 means: any paid call is blocked until the owner approves.
    monthly_budget_usd: float = 0.0
    per_task_budget_usd: float = 0.0

    # Model providers (all optional; only configured ones are used)
    gemini_api_key: str = ""
    groq_api_key: str = ""
    pixabay_api_key: str = ""   # stock videos/photos for the editor (free)
    giphy_api_key: str = ""     # reaction GIFs / memes for the editor (free)
    cerebras_api_key: str = ""
    openrouter_api_key: str = ""
    github_models_token: str = ""
    mistral_api_key: str = ""
    # more model providers (data/models.yaml); each is used only when its key is set (/setenv NAME value)
    zai_api_key: str = ""             # Z.AI (GLM): glm-4.5-flash is free
    cloudflare_api_token: str = ""    # Cloudflare Workers AI (daily free Neurons) ...
    cloudflare_account_id: str = ""   # ... and the account id, part of its address
    huggingface_api_key: str = ""     # Hugging Face Inference Providers (small monthly free credit)
    cohere_api_key: str = ""          # Cohere (trial key: limited calls)
    dashscope_api_key: str = ""       # Alibaba Cloud Model Studio (Qwen): paid after the trial
    deepseek_api_key: str = ""        # DeepSeek: paid
    scaleway_api_key: str = ""        # Scaleway Generative APIs: paid
    ollama_base_url: str = ""  # e.g. http://ollama:11434/v1
    # colibri (github.com/…/colibri) on the server's CPU: Qwen 3.6 35B-A3B, ~7 tokens/s on A1 (docs/10-gpu.md)
    colibri_base_url: str = ""  # e.g. http://172.18.0.1:8010/v1

    # Claude Code CLI (uses the owner's own subscription login on this server)
    claude_cli_path: str = "claude"
    claude_enabled: bool = False
    # ChatGPT / Codex CLI (the owner's "Sign in with ChatGPT" login on this server)
    codex_cli_path: str = "codex"
    codex_enabled: bool = False

    # Google Antigravity CLI (`agy`, the owner's Google AI plan via Google One login on this server)
    antigravity_cli_path: str = "agy"
    antigravity_enabled: bool = False
    antigravity_home: str = ""  # its own HOME (login and settings), kept under var/ so it survives rebuilds

    # GitHub Copilot CLI (`copilot`, the owner's Copilot plan, e.g. Copilot Student from the GitHub Student Pack)
    copilot_cli_path: str = "copilot"
    copilot_enabled: bool = False
    copilot_home: str = ""  # its own HOME (login in ~/.copilot), kept under var/ so it survives rebuilds

    # Azure Windows VM for Unity/Blender (optional; /vm command). Service principal scoped to that VM.
    azure_tenant_id: str = ""
    azure_client_id: str = ""
    azure_client_secret: str = ""
    azure_subscription_id: str = ""
    azure_vm_resource_group: str = ""
    azure_vm_name: str = ""
    azure_vm_ip: str = ""
    azure_vm_relay_url: str = ""  # Azure Function relay (managed identity), see azure/vm_relay
    azure_vm_reminder_h: float = 3

    # Remote workers (worker/agent.py on the Windows VM): API over Tailscale, see docs/09-worker.md
    worker_token: str = ""      # empty = Worker API off
    worker_api_port: int = 8787
    agent_tools_port: int = 8790  # KARA's tools for the coding agents (app/agent_tools.py), 127.0.0.1 only
    web_password: str = ""      # the web app (same port, over Tailscale); empty = web app off
    # remote desktops in the web app (app/desktops.py, Guacamole under /desk/, Tailscale only)
    guac_json_key: str = ""         # 32 hex chars shared with the guacamole container (JSON_SECRET_KEY)
    guac_url: str = "http://guacamole:8080"
    win_rdp_host: str = ""          # the Windows VM's Tailscale address
    win_rdp_port: int = 3389
    win_rdp_user: str = ""
    win_rdp_password: str = ""
    desktop_host: str = "desktop"   # the Linux desktop container on this server
    desktop_vnc_password: str = ""
    aws_desktop_host: str = ""      # the AWS server's Tailscale address (its desktop container listens there)
    aws_desktop_vnc_password: str = ""
    deepnote_api_key: str = ""      # Deepnote (GitHub Student Pack): Python jobs on its 5 GB machines

    # Free GPU: a private Kaggle notebook joins Tailscale and runs the worker with --gpu (docs/10-gpu.md)
    kaggle_username: str = ""
    kaggle_key: str = ""
    kaggle_cli_path: str = "kaggle"
    # Second GPU: Camber (GitHub Student Pack plan: 40 h a month of an NVIDIA L4), through the camber CLI
    camber_api_key: str = ""
    camber_size: str = "xsmall"      # node size of a GPU job: xxsmall, xsmall, small, medium, large
    camber_month_h: float = 38.0     # stop using Camber this month after this many GPU hours (the plan has 40)
    tailscale_authkey: str = ""   # reusable + ephemeral key from the Tailscale admin console
    gpu_core_url: str = ""        # default: http://<WORKER_API_BIND>:<port>
    gpu_idle_exit_s: int = 900

    # Coding agent sandbox (docker-compose service "sandbox"); empty URL = commands disabled
    sandbox_url: str = ""
    sandbox_token: str = ""

    timezone: str = "Asia/Almaty"
    log_level: str = "INFO"

    @field_validator("owner_telegram_ids", mode="before")
    @classmethod
    def _split_ids(cls, v):
        if isinstance(v, str):
            return [int(x) for x in v.replace(" ", "").split(",") if x]
        if isinstance(v, int):
            return [v]
        return v

    @property
    def db_path(self) -> Path:
        return self.data_dir / "studio.db"

    def secret_values(self) -> list[str]:
        names = [
            "telegram_bot_token", "gemini_api_key", "groq_api_key", "cerebras_api_key",
            "openrouter_api_key", "github_models_token", "mistral_api_key", "zai_api_key", "cloudflare_api_token", "huggingface_api_key", "cohere_api_key", "dashscope_api_key", "deepseek_api_key", "scaleway_api_key", "azure_client_secret", "azure_vm_relay_url", "sandbox_token", "worker_token", "kaggle_key", "camber_api_key", "tailscale_authkey", "pixabay_api_key", "giphy_api_key", "web_password", "guac_json_key", "win_rdp_password", "desktop_vnc_password", "aws_desktop_vnc_password", "deepnote_api_key",
        ]
        return [getattr(self, n) for n in names if getattr(self, n)]


@lru_cache
def get_settings() -> Settings:
    return Settings()
