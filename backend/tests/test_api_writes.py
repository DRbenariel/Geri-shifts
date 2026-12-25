"""Write endpoints: read-only gate, role/scope checks, conflict confirmation, legacy password hashes.

Uses an in-memory store with writes enabled; nothing here touches a real Sheet.
"""
import hashlib

import pytest
from fastapi.testclient import TestClient

from api.config import Settings
from api.main import create_app
from api.store import READ_ONLY_MSG
from fixtures import ADMINS, EXTERNALS, INTERNS, MANAGERS, SENIORS, build
from geri_core import MemoryStore
from geri_core import staff as core_staff

SECRET = "w" * 40
PW = "pw-123"
SHA = hashlib.sha256(PW.encode()).hexdigest()
SUPER, ADMIN = ADMINS[0][0], ADMINS[1][0]
MGR_A = MANAGERS[0][0]                       # שיקום גריאטרי א'


@pytest.fixture
def store():
    frames = build()
    frames['staff']['password'] = SHA
    return MemoryStore(frames)


def _client(store, read_only):
    app = create_app(Settings(session_secret=SECRET, read_only=read_only, cookie_secure=False),
                     store_factory=lambda: store)
    return TestClient(app)


@pytest.fixture
def rw(store):
    yield _client(store, read_only=False)
    core_staff.use_legacy_hashes(False)


def as_(client, name):
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"username": name, "password": PW}).status_code == 200
    return client


def test_read_only_gate_refuses_every_write(store):
    ro = _client(store, read_only=True)
    as_(ro, SUPER)                                           # login still works
    for method, path, body in [("POST", "/api/me/password", {"current": PW, "new": "a", "confirm": "a"}),
                               ("PUT", "/api/settings/active_month", {"month": 3}),
                               ("POST", "/api/night/2026-11/auto", {})]:
        r = ro.request(method, path, json=body)
        assert r.status_code == 403 and r.json()['detail'] == READ_ONLY_MSG
    assert store.read('staff')['password'].iloc[0] == SHA     # nothing changed


def test_password_change_stays_sha256_while_streamlit_runs(rw, store):
    as_(rw, INTERNS[0])
    r = rw.post("/api/me/password", json={"current": PW, "new": "new-pw", "confirm": "new-pw"})
    assert r.status_code == 200, r.text
    row = store.read('staff')
    stored = row[row['name'].str.strip() == INTERNS[0].strip()]['password'].iloc[0]
    assert stored == hashlib.sha256(b"new-pw").hexdigest()
    assert rw.post("/api/me/password", json={"current": "bad", "new": "x", "confirm": "x"}).status_code == 400


def test_new_employee_gets_sha256_default_password(rw, store):
    as_(rw, SUPER)
    r = rw.post("/api/staff", json={"name": "עובד חדש", "type": "מתמחה", "dept": "שיקום"})
    assert r.status_code == 200, r.text
    st = store.read('staff')
    assert st[st['name'] == "עובד חדש"]['password'].iloc[0] == hashlib.sha256(b"1234").hexdigest()


def test_constraints_only_for_the_open_month(rw):
    as_(rw, EXTERNALS[0])
    s = rw.get("/api/me").json()['settings']
    ym = f"{s['active_year']}-{s['active_month']:02d}"
    assert rw.put(f"/api/constraints/{ym}", json={"blocked": [3], "wishes": [5]}).status_code == 200
    assert rw.get(f"/api/constraints/{ym}").json() == {"employee": EXTERNALS[0], "blocked": [3], "wishes": [5]}
    other = f"{s['active_year'] + 1}-{s['active_month']:02d}"
    assert rw.put(f"/api/constraints/{other}", json={"blocked": [3]}).status_code == 403
    r = rw.put(f"/api/constraints/{ym}", json={"blocked": [], "wishes": [1, 2, 3]})
    assert r.status_code == 400                                           # more than 2 wishes
    # an employee can't read or write someone else's constraints
    assert rw.get(f"/api/constraints/{ym}?employee={INTERNS[0]}").json()['employee'] == EXTERNALS[0]


def test_superadmin_edits_any_employee_without_rules(rw):
    as_(rw, SUPER)
    r = rw.put("/api/constraints/2026-11", json={"employee": INTERNS[1], "blocked": [1, 2, 3, 4, 5], "wishes": []})
    assert r.status_code == 200, r.text
    assert rw.put("/api/constraints/2026-11", json={"blocked": [1], "wishes": [1]}).status_code == 400   # no employee


def _pending_ids(client):
    return [r['id'] for r in client.get("/api/absences/pending").json()]


def test_approve_needs_scope_and_confirms_conflicts(rw, store):
    as_(rw, SUPER)
    all_ids = _pending_ids(rw)
    assert all_ids
    as_(rw, MANAGERS[1][0])                                # שיקום ב׳: some pending requests are outside
    mine = set(_pending_ids(rw))
    outside = [i for i in all_ids if i not in mine]
    assert outside and mine
    assert rw.post(f"/api/absences/{outside[0]}/approve", json={}).status_code == 403
    assert rw.post(f"/api/absences/{outside[0]}/reject").status_code == 403
    as_(rw, SUPER)
    rid = all_ids[0]
    r = rw.post(f"/api/absences/{rid}/approve", json={})
    if r.status_code == 409:                                  # overlap: same question as Streamlit
        assert r.json()['detail']
        r = rw.post(f"/api/absences/{rid}/approve", json={"force": True})
    assert r.status_code == 200, r.text
    ar = store.read('absence_requests')
    assert ar[ar['id'].astype(str) == str(rid)]['status'].iloc[0] == 'approved'
    assert rw.post("/api/absences/nope/approve", json={}).status_code == 404


def test_employee_cannot_manage_absences(rw):
    as_(rw, INTERNS[0])
    assert rw.post("/api/absences/x/approve", json={}).status_code == 403
    assert rw.post("/api/absences", json={"employee": INTERNS[1], "start": "2026-11-02",
                                          "end": "2026-11-02", "type": "חופש"}).status_code == 403


def test_work_cell_scope(rw):
    as_(rw, MGR_A)
    grid = rw.get("/api/work/שיקום גריאטרי א'/2026-11").json()
    emp = next(r['employee'] for r in grid['rows'] if r['employee'] != MGR_A)
    ok = rw.post("/api/work/cell/cycle", json={"dept": "שיקום גריאטרי א'", "date": "2026-11-03", "employee": emp})
    assert ok.status_code == 200, ok.text
    assert rw.post("/api/work/cell/cycle", json={"dept": "פנימית גריאטרית", "date": "2026-11-03",
                                                 "employee": INTERNS[0]}).status_code == 403
    assert rw.post("/api/work/cell/cycle", json={"dept": "שיקום גריאטרי א'", "date": "2026-11-03",
                                                 "employee": "לא קיים"}).status_code == 400
    as_(rw, SENIORS[0])
    assert rw.post("/api/work/cell/cycle", json={"dept": "שיקום גריאטרי א'", "date": "2026-11-03",
                                                 "employee": SENIORS[0]}).status_code == 403


def test_swaps_only_for_own_shift_and_server_found_options(rw, store):
    sched = store.read('schedule')
    shift = sched[sched['employee'].astype(str).str.strip() == INTERNS[1].strip()].iloc[0]
    as_(rw, INTERNS[1])
    res = rw.get("/api/swaps/search", params={"date": shift['date'], "dept": shift['dept']})
    assert res.status_code == 200, res.text
    assert rw.post("/api/swaps", json={"date": shift['date'], "dept": shift['dept'], "kind": "partial",
                                       "candidate": "מישהו מומצא"}).status_code == 400
    other = sched[(sched['employee'].astype(str).str.strip() != INTERNS[1].strip()) & (sched['employee'] != '---')].iloc[0]
    assert rw.get("/api/swaps/search", params={"date": other['date'], "dept": other['dept']}).status_code == 403
    body = res.json()
    assert body['partial']
    c = body['partial'][0]['name']
    ok = rw.post("/api/swaps", json={"date": shift['date'], "dept": shift['dept'], "kind": "partial", "candidate": c})
    assert ok.status_code == 200, ok.text
    dup = rw.post("/api/swaps", json={"date": shift['date'], "dept": shift['dept'], "kind": "partial", "candidate": c})
    assert dup.status_code == 409


def test_special_days_and_settings_superadmin_only(rw, store):
    as_(rw, ADMIN)
    assert rw.post("/api/special-days", json={"date": "2026-12-24", "description": "x", "day_type": "לידיעה בלבד"}).status_code == 403
    assert rw.put("/api/settings/active_month", json={"month": 12}).status_code == 403
    as_(rw, SUPER)
    n = len(store.read('special_days'))
    assert rw.post("/api/special-days", json={"date": "2026-12-24", "description": "ערב חג", "day_type": "לידיעה בלבד"}).status_code == 200
    assert len(store.read('special_days')) == n + 1
    assert rw.post("/api/special-days", json={"date": "2026-12-24", "description": "x", "day_type": "סתם"}).status_code == 400
    assert rw.put("/api/settings/active_month", json={"month": 12}).json()['active_month'] == 12


def test_manual_night_assign_refuses_blocked_employee(rw, store):
    req = store.read('requests')
    blk = req[req['status'] == 'אילוץ'].iloc[0]
    as_(rw, SUPER)
    r = rw.put("/api/night/slot", json={"date": blk['date'], "dept": "שיקום", "employee": blk['employee']})
    assert r.status_code == 400 and "אילוץ" in r.json()['detail']
    assert rw.put("/api/night/slot", json={"date": "2026-11-03", "dept": "לא קיים", "employee": INTERNS[0]}).status_code == 400


def test_cell_undo_restores_computed_status(rw):
    as_(rw, MGR_A)
    dept = "שיקום גריאטרי א'"
    grid = rw.get(f"/api/work/{dept}/2026-11").json()
    row = next(r for r in grid['rows'] if r['employee'] != MGR_A)
    cell = next(c for c in row['cells'] if not c['manual'] and not c['locked'] and c['status'] not in ('תורנות', None))
    body = {"dept": dept, "date": f"2026-11-{cell['day']:02d}", "employee": row['employee']}
    assert rw.post("/api/work/cell/cycle", json=body).status_code == 200
    assert rw.request("DELETE", "/api/work/cell", json=body).status_code == 200
    after = rw.get(f"/api/work/{dept}/2026-11").json()
    c2 = next(r for r in after['rows'] if r['employee'] == row['employee'])['cells'][cell['day'] - 1]
    assert c2['status'] == cell['status'] and not c2['manual']
    as_(rw, SENIORS[0])
    assert rw.request("DELETE", "/api/work/cell", json=body).status_code == 403


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def test_excel_exports_respect_scope(rw):
    as_(rw, MGR_A)
    r = rw.get("/api/export/work/שיקום גריאטרי א'/2026-11")
    assert r.status_code == 200 and r.headers['content-type'] == XLSX and r.content[:2] == b'PK'
    assert "filename*=UTF-8''" in r.headers['content-disposition']
    assert rw.get("/api/export/work/פנימית גריאטרית/2026-11").status_code == 403
    assert rw.get("/api/export/work-all/2026-11").status_code == 403
    as_(rw, SUPER)
    assert rw.get("/api/export/work-all/2026-11").headers['content-type'] == XLSX
    assert rw.get("/api/export/work/לא קיים/2026-11").status_code == 404
    as_(rw, INTERNS[1])
    assert rw.get("/api/export/work/שיקום גריאטרי א'/2026-11").status_code == 403
    assert rw.get("/api/export/me/2026-11").headers['content-type'] == XLSX


def test_excel_export_works_in_read_only_but_sheet_export_does_not(store):
    ro = _client(store, read_only=True)
    as_(ro, MGR_A)
    assert ro.get("/api/export/work/שיקום גריאטרי א'/2026-11").status_code == 200
    r = ro.post("/api/export/work/שיקום גריאטרי א'/2026-11/sheet")
    assert r.status_code == 403 and r.json()['detail'] == READ_ONLY_MSG


def test_sheet_export_writes_tab_and_returns_url(rw, store):
    as_(rw, MGR_A)
    r = rw.post("/api/export/work/שיקום גריאטרי א'/2026-11/sheet")
    assert r.status_code == 200, r.text
    assert r.json()['url'].startswith("memory://WSD_")
    assert any(n.startswith("WSD_") for n in store.sheets)
    assert rw.post("/api/export/work/פנימית גריאטרית/2026-11/sheet").status_code == 403


def test_temp_transfer_roundtrip(rw, store):
    dept = "שיקום גריאטרי א'"
    as_(rw, MGR_A)
    grid = rw.get(f"/api/work/{dept}/2026-11").json()
    assert grid['editable'] and grid['transfer_candidates']
    on_board = {r['employee'] for r in grid['rows']}
    who = next(n for n in grid['transfer_candidates'] if n not in on_board and n in INTERNS)
    body = {"dept": dept, "date": "2026-11-04", "employee": who}
    assert rw.post("/api/work/transfer", json=body).status_code == 200
    after = rw.get(f"/api/work/{dept}/2026-11").json()
    assert after['transfers'][who]['days'] == [4]
    assert rw.request("DELETE", "/api/work/transfer", json=body).status_code == 200
    assert who not in rw.get(f"/api/work/{dept}/2026-11").json()['transfers']
    ro = _client(store, read_only=True)
    as_(ro, MGR_A)
    g = ro.get(f"/api/work/{dept}/2026-11").json()
    assert g['editable'] is False and g['transfer_candidates']           # form still shown while read-only
    assert ro.post("/api/work/transfer", json=body).status_code == 403
    as_(ro, SENIORS[0])
    mine = ro.get("/api/work/me/2026-11").json()['dept']
    if mine:
        assert ro.get(f"/api/work/{mine}/2026-11").json()['transfer_candidates'] is None


def test_auto_run_keeps_existing_auto_rows_unless_asked(rw, store):
    as_(rw, SUPER)
    month = lambda: (lambda s: s[s['date'].astype(str).str.startswith('2026-11') & (s['employee'] != '---')])(store.read('schedule'))
    is_auto = lambda df: df[df['is_manual'].astype(str).str.upper() != 'TRUE']
    keys = lambda df: set(zip(df['date'].astype(str), df['dept'], df['employee']))
    assert rw.post("/api/night/2026-11/auto", json={"only_weekends": True}).status_code == 200   # makes auto rows
    before = month()
    plan = rw.get("/api/night/2026-11/auto-plan").json()
    assert plan['auto'] == len(is_auto(before)) > 0 and plan['to_fill_recompute'] >= plan['to_fill_keep']
    assert rw.post("/api/night/2026-11/auto", json={}).status_code == 200            # default: keep
    assert keys(is_auto(before)) <= keys(month())
    # Recompute forgets only the automatic rows; manual ones stay.
    from geri_core import DataContext, scheduling
    ctx = DataContext.from_frames({n: store.read(n) for n in DataContext.FRAMES}, store=store)
    scheduling.drop_auto_rows(ctx, 2026, 11)
    after = scheduling.auto_plan(ctx, 2026, 11)
    assert after['auto'] == 0 and after['manual'] == plan['manual'] and after['to_fill_keep'] == after['to_fill_recompute']


def test_clear_month_auto_keeps_manual(rw, store):
    as_(rw, SUPER)
    assert rw.put("/api/night/slot", json={"date": "2026-11-05", "dept": "שיקום", "employee": EXTERNALS[0]}).status_code == 200
    before = store.read('schedule')
    before = before[before['date'].astype(str).str.startswith('2026-11')]
    manual = before[before['is_manual'].astype(str).str.upper() == 'TRUE']
    assert len(manual) < len(before)                          # the month has auto rows to clear
    assert rw.post("/api/night/2026-11/clear", json={"mode": "auto"}).status_code == 200
    s = store.read('schedule')
    nov = s[s['date'].astype(str).str.startswith('2026-11')]
    assert len(nov) == len(manual) and EXTERNALS[0] in set(nov['employee'])
    assert rw.post("/api/night/2026-11/clear", json={"mode": "all"}).status_code == 200
    s = store.read('schedule')
    assert not s['date'].astype(str).str.startswith('2026-11').any()
    as_(rw, ADMIN)
    assert rw.post("/api/night/2026-11/clear", json={"mode": "all"}).status_code == 403


def test_staff_table_save_keeps_passwords_on_rename_and_refuses_duplicates(rw, store):
    as_(rw, SUPER)
    view = rw.get("/api/staff").json()
    rows = [{**r, '_original_name': r['name']} for r in view['rows']]
    old = rows[0]['name']
    rows[0]['name'] = old + ' חדש'
    dup = [*rows, {**rows[1], '_original_name': ''}]
    assert rw.put("/api/staff", json={"rows": dup, "only_home": []}).status_code == 400
    assert rw.put("/api/staff", json={"rows": [], "only_home": []}).status_code == 400
    assert rw.put("/api/staff", json={"rows": rows, "only_home": [rows[1]['name']]}).status_code == 200
    sf = store.read('staff')
    renamed = sf[sf['name'] == old + ' חדש'].iloc[0]
    assert renamed['password'] == SHA                                   # kept, not reset to the default
    assert str(sf[sf['name'] == rows[1]['name']].iloc[0]['only_home_dept']) == 'True'
    assert rw.post("/api/staff", json={"name": "עובד חדש", "type": "מתמחה", "dept": "שיקום"}).status_code == 200
    assert rw.post("/api/staff", json={"name": "עובד חדש", "type": "מתמחה", "dept": "שיקום"}).status_code == 400


def test_absence_history_for_one_employee_is_superadmin_only(rw):
    as_(rw, SUPER)
    r = rw.get("/api/absences/history", params={"employee": INTERNS[0]})
    assert r.status_code == 200 and isinstance(r.json(), list)
    assert rw.get("/api/absences/history", params={"employee": "לא קיים"}).status_code == 404
    as_(rw, ADMIN)
    assert rw.get("/api/absences/history", params={"employee": INTERNS[0]}).status_code == 403


def test_approved_list_scoped_and_deletable(rw, store):
    as_(rw, SUPER)
    r = rw.post("/api/absences", json={"employee": INTERNS[0], "start": "2026-11-10", "end": "2026-11-11", "type": "חופש", "force": True})
    assert r.status_code == 200, r.text
    rows = rw.get("/api/absences/approved").json()
    mine = next(a for a in rows if a['employee'] == INTERNS[0].strip() and a['start_date'] == '2026-11-10')
    assert set(mine) >= {'id', 'dept', 'future', 'type'}
    assert [(a['dept'], a['start_date']) for a in rows] == sorted((a['dept'], a['start_date']) for a in rows)
    as_(rw, MGR_A)
    scoped = rw.get("/api/absences/approved").json()
    assert all(a['dept'] == "שיקום גריאטרי א'" for a in scoped)
    if mine['dept'] != "שיקום גריאטרי א'":
        assert rw.delete(f"/api/absences/{mine['id']}").status_code == 403
    as_(rw, SUPER)
    assert rw.delete(f"/api/absences/{mine['id']}").status_code == 200
    assert all(a['id'] != mine['id'] for a in rw.get("/api/absences/approved").json())


def test_future_absence_takes_a_type(rw, store):
    as_(rw, INTERNS[0])
    ok = rw.post("/api/absences/future", json={"start": "2027-02-01", "end": "2027-02-02", "type": "202", "note": ""})
    assert ok.status_code == 200, ok.text
    assert store.read('absence_requests').iloc[-1]['type'] == '202'
    assert rw.post("/api/absences/future", json={"start": "2027-02-01", "end": "2027-02-02", "type": "סתם"}).status_code == 422
    assert rw.post("/api/absences/future", json={"start": "2027-03-01", "end": "2027-03-01"}).status_code == 200


def test_manual_problem_scan_rewrites_report(rw, store):
    as_(rw, ADMIN)
    assert rw.post("/api/reports/2026-11/scan").status_code == 403
    as_(rw, SUPER)
    r = rw.post("/api/reports/2026-11/scan")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['month'] == '2026-11' and body['rows']
    assert set(store.read('daily_report').columns) >= {'generated_at', 'month', 'severity', 'problem_type', 'description'}


def test_swap_finder_executes_only_server_found_options(rw, store):
    sched = store.read('schedule')
    row = sched[(sched['employee'] != '---') & ~sched['dept'].str.startswith('שישי')].iloc[0]
    as_(rw, SUPER)
    opts = rw.get("/api/swap-options", params={"date": row['date'], "dept": row['dept']})
    assert opts.status_code == 200, opts.text
    o = opts.json()
    assert o['current'] == row['employee'] and set(o) >= {'direct', 'exchange', 'mutual_cross', 'circular'}
    assert rw.post("/api/swap-options/execute", json={"date": row['date'], "dept": row['dept'], "kind": "direct",
                                                     "option": {"name": "מישהו מומצא"}}).status_code == 400
    if o['direct']:
        who = o['direct'][0]
        ok = rw.post("/api/swap-options/execute", json={"date": row['date'], "dept": row['dept'], "kind": "direct", "option": {"name": who}})
        assert ok.status_code == 200, ok.text
        s = store.read('schedule')
        assert s[(s['date'] == row['date']) & (s['dept'] == row['dept'])].iloc[0]['employee'] == who
    as_(rw, ADMIN)
    assert rw.get("/api/swap-options", params={"date": row['date'], "dept": row['dept']}).status_code == 403


def test_suggestion_needs_an_empty_slot_and_known_staff(rw, store):
    sched = store.read('schedule')
    filled = sched[sched['employee'] != '---'].iloc[0]
    as_(rw, SUPER)
    sugg = {"type": "direct_swap", "target_date": filled['date'], "conflicted_emp": INTERNS[0],
            "source_dept": "שיקום", "replacement_emp": INTERNS[1]}
    assert rw.post("/api/night/suggestion", json={"date": filled['date'], "dept": filled['dept'], "suggestion": sugg}).status_code == 409
    empty = sched[sched['employee'] == '---']
    if not empty.empty:
        e = empty.iloc[0]
        bad = {**sugg, "replacement_emp": "לא קיים"}
        assert rw.post("/api/night/suggestion", json={"date": e['date'], "dept": e['dept'], "suggestion": bad}).status_code == 400


def test_usage_events_logged_with_server_side_identity(rw, store):
    as_(rw, INTERNS[0])
    r = rw.post("/api/events", json={"event_type": "tab_view", "detail_1": "הגשת בקשות", "detail_2": "enter",
                                     "session_id": "s1", "vw": 390}, headers={"user-agent": "Mozilla iPhone"})
    assert r.status_code == 200, r.text
    row = store.read('analytics_log').iloc[-1]
    assert row['user_name'] == INTERNS[0].strip() and row['event_type'] == 'tab_view' and row['device_type'] == 'mobile'
    assert rw.post("/api/events", json={"event_type": "drop_tables"}).status_code == 400
    rw.post("/api/auth/logout")
    assert rw.post("/api/events", json={"event_type": "tab_view"}).status_code == 401
    rw.post("/api/auth/login", json={"username": INTERNS[0], "password": "wrong"}, headers={"x-session-id": "s2"})
    last = store.read('analytics_log').iloc[-1]
    assert last['event_type'] == 'login_fail' and last['session_id'] == 's2'


def test_analytics_summary_superadmin_only(rw):
    as_(rw, INTERNS[0])
    rw.post("/api/events", json={"event_type": "login_success", "detail_1": "desktop"})
    assert rw.get("/api/reports/analytics/2026-11").status_code == 403
    as_(rw, SUPER)
    body = rw.get("/api/reports/analytics/2026-11").json()
    assert body['empty'] is False and body['kpi']['logins'] >= 1


def test_analytics_append_keeps_the_sheet_cache():
    from api.store import CacheClearingStore
    from geri_core import DataContext
    cleared = []
    s = CacheClearingStore(MemoryStore(), lambda sheet, df: cleared.append(sheet), DataContext.FRAMES)
    s.append_row('analytics_log', ['a'], header=['x'])
    s.write('WSD_x_2026-11', build()['staff'])
    assert cleared == []
    s.write('schedule', build()['schedule'])
    assert cleared == ['schedule']


class CountingStore(MemoryStore):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.reads = 0

    def read(self, name):
        self.reads += 1
        return super().read(name)


def test_reload_after_a_save_comes_from_the_cache():
    """B-16: a save puts the written sheet into the cache; the reload right after it reads nothing."""
    frames = build(); frames['staff']['password'] = SHA
    st = CountingStore(frames)
    c = TestClient(create_app(Settings(session_secret=SECRET, read_only=False, cookie_secure=False,
                                       cache_seconds=60), store_factory=lambda: st))
    as_(c, SUPER)
    before = c.get('/api/special-days').json()
    assert c.post('/api/special-days', json={'date': '2026-11-20', 'description': 'בדיקה',
                                             'day_type': 'לידיעה בלבד'}).status_code == 200
    reads = st.reads
    after = c.get('/api/special-days').json()
    assert st.reads == reads                                 # served from the cache
    assert len(after) == len(before) + 1 and after[-1]['description'] == 'בדיקה'
    assert after == clean(st.read('special_days'))           # and identical to what a fresh read returns
    core_staff.use_legacy_hashes(False)


def test_special_day_deleted_by_date_and_description(rw, store):
    as_(rw, SUPER)
    rw.post('/api/special-days', json={'date': '2026-11-20', 'description': 'א', 'day_type': 'לידיעה בלבד'})
    rw.post('/api/special-days', json={'date': '2026-11-21', 'description': 'ב', 'day_type': 'לידיעה בלבד'})
    r = rw.delete('/api/special-days', params={'date': '2026-11-20', 'description': 'א'})
    assert r.status_code == 200, r.text
    left = [(d['date'], d['description']) for d in rw.get('/api/special-days').json()]
    assert ('2026-11-20', 'א') not in left and ('2026-11-21', 'ב') in left
    assert rw.delete('/api/special-days', params={'date': '2026-11-20', 'description': 'א'}).status_code == 404


def clean(df):
    return df.to_dict('records')


def test_write_sheets_open_one_screen_only(store):
    """API_WRITE_SHEETS: the listed sheets take writes while everything else stays read-only."""
    app = create_app(Settings(session_secret=SECRET, read_only=True, cookie_secure=False,
                              write_sheets=frozenset({"absence_requests", "work_schedule_daily"})),
                     store_factory=lambda: store)
    c = TestClient(app)
    as_(c, INTERNS[0])
    assert c.get("/api/me").json()['write_sheets'] == ["absence_requests", "work_schedule_daily"]
    before = len(store.read('absence_requests'))
    ok = c.post("/api/absences/future", json={"start": "2027-02-01", "end": "2027-02-02", "type": "202", "note": ""})
    assert ok.status_code == 200, ok.text
    assert len(store.read('absence_requests')) == before + 1
    r = c.post("/api/me/password", json={"current": PW, "new": "a", "confirm": "a"})
    assert r.status_code == 403 and r.json()['detail'] == READ_ONLY_MSG
    assert store.read('staff')['password'].iloc[0] == SHA
    core_staff.use_legacy_hashes(False)


def test_write_sheets_refuses_a_half_open_action():
    from api.config import check_write_sheets
    check_write_sheets(frozenset())
    check_write_sheets(frozenset({"requests", "analytics_log", "WSD_*"}))
    check_write_sheets(frozenset({"schedule", "swap_requests"}))
    for half in ({"absence_requests"}, {"schedule"}, {"dept_rotation", "absence_requests"}):
        with pytest.raises(RuntimeError):
            check_write_sheets(frozenset(half))


def test_sheet_allowed_prefix():
    from api.config import sheet_allowed
    assert sheet_allowed("WSD_שיקום_2026-11", {"WSD_*"})
    assert not sheet_allowed("staff", {"WSD_*", "requests"})


def test_two_instances_do_not_drop_each_others_saves(store):
    """Writes read the Sheet fresh: instance B's cached copy must not wipe what instance A just saved."""
    mk = lambda: TestClient(create_app(Settings(session_secret=SECRET, read_only=False, cookie_secure=False,
                                                cache_seconds=60), store_factory=lambda: store))
    a, b = mk(), mk()
    as_(a, INTERNS[0]); as_(b, INTERNS[1])
    b.get("/api/me")                                          # b now serves from its own cache
    for c, note in ((a, "from-a"), (b, "from-b")):
        r = c.post("/api/absences/future", json={"start": "2027-02-01", "end": "2027-02-02", "type": "202", "note": note})
        assert r.status_code == 200, r.text
    assert {"from-a", "from-b"} <= set(store.read('absence_requests')['notes'])
    core_staff.use_legacy_hashes(False)


def test_every_write_is_logged_with_the_editor(rw, store):
    """edit_log names who made each change; cell edits record the status before and after."""
    as_(rw, MGR_A)
    grid = rw.get("/api/work/שיקום גריאטרי א'/2026-11").json()
    emp = next(r['employee'] for r in grid['rows'] if r['employee'] != MGR_A)
    body = {"dept": "שיקום גריאטרי א'", "date": "2026-11-03", "employee": emp}
    assert rw.post("/api/work/cell/cycle", json=body).status_code == 200
    row = store.read('edit_log').iloc[-1]
    assert row['user_name'] == MGR_A and row['user_role'] == 'מנהל מחלקה'
    assert row['path'] == "/api/work/cell/cycle"
    assert row['employee'] == emp.strip() and row['date'] == "2026-11-03"
    assert row['after'] and row['after'] != row['before']
    n = len(store.read('edit_log'))
    assert rw.post("/api/work/cell/cycle", json={**body, "dept": "פנימית גריאטרית"}).status_code == 403
    assert len(store.read('edit_log')) == n                      # a refused write is not logged


def test_password_is_never_logged(rw, store):
    as_(rw, INTERNS[0])
    assert rw.post("/api/me/password", json={"current": PW, "new": "zz-9", "confirm": "zz-9"}).status_code == 200
    log = store.read('edit_log')
    assert not log.empty and log.iloc[-1]['user_name'] == INTERNS[0]
    assert "zz-9" not in log.to_string() and PW not in log.to_string()


def _add_pending(store, emp, start, end, rid='partial-1'):
    import pandas as pd
    ar = store.read('absence_requests')
    row = {c: '' for c in ar.columns}
    row.update({'id': rid, 'employee': emp, 'start_date': start, 'end_date': end, 'type': 'חופש',
                'status': 'pending', 'notes': 'טיול', 'created_at': '2026-10-01 10:00:00'})
    store.write('absence_requests', pd.concat([ar, pd.DataFrame([row])], ignore_index=True))


def test_partial_approval_splits_the_request(rw, store):
    emp = INTERNS[2]
    _add_pending(store, emp, '2026-11-16', '2026-11-20')     # Monday to Friday
    as_(rw, SUPER)
    days = ['2026-11-16', '2026-11-17', '2026-11-19']
    r = rw.post("/api/absences/partial-1/approve", json={"days": days, "force": True})
    assert r.status_code == 200, r.text
    assert [(p['start_date'], p['end_date'], p['status']) for p in r.json()['parts']] == [
        ('2026-11-16', '2026-11-17', 'approved'), ('2026-11-18', '2026-11-18', 'rejected'),
        ('2026-11-19', '2026-11-19', 'approved'), ('2026-11-20', '2026-11-20', 'rejected')]
    ar = store.read('absence_requests')
    parts = ar[(ar['id'] == 'partial-1') | ar['notes'].astype(str).str.contains('חלק מבקשה partial-1')]
    assert len(parts) == 4 and set(parts['employee']) == {emp}
    first = ar[ar['id'] == 'partial-1'].iloc[0]                # the request keeps its id for its first run
    assert (first['start_date'], first['end_date'], first['status']) == ('2026-11-16', '2026-11-17', 'approved')
    others = ar[ar['notes'].astype(str).str.contains('חלק מבקשה partial-1')]
    assert len(others) == 3 and set(others['approved_by']) == {SUPER}
    wsd = store.read('work_schedule_daily')
    got = {d: set(wsd[(wsd['employee'] == emp) & (wsd['date'] == d)]['status'])
           for d in ['2026-11-16', '2026-11-17', '2026-11-18', '2026-11-19', '2026-11-20']}
    assert got['2026-11-16'] == got['2026-11-17'] == got['2026-11-19'] == {'חופש'}
    assert 'חופש' not in got['2026-11-18'] | got['2026-11-20']
    # already handled now
    assert rw.post("/api/absences/partial-1/approve", json={"days": days}).status_code == 400


def test_partial_approval_input_checks(rw, store):
    _add_pending(store, INTERNS[2], '2026-11-16', '2026-11-18')
    as_(rw, SUPER)
    for days, code in [([], 400), (['2026-11-21'], 400), (['16-11-2026'], 400)]:
        assert rw.post("/api/absences/partial-1/approve", json={"days": days, "force": True}).status_code == code
    ar = store.read('absence_requests')
    assert ar[ar['id'] == 'partial-1']['status'].iloc[0] == 'pending'     # nothing changed
    # every day listed = an ordinary approval, one row
    r = rw.post("/api/absences/partial-1/approve",
                json={"days": ['2026-11-16', '2026-11-17', '2026-11-18'], "force": True})
    assert r.status_code == 200
    ar = store.read('absence_requests')
    assert ar[ar['id'] == 'partial-1'][['start_date', 'end_date', 'status']].values.tolist() == [
        ['2026-11-16', '2026-11-18', 'approved']]
