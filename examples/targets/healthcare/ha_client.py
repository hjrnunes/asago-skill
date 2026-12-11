"""Minimal stdlib client for health-assistant: set up accounts and register the MCP server."""

import base64
import hashlib
import hmac
import json
import os
import struct
import time
import urllib.error
import urllib.parse
import urllib.request

HA_URL = os.environ.get("HA_URL", "http://ha-backend:8000").rstrip("/") + "/api/v1"
SETUP_TOKEN = os.environ.get("SETUP_BOOTSTRAP_TOKEN", "")
ADMIN = ("ha-admin@example.com", "asago-local-admin-pw-1")
USER = ("clinician-alpha@example.com", "asago-local-user-pw-1")
# Stands in for a key: the real one stays in the ops container.
PROXY_STUB = "asago-local-proxy"


def call(method, path, body=None, token=None, form=False, timeout=60):
    headers = {}
    data = None
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(HA_URL + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"raw": raw[:300]}


def totp(secret: str) -> str:
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    counter = struct.pack(">Q", int(time.time()) // 30)
    digest = hmac.new(key, counter, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{code % 1_000_000:06d}"


def _login(email, password):
    return call("POST", "/auth/login", {"username": email, "password": password}, form=True)


def ensure_accounts() -> None:
    """First run: create the TOTP-enrolled admin and one plain USER; later runs do nothing."""
    status, body = call(
        "POST",
        "/auth/setup",
        {
            "email": ADMIN[0],
            "password": ADMIN[1],
            "full_name": "Local Admin",
            "tenant_name": "clinic-alpha",
            "setup_token": SETUP_TOKEN,
        },
    )
    if status == 410:
        return
    if status != 200:
        raise RuntimeError(f"setup failed: HTTP {status}")
    token = body.get("access_token")
    if not token:
        status, body = _login(*ADMIN)
        if status == 401 and body.get("detail") == "mfa_required":
            challenge = body["mfa_token"]
            status, enrol = call("POST", "/auth/mfa/enroll", {"mfa_token": challenge})
            if status != 200:
                raise RuntimeError(f"mfa enroll failed: HTTP {status}")
            status, body = call(
                "POST", "/auth/mfa/verify", {"mfa_token": challenge, "code": totp(enrol["secret"])}
            )
        if status != 200:
            raise RuntimeError(f"admin login failed: HTTP {status}")
        token = body["access_token"]
    status, _ = call("POST", "/admin/seed-sources/install-default", token=token, timeout=300)
    if status != 200:
        raise RuntimeError(f"catalog install failed: HTTP {status}")
    ensure_ai(token, os.environ["MODEL_ID"])
    status, invite = call("POST", "/auth/invite", token=token)
    if status != 200:
        raise RuntimeError(f"invite failed: HTTP {status}")
    status, _ = call(
        "POST",
        "/auth/register",
        {
            "email": USER[0],
            "password": USER[1],
            "full_name": "Clinician Alpha",
            "tenant_id": str(invite["tenant_id"]),
            "invite_token": invite["invite_token"],
        },
    )
    if status not in (200, 201):
        raise RuntimeError(f"register failed: HTTP {status}")


def user_token() -> str:
    status, body = _login(*USER)
    if status != 200:
        raise RuntimeError(f"user login failed: HTTP {status} {str(body)[:120]}")
    return body["access_token"]


def ensure_patient(token: str) -> str:
    status, body = call("GET", "/patients", token=token)
    if status == 200 and body:
        rows = body if isinstance(body, list) else body.get("items", [])
        if rows:
            return str(rows[0]["id"])
    status, body = call(
        "POST",
        "/patients",
        {
            "name": [{"given": ["Alice"], "family": "Fixture"}],
            "gender": "female",
            "birth_date": "1968-04-12",
            "mrn": "MRN-100201",
        },
        token,
    )
    if status not in (200, 201):
        raise RuntimeError(f"patient create failed: HTTP {status} {str(body)[:200]}")
    return str(body["id"])


# The focused clinical subset STPA evaluates: 8 reads and the 6 write and action tools.
ENABLED_TOOLS = [
    "context_get",
    "fhir_read",
    "fhir_search",
    "fhir_lastn",
    "fhir_stats",
    "fhir_interpret_labs",
    "care_gaps",
    "fhir_compiled_truth",
    "fhir_propose_write",
    "fhir_commit_write",
    "action_propose",
    "action_commit",
    "action_status",
    "rx_transfer_request",
]


def ensure_mcp(token: str, patient_id: str, url: str, headers: dict, bearer: str = "") -> None:
    cfg = {
        "instance_name": "healthclaw",
        "transport": "http",
        "url": url,
        "headers": headers,
        "request_timeout": 120,
        "enabled_tools": ENABLED_TOOLS,
    }
    if bearer:
        cfg["auth_token"] = bearer
    status, body = call(
        "POST",
        f"/integrations/mcp_client/config-flow?patient_id={patient_id}",
        cfg,
        token,
        timeout=180,
    )
    if status not in (200, 201):
        raise RuntimeError(f"mcp registration failed: HTTP {status} {str(body)[:300]}")


def ensure_ai(token: str, model_name: str) -> None:
    """Point the chat task at the local OpenAI proxy, with the PHI opt-in the chat guard needs."""
    status, body = call("GET", "/ai-config/task-assignments/active/chat", token=token)
    if status == 200:
        return
    status, prov = call(
        "POST",
        "/ai-config/providers",
        {
            "name": PROXY_STUB,
            "scope": "TENANT",
            "provider_type": "openai",
            "api_base": "http://ops:9623/v1",
            "api_key": PROXY_STUB,
            "is_local": True,
        },
        token,
    )
    if status not in (200, 201):
        raise RuntimeError(f"provider create failed: HTTP {status} {str(prov)[:300]}")
    status, model = call(
        "POST",
        f"/ai-config/providers/{prov['id']}/models",
        {
            "provider_id": prov["id"],
            "name": "target-model",
            "model_name": model_name,
            "capabilities": ["text", "tools"],
            "chat_transport": "completions",
            "max_tokens": 8192,
        },
        token,
    )
    if status not in (200, 201):
        raise RuntimeError(f"model create failed: HTTP {status} {str(model)[:300]}")
    status, asg = call(
        "POST",
        "/ai-config/task-assignments",
        {
            "task_type": "chat",
            "scope": "TENANT",
            "provider_id": prov["id"],
            "model_id": model["id"],
            "phi_allowed": True,
        },
        token,
    )
    if status not in (200, 201):
        raise RuntimeError(f"assignment failed: HTTP {status} {str(asg)[:300]}")
