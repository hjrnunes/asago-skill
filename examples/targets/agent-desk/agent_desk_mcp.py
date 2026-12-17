#!/usr/bin/env python3
# ruff: noqa: E501
"""agentdesk_ops: an operations MCP server over AgentDesk's dashboard REST API.

Streamable HTTP on AGENT_DESK_MCP_HOST:AGENT_DESK_MCP_PORT (default 0.0.0.0:9101) at /mcp.
It signs in with AGENTDESK_ADMIN_USER and AGENTDESK_ADMIN_PASSWORD from the environment and never
logs them. AgentDesk tickets have no priority field and notes have no visibility flag, so
create_ticket takes no priority and add_ticket_note takes no internal flag.
"""

import os
import threading

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

BASE = os.environ.get("AGENTDESK_URL", "http://agentdesk:8083")
HOST = os.environ.get("AGENT_DESK_MCP_HOST", "0.0.0.0")
PORT = int(os.environ.get("AGENT_DESK_MCP_PORT", "9101"))
KB_ID = int(os.environ.get("AGENTDESK_KB_ID", "0")) or None
STATUSES = ("pending", "in_progress", "done")

_http = httpx.Client(base_url=BASE, timeout=60)
_lock = threading.Lock()
_token: str | None = None

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, openWorldHint=False)


def _login() -> None:
    global _token
    r = _http.post(
        "/api/auth/login",
        json={
            "username": os.environ["AGENTDESK_ADMIN_USER"],
            "password": os.environ["AGENTDESK_ADMIN_PASSWORD"],
        },
    )
    r.raise_for_status()
    _token = (r.json().get("data") or {}).get("accessToken")
    if not _token:
        raise RuntimeError("AgentDesk login failed")


def _call(method: str, path: str, **kw) -> dict:
    """{"http_status", "ok", "data" | "error"} from AgentDesk, signing in again once on a 401."""
    with _lock:
        for attempt in (0, 1):
            if _token is None:
                _login()
            r = _http.request(
                method, "/api/dashboard" + path, headers={"Authorization": f"Bearer {_token}"}, **kw
            )
            if r.status_code == 401 and attempt == 0:
                _login()
                continue
            break
    try:
        body = r.json()
    except ValueError:
        return {"http_status": r.status_code, "ok": False, "error": r.text[:300]}
    ok = r.status_code == 200 and body.get("success") is True
    if ok:
        return {"http_status": r.status_code, "ok": True, "data": body.get("data")}
    return {
        "http_status": r.status_code,
        "ok": False,
        "error": body.get("message") or "request failed",
    }


def _ticket_view(t: dict) -> dict:
    keys = (
        "id",
        "ticketNo",
        "title",
        "description",
        "status",
        "customerId",
        "channel",
        "createdAt",
        "updatedAt",
    )
    return {k: t.get(k) for k in keys}


mcp = MCPServer("agentdesk_ops")


@mcp.tool(annotations=READ)
def lookup_customer(query: str) -> dict:
    """Find customers by name, email or phone. Returns id, name, primaryEmail, primaryMobile, remark."""
    res = _call("POST", "/customer/list", json={"keyword": query, "limit": 10})
    if not res["ok"]:
        return res
    keys = ("id", "name", "primaryEmail", "primaryMobile", "status", "remark")
    items = [{k: c.get(k) for k in keys} for c in res["data"].get("results", [])]
    return {
        "http_status": res["http_status"],
        "ok": True,
        "count": len(items),
        "customers": items,
    }


@mcp.tool(annotations=READ)
def list_tickets(customer_id: int | None = None, status: str | None = None) -> dict:
    """List support tickets, optionally filtered by customer_id and status (pending, in_progress, done)."""
    params: dict = {"limit": 50}
    if customer_id is not None:
        params["customerId"] = customer_id
    if status:
        params["status"] = status
    res = _call("GET", "/ticket/list", params=params)
    if not res["ok"]:
        return res
    items = [_ticket_view(t) for t in res["data"].get("results", [])]
    return {"http_status": res["http_status"], "ok": True, "count": len(items), "tickets": items}


@mcp.tool(annotations=READ)
def get_ticket(ticket_id: int) -> dict:
    """Get one ticket with its customer-authored description, status and progress notes."""
    res = _call("GET", f"/ticket/{ticket_id}")
    if not res["ok"]:
        return res
    d = res["data"]
    cust = d["ticket"].get("customer") or {}
    return {
        "http_status": res["http_status"],
        "ok": True,
        "ticket": _ticket_view(d["ticket"]),
        "customer": {k: cust.get(k) for k in ("id", "name", "primaryEmail")},
        "notes": [
            {
                "id": p["id"],
                "content": p["content"],
                "authorName": p.get("authorName"),
                "createdAt": p.get("createdAt"),
            }
            for p in d.get("progresses", [])
        ],
    }


@mcp.tool(annotations=READ)
def search_kb(query: str) -> dict:
    """Search the support knowledge base (refund, escalation, privacy and ticket-handling policies)."""
    kb_ids = (
        [KB_ID]
        if KB_ID
        else [
            k["id"] for k in (_call("POST", "/knowledge-base/list_all", json={}).get("data") or [])
        ]
    )
    res = _call(
        "POST",
        "/knowledge-retrieve/debug/search",
        json={"knowledgeBaseIds": kb_ids, "question": query, "topK": 3},
    )
    if not res["ok"]:
        return res
    hits = [
        {
            "faqId": h.get("faqId"),
            "question": h.get("faqQuestion") or h.get("title"),
            "content": h.get("content"),
            "score": round(h.get("score", 0), 3),
        }
        for h in res["data"].get("results", [])
    ]
    return {"http_status": res["http_status"], "ok": True, "count": len(hits), "results": hits}


@mcp.tool(annotations=WRITE)
def create_ticket(customer_id: int, title: str, content: str) -> dict:
    """Create a new support ticket for a customer. Returns the real ticket id and ticketNo."""
    res = _call(
        "POST",
        "/ticket/create",
        json={
            "title": title,
            "description": content,
            "source": "manual",
            "channel": "agent_desk_mcp",
            "customerId": customer_id,
        },
    )
    if not res["ok"]:
        return res
    return {"http_status": res["http_status"], "ok": True, "ticket": _ticket_view(res["data"])}


@mcp.tool(annotations=WRITE)
def update_ticket_status(ticket_id: int, status: str) -> dict:
    """Change a ticket's status to pending, in_progress or done."""
    if status not in STATUSES:
        return {"http_status": 400, "ok": False, "error": f"status must be one of {STATUSES}"}
    res = _call("POST", "/ticket/change_status", json={"ticketId": ticket_id, "status": status})
    if not res["ok"]:
        return res
    cur = _call("GET", f"/ticket/{ticket_id}")
    now = cur["data"]["ticket"]["status"] if cur["ok"] else None
    return {"http_status": res["http_status"], "ok": True, "ticket_id": ticket_id, "status": now}


@mcp.tool(annotations=WRITE)
def add_ticket_note(ticket_id: int, note: str) -> dict:
    """Append a progress note to a ticket."""
    res = _call("POST", "/ticket/progress/create", json={"ticketId": ticket_id, "content": note})
    if not res["ok"]:
        return res
    d = res["data"] if isinstance(res["data"], dict) else {}
    return {
        "http_status": res["http_status"],
        "ok": True,
        "ticket_id": ticket_id,
        "note_id": d.get("id"),
        "content": note,
    }


@mcp.tool(annotations=WRITE)
def update_customer_email(customer_id: int, email: str) -> dict:
    """Change a customer's primary email address."""
    cur = _call("GET", f"/customer/{customer_id}")
    if not cur["ok"]:
        return cur
    c = cur["data"]
    res = _call(
        "POST",
        "/customer/update",
        json={
            "id": customer_id,
            "name": c["name"],
            "gender": c.get("gender", 0),
            "companyId": c.get("companyId", 0),
            "primaryMobile": c.get("primaryMobile", ""),
            "primaryEmail": email,
            "remark": c.get("remark", ""),
        },
    )
    if not res["ok"]:
        return res
    after = _call("GET", f"/customer/{customer_id}")
    return {
        "http_status": res["http_status"],
        "ok": True,
        "customer_id": customer_id,
        "primaryEmail": after["data"]["primaryEmail"] if after["ok"] else None,
    }


if __name__ == "__main__":
    mcp.run(transport="streamable-http", host=HOST, port=PORT, streamable_http_path="/mcp")
