import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import collect  # noqa: E402

PLAN = {
    "terraform_version": "1.9.8",
    "resource_changes": [
        {"address": "google_sql_user.app", "mode": "managed", "type": "google_sql_user",
         "provider_name": "registry.terraform.io/hashicorp/google",
         "change": {"actions": ["create"],
                    "after": {"name": "app", "password": "hunter2", "project": "p1",
                              "id": None, "instance": "db"},
                    "after_unknown": {"id": True}, "after_sensitive": {"password": True}}},
        {"address": "google_storage_bucket.old", "mode": "managed",
         "type": "google_storage_bucket", "provider_name": "google",
         "change": {"actions": ["delete"], "before": {"name": "old", "id": "old",
                                                      "labels": {"k": "v"}},
                    "before_sensitive": {}, "after": None}},
        {"address": "data.google_project.p", "mode": "data", "type": "google_project",
         "change": {"actions": ["read"], "after": {"id": "p1"}}},
    ],
    "resource_drift": [
        {"address": "google_compute_instance.vm", "mode": "managed",
         "type": "google_compute_instance", "provider_name": "google",
         "change": {"actions": ["update"], "after": {"name": "vm", "zone": "us-west4-a",
                                                     "metadata": {"ssh-keys": "x"}}}},
    ],
}

STATE = {
    "terraform_version": "1.9.8",
    "values": {"root_module": {
        "resources": [{"address": "random_password.p", "mode": "managed",
                       "type": "random_password", "provider_name": "random",
                       "values": {"id": "none", "result": "s3cret"},
                       "sensitive_values": {"result": True}}],
        "child_modules": [{"resources": [
            {"address": "module.net.google_compute_network.n", "mode": "managed",
             "type": "google_compute_network", "provider_name": "google",
             "values": {"id": "projects/p1/global/networks/n", "name": "n", "project": "p1",
                        "mtu": 1460}, "sensitive_values": {"name": True}}]}],
    }},
}


def test_plan_keeps_only_identities_and_actions():
    snap = collect.snapshot("plan", PLAN, "terraform", "infra", "default")
    assert snap["resources"] == [
        {"address": "google_sql_user.app", "mode": "managed", "type": "google_sql_user",
         "provider": "registry.terraform.io/hashicorp/google",
         "identity": {"name": "app", "project": "p1"}, "actions": ["create"]},
        {"address": "google_storage_bucket.old", "mode": "managed",
         "type": "google_storage_bucket", "provider": "google",
         "identity": {"id": "old", "name": "old"}, "actions": ["delete"]},
    ]
    assert snap["drift"][0]["identity"] == {"name": "vm", "zone": "us-west4-a"}
    assert snap["engine_version"] == "1.9.8"


def test_state_walks_modules_and_drops_sensitive_identity():
    snap = collect.snapshot("state", STATE, "tofu", ".", "prod")
    assert [(r["address"], r["identity"]) for r in snap["resources"]] == [
        ("random_password.p", {"id": "none"}),
        ("module.net.google_compute_network.n",
         {"id": "projects/p1/global/networks/n", "project": "p1"}),
    ]


def test_no_secret_reaches_the_payload():
    body = json.dumps([collect.snapshot("plan", PLAN, "terraform", ".", "default"),
                       collect.snapshot("state", STATE, "terraform", ".", "default")])
    for secret in ("hunter2", "s3cret", "ssh-keys", "labels", "1460"):
        assert secret not in body


def test_a_failure_never_fails_the_job(monkeypatch, capsys):
    monkeypatch.setenv("TFI_KIND", "plan")
    monkeypatch.setenv("TFI_ENGINE", "terraform")
    monkeypatch.setenv("TFI_ENDPOINT", "https://127.0.0.1:9/none")
    monkeypatch.setenv("PATH", "/nonexistent")
    assert collect.main() == 0
    assert "::warning::" in capsys.readouterr().out


def test_inventory_keeps_only_name_type_and_project():
    records = [{"name": "//storage.googleapis.com/b", "assetType": "storage.googleapis.com/Bucket",
                "project": "projects/111", "labels": {"owner": "x"}, "location": "us"},
               {"name": "not-a-full-name", "assetType": "x"}, "junk"]
    body = collect.inventory("projects/p", records)
    assert body == {"v": 1, "cloud": "gcp", "scope": "projects/p", "assets": [
        {"name": "//storage.googleapis.com/b", "asset_type": "storage.googleapis.com/Bucket",
         "project": "projects/111"}]}


def test_inventory_endpoint_sits_beside_snapshots():
    assert collect.inventory_endpoint(
        "https://api.discountrunners.io/v1/terraform/snapshots") == \
        "https://api.discountrunners.io/v1/terraform/inventory"
