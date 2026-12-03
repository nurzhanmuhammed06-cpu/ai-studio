import asyncio

import httpx
import pytest

from app.azure_vm import AzureVM, AzureVMError, running_too_long
from app.db import Database


def make_vm(handler):
    return AzureVM("t", "c", "s", "sub", "rg", "wayne-win", ip="1.2.3.4",
                   http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_status_start_stop_use_token_and_deallocate():
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path))
        if "oauth2" in req.url.path:
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        assert req.headers["Authorization"] == "Bearer tok"
        if req.url.path.endswith("/instanceView"):
            return httpx.Response(200, json={"statuses": [{"code": "ProvisioningState/succeeded"},
                                                          {"code": "PowerState/deallocated"}]})
        return httpx.Response(202)

    vm = make_vm(handler)

    async def go():
        st = await vm.status()
        await vm.start()
        await vm.stop()
        return st

    st = asyncio.run(go())
    assert st.power == "deallocated" and not st.billing and st.ip == "1.2.3.4"
    paths = [p for _, p in seen]
    assert sum("oauth2" in p for p in paths) == 1  # token cached
    assert paths[-2].endswith("/start") and paths[-1].endswith("/deallocate")


def test_azure_error_is_readable():
    def handler(req):
        if "oauth2" in req.url.path:
            return httpx.Response(200, json={"access_token": "tok"})
        return httpx.Response(403, json={"error": {"message": "no rights"}})

    with pytest.raises(AzureVMError, match="403: no rights"):
        asyncio.run(make_vm(handler).start())


def test_running_reminder(tmp_path):
    db = Database(tmp_path / "x.db")
    assert running_too_long(db, 0, "running", 3) is None
    assert running_too_long(db, 2 * 3600, "running", 3) is None
    assert "3 ч" in running_too_long(db, 3 * 3600, "running", 3)
    assert running_too_long(db, 4 * 3600, "running", 3) is None  # not again within the window
    assert running_too_long(db, 5 * 3600, "deallocated", 3) is None
    assert running_too_long(db, 6 * 3600, "running", 3) is None  # timer restarted


async def test_relay_vm_uses_function_url():
    import httpx
    from app.azure_vm import RelayVM
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        if "action=status" in str(req.url):
            return httpx.Response(200, json={"statuses": [{"code": "PowerState/deallocated"}]})
        return httpx.Response(202)
    vm = RelayVM("https://f.example/api/vm?code=K", "wayne-win",
                 http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert (await vm.status()).power == "deallocated"
    await vm.start()
    await vm.stop()
    assert seen[1].endswith("code=K&action=start") and seen[2].endswith("action=stop")
