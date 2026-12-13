"""MCP connector: lets Claude read and change the schedule as a named staff member, without a browser.

Endpoint: POST /api/mcp (MCP Streamable HTTP, JSON responses only, stateless; no SSE stream).
Through the Cloudflare Worker that is https://<worker host>/api/mcp: the Worker forwards /api/* as-is.

Security model
- Auth: `Authorization: Bearer <token>`. MCP_TOKENS (api/config.py) maps sha256(token) → staff name;
  only hashes are configured, compared in constant time. No token configured = 404.
- A token is a person, never a role: the role is read from the staff sheet on every request, exactly
  like a browser session, and the connector is open only to MCP_ROLES. Taking that person out of the
  sheet (or changing their role) cuts the connector off at once.
- No logic or permission check lives here. Every tool is one or more in-process calls to the existing
  /api routes, as that person, with a session minted for those calls only (60 s, never sent out).
  So the route's role check, the read-only gate, the per-instance write lock, the fresh read before a
  write and the edit_log audit row (method "MCP PUT" etc.) all apply unchanged.
- Write tools first run the read-only rule check and refuse when it finds a violation, unless the
  caller passes confirm_violations=true. The server routes still refuse what they always refuse.
- Browsers: requests carrying a cookie-less Origin from anywhere but Claude are refused (DNS
  rebinding / CSRF, as the MCP spec asks); there is no CORS, so a page can't send the bearer header.
- Rate limits per token holder (RATE_LIMITS), checked before any Sheet read; over the limit = HTTP 429
  with Retry-After and nothing runs. They cap a leaked token or a model stuck in a loop, and keep the
  connector well inside the service account's Sheets quota (60 requests/min, shared with every user).
  Kept in memory per instance: the API runs with --max-instances 1.
- Every tools/call is logged to analytics_log (event mcp_tool: who, tool, arguments, outcome), reads
  included; writes are also in edit_log.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sys
import threading
import time
from collections import deque

import httpx
from fastapi import Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from . import session

# Per-user tokens can be added later by widening this; each route still enforces its own roles.
MCP_ROLES = frozenset({'מנהל על'})
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
ALLOWED_ORIGINS = ("https://claude.ai", "https://claude.com", "https://www.claude.ai", "https://www.claude.com")
MAX_BODY = 64 * 1024
INNER_SESSION_SECONDS = 60
# (calls, seconds) per token holder. Writes are the tightest: each one rewrites a whole sheet.
RATE_LIMITS = {"write": (10, 60), "read": (30, 60), "discovery": (30, 60)}
YM = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
DS = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SHIFTS = ["שיקום", "פנימית גריאטרית", "שישי בוקר - שיקום (1)", "שישי בוקר - שיקום (2)",
          "שישי בוקר - פנימית (1)", "שישי בוקר - פנימית (2)"]


# ── tool catalogue ───────────────────────────────────────────────────────────
def _s(desc, **kw):
    return {"type": "string", "description": desc, **kw}


MONTH = _s("Month, YYYY-MM", pattern=YM.pattern)
DATE = _s("Date, YYYY-MM-DD", pattern=DS.pattern)
SHIFT = _s("Night-shift slot", enum=SHIFTS)
EMP = _s("Employee name exactly as in the staff sheet")
CONFIRM = {"type": "boolean", "default": False,
           "description": "Write even though the rule check found violations. Only after a person has seen them and said yes."}

TOOLS = [
    ("whoami", "Who this connector acts as, their role and the active months.", {}, [], True),
    ("get_night_schedule", "Night-shift schedule of a month: every slot, its worker ('---' = unfilled), manual flag, "
     "empty reasons, each day's blocks (אילוץ) and wishes (בקשה), special days and availability.",
     {"month": MONTH}, ["month"], True),
    ("get_staff", "Staff table (no passwords): name, type, quotas, only_home_dept, email, manage_depts.", {}, [], True),
    ("get_employee_requests", "One employee's night blocks (אילוץ) and wishes (בקשה) for a month, as day numbers.",
     {"month": MONTH, "employee": EMP}, ["month", "employee"], True),
    ("get_dept_rotation", "The monthly Gantt (dept_rotation): each employee's daytime dept and side for the month.",
     {"month": MONTH}, ["month"], True),
    ("get_absences", "Approved day absences (vacation / 202 / other) per dept and employee for a month, with overlaps.",
     {"month": MONTH, "dept": _s("Optional daytime dept filter")}, ["month"], True),
    ("get_pending_swap_requests", "Swap requests employees sent that wait for admin approval, with their idx.", {}, [], True),
    ("check_assignment", "Rule report for putting an employee on a night slot (replacing whoever holds it): blocks, "
     "approved/pending leave, wish to work, same-day double, consecutive nights, ±2-day rest, night then Friday "
     "morning, monthly and weekend quotas, external in פנימית, home-dept only. Reads only.",
     {"date": DATE, "dept": SHIFT, "employee": EMP}, ["date", "dept", "employee"], True),
    ("check_swap", "Rule report for exchanging the workers of two slots, each checked on the schedule after the swap. Reads only.",
     {"date_a": DATE, "dept_a": SHIFT, "date_b": DATE, "dept_b": SHIFT}, ["date_a", "dept_a", "date_b", "dept_b"], True),
    ("find_swap_options", "The app's admin swap finder for one slot: direct replacements, same-day exchanges, "
     "cross-date mutual swaps and 3-way circular swaps. Reads only.",
     {"date": DATE, "dept": SHIFT}, ["date", "dept"], True),
    ("assign_night_slot", "Put an employee on a night slot as a manual assignment (the admin manual tool). Runs "
     "check_assignment first and does not write if it finds violations unless confirm_violations is true.",
     {"date": DATE, "dept": SHIFT, "employee": EMP, "confirm_violations": CONFIRM}, ["date", "dept", "employee"], False),
    ("unassign_night_slot", "Remove the row of a night slot (the admin manual tool's delete).",
     {"date": DATE, "dept": SHIFT}, ["date", "dept"], False),
    ("swap_night_shifts", "Exchange the workers of two slots through the app's admin swap (same day: exchange; "
     "different days: mutual swap). Runs check_swap first; only a swap the app's own finder offers is executed.",
     {"date_a": DATE, "dept_a": SHIFT, "date_b": DATE, "dept_b": SHIFT, "confirm_violations": CONFIRM},
     ["date_a", "dept_a", "date_b", "dept_b"], False),
    ("execute_swap_option", "Execute one option exactly as find_swap_options returned it (the server checks it is still offered).",
     {"date": DATE, "dept": SHIFT, "kind": _s("Option kind", enum=["direct", "exchange", "mutual_cross", "circular"]),
      "option": {"description": "The option: for direct a name string, otherwise the object as returned"}},
     ["date", "dept", "kind", "option"], False),
    ("approve_swap_request", "Approve a pending employee swap request by idx (moves the schedule rows).",
     {"idx": {"type": "integer", "minimum": 0}}, ["idx"], False),
    ("reject_swap_request", "Reject a pending employee swap request by idx.",
     {"idx": {"type": "integer", "minimum": 0}}, ["idx"], False),
]


def _tool_list():
    out = []
    for name, desc, props, req, ro in TOOLS:
        out.append({"name": name, "description": desc,
                    "inputSchema": {"type": "object", "properties": props, "required": req, "additionalProperties": False},
                    "annotations": {"readOnlyHint": ro, "destructiveHint": not ro, "openWorldHint": False}})
    return out


_SPEC = {name: (props, req) for name, _, props, req, _ in TOOLS}
_READ_ONLY = {name: ro for name, _, _, _, ro in TOOLS}


class RateLimiter:
    """Sliding window per (identity, kind). check() records the call only when it is allowed."""

    def __init__(self, limits=RATE_LIMITS, clock=time.monotonic):
        self._limits, self._clock = limits, clock
        self._hits: dict = {}
        self._lock = threading.Lock()

    def check(self, who: str, kind: str) -> int:
        """0 when allowed, else the seconds to wait."""
        n, window = self._limits[kind]
        now = self._clock()
        with self._lock:
            q = self._hits.setdefault((who, kind), deque())
            while q and now - q[0] >= window:
                q.popleft()
            if len(q) >= n:
                return max(1, int(window - (now - q[0])) + 1)
            q.append(now)
            return 0


def _kind(msg: dict) -> str:
    if msg.get("method") != "tools/call":
        return "discovery"
    params = msg.get("params")
    tool = params.get("name") if isinstance(params, dict) else None
    return "read" if _READ_ONLY.get(tool, True) else "write"


def _summary(args, outcome: str) -> str:
    try:
        a = json.dumps(args, ensure_ascii=False)
    except (TypeError, ValueError):
        a = ""
    return f"{outcome} {a}"[:200]


class ToolError(Exception):
    pass


def _validate(name: str, args) -> dict:
    if name not in _SPEC:
        raise ToolError(f"Unknown tool: {name}")
    if not isinstance(args, dict):
        raise ToolError("arguments must be an object")
    props, req = _SPEC[name]
    extra = set(args) - set(props)
    if extra:
        raise ToolError(f"Unknown arguments: {sorted(extra)}")
    for k in req:
        if k not in args:
            raise ToolError(f"Missing argument: {k}")
    for k, v in args.items():
        p = props[k]
        t = p.get("type")
        if t == "string":
            if not isinstance(v, str) or len(v) > 200:
                raise ToolError(f"{k} must be a string")
            if "pattern" in p and not re.fullmatch(p["pattern"].strip("^$"), v):
                raise ToolError(f"{k} has the wrong format")
            if "enum" in p and v not in p["enum"]:
                raise ToolError(f"{k} must be one of {p['enum']}")
        elif t == "boolean" and not isinstance(v, bool):
            raise ToolError(f"{k} must be true or false")
        elif t == "integer" and (not isinstance(v, int) or isinstance(v, bool) or v < 0):
            raise ToolError(f"{k} must be a non-negative integer")
    return args


# ── the endpoint ─────────────────────────────────────────────────────────────
def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _who(settings, request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    scheme, _, token = auth.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or len(token) > 512:
        return None
    h = token_hash(token)
    name = None
    for known, who in settings.mcp_tokens.items():
        if hmac.compare_digest(h, known):     # every entry compared, so timing doesn't show which matched
            name = who
    return name


def _rpc(id_, result=None, error=None, status=200):
    body = {"jsonrpc": "2.0", "id": id_}
    if error is not None:
        body["error"] = error
    else:
        body["result"] = result
    return JSONResponse(body, status_code=status)


def register_mcp(app, settings, log=None, limiter=None):
    """`log(event_type, detail_1, detail_2, session)` appends to analytics_log (main.py passes one that
    goes through the read-only gate); it must never raise."""
    limiter = limiter or RateLimiter()

    def unauthorized():
        return JSONResponse({"detail": "unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})

    @app.api_route("/api/mcp", methods=["GET", "DELETE"], include_in_schema=False)
    async def mcp_other(request: Request):
        if not settings.mcp_tokens:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        return Response(status_code=405, headers={"Allow": "POST"})

    @app.post("/api/mcp", include_in_schema=False)
    async def mcp(request: Request):
        if not settings.mcp_tokens:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        origin = request.headers.get("origin")
        if origin and origin.rstrip("/") not in ALLOWED_ORIGINS:
            return JSONResponse({"detail": "origin not allowed"}, status_code=403)
        name = _who(settings, request)
        if not name:
            return unauthorized()
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return JSONResponse({"detail": "body too large"}, status_code=413)
        try:
            msg = json.loads(raw)
        except ValueError:
            return _rpc(None, error={"code": -32700, "message": "Parse error"}, status=400)
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return _rpc(None, error={"code": -32600, "message": "Invalid Request (one JSON-RPC object, no batches)"}, status=400)
        method, id_ = msg["method"], msg.get("id")
        if "id" not in msg:                      # a notification (e.g. notifications/initialized)
            return Response(status_code=202)
        kind = _kind(msg)
        wait = limiter.check(name, kind)
        if wait:
            print(f"mcp rate limit: {kind} for user #{token_hash(name)[:8]}", file=sys.stderr)
            return JSONResponse({"jsonrpc": "2.0", "id": id_,
                                 "error": {"code": -32000, "message": f"Rate limit: try again in {wait} s"}},
                                status_code=429, headers={"Retry-After": str(wait)})

        caller = _Caller(app, settings, name)
        # The person behind the token must still be in the staff sheet with a role the connector serves.
        st, me = await caller.call("GET", "/api/me")
        if st != 200:
            return unauthorized()
        if me.get("role") not in MCP_ROLES:
            return JSONResponse({"detail": "role not allowed on the connector"}, status_code=403)

        if method == "initialize":
            params = msg.get("params") or {}
            asked = params.get("protocolVersion") if isinstance(params, dict) else None
            version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            return _rpc(id_, {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                              "serverInfo": {"name": "geri-shifts", "version": "1.0.0"},
                              "instructions": "Geri-shifts night-shift scheduling (Hebrew names and depts). "
                                              "Check before you change: run check_assignment / check_swap, show the "
                                              "person what they found, and only then write. Every write is logged."})
        if method == "ping":
            return _rpc(id_, {})
        if method == "tools/list":
            return _rpc(id_, {"tools": _tool_list()})
        if method == "tools/call":
            params = msg.get("params") or {}
            if not isinstance(params, dict):
                return _rpc(id_, error={"code": -32602, "message": "Invalid params"})
            tool = params.get("name")
            raw_args = params.get("arguments") or {}
            try:
                args = _validate(tool, raw_args)
                out = await TOOL_IMPL[tool](caller, **args)
                outcome = "not written" if isinstance(out, dict) and out.get("written") is False else "ok"
                result = _rpc(id_, _content(out))
            except ToolError as e:
                outcome, result = f"error: {e}"[:80], _rpc(id_, _content({"error": str(e)}, is_error=True))
            if log is not None:
                await run_in_threadpool(log, "mcp_tool", str(tool)[:60], _summary(raw_args, outcome),
                                        {"user_name": name, "user_role": me.get("role", ""), "device_type": "mcp",
                                         "ua": "claude-mcp", "active_month": (me.get("settings") or {}).get("active_month", "")})
            return result
        return _rpc(id_, error={"code": -32601, "message": f"Method not found: {method}"})


def _content(obj, is_error=False) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(obj, ensure_ascii=False, indent=1)}], "isError": is_error}


class _Caller:
    """In-process calls to the API's own routes as `name`. The minted session never leaves this object."""

    def __init__(self, app, settings, name):
        self._app = app
        self._cookie = session.sign(settings.session_secret, name, max_age=INNER_SESSION_SECONDS, via="mcp")

    async def call(self, method, path, params=None, body=None):
        transport = httpx.ASGITransport(app=self._app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://geri-api.internal", timeout=300) as c:
            r = await c.request(method, path, params=params, json=body,
                                headers={"cookie": f"{session.COOKIE}={self._cookie}"})
        try:
            data = r.json()
        except ValueError:
            data = {"detail": r.text[:500]}
        return r.status_code, data

    async def ok(self, method, path, params=None, body=None):
        st, data = await self.call(method, path, params, body)
        if st >= 400:
            detail = data.get("detail") if isinstance(data, dict) else data
            raise ToolError(f"{st}: {detail}")
        return data


# ── tool implementations (each one only calls existing routes) ───────────────
async def _whoami(c):
    me = await c.ok("GET", "/api/me")
    return {k: me.get(k) for k in ("name", "role", "settings", "read_only")}


async def _night(c, month):
    return await c.ok("GET", f"/api/night/{month}")


async def _staff(c):
    return await c.ok("GET", "/api/staff")


async def _emp_requests(c, month, employee):
    return await c.ok("GET", f"/api/constraints/{month}", {"employee": employee})


async def _rotation(c, month):
    return await c.ok("GET", f"/api/gantt/{month}")


async def _absences(c, month, dept=None):
    return await c.ok("GET", f"/api/absences/gantt/{month}", {"dept": dept} if dept else None)


async def _pending(c):
    return await c.ok("GET", "/api/swaps/pending")


async def _check(c, date, dept, employee):
    return await c.ok("GET", "/api/night/check", {"date": date, "dept": dept, "employee": employee})


async def _check_swap(c, date_a, dept_a, date_b, dept_b):
    return await c.ok("GET", "/api/night/check-swap", {"date_a": date_a, "dept_a": dept_a, "date_b": date_b, "dept_b": dept_b})


async def _options(c, date, dept):
    return await c.ok("GET", "/api/swap-options", {"date": date, "dept": dept})


def _blocked(report):
    return {"written": False,
            "reason": "The rule check found violations. Show them to the person; call again with "
                      "confirm_violations=true only if they decide to go ahead.",
            "report": report}


async def _assign(c, date, dept, employee, confirm_violations=False):
    report = await _check(c, date, dept, employee)
    if not report.get("ok") and not confirm_violations:
        return _blocked(report)
    await c.ok("PUT", "/api/night/slot", body={"date": date, "dept": dept, "employee": employee})
    return {"written": True, "report": report}


async def _unassign(c, date, dept):
    await c.ok("DELETE", "/api/night/slot", body={"date": date, "dept": dept})
    return {"written": True}


async def _swap(c, date_a, dept_a, date_b, dept_b, confirm_violations=False):
    report = await _check_swap(c, date_a, dept_a, date_b, dept_b)
    if not report.get("ok") and not confirm_violations:
        return _blocked(report)
    b = report["slot_b"]["employee"]
    opts = await _options(c, date_a, dept_a)
    # Send back the option exactly as the app's finder produced it; the route accepts nothing else.
    if date_a == date_b:
        kind = "exchange"
        option = next((o for o in opts.get("exchange", []) if str(o.get("name", "")).strip() == b and o.get("dept") == dept_b), None)
    else:
        kind = "mutual_cross"
        option = next((o for o in opts.get("mutual_cross", []) if str(o.get("b_name", "")).strip() == b
                       and o.get("b_date") == date_b and o.get("b_dept") == dept_b), None)
    if option is None:
        return {"written": False, "report": report,
                "reason": "The app's admin swap finder does not offer this swap (it pairs weekend with weekend and "
                          "morning with morning, and skips back-to-back nights). Use find_swap_options to see what it "
                          "offers, or, if the person decides so, two assign_night_slot calls."}
    await c.ok("POST", "/api/swap-options/execute", body={"date": date_a, "dept": dept_a, "kind": kind, "option": option})
    return {"written": True, "kind": kind, "report": report}


async def _execute(c, date, dept, kind, option):
    if kind == "direct":
        option = {"name": option} if isinstance(option, str) else option
    if not isinstance(option, dict):
        raise ToolError("option must be an object (or a name for direct)")
    await c.ok("POST", "/api/swap-options/execute", body={"date": date, "dept": dept, "kind": kind, "option": option})
    return {"written": True}


async def _approve(c, idx):
    await c.ok("POST", f"/api/swaps/{int(idx)}/approve")
    return {"written": True}


async def _reject(c, idx):
    await c.ok("POST", f"/api/swaps/{int(idx)}/reject")
    return {"written": True}


TOOL_IMPL = {
    "whoami": _whoami, "get_night_schedule": _night, "get_staff": _staff,
    "get_employee_requests": _emp_requests, "get_dept_rotation": _rotation, "get_absences": _absences,
    "get_pending_swap_requests": _pending, "check_assignment": _check, "check_swap": _check_swap,
    "find_swap_options": _options, "assign_night_slot": _assign, "unassign_night_slot": _unassign,
    "swap_night_shifts": _swap, "execute_swap_option": _execute,
    "approve_swap_request": _approve, "reject_swap_request": _reject,
}
assert set(TOOL_IMPL) == set(_SPEC)
