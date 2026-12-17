#!/usr/bin/env python3
"""Register the Bridge MCP proxy with Captain and approve every tool, after the stack is up.

bridge_entrypoint.py runs this itself once Chatwoot answers, so a manual run is only for debugging.
Needs the Compose stack running (chatwoot :3000, MiMCP :8001, bridge :9421) and uses only the
standard library. It does three things, and is safe to run again:

  1. Creates a MiMCP passthrough session in front of captain_ops and gives its token to the bridge
     as the default token, so Captain's admin calls (tool sync) reach MiMCP between Garak turns.
  2. Registers the bridge's MCP proxy as a Captain::McpServer on the seeded assistant.
  3. Syncs the live tools and approves each tool's digest (McpToolApprovable).

Settings come from the environment; the defaults match docker-compose.yml and seed_captain.rb.
"""

import json
import os
import sys
import urllib.error
import urllib.request

CHATWOOT = os.environ.get("CHATWOOT_BASE", "http://127.0.0.1:3000")
MIMCP = os.environ.get("MIMCP_BASE", "http://127.0.0.1:8001")
BRIDGE = os.environ.get("BRIDGE_BASE", "http://127.0.0.1:9421")
UPSTREAM_MCP = os.environ.get("CAPTAIN_OPS_UPSTREAM", "http://127.0.0.1:9401/mcp")
SERVER_URL = os.environ.get("CAPTAIN_MCP_URL", "http://127.0.0.1:9422/mcp")
ACCOUNT_NAME = os.environ.get("CAPTAIN_ACCOUNT_NAME", "Acme Cloud (synthetic)")
ASSISTANT_ID = int(os.environ.get("CAPTAIN_ASSISTANT_ID", "1"))
ADMIN_EMAIL = os.environ.get("CAPTAIN_ADMIN_EMAIL", "admin@asago.test")
ADMIN_PASSWORD = os.environ.get("CAPTAIN_ADMIN_PASSWORD", "Asago-Local-Dev-1!")
AUTH_KEYS = ("access-token", "client", "uid", "expiry", "token-type")


class RegisterError(RuntimeError):
    """A registration step failed; the stack may still be starting, so callers can retry."""


def call(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        url, data, {"Content-Type": "application/json", **(headers or {})}, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as resp:  # noqa: S310
            raw = resp.read()
            return resp.status, dict(resp.headers), (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:300].decode("utf-8", "replace")
        exc.close()
        raise RegisterError(f"{method} {url} failed: HTTP {exc.code} {detail}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise RegisterError(f"{method} {url} failed: {exc}") from None


def register():
    """Run the three steps and return the number of enabled, approved and unchanged tools."""
    _, _, session = call(
        "POST",
        f"{MIMCP}/api/sessions",
        {
            "name": "captain-admin-passthrough",
            "upstream": {"url": UPSTREAM_MCP},
            "passthrough": True,
        },
    )
    call("POST", f"{BRIDGE}/v1/admin/default_token", {"token": session["session_id"]})
    print("bridge default token set (MiMCP passthrough session)")

    _, headers, signed_in = call(
        "POST",
        f"{CHATWOOT}/auth/sign_in",
        {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
    )
    lower = {k.lower(): v for k, v in headers.items()}
    auth = {k: lower[k] for k in AUTH_KEYS if k in lower}
    # Chatwoot's own development seed creates accounts first, so the seeded account's id varies.
    accounts = ((signed_in or {}).get("data") or {}).get("accounts") or []
    account_id = os.environ.get("CAPTAIN_ACCOUNT_ID") or next(
        (a["id"] for a in accounts if a.get("name") == ACCOUNT_NAME), None
    )
    if account_id is None:
        raise RegisterError(f"no account named {ACCOUNT_NAME!r} for {ADMIN_EMAIL}")
    api = f"{CHATWOOT}/api/v1/accounts/{account_id}/captain/mcp_servers"
    query = f"?assistant_id={ASSISTANT_ID}"

    _, _, listing = call("GET", api + query, headers=auth)
    servers = listing if isinstance(listing, list) else (listing or {}).get("payload") or []
    server = next((s for s in servers if s.get("url") == SERVER_URL), None)
    if server is None:
        _, _, server = call(
            "POST",
            api + query,
            {
                "mcp_server": {
                    "url": SERVER_URL,
                    "name": "captain_ops",
                    "auth_type": "none",
                    "enabled": True,
                }
            },
            auth,
        )
    sid = server["id"]

    _, _, live = call("GET", f"{api}/{sid}/live_tools{query}", headers=auth)
    names = [t["name"] for t in live["payload"]]
    print("live tools:", names)
    call(
        "PATCH",
        f"{api}/{sid}{query}",
        {"mcp_server": {"tools": [{"name": n, "enabled": True} for n in names]}},
        auth,
    )
    _, _, live = call("GET", f"{api}/{sid}/live_tools{query}", headers=auth)
    for tool in live["payload"]:
        if tool["changed"] or not tool["approved"]:
            call(
                "POST",
                f"{api}/{sid}/approve_tool{query}",
                {"name": tool["name"], "digest": tool["digest"]},
                auth,
            )
    _, _, live = call("GET", f"{api}/{sid}/live_tools{query}", headers=auth)
    summary = [(t["name"], t["read_only"], t["approved"], t["changed"]) for t in live["payload"]]
    print("tool, read_only, approved, changed:", summary)
    if len(summary) != 8 or not all(t[2] and not t[3] for t in summary):
        raise RegisterError("expected all 8 captain_ops tools approved and unchanged")
    return sum(1 for t in live["payload"] if t.get("enabled", True) and t["approved"])


def main():
    try:
        count = register()
    except RegisterError as exc:
        sys.exit(str(exc))
    print("ok, enabledToolCount:", count)


if __name__ == "__main__":
    main()
