"""Wayne VM relay: an Azure Function that starts, stops and reads ONE VM with its own managed identity.

Needed because the university tenant forbids app registrations (service principals). The function's
identity has "Virtual Machine Contributor" on that VM only; Wayne calls
POST https://<app>/api/vm?code=<function key>&action=status|start|stop.
"""
import json
import os
import urllib.error
import urllib.request

import azure.functions as func

app = func.FunctionApp(http_auth_level=func.AuthLevel.FUNCTION)
ARM = "https://management.azure.com"
API = "2024-07-01"
ACTIONS = {"status": ("GET", "/instanceView"), "start": ("POST", "/start"), "stop": ("POST", "/deallocate")}


def _token() -> str:
    url = f"{os.environ['IDENTITY_ENDPOINT']}?resource={ARM}/&api-version=2019-08-01"
    req = urllib.request.Request(url, headers={"X-IDENTITY-HEADER": os.environ["IDENTITY_HEADER"]})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)["access_token"]


@app.route(route="vm", methods=["POST"])
def vm(req: func.HttpRequest) -> func.HttpResponse:
    action = ACTIONS.get(req.params.get("action", ""))
    if not action:
        return func.HttpResponse('{"error":"action must be status, start or stop"}', status_code=400,
                                 mimetype="application/json")
    method, path = action
    arm = urllib.request.Request(f"{ARM}{os.environ['VM_ID']}{path}?api-version={API}", method=method,
                                 data=b"" if method == "POST" else None,
                                 headers={"Authorization": f"Bearer {_token()}"})
    try:
        with urllib.request.urlopen(arm, timeout=30) as r:
            body, code = r.read(), 200
    except urllib.error.HTTPError as e:
        body, code = e.read(), e.code
    return func.HttpResponse(body or b"{}", status_code=code, mimetype="application/json")
