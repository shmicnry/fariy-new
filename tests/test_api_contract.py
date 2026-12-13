"""Keep the checked-in client contract aligned with the mounted service."""

import json
import re
from pathlib import Path

import pytest


def test_published_operations_and_schemas_match_runtime(owner_app):
    app, _ = owner_app
    api = next(r.app for r in app.routes if getattr(r, "path", None) == "/v2")
    live = api.openapi()
    contract = Path(__file__).resolve().parents[1] / "contracts" / "openapi.json"
    published = json.loads(contract.read_text(encoding="utf-8"))
    assert published["paths"].keys() == live["paths"].keys(), "Run scripts/export_contract.py"
    assert published["paths"] == live["paths"]
    assert published["components"]["schemas"] == live["components"]["schemas"]


@pytest.mark.parametrize("prefix", ["/v2", "/api/v1"])
def test_home_operations_require_owner_across_mounts(owner_app, prefix):
    app, client = owner_app
    api = next(r.app for r in app.routes if getattr(r, "path", None) == prefix)
    home = {p: ops for p, ops in api.openapi()["paths"].items() if p.startswith("/home/")}
    assert "/home/life/suggestions/{op}" in home
    device = client.post(
        "/v2/devices", json={"name": "test device"}, headers={"Idempotency-Key": "contract-test"}
    ).raise_for_status().json()
    for path, operations in home.items():
        target = prefix + re.sub(r"\{[^}]+\}", "life", path.replace("{op}", "accept"))
        for method in operations:
            for token, status in [("", 401), ("Bearer " + device["token"], 403)]:
                result = client.request(method, target, headers={"Authorization": token})
                assert result.status_code == status, (target, method, status, result.status_code)
