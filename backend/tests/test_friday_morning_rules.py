"""A Friday morning is a half shift, not a night (README "Intentional differences" #10).

It does not use the monthly quota, and in the rest rules it clashes only with the night right
before it. December 2026: 2 = Wednesday, 3 = Thursday, 4 = Friday, 5 = Saturday.
"""
import pandas as pd
import pytest

from fixtures import INTERNS, build
from geri_core import DataContext, MemoryStore, night, scheduling

A, B = INTERNS[1], INTERNS[4]                        # quota 6 and 5, not home-dept-only
PN, SH = 'פנימית גריאטרית', 'שיקום'
M_PN1, M_SH1 = 'שישי בוקר - פנימית (1)', 'שישי בוקר - שיקום (1)'


def _row(ds, dept, emp, manual='True'):
    return {'date': ds, 'dept': dept, 'employee': emp, 'is_manual': manual, 'empty_reason': ''}


def _ctx(rows, requests=None, rotation=None):
    f = build()
    f['schedule'] = pd.DataFrame(rows, columns=['date', 'dept', 'employee', 'is_manual', 'empty_reason'])
    f['requests'] = pd.DataFrame(requests or [], columns=['employee', 'date', 'status'])
    if rotation:
        f['dept_rotation'] = pd.concat([f['dept_rotation'], pd.DataFrame(rotation)], ignore_index=True)
    return DataContext.load(MemoryStore(f))


def valid(ctx, emp, ds, dept):
    return night.check_assignment_validity(ctx, ctx.schedule, emp, ds, dept, ctx.staff, ctx.requests,
                                           ignore_quota=True)


# 1. check_assignment_validity: rest and same-day rules
@pytest.mark.parametrize('have, want, ok', [
    (('2026-12-04', M_PN1), ('2026-12-03', PN), False),   # night, then a morning the next day
    (('2026-12-03', SH), ('2026-12-04', M_SH1), False),   # the same, from the morning's side
    (('2026-12-04', M_PN1), ('2026-12-05', PN), True),    # Friday morning, then Saturday night
    (('2026-12-04', M_PN1), ('2026-12-02', PN), True),    # Wednesday night, two days before
    (('2026-12-04', M_PN1), ('2026-12-06', SH), True),    # Sunday night, two days after
    (('2026-12-04', PN), ('2026-12-04', M_PN1), True),    # same Friday: night and morning
    (('2026-12-04', M_SH1), ('2026-12-04', M_PN1), False),  # two mornings on one Friday
    (('2026-12-04', SH), ('2026-12-04', PN), False),      # two nights on one day
    (('2026-12-03', SH), ('2026-12-05', PN), False),      # nights still need two free days
])
def test_validity_rest_and_same_day(have, want, ok):
    ctx = _ctx([_row(*have, A)])
    got, why = valid(ctx, A, *want)
    assert got is ok, why


# 2. the schedulers' starting load counts nights only
def test_initial_load_counts_nights_only():
    ctx = _ctx([_row('2026-12-01', PN, A), _row('2026-12-04', M_PN1, A), _row('2026-12-11', M_SH1, A)])
    _, work_load, *_ = scheduling._initial_state(ctx, ctx.staff, 2026, 12)
    assert work_load[A] == 1


# 3. the post-pass replacement morning does not use the replacement's quota
def test_post_pass_replacement_keeps_the_night_load():
    rotation = [{'employee': B, 'year_month': '2026-12', 'daily_dept': "שיקום גריאטרי א'", 'side': ''}]
    ctx = _ctx([], rotation=rotation)
    ext = ctx.staff[ctx.staff['type'] == 'תורן חוץ']['name'].iloc[0]
    new_schedule = [_row('2026-12-04', SH, ext, 'False')]
    work_load = {B: 4}                                    # one night under B's quota of 5
    scheduling._friday_post_pass(ctx, ctx.staff, new_schedule, work_load,
                                 [pd.Timestamp('2026-12-04').date()])
    got = [r for r in new_schedule if r['dept'] == M_SH1]
    assert got and got[0]['employee'] == B
    assert work_load[B] == 4


# 4. greedy: an intern's Wednesday night is not blocked by a Friday morning that week
def test_greedy_wednesday_ignores_a_friday_morning():
    others = [n for n in ctx_names() if n != A]
    reqs = [{'employee': n, 'date': '2026-12-02', 'status': 'אילוץ'} for n in others]
    # keep A off the nights around it, so only the Friday morning could stand in the way
    reqs += [{'employee': A, 'date': f'2026-{d}', 'status': 'אילוץ'}
             for d in ('11-30', '12-01', '12-03', '12-04', '12-05', '12-06')]
    ctx = _ctx([_row('2026-12-04', M_PN1, A)], requests=reqs)
    res = scheduling.run_smart_scheduling(ctx, 2026, 12, save=False)
    s = res.schedule
    wed = s[(s['date'].astype(str) == '2026-12-02') & (s['employee'] != '---')]
    mine = wed[wed['employee'] == A]
    assert len(mine) == 1, wed.to_dict('records')
    assert mine['empty_reason'].iloc[0] == '', 'placed only by the relaxed fallback'


def ctx_names():
    return list(build()['staff']['name'])
