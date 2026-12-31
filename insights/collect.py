"""Reads `terraform show -json`, keeps each resource's address, type, provider, planned actions
and identity attributes, and uploads them with the job's GitHub OIDC token. With kind inventory,
lists a Google Cloud scope's resources and sends only their names, types and projects.
Never fails the job."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

IDENTITY = ("id", "name", "project", "region", "zone", "location", "self_link", "arn")
MAX_VALUE = 1000
MAX_RESOURCES = 20_000
MAX_BYTES = 8 * 1024 * 1024
AUDIENCE = "discountrunners"
MAX_ASSETS = 40_000
SCOPES = ("projects/", "folders/", "organizations/")


def _sensitive(marks, key: str) -> bool:
    return isinstance(marks, dict) and bool(marks.get(key))


def identity(values, sensitive=None, unknown=None) -> dict[str, str]:
    """Scalar identity attributes that are neither marked sensitive nor unknown yet."""
    out: dict[str, str] = {}
    if not isinstance(values, dict):
        return out
    for key in IDENTITY:
        v = values.get(key)
        if _sensitive(sensitive, key) or _sensitive(unknown, key):
            continue
        if isinstance(v, bool) or v is None or isinstance(v, (dict, list)):
            continue
        out[key] = str(v)[:MAX_VALUE]
    return out


def _resource(address, mode, type_, provider, ident, actions=()) -> dict:
    return {"address": address, "mode": mode, "type": type_, "provider": provider or "",
            "identity": ident, "actions": list(actions)}


def _change(rc: dict) -> dict | None:
    if rc.get("mode") != "managed":
        return None
    ch = rc.get("change") or {}
    actions = [a for a in ch.get("actions") or [] if a in
               ("create", "read", "update", "delete", "no-op")][:2]
    gone = actions == ["delete"]
    ident = identity(ch.get("before") if gone else ch.get("after"),
                     ch.get("before_sensitive") if gone else ch.get("after_sensitive"),
                     None if gone else ch.get("after_unknown"))
    return _resource(rc["address"], "managed", rc["type"], rc.get("provider_name"), ident, actions)


def from_plan(doc: dict) -> tuple[list[dict], list[dict]]:
    resources = [r for rc in doc.get("resource_changes") or [] if (r := _change(rc))]
    drift = [r for rc in doc.get("resource_drift") or [] if (r := _change(rc))]
    return resources, drift


def _modules(module: dict):
    yield from module.get("resources") or []
    for child in module.get("child_modules") or []:
        yield from _modules(child)


def from_state(doc: dict) -> list[dict]:
    root = (doc.get("values") or {}).get("root_module") or {}
    return [_resource(r["address"], "managed", r["type"], r.get("provider_name"),
                      identity(r.get("values"), r.get("sensitive_values")))
            for r in _modules(root) if r.get("mode") == "managed"]


def snapshot(kind: str, doc: dict, engine: str, directory: str, workspace: str) -> dict:
    if kind == "plan":
        resources, drift = from_plan(doc)
    else:
        resources, drift = from_state(doc), []
    return {"v": 1, "kind": kind, "engine": engine,
            "engine_version": str(doc.get("terraform_version") or "")[:40],
            "working_directory": directory or ".", "workspace": workspace or "default",
            "resources": resources[:MAX_RESOURCES], "drift": drift[:MAX_RESOURCES]}


def inventory(scope: str, records: list[dict]) -> dict:
    """Only name, type and project of each Cloud Asset Inventory search result."""
    assets = [{"name": str(r["name"])[:2000], "asset_type": str(r["assetType"])[:200],
               "project": str(r["project"])[:100] if r.get("project") else None}
              for r in records if isinstance(r, dict) and r.get("name") and r.get("assetType")
              and str(r["name"]).startswith("//")]
    return {"v": 1, "cloud": "gcp", "scope": scope, "assets": assets[:MAX_ASSETS]}


def inventory_endpoint(endpoint: str) -> str:
    return endpoint.rsplit("/", 1)[0] + "/inventory"


def oidc_token() -> str:
    url, bearer = (os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL"),
                   os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN"))
    if not url or not bearer:
        raise RuntimeError("no OIDC token: give the job `permissions: id-token: write`")
    sep = "&" if "?" in url else "?"
    req = urllib.request.Request(f"{url}{sep}audience={urllib.parse.quote(AUDIENCE)}",
                                 headers={"Authorization": f"Bearer {bearer}"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)["value"]


def upload(endpoint: str, body: bytes, token: str, tries: int = 4) -> dict:
    """Retries a busy (503) answer after its Retry-After, up to `tries` attempts."""
    for attempt in range(tries):
        req = urllib.request.Request(endpoint, data=body, method="POST", headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code != 503 or attempt == tries - 1:
                detail = e.read().decode(errors="replace")[:300]
                raise RuntimeError(f"HTTP {e.code}: {detail}") from None
            time.sleep(min(int(e.headers.get("Retry-After") or 10), 30))
    raise RuntimeError("unreachable")


def main() -> int:
    env = os.environ
    kind, engine = env.get("TFI_KIND", ""), env.get("TFI_ENGINE", "terraform")
    if kind == "inventory":
        return send_inventory(env)
    if kind not in ("plan", "state") or engine not in ("terraform", "tofu"):
        print("::warning::Terraform insights: kind must be plan or state and engine terraform "
              "or tofu; sent nothing")
        return 0
    cmd = [engine, "show", "-json"] + ([env.get("TFI_PLAN") or "tfplan"] if kind == "plan" else [])
    try:
        out = subprocess.run(cmd, capture_output=True, check=True, timeout=600).stdout
        snap = snapshot(kind, json.loads(out), engine, env.get("TFI_DIR", "."),
                        env.get("TFI_WORKSPACE", "default"))
        body = json.dumps(snap).encode()
        if len(body) > MAX_BYTES:
            print("::warning::Terraform insights: snapshot too large; sent nothing")
            return 0
        result = upload(env["TFI_ENDPOINT"], body, oidc_token())
        again = " again" if result.get("duplicate") else ""
        print(f"Terraform insights: sent {kind} ({len(snap['resources'])} resources){again}")
    except subprocess.CalledProcessError as e:
        print(f"::warning::Terraform insights: `{' '.join(cmd)}` failed: "
              f"{e.stderr.decode(errors='replace')[-500:]}")
    except Exception as e:  # noqa: BLE001
        print(f"::warning::Terraform insights: sent nothing: {e}")
    return 0


def send_inventory(env) -> int:
    scope = env.get("TFI_SCOPE", "")
    if not scope.startswith(SCOPES):
        print("::warning::Terraform insights: scope must be projects/ID, folders/ID or "
              "organizations/ID; sent nothing")
        return 0
    cmd = ["gcloud", "asset", "search-all-resources", f"--scope={scope}", "--format=json",
           "--page-size=500"]
    try:
        out = subprocess.run(cmd, capture_output=True, check=True, timeout=1800).stdout
        body = inventory(scope, json.loads(out or b"[]"))
        result = upload(inventory_endpoint(env["TFI_ENDPOINT"]), json.dumps(body).encode(),
                        oidc_token())
        print(f"Terraform insights: sent {len(body['assets'])} resources of {scope}; "
              f"{result.get('unmanaged', 0)} not managed by Terraform")
    except subprocess.CalledProcessError as e:
        print(f"::warning::Terraform insights: `{' '.join(cmd)}` failed: "
              f"{e.stderr.decode(errors='replace')[-500:]}")
    except Exception as e:  # noqa: BLE001
        print(f"::warning::Terraform insights: sent nothing: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
