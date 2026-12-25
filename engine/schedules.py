"""Scheduled (recurring) transactions: MMEX's BILLSDEPOSITS_V1, as plan ops.

    {"op": "schedule_add", "type": ..., "date": DATE_PAID, "due_date": DATE,
     "account": NAME, "amount": 12.5, "payee": NAME, "category": PATH,
     "to_account": NAME, "to_amount": 40.1, "notes": "", "number": "",
     "status": "", "tags": [NAME, ...], "freq": CODE, "count": N, "mode": 0}
        # freq and mode: see repeat.py. count: the times left (left out or -1:
        # no end), or the X of an "in X" / "every X" frequency.
    {"op": "schedule_update", "id": BDID, "expect": {...}, <the same fields, all of them>}
    {"op": "schedule_delete", "id": BDID, "expect": {...}}
    {"op": "schedule_enter", "id": BDID, "expect": {...}, "date": DATE, <transaction fields>,
     "allow_duplicate": false}
        # Adds the transaction, then moves the schedule to its next date (or
        # removes it after its last occurrence). Edited fields apply to this
        # transaction only.
    {"op": "schedule_skip", "id": BDID, "expect": {...}}

As in MMEX: `date` is the day the payment is made (TRANSDATE, the entered
row's date) and `due_date` the day it's due (NEXTOCCURRENCEDATE). Both move
on together. Removing a schedule deletes its row: MMEX has no trash for these.

Splits, attachments and custom fields on a schedule aren't supported: such
a schedule is left to desktop MMEX.
"""

import datetime

from . import repeat
from .core import SET_STATUSES, Ids, PlanError, describe, parse_date

TABLE = 'BILLSDEPOSITS_V1'
REFTYPE = 'RecurringTransaction'
SCHEDULE_STATUSES = SET_STATUSES + ('D',)
# The columns a schedule shares with the transaction it creates.
SHARED = ('ACCOUNTID', 'TOACCOUNTID', 'PAYEEID', 'TRANSCODE', 'TRANSAMOUNT', 'STATUS', 'TRANSACTIONNUMBER', 'NOTES',
          'CATEGID', 'TRANSDATE', 'TOTRANSAMOUNT')


def fetch(conn, schema, sched_id):
    cols = schema.cols(TABLE)
    row = conn.execute(f'SELECT {", ".join(cols)} FROM {TABLE} WHERE BDID = ?', (sched_id,)).fetchone()
    return dict(zip(cols, row)) if row else None


def _links(conn, sched_id) -> list:
    return [list(r) for r in conn.execute(
        'SELECT TAGLINKID, TAGID FROM TAGLINK_V1 WHERE REFTYPE = ? AND REFID = ? ORDER BY TAGLINKID', (REFTYPE, sched_id))]


def snapshot(conn, schema, sched_id):
    """The schedule row and its tag links, or None: what undo compares and restores."""
    row = fetch(conn, schema, sched_id)
    return {'row': row, 'links': _links(conn, sched_id)} if row else None


def extras(conn, sched_id) -> list:
    """What this schedule has that the app can't carry over to a transaction.
    (MMEX files a schedule's custom field values under the negated id.)"""
    found = (
        ('split categories', 'SELECT COUNT(*) FROM BUDGETSPLITTRANSACTIONS_V1 WHERE TRANSID = ?', (sched_id,)),
        ('attachments', 'SELECT COUNT(*) FROM ATTACHMENT_V1 WHERE REFTYPE = ? AND REFID = ?', (REFTYPE, sched_id)),
        ('custom fields', 'SELECT COUNT(*) FROM CUSTOMFIELDDATA_V1 WHERE REFID = ?', (-sched_id,)))
    return [name for name, sql, args in found if conn.execute(sql, args).fetchone()[0]]


def view(ref, conn, row) -> dict:
    """A schedule as plan-level names, used for `expect` and for the pages."""
    r = repeat.decode(row['REPEATS'], row['NUMOCCURRENCES'])
    date = (row['TRANSDATE'] or '')[:10]
    out = {
        'id': row['BDID'],
        'date': date,
        'due_date': (row['NEXTOCCURRENCEDATE'] or '')[:10] or date,
        'type': row['TRANSCODE'],
        'account': ref.account_name(row['ACCOUNTID']),
        'amount': round(row['TRANSAMOUNT'] or 0, 2),
        'category': ref.category_path(row['CATEGID']),
        'notes': row['NOTES'] or '',
        'status': row['STATUS'] or '',
        'number': row['TRANSACTIONNUMBER'] or '',
        'tags': sorted(ref.tags[t]['name'] for _, t in _links(conn, row['BDID']) if t in ref.tags),
        'mode': r.mode,
        'freq': r.freq,
        # The times left (-1: no end), or X.
        'count': r.x if r.freq in repeat.HAS_X else r.num,
    }
    if row['TRANSCODE'] == 'Transfer':
        out['to_account'] = ref.account_name(row['TOACCOUNTID'])
        out['to_amount'] = round(row['TOTRANSAMOUNT'] or 0, 2)
    else:
        out['payee'] = ref.payee_name(row['PAYEEID'])
    return out


def label(v) -> str:
    who = f'-> {v["to_account"]}' if v['type'] == 'Transfer' else v.get('payee', '')
    return f'{who} {v["amount"]:.2f} ({v["account"]})'


def _describe(v) -> str:
    every = repeat.FREQUENCIES[v['freq']].replace('X', str(v['count'])) if v['freq'] in repeat.HAS_X \
        else repeat.FREQUENCIES[v['freq']] + (f', {v["count"]} left' if v['freq'] and v['count'] > 0 else '')
    return f'{describe(v)} [{every}; due {v["due_date"]}]'


def fill_notes(notes, date) -> str:
    """{YYYY} and {MM} in a schedule's notes, from the date the transaction
    is entered with. The schedule itself keeps them."""
    return (notes or '').replace('{YYYY}', date[:4]).replace('{MM}', date[5:7])


def _live(a, spec, what) -> dict:
    row = fetch(a.conn, a.schema, spec.get('id'))
    if row is None:
        raise PlanError(f'{what}: no recurring transaction with id {spec.get("id")}')
    a.check_expect_view(view(a.ref, a.conn, row), spec.get('expect'), what)
    return row


def _refuse_extras(a, sched_id, what):
    found = extras(a.conn, sched_id)
    if found:
        raise PlanError(f'{what}: this recurring transaction has {", ".join(found)}; use desktop MMEX for it')


def _resolve_repeat(spec, what, mode=repeat.MANUAL) -> repeat.Repeat:
    freq, count = spec.get('freq'), spec.get('count')
    mode = spec.get('mode', mode)
    if (isinstance(freq, bool) or isinstance(mode, bool) or freq not in repeat.FREQUENCIES
            or mode not in repeat.MODES):
        raise PlanError(f'{what}: unknown repeat frequency or mode')
    if count in (None, ''):
        count = -1
    if not isinstance(count, int) or isinstance(count, bool):
        raise PlanError(f'{what}: count must be a whole number')
    if count > repeat.MAX_COUNT:
        raise PlanError(f'{what}: count can be {repeat.MAX_COUNT} at most')
    if freq in repeat.HAS_X and count < 1:
        raise PlanError(f'{what}: this frequency needs a number of days or months')
    if freq not in repeat.HAS_X and freq != repeat.ONCE and count != -1 and count < 1:
        raise PlanError(f'{what}: the number of payments must be 1 or more, or left empty')
    return repeat.make(mode, freq, count)


def _columns(a, spec, what, mode=repeat.MANUAL) -> tuple:
    """(row columns, tag ids) from an add or update op's fields."""
    cols = a.resolve_fields(spec, what, create_payee=bool(spec.get('create_payee')))
    cols['STATUS'] = a.resolve_status(spec.get('status', ''), SCHEDULE_STATUSES, what)
    tag_ids = a.resolve_tags(spec.get('tags', []), what, create=bool(spec.get('create_tags')))
    cols.setdefault('NOTES', '')
    cols.setdefault('TRANSACTIONNUMBER', '')
    cols['REPEATS'], cols['NUMOCCURRENCES'] = repeat.encode(_resolve_repeat(spec, what, mode))
    cols['NEXTOCCURRENCEDATE'] = parse_date(spec.get('due_date') or spec.get('date'), what)
    return cols, tag_ids


def _write(a, sched_id, cols, tag_ids, before):
    """Insert or update the row and its tags, and journal it."""
    names = a.schema.cols(TABLE)
    # Columns MMEX no longer uses: empty on a new row, left alone on an old one.
    legacy = {c: before['row'][c] if before else None for c in a.schema.legacy(TABLE)}
    cols = dict(cols, BDID=sched_id, **legacy)
    if before is None:
        a.conn.execute(f'INSERT INTO {TABLE} ({", ".join(names)}) VALUES ({", ".join("?" * len(names))})',
                       [cols[c] for c in names])
    else:
        a.conn.execute(f'UPDATE {TABLE} SET {", ".join(c + " = ?" for c in names[1:])} WHERE BDID = ?',
                       [cols[c] for c in names[1:]] + [sched_id])
    if tag_ids is not None and tag_ids != sorted(t for _, t in _links(a.conn, sched_id)):
        a.conn.execute('DELETE FROM TAGLINK_V1 WHERE REFTYPE = ? AND REFID = ?', (REFTYPE, sched_id))
        for tag_id in tag_ids:
            link_id = a.ids.next(a.conn, 'TAGLINK_V1', 'TAGLINKID')
            a.conn.execute('INSERT INTO TAGLINK_V1 (TAGLINKID, REFTYPE, REFID, TAGID) VALUES (?, ?, ?, ?)',
                           (link_id, REFTYPE, sched_id, tag_id))
    a.journal.append({'op': 'schedule', 'id': sched_id, 'before': before, 'after': snapshot(a.conn, a.schema, sched_id)})


def _remove(a, sched_id):
    before = snapshot(a.conn, a.schema, sched_id)
    a.conn.execute('DELETE FROM TAGLINK_V1 WHERE REFTYPE = ? AND REFID = ?', (REFTYPE, sched_id))
    a.conn.execute(f'DELETE FROM {TABLE} WHERE BDID = ?', (sched_id,))
    a.journal.append({'op': 'schedule', 'id': sched_id, 'before': before, 'after': None})


def op_add(a, spec, what):
    cols, tag_ids = _columns(a, spec, what)
    sched_id = a.ids.next(a.conn, TABLE, 'BDID')
    cols.update({'FOLLOWUPID': -1, 'COLOR': -1})
    _write(a, sched_id, cols, tag_ids, before=None)
    v = view(a.ref, a.conn, fetch(a.conn, a.schema, sched_id))
    a.preview.append(f'+ recurring: {_describe(v)}  (id {sched_id})')
    a.events.append({'kind': 'schedule_add', 'schedule': v, 'label': label(v)})


def op_update(a, spec, what):
    row = _live(a, spec, what)
    _refuse_extras(a, row['BDID'], what)
    before = snapshot(a.conn, a.schema, row['BDID'])
    old = repeat.decode(row['REPEATS'], row['NUMOCCURRENCES'])
    if 'count' not in spec:
        spec = dict(spec, count=view(a.ref, a.conn, row)['count'])
    cols, tag_ids = _columns(a, spec, what, mode=old.mode)
    # MMEX keeps a time of day with the date; keep it.
    cols['TRANSDATE'] = cols['TRANSDATE'][:10] + ((row['TRANSDATE'] or '')[10:] or 'T00:00:00')
    cols.update({'FOLLOWUPID': row['FOLLOWUPID'], 'COLOR': row['COLOR']})
    _write(a, row['BDID'], cols, tag_ids, before)
    v = view(a.ref, a.conn, fetch(a.conn, a.schema, row['BDID']))
    a.preview.append(f'~ recurring: {_describe(v)}  (id {row["BDID"]})')
    a.events.append({'kind': 'schedule_update', 'schedule': v, 'label': label(v)})


def op_delete(a, spec, what):
    row = _live(a, spec, what)
    _refuse_extras(a, row['BDID'], what)
    v = view(a.ref, a.conn, row)
    _remove(a, row['BDID'])
    a.preview.append(f'- recurring: {_describe(v)}  (id {row["BDID"]})')
    a.events.append({'kind': 'schedule_delete', 'schedule': v, 'label': label(v)})


def _move_on(a, row, action, what):
    """To the next occurrence, or gone after the last one."""
    r = repeat.decode(row['REPEATS'], row['NUMOCCURRENCES'])
    v = view(a.ref, a.conn, row)
    if r.num == 1:
        _refuse_extras(a, row['BDID'], what)
        _remove(a, row['BDID'])
        next_due = None
    else:
        before = snapshot(a.conn, a.schema, row['BDID'])
        try:
            paid = repeat.next_date(r, datetime.date.fromisoformat(v['date'])).isoformat()
            next_due = repeat.next_date(r, datetime.date.fromisoformat(v['due_date'])).isoformat()
        except (ValueError, OverflowError):
            raise PlanError(f'{what}: the next date can\'t be worked out; check how often it repeats')
        cols = dict(row, TRANSDATE=paid + ((row['TRANSDATE'] or '')[10:] or 'T00:00:00'), NEXTOCCURRENCEDATE=next_due)
        cols['REPEATS'], cols['NUMOCCURRENCES'] = repeat.encode(repeat.advance(r))
        _write(a, row['BDID'], cols, None, before)
    a.preview.append(f'  recurring {label(v)} {action}: ' + (f'next due {next_due}' if next_due else 'that was the last one'))
    a.events.append({'kind': 'schedule_advance', 'action': action, 'schedule': v, 'label': label(v), 'next_due': next_due})


def op_enter(a, spec, what):
    row = _live(a, spec, what)
    _refuse_extras(a, row['BDID'], what)
    cols = a.resolve_fields(spec, what, create_payee=bool(spec.get('create_payee')))
    cols['STATUS'] = a.resolve_status(spec.get('status', ''), SCHEDULE_STATUSES, what)
    tag_ids = a.resolve_tags(spec.get('tags', []), what, create=bool(spec.get('create_tags')))
    cols['TRANSDATE'] = cols['TRANSDATE'][:10] + ((row['TRANSDATE'] or '')[10:] or 'T00:00:00')
    cols['NOTES'] = fill_notes(cols.get('NOTES'), cols['TRANSDATE'])
    a.insert_transaction(cols, tag_ids, spec, what, followup=row['FOLLOWUPID'], color=row['COLOR'])
    _move_on(a, row, 'entered', what)


def op_skip(a, spec, what):
    _move_on(a, _live(a, spec, what), 'skipped', what)


OPS = {'schedule_add': op_add, 'schedule_update': op_update, 'schedule_delete': op_delete,
       'schedule_enter': op_enter, 'schedule_skip': op_skip}


def restore(conn, schema, entry, force) -> tuple:
    """Undo one journalled schedule change. Returns (line, journal entry)."""
    sched_id, names = entry['id'], schema.cols(TABLE)
    current = snapshot(conn, schema, sched_id)
    if current != entry['after'] and not force:
        raise PlanError(f'recurring transaction {sched_id} has been changed since; not undoing.')
    target = entry['before']
    conn.execute('DELETE FROM TAGLINK_V1 WHERE REFTYPE = ? AND REFID = ?', (REFTYPE, sched_id))
    conn.execute(f'DELETE FROM {TABLE} WHERE BDID = ?', (sched_id,))
    if target:
        conn.execute(f'INSERT INTO {TABLE} ({", ".join(names)}) VALUES ({", ".join("?" * len(names))})',
                     [target['row'].get(c) for c in names])
        for link_id, tag_id in target['links']:
            if conn.execute('SELECT 1 FROM TAGLINK_V1 WHERE TAGLINKID = ?', (link_id,)).fetchone():
                link_id = Ids().next(conn, 'TAGLINK_V1', 'TAGLINKID')
            conn.execute('INSERT INTO TAGLINK_V1 (TAGLINKID, REFTYPE, REFID, TAGID) VALUES (?, ?, ?, ?)',
                         (link_id, REFTYPE, sched_id, tag_id))
    what = 'restored' if target else 'removed'
    return f'{what} recurring transaction {sched_id}', {'op': 'schedule', 'id': sched_id, 'before': current,
                                                        'after': snapshot(conn, schema, sched_id)}


def listing(conn, schema, ref, today) -> list:
    """Every schedule, soonest due first, with:
    - due_days: days until due (negative: overdue)
    - pay_days: days until the payment date
    - last: whether this is its last occurrence
    - extras: what stops the app entering it"""
    cols = schema.cols(TABLE)
    out = []
    for raw in conn.execute(f'SELECT {", ".join(cols)} FROM {TABLE}'):
        row = dict(zip(cols, raw))
        v = view(ref, conn, row)
        v['account_id'], v['to_account_id'] = row['ACCOUNTID'], row['TOACCOUNTID']
        v['due_days'] = (datetime.date.fromisoformat(v['due_date']) - today).days
        v['pay_days'] = (datetime.date.fromisoformat(v['date']) - today).days
        v['last'] = repeat.decode(row['REPEATS'], row['NUMOCCURRENCES']).num == 1
        v['extras'] = extras(conn, row['BDID'])
        out.append(v)
    return sorted(out, key=lambda v: (v['due_date'], v['id']))


def due_count(conn, today) -> int:
    """Schedules due today or overdue."""
    return conn.execute(f"SELECT COUNT(*) FROM {TABLE} WHERE substr(COALESCE(NULLIF(NEXTOCCURRENCEDATE, ''), TRANSDATE), "
                        '1, 10) <= ?', (today.isoformat(),)).fetchone()[0]

