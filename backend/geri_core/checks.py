"""Rule report for one night-shift assignment or swap, before it is made.

`night.check_assignment_validity` answers yes/no with the first failing rule, and it treats a
Friday-morning half shift like any other shift. Here every rule is reported, so an admin (or the MCP
connector) can see everything a change would break, with the Friday-morning slots handled as the
scheduler's post-pass derives them (the Friday/Saturday פנימית night worker also does that Friday morning).

Each check is {'rule', 'level', 'detail'} with level:
  violation  a hard rule the scheduler never breaks (block, approved leave, external in פנימית,
             two nights in a row, night then Friday morning, over the monthly quota of nights, an intern's
             Wednesday with that week's Friday or Saturday, ...)
  warning    a soft rule the scheduler keeps but an admin may override (±2-day rest, weekend quota,
             pending leave)
  info       worth knowing (wished to work this day)
Nothing here writes.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd

from .constants import ALL_SHIFT_DEPTS
from .days import is_functional_weekend
from .normalize import is_true, safe_int
from .people import emp_night_dept, staff_row


def _is_morning(dept) -> bool:
    return 'שישי בוקר' in str(dept)


def _family(dept) -> str:
    return 'שיקום' if 'שיקום' in str(dept) else 'פנימית'


def _records(ctx, schedule=None) -> list:
    s = ctx.schedule if schedule is None else schedule
    if isinstance(s, pd.DataFrame):
        s = [] if s.empty else s.to_dict('records')
    return [{'date': str(r.get('date', ''))[:10], 'dept': str(r.get('dept', '')).strip(),
             'employee': str(r.get('employee', '')).strip()} for r in s]


def _parse(ds: str):
    try:
        return datetime.strptime(str(ds), '%Y-%m-%d').date()
    except ValueError:
        raise ValueError("תאריך לא תקין (YYYY-MM-DD)")


def slot_occupant(ctx, ds: str, dept: str, schedule=None) -> str:
    """Who holds (date, dept) now: a name, '---' for an unfilled slot, '' when there is no row."""
    for r in _records(ctx, schedule):
        if r['date'] == ds and r['dept'] == dept:
            return r['employee']
    return ''


def assignment_report(ctx, ds: str, dept: str, employee: str, schedule=None) -> dict:
    """Every rule that putting `employee` on (ds, dept) would keep or break.

    `schedule` defaults to the current sheet; the slot's present occupant is removed first, as the
    manual tool overwrites the slot. Pass a simulated schedule to check one side of a swap."""
    d = _parse(ds)
    dept = str(dept).strip()
    if dept not in ALL_SHIFT_DEPTS:
        raise ValueError("משמרת לא קיימת")
    emp = str(employee).strip()
    checks = []

    def add(rule, level, detail):
        checks.append({'rule': rule, 'level': level, 'detail': detail})

    row = staff_row(ctx, emp)
    if row is None or emp in ('', '---', 'ADMIN'):
        add('עובד/ת', 'violation', f"{emp or '(ריק)'} לא נמצא/ה בטבלת הצוות")
        return _result(ds, dept, emp, checks)
    p_type = str(row.get('type', '')).strip()
    ym = ds[:7]

    recs = [r for r in _records(ctx, schedule) if not (r['date'] == ds and r['dept'] == dept)]
    mine = [r for r in recs if r['employee'] == emp]

    # Who may take the slot at all
    if p_type not in ('מתמחה', 'תורן חוץ'):
        add('תפקיד', 'violation', f"{emp} ({p_type}) אינו/ה משובץ/ת בתורנויות")
    if 'חוץ' in p_type and 'פנימית' in dept:
        add('תורן חוץ בפנימית', 'violation', "תורן חוץ לא עובד בפנימית גריאטרית")
    quota = safe_int(row.get('monthly_quota', 6), 6)
    if quota == 0:
        add('מכסה 0', 'violation', f"למכסה החודשית של {emp} ערך 0 (לא פעיל/ה)")
    if is_true(row.get('only_home_dept', False)):
        target = dept if not _is_morning(dept) else ('שיקום' if 'שיקום' in dept else 'פנימית גריאטרית')
        home = emp_night_dept(ctx, emp, ym) or str(row.get('dept', '') or '')
        if home != 'כללי' and home != target:
            add('מחלקת בית בלבד', 'violation', f"{emp} מוגבל/ת למחלקת הבית ({home})")

    # Their own requests and leave
    req = ctx.requests
    if not req.empty:
        rq = req[(req['employee'].astype(str).str.strip() == emp) & (req['date'].astype(str) == ds)]
        st = set(rq['status'].astype(str))
        if 'אילוץ' in st:
            add('אילוץ', 'violation', f"ל{emp} יש אילוץ ב-{ds}")
        if 'בקשה' in st:
            add('בקשה לעבוד', 'info', f"{emp} ביקש/ה לעבוד ב-{ds}")
    for sd, ed, atype in ctx.approved_map.get(emp, []):
        if sd <= d <= ed:
            add('היעדרות מאושרת', 'violation', f"{emp} ב{atype} מאושר/ת {sd}–{ed}")
    ar = ctx.absence_requests
    if not ar.empty and 'status' in ar.columns:
        pend = ar[(ar['employee'].astype(str).str.strip() == emp) & (ar['status'].astype(str).str.lower() == 'pending')
                  & (ar['start_date'].astype(str) <= ds) & (ar['end_date'].astype(str) >= ds)]
        for _, r in pend.iterrows():
            add('בקשת היעדרות ממתינה', 'warning', f"{emp} ביקש/ה {r.get('type', '')} {r['start_date']}–{r['end_date']} (ממתין לאישור)")

    # The same day
    for r in (r for r in mine if r['date'] == ds):
        if _is_morning(r['dept']) == _is_morning(dept):
            add('כבר משובץ/ת ביום זה', 'violation', f"{emp} כבר ב{r['dept']} ב-{ds}")
        elif _family(r['dept']) != _family(dept):
            # Friday's night worker doing that Friday's morning in the same dept is the post-pass's own
            # pattern; a morning in the other dept is shown so the admin sees the double day.
            add('בוקר ולילה באותו יום', 'warning', f"{emp} גם ב{r['dept']} ב-{ds}")

    # Nights around it
    def nights_on(day):
        return [r for r in mine if r['date'] == str(day) and not _is_morning(r['dept'])]

    if not _is_morning(dept):
        for off in (-1, 1):
            for r in nights_on(d + timedelta(days=off)):
                add('לילות רצופים', 'violation', f"{emp} בתורנות לילה גם ב-{r['date']} ({r['dept']})")
        for off in (-2, 2):
            for r in nights_on(d + timedelta(days=off)):
                add('מרווח מנוחה', 'warning', f"{emp} בתורנות ב-{r['date']}: פחות משני ימי מנוחה")
        # Thursday night, then the next morning's Friday half shift
        nxt = str(d + timedelta(days=1))
        for r in mine:
            if r['date'] == nxt and _is_morning(r['dept']):
                add('לילה ואז שישי בוקר', 'violation', f"{emp} בתורנות לילה ב-{ds} ואז ב{r['dept']} ב-{nxt}")
        # Interns: Wednesday with the Friday or Saturday after it (both schedulers, hard in CP-SAT)
        if p_type == 'מתמחה':
            pairs = {2: (2, 3), 4: (-2,), 5: (-3,)}.get(d.weekday(), ())
            for off in pairs:
                for r in nights_on(d + timedelta(days=off)):
                    add('רביעי ושישי/שבת', 'violation', f"{emp} בתורנות גם ב-{r['date']}: מתמחה לא עושה רביעי וגם שישי/שבת באותו שבוע")
    else:
        for r in nights_on(d - timedelta(days=1)):
            add('לילה ואז שישי בוקר', 'violation', f"{emp} בתורנות לילה ב-{r['date']} ({r['dept']}) לפני שישי בוקר")

    # Quotas. The monthly quota counts nights only: Friday-morning half shifts never count toward it,
    # and taking one doesn't use any of it.
    in_month = [r for r in mine if r['date'].startswith(ym)]
    nights = [r for r in in_month if not _is_morning(r['dept'])]
    mornings = len(in_month) - len(nights) + (1 if _is_morning(dept) else 0)
    after = len(nights) + (0 if _is_morning(dept) else 1)
    if not _is_morning(dept) and quota > 0 and after > quota:
        add('מכסה חודשית', 'violation', f"{emp} יגיע/תגיע ל-{after} תורנויות לילה, מעל המכסה ({quota})")
    if not _is_morning(dept) and is_functional_weekend(d, ctx.special_days):
        wq = safe_int(row.get('weekend_quota', 0), 0)
        weeks = {_parse(r['date']).isocalendar()[1] for r in in_month
                 if not _is_morning(r['dept']) and is_functional_weekend(_parse(r['date']), ctx.special_days)}
        if d.isocalendar()[1] not in weeks and len(weeks) + 1 > wq:
            add('מכסת סופ"ש', 'warning', f"{emp} יגיע/תגיע ל-{len(weeks) + 1} סופי שבוע, מעל המכסה ({wq})")

    return _result(ds, dept, emp, checks, monthly=after, quota=quota, mornings=mornings)


def _result(ds, dept, emp, checks, monthly=None, quota=None, mornings=None) -> dict:
    levels = {c['level'] for c in checks}
    return {'date': ds, 'dept': dept, 'employee': emp,
            'ok': 'violation' not in levels, 'has_warnings': 'warning' in levels,
            'nights_in_month_after': monthly, 'monthly_quota': quota,
            'friday_mornings_in_month_after': mornings, 'checks': checks}


def swap_report(ctx, date_a: str, dept_a: str, date_b: str, dept_b: str) -> dict:
    """Exchange the workers of two slots: report for each person on their new slot, checked against
    the schedule as it would be after the swap."""
    _parse(date_a), _parse(date_b)
    dept_a, dept_b = str(dept_a).strip(), str(dept_b).strip()
    if (date_a, dept_a) == (date_b, dept_b):
        raise ValueError("שתי המשמרות זהות")
    recs = _records(ctx)
    a = slot_occupant(ctx, date_a, dept_a, recs)
    b = slot_occupant(ctx, date_b, dept_b, recs)
    for who, ds, dp in ((a, date_a, dept_a), (b, date_b, dept_b)):
        if who in ('', '---'):
            raise ValueError(f"אין עובד/ת משובץ/ת ב{dp} ב-{ds}")
    if a == b:
        raise ValueError("אותו/ה עובד/ת בשתי המשמרות")
    sim = []
    for r in recs:
        if r['date'] == date_a and r['dept'] == dept_a:
            sim.append({**r, 'employee': b})
        elif r['date'] == date_b and r['dept'] == dept_b:
            sim.append({**r, 'employee': a})
        else:
            sim.append(r)
    ra = assignment_report(ctx, date_b, dept_b, a, schedule=sim)
    rb = assignment_report(ctx, date_a, dept_a, b, schedule=sim)
    return {'slot_a': {'date': date_a, 'dept': dept_a, 'employee': a},
            'slot_b': {'date': date_b, 'dept': dept_b, 'employee': b},
            'ok': ra['ok'] and rb['ok'], 'has_warnings': ra['has_warnings'] or rb['has_warnings'],
            'a_takes_b': ra, 'b_takes_a': rb}
