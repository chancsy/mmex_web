"""Recurring transactions (MMEX's scheduled transactions): the list, add, edit
and delete, and Enter / Skip for the next occurrence.

Nothing is written on a schedule's date by itself. Enter adds the transaction
and moves the schedule on; Skip only moves it on. Both, like every write
here, show in History and can be undone there.
"""

import datetime
import json
import re

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from werkzeug.datastructures import MultiDict

from engine import repeat, schedules, views

from .auth import login_required
from .entry import (ADD_STATUSES, TYPES, FormError, _date, _engine_error, _flash_result, _picker_context,
                    _require_writable, _saved_message, build_fields, form_values, writer)
from .pages import db

bp = Blueprint('recurring', __name__, url_prefix='/recurring')
# What the app compares before changing a schedule, so a stale page (or a
# double tap on Skip) is refused.
EXPECT_FIELDS = ('date', 'due_date', 'type', 'account', 'amount', 'category', 'notes', 'status', 'number', 'tags',
                 'payee', 'to_account', 'to_amount', 'mode', 'freq', 'count')
_ISO = re.compile(r'\d{4}-\d{2}-\d{2}')
STALE = 'This recurring transaction has changed since the page was loaded. Check it and try again.'


def _listing(d) -> list:
    return schedules.listing(d.conn, d.schema, d.ref, datetime.date.today()) if d.schema else []


def _load(d, sched_id) -> dict:
    for s in _listing(d):
        if s['id'] == sched_id:
            return s
    abort(404, 'No such recurring transaction.')


def _expect(s) -> dict:
    return {k: s[k] for k in EXPECT_FIELDS if k in s}


def _read_expect() -> dict:
    try:
        expect = json.loads(request.form.get('orig', ''))
    except ValueError:
        expect = None
    if not isinstance(expect, dict) or not expect:
        abort(400, 'The form is missing the recurring transaction it was opened with. Reload the page.')
    return expect


def _values_of(s) -> dict:
    """A schedule as the form's starting values."""
    return {'type': s['type'], 'account_id': str(s['account_id']),
            'to_account_id': str(s['to_account_id'] if s['type'] == 'Transfer' else ''),
            'payee': s.get('payee', ''), 'create_payee': False, 'category': s['category'],
            'amount': f'{s["amount"]:.2f}', 'to_amount': f'{s["to_amount"]:.2f}' if s['type'] == 'Transfer' else '',
            'date': s['date'], 'due_date': s['due_date'], 'notes': s['notes'], 'number': s['number'],
            'status': s['status'], 'tags': list(s['tags']), 'new_tags': '', 'freq': s['freq'],
            'count': str(s['count']) if s['count'] > 0 and s['freq'] != repeat.ONCE else ''}


def _form_values() -> dict:
    values = form_values(request.form)
    values['due_date'] = request.form.get('due_date', '').strip()
    values['freq'] = request.form.get('freq', repeat.MONTHLY, type=int)
    values['count'] = request.form.get('count', '').strip()
    return values


def _refused(sched):
    """Back to the list, when this schedule has something only MMEX handles."""
    flash(f'This one has {", ".join(sched["extras"])}; use desktop MMEX for it.', 'error')
    return redirect(url_for('recurring.index'))


def _render(d, mode, values, sched=None, error=None, duplicates=None, late=False, status=200):
    ctx = _picker_context(d, values)
    statuses = list(ADD_STATUSES)
    statuses += [(s, label) for s, label in (('V', 'Void (V)'), ('D', 'Duplicate (D)')) if values['status'] == s]
    # "Save anyway" answers the warnings on this page only: after anything
    # else (an error, say) they're checked again.
    warned = late or bool(duplicates)
    confirmed = {'confirm_late': warned and (late or bool(request.form.get('confirm_late'))),
                 'confirm_duplicate': warned and (bool(duplicates) or bool(request.form.get('confirm_duplicate')))}
    return render_template('recurring_form.html', mode=mode, v=values, sched=sched, error=error,
                           duplicates=duplicates, late=late, confirmed=confirmed, statuses=statuses, types=TYPES,
                           notes_preview=(schedules.fill_notes(values['notes'], values['date'])
                                          if _ISO.fullmatch(values['date']) else values['notes']),
                           notes_auto=request.form.get('notes_auto', values['notes']),
                           frequencies=repeat.FREQUENCIES, has_x=repeat.HAS_X, modes=repeat.MODES,
                           orig=request.form.get('orig') or (json.dumps(_expect(sched)) if sched else ''),
                           banners=d.banners, **ctx), status


def _is_late(fields, due_date) -> bool:
    """A payment date after the due date: MMEX asks whether that's meant."""
    return fields['date'] > due_date and not request.form.get('confirm_late')


@bp.route('')
@login_required
def index():
    d = db()
    items = _listing(d)
    for s in items:
        s['currency'] = d.currencies.get(d.ref.accounts[s['account_id']]['currency'])
        s['orig'] = json.dumps(_expect(s))
    return render_template('recurring.html', items=items, frequencies=repeat.FREQUENCIES, has_x=repeat.HAS_X,
                           modes=repeat.MODES, banners=d.banners)


@bp.route('/new', methods=['GET', 'POST'])
@login_required
def new():
    d = db()
    _require_writable(d)
    if request.method == 'GET':
        values = form_values(MultiDict(), 'Withdrawal')
        today = datetime.date.today().isoformat()
        values.update({'date': today, 'due_date': today, 'freq': repeat.MONTHLY, 'count': ''})
        return _render(d, 'add', values)
    return _save(d, 'add', None)


@bp.route('/<int:sched_id>/edit', methods=['GET', 'POST'])
@login_required
def edit(sched_id):
    d = db()
    sched = _load(d, sched_id)
    _require_writable(d)
    if sched['extras']:
        return _refused(sched)
    if request.method == 'GET':
        return _render(d, 'edit', _values_of(sched), sched=sched)
    return _save(d, 'edit', sched)


def _save(d, mode, sched):
    """Add or edit a schedule from the form."""
    values = _form_values()
    try:
        fields = build_fields(d, request.form, request.form.get('type', ''))
        due_date = _date(request.form.get('due_date'))
        freq = values['freq']
        if freq not in repeat.FREQUENCIES:
            raise FormError('Repeats: pick how often')
        count = values['count']
        if count and not (count.isdecimal() and 0 < int(count) <= repeat.MAX_COUNT):
            raise FormError(f'Number: enter a whole number from 1 to {repeat.MAX_COUNT}')
        if freq in repeat.HAS_X and not count:
            raise FormError('Number: this frequency needs the number of days or months')
    except FormError as exc:
        return _render(d, mode, values, sched=sched, error=str(exc), status=422)
    if _is_late(fields, due_date):
        return _render(d, mode, values, sched=sched, late=True)
    create_tags = fields.pop('_create_tags')
    op = {**fields, 'due_date': due_date, 'freq': freq, 'count': int(count) if count else None,
          'create_tags': create_tags}
    if fields['type'] != 'Transfer':
        op['create_payee'] = bool(request.form.get('create_payee'))
    if mode == 'add':
        op['op'] = 'schedule_add'
    else:
        op.update({'op': 'schedule_update', 'id': sched['id'], 'expect': _read_expect()})

    result, write_id = writer().write({'ops': [op]}, action='add' if mode == 'add' else 'edit')
    if not result.ok:
        return _render(d, mode, values, sched=sched, error=STALE if result.stale else _engine_error(result.error),
                       status=409 if result.stale else 422)
    _flash_result(result)
    _saved_message(write_id, 'Recurring transaction added.' if mode == 'add' else 'Recurring transaction saved.')
    return redirect(url_for('recurring.index'))


@bp.route('/<int:sched_id>/enter', methods=['GET', 'POST'])
@login_required
def enter(sched_id):
    """The next occurrence as a transaction, to check and change before it's
    added. Changes apply to this one only."""
    d = db()
    sched = _load(d, sched_id)
    _require_writable(d)
    if sched['extras']:
        return _refused(sched)
    if request.method == 'GET':
        values = _values_of(sched)
        values['notes'] = schedules.fill_notes(values['notes'], values['date'])
        return _render(d, 'enter', values, sched=sched)

    values = _form_values()
    try:
        fields = build_fields(d, request.form, request.form.get('type', ''))
    except FormError as exc:
        return _render(d, 'enter', values, sched=sched, error=str(exc), status=422)
    late = _is_late(fields, sched['due_date'])
    duplicates = []
    if not request.form.get('confirm_duplicate'):
        account_id = d.ref.account(fields['account'], 'a', allow_closed=True)['id']
        duplicates = views.near_duplicates(d.conn, d.ref, account_id, fields['amount'], fields['date'])
    if late or duplicates:
        return _render(d, 'enter', values, sched=sched, late=late, duplicates=duplicates)
    create_tags = fields.pop('_create_tags')
    op = {**fields, 'op': 'schedule_enter', 'id': sched_id, 'expect': _read_expect(), 'create_tags': create_tags}
    if fields['type'] != 'Transfer':
        op['create_payee'] = bool(request.form.get('create_payee'))
    if request.form.get('confirm_duplicate'):
        op['allow_duplicate'] = True

    result, write_id = writer().write({'ops': [op]}, action='add')
    if not result.ok:
        return _render(d, 'enter', values, sched=sched, error=STALE if result.stale else _engine_error(result.error),
                       status=409 if result.stale else 422)
    _flash_result(result)
    _saved_message(write_id, f'Entered {fields["date"]} {fields.get("payee") or "→ " + fields["to_account"]} '
                             f'{fields["amount"]:.2f}.{_next_due(result)}')
    return redirect(url_for('recurring.index'))


def _next_due(result) -> str:
    for e in result.events:
        if e['kind'] == 'schedule_advance':
            return f' Next due {e["next_due"]}.' if e['next_due'] else ' That was the last one.'
    return ''


@bp.post('/<int:sched_id>/skip')
@login_required
def skip(sched_id):
    d = db()
    _require_writable(d)
    op = {'op': 'schedule_skip', 'id': sched_id, 'expect': _read_expect()}
    result, write_id = writer().write({'ops': [op]}, action='edit')
    if not result.ok:
        flash(STALE if result.stale else _engine_error(result.error), 'error')
    else:
        _flash_result(result)
        _saved_message(write_id, f'Skipped.{_next_due(result)}')
    return redirect(url_for('recurring.index'))


@bp.route('/<int:sched_id>/delete', methods=['GET', 'POST'])
@login_required
def delete(sched_id):
    d = db()
    sched = _load(d, sched_id)
    _require_writable(d)
    if sched['extras']:
        return _refused(sched)
    if request.method == 'GET':
        return render_template('recurring_delete.html', s=sched, orig=json.dumps(_expect(sched)),
                               currency=d.currencies.get(d.ref.accounts[sched['account_id']]['currency']),
                               banners=d.banners)
    op = {'op': 'schedule_delete', 'id': sched_id, 'expect': _read_expect()}
    result, write_id = writer().write({'ops': [op]}, action='delete')
    if not result.ok:
        flash(STALE if result.stale else _engine_error(result.error), 'error')
        return redirect(url_for('recurring.delete', sched_id=sched_id))
    _flash_result(result)
    _saved_message(write_id, 'Recurring transaction deleted.')
    return redirect(url_for('recurring.index'))
