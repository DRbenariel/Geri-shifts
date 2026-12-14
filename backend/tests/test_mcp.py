"""MCP connector (api/mcp.py) and the rule report behind it (geri_core/checks.py).

In-memory store only; nothing here touches a real Sheet.
December 2026: 3 = Thursday, 4 = Friday, 5 = Saturday, 10 = Thursday, 11 = Friday.
"""
import hashlib

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from api.config import Settings, parse_mcp_tokens
from api.main import create_app
from api.store import READ_ONLY_MSG
from fixtures import ADMINS, EXTERNALS, INTERNS, build
from geri_core import DataContext, MemoryStore, checks

SECRET = "m" * 40
TOKEN = "geri_test-token-for-the-admin-0123456789abcdef"
INTERN_TOKEN = "geri_test-token-for-an-intern-0123456789abcdef"
SUPER = ADMINS[0][0]
A, B, C = INTERNS[1], INTERNS[4], INTERNS[5]          # interns, quota 6, not home-dept-only
EXT = EXTERNALS[0]
PN, SH = 'פנימית גריאטרית', 'שיקום'
FRI_PN1 = 'שישי בוקר - פנימית (1)'


def _h(t):
    return hashlib.sha256(t.encode()).hexdigest()


def _row(ds, dept, emp):
    return {'date': ds, 'dept': dept, 'employee': emp, 'is_manual': 'False', 'empty_reason': ''}


@pytest.fixture
def frames():
    f = build()
    f['schedule'] = pd.DataFrame([
        _row('2026-12-01', PN, A),
        _row('2026-12-03', SH, B),          # B: Thursday night
        _row('2026-12-08', PN, C),
        _row('2026-12-09', SH, EXT),
        _row('2026-12-12', PN, A),
    ])
    f['requests'] = pd.DataFrame([
        {'employee': A, 'date': '2026-12-06', 'status': 'אילוץ'},
        {'employee': C, 'date': '2026-12-06', 'status': 'בקשה'},
    ])
    ar = f['absence_requests']
    f['absence_requests'] = pd.concat([ar, pd.DataFrame([{
        'id': 'leave-1', 'employee': C, 'start_date': '2026-12-14', 'end_date': '2026-12-16', 'type': 'חופש',
        'status': 'approved', 'dept_at_request': PN, 'manager_email': '', 'approved_by': 'x', 'notes': '',
        'created_at': '', 'responded_at': ''}])], ignore_index=True)
    return f


@pytest.fixture
def ctx(frames):
    return DataContext.load(MemoryStore(frames))


def rules(report, level=None):
    return {c['rule'] for c in report['checks'] if level is None or c['level'] == level}


# ── rule report ───────────────────────────────────────────────────────────────
def test_clean_assignment_passes(ctx):
    r = checks.assignment_report(ctx, '2026-12-06', PN, C)
    assert r['ok'] and rules(r, 'violation') == set()
    assert 'בקשה לעבוד' in rules(r, 'info')


def test_block_and_consecutive_nights(ctx):
    r = checks.assignment_report(ctx, '2026-12-06', SH, A)
    assert not r['ok'] and 'אילוץ' in rules(r, 'violation')
    r = checks.assignment_report(ctx, '2026-12-02', SH, A)            # A works the 1st
    assert 'לילות רצופים' in rules(r, 'violation')
    r = checks.assignment_report(ctx, '2026-12-10', SH, A)            # A works the 12th: two days apart
    assert r['ok'] and 'מרווח מנוחה' in rules(r, 'warning')


def test_approved_leave(ctx):
    r = checks.assignment_report(ctx, '2026-12-15', SH, C)
    assert 'היעדרות מאושרת' in rules(r, 'violation')


def test_night_then_friday_morning(ctx):
    r = checks.assignment_report(ctx, '2026-12-04', FRI_PN1, B)      # B on Thursday night 3rd
    assert 'לילה ואז שישי בוקר' in rules(r, 'violation')
    # Friday's own night worker on that morning is the post-pass's pattern: no same-day flag
    s = pd.concat([ctx.schedule, pd.DataFrame([_row('2026-12-04', PN, C)])], ignore_index=True)
    r = checks.assignment_report(ctx, '2026-12-04', FRI_PN1, C, schedule=s)
    assert r['ok'] and not ({'כבר משובץ/ת ביום זה', 'בוקר ולילה באותו יום'} & rules(r))


def test_external_in_pnimit_and_quota(ctx):
    r = checks.assignment_report(ctx, '2026-12-20', PN, EXT)
    assert 'תורן חוץ בפנימית' in rules(r, 'violation')
    s = pd.DataFrame([_row(f'2026-12-{d:02d}', SH, EXT) for d in (1, 5, 9, 13)])   # quota 4
    r = checks.assignment_report(ctx, '2026-12-20', SH, EXT, schedule=s)
    assert 'מכסה חודשית' in rules(r, 'violation') and r['nights_in_month_after'] == 5


def test_intern_wednesday_with_friday_or_saturday(ctx):
    # A works Sat 12; Wed 9 → violation. B works Thu 3 only; Wed 2 → Fri 4 / Sat 5 are separate checks
    r = checks.assignment_report(ctx, '2026-12-09', SH, A)
    assert 'רביעי ושישי/שבת' in rules(r, 'violation')
    s = pd.concat([ctx.schedule, pd.DataFrame([_row('2026-12-02', SH, C)])], ignore_index=True)
    assert 'רביעי ושישי/שבת' in rules(checks.assignment_report(ctx, '2026-12-04', PN, C, schedule=s), 'violation')
    # externals are not bound by it
    s = pd.DataFrame([_row('2026-12-02', SH, EXT)])
    assert 'רביעי ושישי/שבת' not in rules(checks.assignment_report(ctx, '2026-12-05', SH, EXT, schedule=s))


def test_weekend_quota(ctx):
    s = pd.concat([ctx.schedule, pd.DataFrame([_row('2026-12-04', SH, C)])], ignore_index=True)
    r = checks.assignment_report(ctx, '2026-12-19', SH, C, schedule=s)   # second weekend, quota 1
    assert 'מכסת סופ"ש' in rules(r, 'warning')


def test_swap_report_checks_both_sides_after_the_swap(ctx):
    r = checks.swap_report(ctx, '2026-12-08', PN, '2026-12-09', SH)
    assert r['slot_a']['employee'] == C and r['slot_b']['employee'] == EXT
    assert 'תורן חוץ בפנימית' in rules(r['b_takes_a'], 'violation') and not r['ok']
    with pytest.raises(ValueError):
        checks.swap_report(ctx, '2026-12-08', PN, '2026-12-02', PN)          # empty slot


# ── the endpoint ──────────────────────────────────────────────────────────────
@pytest.fixture
def store(frames):
    return MemoryStore(frames)


def _client(store, tokens, read_only=False):
    s = Settings(session_secret=SECRET, read_only=read_only, cookie_secure=False, mcp_tokens=tokens)
    return TestClient(create_app(s, store_factory=lambda: store))


@pytest.fixture
def mcp(store):
    return _client(store, {_h(TOKEN): SUPER, _h(INTERN_TOKEN): A})


def rpc(client, method, params=None, token=TOKEN, **headers):
    h = {"Authorization": f"Bearer {token}", **headers} if token else headers
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    return client.post("/api/mcp", json=body, headers=h)


def tool(client, name, **args):
    r = rpc(client, "tools/call", {"name": name, "arguments": args})
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    import json
    return res["isError"], json.loads(res["content"][0]["text"])


def test_off_without_tokens(store):
    c = _client(store, {})
    assert c.post("/api/mcp", json={}).status_code == 404
    assert c.get("/api/mcp").status_code == 404


def test_auth_is_required_and_checked(mcp):
    assert rpc(mcp, "tools/list", token=None).status_code == 401
    assert rpc(mcp, "tools/list", token="geri_wrong").status_code == 401
    r = mcp.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                 headers={"Authorization": f"Basic {TOKEN}"})
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    # a browser session cookie is not a way in
    assert mcp.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    cookies={"geri_session": "x.y"}).status_code == 401


def test_role_comes_from_the_staff_sheet(mcp, store):
    assert rpc(mcp, "tools/list", token=INTERN_TOKEN).status_code == 403
    st = store.read('staff')
    store.write('staff', st[st['name'] != SUPER])                       # removed from staff → cut off
    fresh = _client(store, {_h(TOKEN): SUPER})
    assert rpc(fresh, "tools/list").status_code == 401


def test_foreign_origin_refused(mcp):
    assert rpc(mcp, "tools/list", Origin="https://evil.example").status_code == 403
    assert rpc(mcp, "tools/list", Origin="https://claude.ai").status_code == 200


def test_initialize_and_list(mcp):
    r = rpc(mcp, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}})
    assert r.json()["result"]["protocolVersion"] == "2025-06-18"
    assert "set-cookie" not in r.headers                                # the inner session never leaves
    n = mcp.post("/api/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                 headers={"Authorization": f"Bearer {TOKEN}"})
    assert n.status_code == 202
    names = {t["name"] for t in rpc(mcp, "tools/list").json()["result"]["tools"]}
    assert {"get_night_schedule", "check_assignment", "assign_night_slot", "swap_night_shifts"} <= names
    assert rpc(mcp, "nope").json()["error"]["code"] == -32601
    batch = mcp.post("/api/mcp", json=[{"jsonrpc": "2.0", "id": 1, "method": "ping"}],
                     headers={"Authorization": f"Bearer {TOKEN}"})
    assert batch.status_code == 400


def test_reads(mcp):
    err, night = tool(mcp, "get_night_schedule", month="2026-12")
    assert not err and night['slots']['2026-12-01'][0]['employee'] == A
    err, staff = tool(mcp, "get_staff")
    assert not err and 'password' not in staff['columns']
    err, req = tool(mcp, "get_employee_requests", month="2026-12", employee=A)
    assert req['blocked'] == [6]
    err, rep = tool(mcp, "check_assignment", date="2026-12-06", dept=SH, employee=A)
    assert not err and not rep['ok']


def test_arguments_are_validated_before_any_route(mcp):
    for args in ({"month": "../staff"}, {"month": "2026-12", "x": 1}, {}):
        err, out = tool(mcp, "get_night_schedule", **args)
        assert err and 'error' in out
    err, _ = tool(mcp, "check_assignment", date="2026-12-06", dept="ADMIN", employee=A)
    assert err


def _schedule(store):
    s = store.read('schedule')
    return {(r['date'], r['dept']): r['employee'] for _, r in s.iterrows()}


def test_assign_refuses_violations_until_confirmed(mcp, store):
    err, out = tool(mcp, "assign_night_slot", date="2026-12-02", dept=SH, employee=A)
    assert not err and out['written'] is False and 'לילות רצופים' in rules(out['report'])
    assert ('2026-12-02', SH) not in _schedule(store)
    err, out = tool(mcp, "assign_night_slot", date="2026-12-02", dept=SH, employee=A, confirm_violations=True)
    assert not err and out['written'] is True
    assert _schedule(store)[('2026-12-02', SH)] == A
    log = store.read('edit_log')
    assert log.iloc[-1]['method'] == 'MCP PUT' and log.iloc[-1]['user_name'] == SUPER
    # the app's own refusal still holds even when confirmed: a blocked day
    err, out = tool(mcp, "assign_night_slot", date="2026-12-06", dept=SH, employee=A, confirm_violations=True)
    assert err and 'אילוץ' in out['error']


def test_clean_assign_and_unassign(mcp, store):
    err, out = tool(mcp, "assign_night_slot", date="2026-12-06", dept=PN, employee=C)
    assert out['written'] and _schedule(store)[('2026-12-06', PN)] == C
    err, out = tool(mcp, "unassign_night_slot", date="2026-12-06", dept=PN)
    assert out['written'] and ('2026-12-06', PN) not in _schedule(store)


def test_swap_through_the_admin_finder(mcp, store):
    # C on Tue 8 פנימית ↔ A on Tue 1 פנימית would make A work 8 and 12 (rest warning only) → allowed
    err, out = tool(mcp, "check_swap", date_a="2026-12-08", dept_a=PN, date_b="2026-12-01", dept_b=PN)
    assert not err and out['ok']
    err, out = tool(mcp, "swap_night_shifts", date_a="2026-12-08", dept_a=PN, date_b="2026-12-01", dept_b=PN)
    assert not err and out['written'], out
    s = _schedule(store)
    assert s[('2026-12-08', PN)] == A and s[('2026-12-01', PN)] == C


def test_read_only_mode_refuses_writes(store):
    c = _client(store, {_h(TOKEN): SUPER}, read_only=True)
    err, out = tool(c, "check_assignment", date="2026-12-06", dept=PN, employee=C)
    assert not err
    err, out = tool(c, "assign_night_slot", date="2026-12-06", dept=PN, employee=C)
    assert err and READ_ONLY_MSG in out['error']


def test_token_config_parsing():
    good = {_h("a"): "x"}
    import json
    assert parse_mcp_tokens(json.dumps(good)) == good
    assert parse_mcp_tokens("") == {}
    assert parse_mcp_tokens('{"short": "x"}') == {}          # malformed → off, the API still starts
    assert parse_mcp_tokens("not json") == {}
    assert parse_mcp_tokens("\ufeff" + json.dumps(good)) == good   # Notepad BOM


def test_approve_pending_swap_request(frames):
    # A asks to hand Dec 1 פנימית to C, who gives Dec 8 פנימית back (a full swap)
    frames['swap_requests'] = pd.DataFrame([{
        'requester': A, 'requester_date': '2026-12-01', 'requester_dept': PN, 'candidate': C,
        'candidate_date': '2026-12-08', 'candidate_dept': PN, 'swap_type': 'full', 'chain_ext': '',
        'chain_ext_dept': '', 'created_at': '', 'status': 'pending'}])
    store = MemoryStore(frames)
    c = _client(store, {_h(TOKEN): SUPER})
    err, pend = tool(c, "get_pending_swap_requests")
    assert not err and len(pend) == 1
    err, out = tool(c, "approve_swap_request", idx=int(pend[0]['index']))
    assert not err and out['written'], out
    s = _schedule(store)
    assert s[('2026-12-01', PN)] == C and s[('2026-12-08', PN)] == A
    assert store.read('swap_requests')['status'].iloc[0] == 'approved'
    err, out = tool(c, "reject_swap_request", idx=int(pend[0]['index']))
    assert err                                                     # already handled


def test_trailing_newline_is_not_a_month(mcp):
    err, _ = tool(mcp, "get_night_schedule", month="2026-12\n")
    assert err


def test_rate_limit_per_identity_and_kind():
    from api.mcp import RateLimiter
    now = [0.0]
    rl = RateLimiter({"write": (2, 60), "read": (3, 60), "discovery": (3, 60)}, clock=lambda: now[0])
    assert rl.check("a", "write") == 0 and rl.check("a", "write") == 0
    wait = rl.check("a", "write")
    assert 1 <= wait <= 61
    assert rl.check("b", "write") == 0                       # another person has their own budget
    assert rl.check("a", "read") == 0                        # reads are counted apart from writes
    now[0] = 61
    assert rl.check("a", "write") == 0                       # the window slides


def test_over_the_limit_is_429_and_nothing_runs(store):
    from api.mcp import RateLimiter
    s = Settings(session_secret=SECRET, read_only=False, cookie_secure=False, mcp_tokens={_h(TOKEN): SUPER})
    app = create_app(s, store_factory=lambda: store)
    # swap in a tight limiter: rebuild the routes with one write per minute
    app.router.routes = [r for r in app.router.routes if getattr(r, 'path', '') != '/api/mcp']
    from api.mcp import register_mcp
    register_mcp(app, s, limiter=RateLimiter({"write": (1, 60), "read": (30, 60), "discovery": (30, 60)}))
    c = TestClient(app)
    err, out = tool(c, "assign_night_slot", date="2026-12-06", dept=PN, employee=C)
    assert out['written']
    r = rpc(c, "tools/call", {"name": "unassign_night_slot", "arguments": {"date": "2026-12-06", "dept": PN}})
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert _schedule(store)[('2026-12-06', PN)] == C           # the second write did not run
    err, _ = tool(c, "whoami")                                   # reads still go through
    assert not err


def test_every_tool_call_is_logged(mcp, store):
    tool(mcp, "get_staff")
    tool(mcp, "assign_night_slot", date="2026-12-02", dept=SH, employee=A)       # refused by the check
    tool(mcp, "get_night_schedule", month="bad")                                 # invalid argument
    log = store.read('analytics_log')
    rows = log[log['event_type'] == 'mcp_tool']
    assert list(rows['detail_1']) == ['get_staff', 'assign_night_slot', 'get_night_schedule']
    assert set(rows['user_name']) == {SUPER} and set(rows['device_type']) == {'mcp'}
    assert rows.iloc[0]['detail_2'].startswith('ok')
    assert rows.iloc[1]['detail_2'].startswith('not written')
    assert rows.iloc[2]['detail_2'].startswith('error')


FRI_SH1 = 'שישי בוקר - שיקום (1)'


def test_friday_mornings_do_not_count_toward_the_quota(ctx):
    # The reported case: A is at quota in nights (6) and also has a Friday morning; C has 5 + 2 mornings.
    # Swapping two nights within the month changes nobody's count, so no quota violation.
    a_nights = ['2026-12-01', '2026-12-04', '2026-12-14', '2026-12-18', '2026-12-22', '2026-12-27']
    c_nights = ['2026-12-02', '2026-12-10', '2026-12-17', '2026-12-24', '2026-12-29']
    s = pd.DataFrame([_row(d, PN, A) for d in a_nights] + [_row(d, PN, C) for d in c_nights]
                     + [_row('2026-12-04', FRI_PN1, A), _row('2026-12-04', FRI_SH1, C), _row('2026-12-11', FRI_SH1, C)])
    ctx.schedule = s
    r = checks.swap_report(ctx, '2026-12-01', PN, '2026-12-02', PN)
    for side in (r['a_takes_b'], r['b_takes_a']):
        assert 'מכסה חודשית' not in rules(side)
    assert r['a_takes_b']['nights_in_month_after'] == 6 and r['a_takes_b']['friday_mornings_in_month_after'] == 1
    assert r['b_takes_a']['nights_in_month_after'] == 5 and r['b_takes_a']['friday_mornings_in_month_after'] == 2
    # a 7th night is still over A's quota of 6 …
    assert 'מכסה חודשית' in rules(checks.assignment_report(ctx, '2026-12-07', SH, A), 'violation')
    # … but a Friday morning on top of the full quota is not
    r = checks.assignment_report(ctx, '2026-12-11', 'שישי בוקר - פנימית (2)', A)
    assert 'מכסה חודשית' not in rules(r) and r['nights_in_month_after'] == 6


def test_app_validity_counts_nights_only(ctx):
    from geri_core import night
    recs = ([_row(d, PN, A) for d in ('2026-12-01', '2026-12-05', '2026-12-09', '2026-12-13', '2026-12-17')]
            + [_row('2026-12-04', FRI_PN1, A)])                     # A: 5 nights + 1 morning, quota 6
    ok, why = night.check_assignment_validity(ctx, recs, A, '2026-12-25', SH, ctx.staff, ctx.requests)
    assert ok, why                                                  # the 6th night fits
    recs.append(_row('2026-12-21', PN, A))                          # now 6 nights
    ok, why = night.check_assignment_validity(ctx, recs, A, '2026-12-25', SH, ctx.staff, ctx.requests)
    assert not ok and why.startswith('Quota Exceeded (6/6)')
    ok, why = night.check_assignment_validity(ctx, recs, A, '2026-12-11', 'שישי בוקר - פנימית (1)',
                                              ctx.staff, ctx.requests)
    assert not why.startswith('Quota'), why                         # a morning never trips the quota
