'use client';
import { useState } from 'react';
import { Check, ListChecks, Plus, Trash, Tray, Warning, X } from '@phosphor-icons/react';
import { ApiError, useApi, type AbsGantt, type Pending } from '@/lib/api';
import { DAILY_DEPTS, DOW_LETTER, dowOf } from '@/lib/mock';
import { useMe, ymOf } from '@/lib/store';
import { Bezel, Cta, Expander, Field, Modal, Note, PageHead, Person, PillSeg, useDayTip } from '../ui';
import { dmy, isExpired, Load, MonthPick, range, STATUS_CLASS, useAction } from './common';

const TYPE_BADGE: Record<string, string> = { 'חופש': 'b-info', '202': 'b-warn', 'חופש עתידי': 'b-teal', 'היעדרות אחרת': 'b-mute' };

/** Every day of a request, 'YYYY-MM-DD', in order (local dates, no time-zone shift). */
function daysOf(a: { start_date: string; end_date: string }): string[] {
  const start = a.start_date.slice(0, 10), end = (a.end_date || a.start_date).slice(0, 10);
  const [y, m, d] = start.split('-').map(Number);
  const out: string[] = [];
  for (let t = new Date(y, m - 1, d); out.length < 400; t.setDate(t.getDate() + 1)) {
    const ds = `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}-${String(t.getDate()).padStart(2, '0')}`;
    if (ds > end) break;
    out.push(ds);
  }
  return out;
}

function PendingList({ filter, onChange }: { filter: string; onChange: () => void }) {
  const q = useApi<Pending[]>(`/absences/pending${filter !== 'הכל' ? `?dept=${encodeURIComponent(filter)}` : ''}`);
  const { run, busy } = useAction();
  const [ask, setAsk] = useState<{ id: string; question: string; days?: string[] } | null>(null);
  // Partial approval: the request's days, ticked = approved; the rest is rejected (backend splits the row).
  const [part, setPart] = useState<{ a: Pending; keep: string[] } | null>(null);
  const approve = async (id: string, force = false, days?: string[]) => {
    const body = days ? { force, days } : { force };
    try {
      await run(`/absences/${id}/approve`, 'POST', body, days ? 'הבקשה אושרה חלקית' : 'הבקשה אושרה');
      setAsk(null); setPart(null); q.reload(); onChange();
    } catch (e) { if ((e as ApiError).status === 409) setAsk({ id, question: (e as ApiError).message, days }); }
  };
  return (
    <Load q={q}>{(all) => { const list = all.filter((a) => !isExpired(a)); return (
      <>
        {list.length === 0 ? <p className="muted">אין בקשות ממתינות.</p> : (
          <div className="cardlist">
            {list.map((a) => (
              <div key={a.id} className="rcard" style={a.conflicts.length ? { boxShadow: 'inset 0 0 0 1.5px var(--danger)' } : undefined}>
                <Person name={a.employee} />
                <div className="main">
                  <b>{range(a.start_date, a.end_date)} <span className={`badge ${TYPE_BADGE[a.type] ?? 'b-mute'}`}>{a.type}</span></b>
                  <div className="meta"><span>{a.dept_canonical || a.dept_at_request || '—'}</span>{a.notes && <span>&quot;{a.notes}&quot;</span>}</div>
                  {a.conflicts.length > 0 && <div className="meta" style={{ color: 'var(--danger)' }}><Warning size={14} weight="fill" />חפיפה עם {a.conflicts.map((c) => c.employee).join(', ')}</div>}
                </div>
                <button className="btn ok" disabled={busy} onClick={() => approve(a.id)}><Check size={14} />אישור</button>
                {daysOf(a).length > 1 && <button className="btn" disabled={busy} onClick={() => setPart({ a, keep: daysOf(a) })}><ListChecks size={14} />אישור חלקי</button>}
                <button className="btn no" disabled={busy} onClick={() => run(`/absences/${a.id}/reject`, 'POST', undefined, 'הבקשה נדחתה').then(() => { q.reload(); onChange(); }).catch(() => {})}><X size={14} />דחייה</button>
              </div>
            ))}
          </div>
        )}
        <Modal open={!!ask} onClose={() => setAsk(null)}>
          <h2 className="sec"><Warning size={22} />יש חפיפה</h2>
          <p style={{ whiteSpace: 'pre-line', marginBottom: 16 }}>{ask?.question}</p>
          <div className="row">
            <Cta onClick={() => ask && approve(ask.id, true, ask.days)}>כן, אישור למרות החפיפה</Cta>
            <button className="btn" onClick={() => setAsk(null)}>ביטול</button>
          </div>
        </Modal>
        <Modal open={!!part && !ask} onClose={() => setPart(null)}>
          {part && (() => {
            const all = daysOf(part.a);
            const keep = new Set(part.keep);
            const off = all.length - keep.size;
            return (
              <>
                <h2 className="sec"><ListChecks size={22} />אישור חלקי: {part.a.employee}</h2>
                <p className="muted" style={{ marginBottom: 12 }}>
                  {range(part.a.start_date, part.a.end_date)} · {part.a.type}. הימים המסומנים יאושרו, והשאר יידחו.
                </p>
                <div className="chips" style={{ marginBottom: 12 }}>
                  {all.map((ds) => {
                    const on = keep.has(ds);
                    const [y, m, d] = ds.split('-').map(Number);
                    return (
                      <button key={ds} type="button" className={`chip ${on ? 'sel' : ''}`} aria-pressed={on}
                        onClick={() => setPart({ ...part, keep: on ? part.keep.filter((x) => x !== ds) : [...part.keep, ds].sort() })}>
                        {on ? <Check size={12} /> : <X size={12} />}{DOW_LETTER[dowOf(y, m, d)]}׳ {dmy(ds)}
                      </button>
                    );
                  })}
                </div>
                <p className="small" style={{ marginBottom: 16 }}>יאושרו {keep.size} ימים · יידחו {off} ימים</p>
                <div className="row">
                  <Cta onClick={() => approve(part.a.id, false, part.keep)} disabled={busy || keep.size === 0}>אישור הימים המסומנים</Cta>
                  <button className="btn" onClick={() => setPart(null)}>ביטול</button>
                </div>
              </>
            );
          })()}
        </Modal>
      </>
    ); }}</Load>
  );
}

// Short cell labels, as in the work grid (GRID_STATUS_LABEL_SHORT); OFF = statuses that count toward an overlap.
const SHORT: Record<string, string> = { 'עובד': 'ע', 'חופש': 'ח', '202': '202', 'אחרי תורנות': 'א', 'אחר': '+', 'תורנות': 'ת' };
const OFF = new Set(['חופש', '202', 'אחר', 'אחרי תורנות']);
const SIDE_LABEL: Record<string, string> = { 'ורוד': 'צד ורוד', 'כחול': 'צד כחול', '-': 'ללא צד', '?': 'לא משובצים החודש' };
const SIDE_CLASS: Record<string, string> = { 'ורוד': 'pink', 'כחול': 'blue' };

function GanttLive({ filter, scope, manager }: { filter: string; scope: string[]; manager: boolean }) {
  const [ym, setYm] = useState(ymOf(new Date().getFullYear(), new Date().getMonth() + 1));
  const [y, m] = ym.split('-').map(Number);
  const dept = filter !== 'הכל' ? filter : manager && scope.length === 1 ? scope[0] : '';
  const q = useApi<AbsGantt | Record<string, AbsGantt>>(`/absences/gantt/${ym}${dept ? `?dept=${encodeURIComponent(dept)}` : ''}`);
  const days = Array.from({ length: new Date(y, m, 0).getDate() }, (_, i) => i + 1).filter((d) => dowOf(y, m, d) <= 4);
  const { bind, node } = useDayTip();
  return (
    <Bezel>
      <div className="row" style={{ marginBottom: 14 }}><h2 className="sec" style={{ margin: 0 }}>נוכחות והיעדרויות בחודש</h2><span className="grow" /><MonthPick value={ym} onChange={setYm} /></div>
      <Load q={q}>{(raw) => {
        // Managers get {dept: gantt}; admins one gantt across departments.
        const parts: AbsGantt[] = 'by_dept' in raw ? [raw as AbsGantt] : Object.values(raw as Record<string, AbsGantt>);
        const by: Record<string, Record<string, [number, string][]>> = Object.assign({}, ...parts.map((p) => p.by_dept));
        const notes: Record<string, Record<string, string>> = Object.assign({}, ...parts.map((p) => p.notes ?? {}));
        const roster: NonNullable<AbsGantt['roster']> = Object.assign({}, ...parts.map((p) => p.roster ?? {}));
        // Absences per person, whichever dept the server filed them under (a manager's staff.dept is
        // "הנהלה", but their row is in the dept they manage).
        const absOf: Record<string, Record<number, string>> = {};
        for (const emps of Object.values(by)) for (const [e, items] of Object.entries(emps)) absOf[e] = { ...absOf[e], ...Object.fromEntries(items) };
        const onRoster = new Set(Object.values(roster).flatMap((r) => r.groups.flatMap((g) => g.employees)));
        // Everyone in the dept gets a row (פנימית by side); anyone absent but on no roster comes last.
        const groupsOf = (d: string) => {
          const gs = (roster[d]?.groups ?? []).map((g) => ({ ...g }));
          const extra = Object.keys(by[d] ?? {}).filter((e) => !onRoster.has(e));
          const sided = gs.some((g) => g.side);
          if (extra.length) gs.push({ side: sided ? '?' : '', employees: extra });
          // In a sided dept, people without a side get their own heading instead of trailing the blue side.
          return sided ? gs.map((g) => (g.side ? g : { ...g, side: '-' })) : gs;
        };
        const depts = [...new Set([...Object.keys(roster), ...Object.keys(by)])]
          .filter((d) => (!manager || scope.includes(d)) && groupsOf(d).length > 0);
        if (depts.length === 0) return <p className="muted">אין עובדים או היעדרויות בחודש זה.</p>;
        return depts.map((d) => (
          <div key={d} style={{ marginBottom: 20 }}>
            <h3 className="sub">{d === '—' ? 'ללא שיבוץ מחלקתי' : d}</h3>
            <div className="tbl-wrap"><table className="t abs-t">
              <thead><tr><th>עובד/ת</th>{days.map((x) => <th key={x} className="num">{x}<div className="muted small">{DOW_LETTER[dowOf(y, m, x)]}</div></th>)}</tr></thead>
              <tbody>{groupsOf(d).flatMap((g, _i, all) => {
                // A day's status as the work grid has it (ע, ח, 202, א...); people off the roster: their absences only.
                const stOf = (e: string, x: number): string | undefined => roster[d]?.days[e]?.[String(x)] ?? (onRoster.has(e) ? undefined : absOf[e]?.[x]);
                // Two or more people of this dept off on the same day → red border.
                const offOn = (x: number) => all.flatMap((gg) => gg.employees).filter((e) => OFF.has(stOf(e, x) ?? ''));
                return [
                g.side && <tr key={'s' + g.side} className="abs-side"><td colSpan={days.length + 1}>
                  <span className={`side-h ${SIDE_CLASS[g.side] ?? ''}`}>{SIDE_LABEL[g.side] ?? g.side} · {g.employees.length}</span></td></tr>,
                ...g.employees.map((emp) => {
                const moved = roster[d]?.transfers[emp];
                return <tr key={emp}><td style={{ whiteSpace: 'nowrap' }}>{emp}{moved && <span className="badge b-mute" style={{ marginInlineStart: 6 }}>העברה</span>}</td>{days.map((x) => {
                  const st = stOf(emp, x);
                  if (!st) return <td key={x} />;
                  const others = OFF.has(st) ? offOn(x).filter((o) => o !== emp) : [];
                  const note = notes[emp]?.[String(x)];
                  const lines = [st, ...(note ? [note] : [])];
                  return <td key={x} className={`gc ${STATUS_CLASS[st] ?? 'O'} ${others.length ? 'ov' : ''}`} {...bind(lines)}>{SHORT[st] ?? st[0]}</td>;
                })}</tr>;
              })];
              })}</tbody>
            </table></div>
          </div>
        ));
      }}</Load>
      {node}
    </Bezel>
  );
}

function AddAbsenceLive({ onDone }: { onDone: () => void }) {
  const people = useApi<{ name: string; type: string }[]>('/people');
  const { run, busy } = useAction();
  const [f, setF] = useState({ employee: '', start: '', end: '', type: 'חופש', note: '' });
  const [ask, setAsk] = useState('');
  const send = async (force = false) => {
    try { await run('/absences', 'POST', { ...f, force }, `נוספה היעדרות מאושרת ל${f.employee}`); setAsk(''); onDone(); }
    catch (e) { if ((e as ApiError).status === 409) setAsk((e as ApiError).message); }
  };
  return (
    <Expander title="הוספת היעדרות לעובד/ת" icon={<Plus size={20} />}>
      <Load q={people}>{(list) => (
        <>
          <div className="cols3">
            <Field label="עובד/ת"><select className="input" value={f.employee} onChange={(e) => setF({ ...f, employee: e.target.value })}>
              <option value="">בחר/י</option>{list.filter((p) => ['מתמחה', 'רופא בכיר', 'מנהל מחלקה'].includes(p.type)).map((p) => <option key={p.name}>{p.name}</option>)}</select></Field>
            <Field label="מתאריך"><input className="input" type="date" value={f.start} onChange={(e) => setF({ ...f, start: e.target.value })} /></Field>
            <Field label="עד תאריך"><input className="input" type="date" value={f.end} onChange={(e) => setF({ ...f, end: e.target.value })} /></Field>
            <Field label="סוג"><select className="input" value={f.type} onChange={(e) => setF({ ...f, type: e.target.value })}><option>חופש</option><option>202</option><option>היעדרות אחרת</option></select></Field>
            <Field label="הערה"><input className="input" value={f.note} onChange={(e) => setF({ ...f, note: e.target.value })} /></Field>
          </div>
          {ask && <Note kind="warn"><div style={{ whiteSpace: 'pre-line' }}>{ask}</div></Note>}
          <Cta variant="teal" icon={<Check size={16} />} disabled={busy || !f.employee || !f.start || !f.end} onClick={() => send(!!ask)}>{ask ? 'כן, הוספה למרות החפיפה' : 'הוספת היעדרות מאושרת'}</Cta>
        </>
      )}</Load>
    </Expander>
  );
}

interface Approved { id: string; employee: string; dept: string; start_date: string; end_date: string; type: string; approved_by: string; notes: string; future: boolean }

/** Streamlit "תצוגת טבלה (כל הבקשות העתידיות שאושרו)" + "מחיקת בקשה מאושרת", as one list. */
function ApprovedLive({ onChange }: { onChange: () => void }) {
  const q = useApi<Approved[]>('/absences/approved');
  const { run, busy } = useAction();
  const [all, setAll] = useState(false);
  const [del, setDel] = useState<Approved | null>(null);
  const remove = (a: Approved) => run(`/absences/${a.id}`, 'DELETE', undefined, 'הבקשה נמחקה').then(() => { setDel(null); onChange(); }).catch(() => {});
  return (
    <Expander title="היעדרויות שאושרו" icon={<ListChecks size={20} />} badge={q.data ? <span className="badge b-mute">{q.data.filter((a) => all || a.future).length}</span> : undefined}>
      <div className="row" style={{ marginBottom: 12 }}>
        <PillSeg value={all ? 'all' : 'future'} onChange={(v) => setAll(v === 'all')} options={[{ v: 'future', l: 'עתידיות' }, { v: 'all', l: 'כולן' }]} />
      </div>
      <Load q={q}>{(list) => {
        const rows = list.filter((a) => all || a.future);
        if (rows.length === 0) return <p className="muted">{all ? 'אין בקשות שאושרו.' : 'אין בקשות שאושרו לתאריכים עתידיים.'}</p>;
        return (
          <div className="tbl-wrap"><table className="t">
            <thead><tr><th>מחלקה</th><th>עובד/ת</th><th>תאריכים</th><th>סוג</th><th>אושר ע״י</th><th>הערה</th><th aria-label="מחיקה" /></tr></thead>
            <tbody>{rows.map((a) => (
              <tr key={a.id}>
                <td className="small">{a.dept}</td><td style={{ whiteSpace: 'nowrap' }}>{a.employee}</td><td className="num">{range(a.start_date, a.end_date)}</td>
                <td><span className={`badge ${TYPE_BADGE[a.type] ?? 'b-mute'}`}>{a.type}</span></td>
                <td className="small">{a.approved_by}</td><td className="muted small">{a.notes}</td>
                <td><button className="iconbtn del" aria-label={`מחיקת ההיעדרות של ${a.employee}`} title="מחיקת בקשה מאושרת" disabled={busy} onClick={() => setDel(a)}><Trash size={16} /></button></td>
              </tr>
            ))}</tbody>
          </table></div>
        );
      }}</Load>
      <Modal open={!!del} onClose={() => setDel(null)}>
        {del && <>
          <h2 className="sec"><Trash size={22} />למחוק את הבקשה המאושרת?</h2>
          <p style={{ marginBottom: 12 }}><b>{del.employee}</b> · {del.dept} · {range(del.start_date, del.end_date)} · {del.type}</p>
          <Note kind="warn">המחיקה אינה הפיכה. הימים יחזרו להיות ימי עבודה בסידור.</Note>
          <div className="row" style={{ marginTop: 16 }}>
            <Cta variant="danger" icon={<Trash size={16} />} disabled={busy} onClick={() => remove(del)}>מחיקת בקשה</Cta>
            <button className="btn" onClick={() => setDel(null)}>ביטול</button>
          </div>
        </>}
      </Modal>
    </Expander>
  );
}

export default function LiveRequests() {
  const me = useMe();
  const manager = me.type === 'מנהל מחלקה';
  const scope = manager ? DAILY_DEPTS.filter((d) => me.manage_depts.includes(d)) : DAILY_DEPTS;
  const [filter, setFilter] = useState('הכל');
  const [tick, setTick] = useState(0);
  if (scope.length === 0) return <><PageHead title="ניהול בקשות" /><Note kind="warn">לא הוגדרו מחלקות בניהולך. פנה/י למנהל המערכת.</Note></>;
  return (
    <>
      <PageHead eyebrow={manager ? `המחלקות שלך: ${scope.join(', ')}` : 'היעדרויות מעבודה יומית'} title="ניהול בקשות" />
      {!manager && (
        <div className="row" style={{ marginBottom: 18 }}>
          <span className="muted small">סינון לפי מחלקה</span>
          <PillSeg value={filter} onChange={setFilter} options={['הכל', ...scope].map((d) => ({ v: d, l: d }))} />
        </div>
      )}
      <Bezel><h2 className="sec"><Tray size={22} />בקשות ממתינות</h2><PendingList key={filter + tick} filter={filter} onChange={() => setTick((t) => t + 1)} /></Bezel>
      <GanttLive key={'g' + filter + tick} filter={filter} scope={scope} manager={manager} />
      <ApprovedLive key={'a' + tick} onChange={() => setTick((t) => t + 1)} />
      <AddAbsenceLive onDone={() => setTick((t) => t + 1)} />
    </>
  );
}
