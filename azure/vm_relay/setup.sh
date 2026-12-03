# Wayne VM relay setup. Paste into Azure Cloud Shell (Bash) at portal.azure.com, then run:  wayne_relay
# Creates in wayne-win_group: a storage account + a Flex Consumption Function App (free monthly grant)
# whose managed identity may only start/stop/read the VM wayne-win. Prints the URL for Wayne's .env.
wayne_relay() {
  local RG="${RG:-wayne-win_group}" VM="${VM:-wayne-win}" LOC="${LOC:-swedencentral}"
  local SUF="$(date +%s | tail -c 7)$RANDOM"
  local ST="wrelay${SUF}" APP="wayne-vm-${SUF}" DIR; DIR="$(mktemp -d)"
  local VMID; VMID="$(az vm show -g "$RG" -n "$VM" --query id -o tsv)" || { echo "VM not found"; return 1; }
  echo "0/6 enabling Functions for this subscription (one time, 1-2 min)"
  az provider register --namespace Microsoft.Web --wait || return 1
  echo "1/6 storage $ST ($LOC)"
  az storage account create -n "$ST" -g "$RG" -l "$LOC" --sku Standard_LRS --allow-blob-public-access false -o none || return 1
  echo "2/6 function app $APP"
  az functionapp create -g "$RG" -n "$APP" --storage-account "$ST" --flexconsumption-location "$LOC" \
     --runtime python --runtime-version 3.11 -o none || return 1
  echo "3/6 managed identity + role on the VM only"
  local PID; PID="$(az functionapp identity assign -g "$RG" -n "$APP" --query principalId -o tsv)" || return 1
  sleep 20
  az role assignment create --assignee-object-id "$PID" --assignee-principal-type ServicePrincipal \
     --role "Virtual Machine Contributor" --scope "$VMID" -o none || return 1
  az functionapp config appsettings set -g "$RG" -n "$APP" --settings "VM_ID=$VMID" -o none || return 1
  echo "4/6 code"
  mkdir -p "$DIR/src"
  cat > "$DIR/src/function_app.py" <<'PYEOF'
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
PYEOF
  cat > "$DIR/src/requirements.txt" <<'REQEOF'
azure-functions
REQEOF
  cat > "$DIR/src/host.json" <<'HOSTEOF'
{"version": "2.0", "extensionBundle": {"id": "Microsoft.Azure.Functions.ExtensionBundle", "version": "[4.*, 5.0.0)"}}
HOSTEOF
  (cd "$DIR/src" && zip -qr "$DIR/relay.zip" .) || return 1
  echo "5/6 deploy (2-4 min)"
  az functionapp deployment source config-zip -g "$RG" -n "$APP" --src "$DIR/relay.zip" --build-remote true -o none || return 1
  sleep 30
  echo "6/6 test"
  local HOST KEY; HOST="$(az functionapp show -g "$RG" -n "$APP" --query "properties.defaultHostName || defaultHostName || hostNames[0]" -o tsv)"
  KEY="$(az functionapp function keys list -g "$RG" -n "$APP" --function-name vm --query default -o tsv)"
  local URL="https://$HOST/api/vm?code=$KEY"
  curl -s -X POST "$URL&action=status" | head -c 300; echo
  echo
  echo "=== Put this line into Wayne's .env (do NOT paste it into chats) ==="
  echo "AZURE_VM_RELAY_URL=$URL"
}
