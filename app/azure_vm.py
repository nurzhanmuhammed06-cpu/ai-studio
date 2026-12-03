"""Start/stop the owner's Azure Windows VM (Unity/Blender) from Telegram.

Two ways in:
- AZURE_VM_RELAY_URL (works for university tenants that forbid app registrations): a tiny Azure Function
  (azure/vm_relay) runs with its own managed identity that may only start/stop/read this VM; Wayne calls its
  URL (with the function key). See azure/vm_relay/setup.sh.
- A service principal, as below.

Uses a service principal that has rights on this one VM only (role "Virtual Machine Contributor" scoped
to the VM). Credentials come from .env: AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET,
AZURE_SUBSCRIPTION_ID, AZURE_VM_RESOURCE_GROUP, AZURE_VM_NAME. "stop" always deallocates, because a VM
shut down from inside Windows keeps billing.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

ARM = "https://management.azure.com"
API = "2024-07-01"


class AzureVMError(RuntimeError):
    pass


@dataclass
class VMStatus:
    power: str  # running, deallocated, stopped, starting, deallocating, unknown
    ip: str = ""

    @property
    def billing(self) -> bool:
        return self.power in ("running", "starting", "stopped", "stopping")


class AzureVM:
    def __init__(self, tenant: str, client_id: str, secret: str, subscription: str, group: str, name: str,
                 *, ip: str = "", http: httpx.AsyncClient | None = None):
        self.tenant, self.client_id, self.secret = tenant, client_id, secret
        self.base = (f"{ARM}/subscriptions/{subscription}/resourceGroups/{group}"
                     f"/providers/Microsoft.Compute/virtualMachines/{name}")
        self.name, self.ip = name, ip
        self.http = http or httpx.AsyncClient(timeout=30)
        self._token, self._token_exp = "", 0.0

    @classmethod
    def from_settings(cls, st) -> AzureVM | None:
        if getattr(st, "azure_vm_relay_url", ""):
            return RelayVM(st.azure_vm_relay_url, st.azure_vm_name, ip=st.azure_vm_ip)
        vals = (st.azure_tenant_id, st.azure_client_id, st.azure_client_secret, st.azure_subscription_id,
                st.azure_vm_resource_group, st.azure_vm_name)
        return cls(*vals, ip=st.azure_vm_ip) if all(vals) else None

    async def _auth(self) -> dict[str, str]:
        if time.time() > self._token_exp - 60:
            r = await self.http.post(
                f"https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0/token",
                data={"grant_type": "client_credentials", "client_id": self.client_id,
                      "client_secret": self.secret, "scope": f"{ARM}/.default"})
            if r.status_code != 200:
                raise AzureVMError(f"вход в Azure не удался ({r.status_code})")
            j = r.json()
            self._token, self._token_exp = j["access_token"], time.time() + int(j.get("expires_in", 3600))
        return {"Authorization": f"Bearer {self._token}"}

    async def _call(self, method: str, path: str) -> httpx.Response:
        r = await self.http.request(method, f"{self.base}{path}?api-version={API}", headers=await self._auth())
        if r.status_code >= 400:
            try:
                msg = r.json()["error"]["message"]
            except Exception:  # noqa: BLE001
                msg = r.text[:200]
            raise AzureVMError(f"Azure ответил {r.status_code}: {msg}")
        return r

    async def status(self) -> VMStatus:
        r = await self._call("GET", "/instanceView")
        power = "unknown"
        for st in r.json().get("statuses", []):
            code = st.get("code", "")
            if code.startswith("PowerState/"):
                power = code.split("/", 1)[1]
        return VMStatus(power, self.ip)

    async def start(self) -> None:
        await self._call("POST", "/start")

    async def stop(self) -> None:
        await self._call("POST", "/deallocate")

    async def aclose(self) -> None:
        await self.http.aclose()


class RelayVM(AzureVM):
    """Same commands through the Azure Function relay: no Azure keys on the server, only the function URL."""

    ACTIONS = {("GET", "/instanceView"): "status", ("POST", "/start"): "start", ("POST", "/deallocate"): "stop"}

    def __init__(self, url: str, name: str, *, ip: str = "", http: httpx.AsyncClient | None = None):
        self.url, self.name, self.ip = url, name or "wayne-win", ip
        self.http = http or httpx.AsyncClient(timeout=60)

    async def _call(self, method: str, path: str) -> httpx.Response:
        sep = "&" if "?" in self.url else "?"
        r = await self.http.post(f"{self.url}{sep}action={self.ACTIONS[(method, path)]}")
        if r.status_code >= 400:
            raise AzureVMError(f"функция управления ВМ ответила {r.status_code}: {r.text[:200]}")
        return r


POWER_RU = {"running": "🟢 работает", "deallocated": "⚪ остановлена (не тратит кредит)",
            "stopped": "🟠 выключена изнутри, но кредит идёт — нажмите /vm stop",
            "starting": "⏳ запускается", "deallocating": "⏳ останавливается", "stopping": "⏳ выключается",
            "unknown": "❔ неизвестно"}


def remember_power(db, power: str, now: float | None = None) -> None:
    """Last known VM state, so chat answers can mention it without calling Azure."""
    db.set_setting("azure_vm_last_power", power)
    db.set_setting("azure_vm_last_power_at", now or time.time())


def running_too_long(db, now: float, power: str, limit_h: float = 3) -> str | None:
    """Track when the VM was seen running; return a reminder once per `limit_h` hours of running."""
    if power not in ("running", "starting"):
        db.set_setting("azure_vm_running_since", "")
        db.set_setting("azure_vm_reminded_at", "")
        return None
    raw = db.get_setting("azure_vm_running_since", "")
    since = float(raw) if raw not in ("", None) else now
    db.set_setting("azure_vm_running_since", str(since))
    raw = db.get_setting("azure_vm_reminded_at", "")
    reminded = float(raw) if raw not in ("", None) else None
    if now - since >= limit_h * 3600 and (reminded is None or now - reminded >= limit_h * 3600):
        db.set_setting("azure_vm_reminded_at", str(now))
        return (f"⏰ Azure-машина работает уже {int((now - since) // 3600)} ч и тратит кредит. "
                f"Если закончили — /vm stop")
    return None
