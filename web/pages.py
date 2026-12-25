"""Pages that only read: accounts, one account's register, recent changes.
The pages that write are in entry.py."""

import datetime
import os
import re
import sqlite3

from flask import Blueprint, abort, current_app, g, render_template, request

from engine import core, dbfile, reports, schedules, search as finder, views
from engine.schema import SchemaError, check

from .auth import login_required
from .store import report_config

bp = Blueprint('pages', __name__)
PAGE_SIZE = 100


class ReadDb:
    """A read-only connection for one request, plus anything the page should
    warn about (unsupported schema, sync conflict, MMEX in use)."""

    def __init__(self, path):
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        self.conn = sqlite3.connect(f'file:{os.path.abspath(path)}?mode=ro', uri=True,
                                    timeout=dbfile.BUSY_TIMEOUT_MS / 1000)
        self.banners = []
        try:
            self.schema = check(self.conn)
        except SchemaError as exc:
            # Reading may still work; writing never will. Say so on every page.
            self.schema = None
            self.banners.append(('error', f'This database can\'t be written by mmex_web: {exc}.'))
        found = dbfile.guard_warnings(path)
        if found['conflict']:
            self.banners.append(('warn', f'Syncthing conflict copy next to the database: {", ".join(found["conflict"])}.'))
        if found['in_use']:
            self.banners.append(('warn', 'MMEX has this database open somewhere (ISUSED is set).'))
        self.ref = core.Ref(self.conn)
        self.currencies = views.currencies(self.conn)

    def close(self):
        self.conn.close()


def db() -> ReadDb:
    if 'mmex_db' not in g:
        d = ReadDb(current_app.config['MMEX_SETTINGS'].db_path)
        # Why the app can't write right now (None when it can).
        d.write_block = ('This database can\'t be written by mmex_web.' if d.schema is None
                         else current_app.config['MMEX_WRITER'].unavailable())
        if d.write_block and d.schema is not None:
            d.banners.append(('info', d.write_block))
        g.mmex_db = d
    return g.mmex_db


def recurring_due() -> int:
    """Recurring transactions due today or overdue, for the menu's badge.
    0 when the database can't be read: the page itself says why."""
    try:
        return schedules.due_count(db().conn, datetime.date.today())
    except (OSError, sqlite3.Error):
        return 0


def can_write() -> bool:
    d = g.get('mmex_db')
    return d is not None and not d.write_block


@bp.teardown_app_request
def _close_db(exc):
    conn = g.pop('mmex_db', None)
    if conn is not None:
        conn.close()


def _date_arg(name):
    value = request.args.get(name, '').strip()
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value).isoformat()
    except ValueError:
        abort(400, f'{name} must be a date (YYYY-MM-DD)')


# MMEX's home page order and names for account types; others follow, A-Z.
TYPE_ORDER = ['Checking', 'Credit Card', 'Cash', 'Loan', 'Term', 'Investment', 'Shares', 'Asset']
TYPE_LABELS = {'Checking': 'Bank Accounts', 'Credit Card': 'Credit Card Accounts', 'Cash': 'Cash Accounts',
               'Loan': 'Loan Accounts', 'Term': 'Term Accounts', 'Investment': 'Investment Accounts',
               'Shares': 'Share Accounts', 'Asset': 'Asset Accounts'}


def account_groups(rows, prefs) -> tuple:
    """(groups, grand total) for the accounts page.

    Each group: type, label, shown (accounts), others (accounts the user
    hid; listed under "Others"), and totals in the base currency. Totals
    count open accounts only, hidden ones included (hiding only tidies the
    page), as MMEX's home page leaves closed accounts out."""
    hidden = set(prefs['hidden_accounts'])
    favourites_first = prefs['favourites_first']
    groups = {}
    grand = {'balance': 0.0, 'reconciled': 0.0}
    for a in rows:
        t = a['type'] or 'Other'
        g = groups.setdefault(t, {'type': t, 'label': TYPE_LABELS.get(t, t), 'shown': [], 'others': [],
                                  'balance': 0.0, 'reconciled': 0.0, 'others_balance': 0.0})
        is_hidden = a['id'] in hidden
        (g['others'] if is_hidden else g['shown']).append(a)
        if a['status'] == 'Open':
            g['balance'] += a['base_balance']
            g['reconciled'] += a['base_reconciled']
            grand['balance'] += a['base_balance']
            grand['reconciled'] += a['base_reconciled']
            if is_hidden:
                g['others_balance'] += a['base_balance']

    def order(a):
        return (favourites_first and not a['favorite'], a['name'].lower())

    for g in groups.values():
        g['shown'].sort(key=order)
        g['others'].sort(key=order)
    ordered = sorted(groups.values(), key=lambda g: (TYPE_ORDER.index(g['type']) if g['type'] in TYPE_ORDER
                                                     else len(TYPE_ORDER), g['label'].lower()))
    return ordered, grand


@bp.route('/')
@login_required
def accounts():
    include_closed = request.args.get('closed') == '1'
    # "Show all in <base>": each balance converted at the rate the totals use
    # (MMEX's: the history rate nearest today, i.e. the latest month-end).
    in_base = request.args.get('base') == '1'
    d = db()
    prefs = current_app.config['MMEX_STORE'].prefs()
    until = datetime.date.today().isoformat() if prefs['accounts_ignore_future'] else None
    rows = views.accounts(d.conn, d.ref, include_closed=include_closed, until=until)
    groups, grand = account_groups(rows, prefs)
    base = d.currencies.get(views.base_currency(d.conn))
    return render_template('accounts.html', groups=groups, grand=grand, base=base, include_closed=include_closed,
                           in_base=in_base and base is not None, currencies=d.currencies, banners=d.banners,
                           assets=assets_total(d.conn))


def assets_total(conn, today=None) -> float:
    """Every asset in MMEX's Assets list at its value today, in the base
    currency, as MMEX's home page adds them up (whether or not an account
    holds them)."""
    day = today or datetime.date.today().isoformat()
    rates = reports.Rates(conn)
    return sum(reports.asset_value(x, day, rates) for x in reports.assets(conn).values())


@bp.route('/account/<int:account_id>')
@login_required
def register(account_id):
    d = db()
    if account_id not in d.ref.accounts:
        abort(404)
    status = request.args.get('status', 'all')
    if status not in views.STATUS_FILTERS:
        abort(400, 'unknown status filter')
    try:
        page = max(1, int(request.args.get('page', '1')))
    except ValueError:
        abort(400, 'page must be a number')
    date_from, date_to = _date_arg('from'), _date_arg('to')
    text = request.args.get('q', '').strip()[:100]
    reg = views.register(d.conn, d.ref, account_id, status=status, date_from=date_from, date_to=date_to,
                         text=text or None, limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE)
    pages = max(1, -(-reg['total'] // PAGE_SIZE))
    account = d.ref.accounts[account_id]
    favorite = (d.conn.execute('SELECT FAVORITEACCT FROM ACCOUNTLIST_V1 WHERE ACCOUNTID = ?',
                               (account_id,)).fetchone()[0] or '').upper() == 'TRUE'
    return render_template('register.html', favorite=favorite, account=account, reg=reg, page=page, pages=pages,
                           currency=d.currencies.get(account['currency']), banners=d.banners,
                           filters={'status': status, 'from': date_from or '', 'to': date_to or '', 'q': text},
                           status_filters=list(views.STATUS_FILTERS))


def _text_arg(name) -> str:
    """A search field's text. Too long is refused, not cut: these match whole texts."""
    text = request.args.get(name, '').strip()
    if len(text) > 1000:
        abort(400, f'{name} is too long to search for')
    return text


def _amount_arg(name) -> str:
    """An amount from the address, without thousands commas; '' when not given."""
    text = request.args.get(name, '').strip().replace(',', '')
    if text and not re.fullmatch(r'\d{1,15}(\.\d*)?|\.\d+', text, re.ASCII):
        abort(400, f'{name} must be an amount')
    return text


@bp.route('/search')
@login_required
def search():
    d = db()
    args = request.args
    f = {'q': args.get('q', '').strip()[:100], 'from': _date_arg('from') or '', 'to': _date_arg('to') or '',
         'account': args.get('account', type=int), 'type': args.get('type', ''),
         'status': args.get('status', 'all'), 'cat': args.get('cat', ''),
         'payee': _text_arg('payee'), 'notes': _text_arg('notes'), 'tag': _text_arg('tag'),
         'min': _amount_arg('min'), 'max': _amount_arg('max')}
    if f['status'] not in views.STATUS_FILTERS:
        abort(400, 'unknown status filter')
    if f['type'] and f['type'] not in finder.TYPES:
        abort(400, 'unknown type')
    if f['account'] is not None and f['account'] not in d.ref.accounts:
        abort(404)
    try:
        page = max(1, int(args.get('page', '1')))
    except ValueError:
        abort(400, 'page must be a number')
    # Opened from a figure in the By category report: its rules, not the form's.
    report = args.get('report') == '1'
    if not report:  # a report's link carries the category's own path, as it is
        f['cat'] = f['cat'].strip()[:200]
    exact = args.get('exact') == '1'
    if report and not (f['cat'] and f['from'] and f['to']):
        abort(400, 'a report search needs cat, from and to')
    f['more'] = bool(f['from'] or f['to'] or f['account'] or f['type'] or f['cat'] or f['status'] != 'all'
                     or f['payee'] or f['notes'] or f['tag'] or f['min'] or f['max'])
    asked = bool(f['q'] or f['more'])

    rows, totals = [], None
    if report:
        types = {r[0]: r[1] for r in d.conn.execute('SELECT ACCOUNTID, ACCOUNTTYPE FROM ACCOUNTLIST_V1')}
        cfg = report_config(current_app.config['MMEX_STORE'].prefs(), types)
        rows, totals = finder.report_entries(d.conn, d.ref, f['from'], f['to'], f['cat'], exact=exact,
                                             ignored=cfg['ignored'])
    elif asked:
        rows = finder.search(d.conn, d.ref, text=f['q'], date_from=f['from'] or None, date_to=f['to'] or None,
                             account_id=f['account'], kind=f['type'] or None, status=f['status'],
                             category=f['cat'] or None, payee=f['payee'], notes=f['notes'], tag=f['tag'],
                             amount_min=float(f['min']) if f['min'] else None,
                             amount_max=float(f['max']) if f['max'] else None)
        totals = finder.totals(d.conn, rows)
    total = len(rows)
    pages = max(1, -(-total // PAGE_SIZE))
    rows = rows[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
    split_shown = any('counted' in v or (report and v['split']) for v in rows)
    for v in rows:
        v['currency'] = d.currencies.get(d.ref.accounts.get(v['account_id'], {}).get('currency'))
    # The pager keeps the filters, and nothing else from the address.
    link = {k: args[k] for k in ('q', 'from', 'to', 'account', 'type', 'status', 'cat', 'exact', 'report',
                                 'payee', 'notes', 'tag', 'min', 'max') if k in args}
    paths = sorted((d.ref.category_path(c) for c in d.ref.categories), key=str.lower)
    return render_template(
        'search.html', f=f, asked=asked, report=report, exact=exact, rows=rows, totals=totals, total=total,
        page=page, pages=pages, args=link, split_shown=split_shown, banners=d.banners, categories=paths,
        subcategories=any(p.startswith(f['cat'] + core.CATEG_DELIM) for p in paths),
        accounts=sorted(d.ref.accounts.values(), key=lambda a: a['name'].lower()),
        types=finder.TYPES, status_filters=list(views.STATUS_FILTERS),
        payees=sorted((p['name'] for p in d.ref.payees.values()), key=str.lower),
        tags=sorted((t['name'] for t in d.ref.tags.values()), key=str.lower),
        base=d.currencies.get(views.base_currency(d.conn)))


@bp.route('/recent')
@login_required
def recent():
    by = request.args.get('by', 'added')
    if by not in ('added', 'edited', 'deleted'):
        abort(400, 'by must be added, edited or deleted')
    d = db()
    rows = views.recent(d.conn, d.ref, by=by, limit=100)
    sources = current_app.config['MMEX_STORE'].last_source(v['id'] for v in rows)
    for v in rows:
        v['currency'] = d.currencies.get(d.ref.accounts[v['account_id']]['currency'])
        v['source'] = sources.get(v['id'])
    return render_template('recent.html', rows=rows, by=by, banners=d.banners)
