"""Search across every account. Read-only.

Amounts add up in the base currency at the rate on each row's date. Transfers
are counted apart from money in and out, as MMEX's transaction report shows
its totals with and without them. Void rows are listed but never counted.
"""

import re

from .core import CATEG_DELIM, TRANS
from .reports import NO_CATEGORY, Rates, flows
from .views import NOT_DELETED, STATUS_FILTERS, _row_view, _tags_for

TYPES = ('Withdrawal', 'Deposit', 'Transfer')
_AMOUNT = re.compile(r'\d+(\.\d+)?|\.\d+', re.ASCII)


def _in_category(path, category, exact) -> bool:
    return path == category or (not exact and path.startswith(category + CATEG_DELIM))


# The field filters match as MMEX desktop's transaction filter does, except
# that the payee takes the same wildcards as the notes.

def _payee_ids(ref, wanted) -> set:
    """The payee of that name, else every payee matching it as the notes
    filter would."""
    names = {i: p['name'].strip() for i, p in ref.payees.items()}
    named = {i for i, name in names.items() if name.casefold() == wanted.casefold()}
    if named:
        return named
    matches = _matcher(wanted)
    return {i for i, name in names.items() if matches(name)}


def _matcher(wanted):
    """A test for whole strings, in which * and ? are wildcards. (MMEX's
    "regex:" isn't offered: a bad expression could stall the whole app.)"""
    flags = re.IGNORECASE | re.DOTALL
    # The pieces between the stars are found one after another, never going
    # back, so that many stars can't make a slow search.
    pieces = wanted.split('*')
    found = [re.compile(''.join('.' if c == '?' else re.escape(c) for c in p), flags) for p in pieces]
    if len(pieces) == 1:
        return lambda text: found[0].fullmatch(text) is not None

    def matches(text):
        start = found[0].match(text)
        if not start:
            return False
        at = start.end()
        for piece, expression in zip(pieces[1:-1], found[1:-1]):
            if piece:
                hit = expression.search(text, at)
                if not hit:
                    return False
                at = hit.end()
        last = len(text) - len(pieces[-1])
        return last >= at and found[-1].fullmatch(text, last) is not None
    return matches


def _tags_match(wanted, have) -> bool:
    """Every tag listed; "|" before one makes it an alternative. Read from
    left to right, like MMEX."""
    have = {t.casefold() for t in have}
    if not have:
        return False
    words = [w.casefold() for w in wanted.split()]
    match, join = True, '&'
    for word in words:
        if word in ('&', '|'):
            join = word
            continue
        here = word in have or word.lstrip('#') in have  # a tag's name may itself start with #
        match = match or here if join == '|' else match and here
        join = '&'
    return match


def _splits(conn, ref) -> dict:
    """{transaction id: [(category id, amount, notes, tag names), ...]}"""
    tags = {}
    for ref_id, tag_id in conn.execute("SELECT REFID, TAGID FROM TAGLINK_V1 WHERE REFTYPE = 'TransactionSplit'"):
        if tag_id in ref.tags:
            tags.setdefault(ref_id, []).append(ref.tags[tag_id]['name'])
    out = {}
    for split_id, tid, cat, amount, notes in conn.execute(
            'SELECT SPLITTRANSID, TRANSID, CATEGID, SPLITTRANSAMOUNT, NOTES FROM SPLITTRANSACTIONS_V1'):
        out.setdefault(tid, []).append((cat, amount or 0, notes or '', tags.get(split_id, [])))
    return out


def search(conn, ref, text=None, date_from=None, date_to=None, account_id=None, kind=None, status='all',
           category=None, exact=False, ids=None, payee=None, notes=None, tag=None,
           amount_min=None, amount_max=None) -> list:
    """Matching rows, newest first, each seen from its own account (from
    account_id when that's given). Deleted rows never match.

    text: every word must appear in the payee or other account, the account,
    category, notes, number or a #tag, or equal the amount. category: a path,
    with its subcategories unless exact. ids: only these transactions.
    payee, notes, tag and the amount range work as in MMEX: see above; the
    amounts are inclusive, in the account's currency, and a split matches on
    its total or any line."""
    where, args = [NOT_DELETED], []
    if account_id is not None:
        where.append("(ACCOUNTID = ? OR (TRANSCODE = 'Transfer' AND TOACCOUNTID = ?))")
        args += [account_id, account_id]
    if kind:
        where.append('TRANSCODE = ?')
        args.append(kind)
    if date_from:
        where.append('substr(TRANSDATE, 1, 10) >= ?')
        args.append(date_from)
    if date_to:
        where.append('substr(TRANSDATE, 1, 10) <= ?')
        args.append(date_to)
    rows = conn.execute(
        'SELECT TRANSID, ACCOUNTID, TOACCOUNTID, PAYEEID, TRANSCODE, TRANSAMOUNT, TOTRANSAMOUNT, STATUS, '
        f'TRANSACTIONNUMBER, NOTES, CATEGID, TRANSDATE FROM {TRANS} WHERE {" AND ".join(where)} '
        'ORDER BY TRANSDATE DESC, TRANSID DESC', args).fetchall()
    if ids is not None:
        rows = [r for r in rows if r[0] in ids]
    if payee:  # transfers have no payee
        payees = _payee_ids(ref, payee)
        rows = [r for r in rows if r[4] != 'Transfer' and r[3] in payees]
    notes_match = _matcher(notes) if notes else None

    def in_range(amount):
        return ((amount_min is None or amount >= amount_min - 1e-9)
                and (amount_max is None or amount <= amount_max + 1e-9))

    splits, tags = _splits(conn, ref), _tags_for(conn, ref, (r[0] for r in rows))
    keep = STATUS_FILTERS[status]
    words = (text or '').lower().split()
    out = []
    for r in rows:
        acct = account_id if account_id is not None else r[1]
        v = _row_view(ref, acct, r)
        if keep and not keep(v['status']):
            continue
        parts = splits.get(v['id'], [])
        own_tags = tags.get(v['id'], [])

        def fits(amount, texts, names):
            return (in_range(amount) and (not notes_match or any(map(notes_match, texts)))
                    and (not tag or _tags_match(tag, names)))

        paths = [ref.category_path(c) or NO_CATEGORY for c, _, _, _ in parts] or [v['category'] or NO_CATEGORY]
        amounts_of = [a for _, a, _, _ in parts] or [r[5] or 0]
        whole = not category and fits(r[5] or 0, [v['notes']], own_tags)
        if not whole:
            if parts:
                # As in MMEX's transaction report, one line has to meet every
                # filter, with the transaction's own notes and tags counting
                # for it; only such lines go into the totals.
                lines = [(p, a, [v['notes'], n], [*own_tags, *ts]) for p, (_, a, n, ts) in zip(paths, parts)]
            else:
                lines = [(paths[0], amounts_of[0], [v['notes']], own_tags)]
            hits = [a for p, a, texts, names in lines
                    if (not category or _in_category(p.strip().lower(), category.strip().lower(), exact))
                    and fits(a, texts, names)]
            if not hits:
                continue
            if parts:
                v['counted'] = v['raw'] * sum(hits) / r[5] if r[5] else 0
        v['split'] = bool(parts)
        v.update({'account': ref.account_name(acct), 'account_id': acct, 'tags': own_tags})
        if parts:
            v['category'] = 'Split: ' + ', '.join(paths)
        if words:
            haystack = ' '.join([v['other'], v['account'], *paths, v['notes'], v['number'], *('#' + t for t in own_tags),
                                 *(n for _, _, n, _ in parts), *('#' + t for *_, ts in parts for t in ts)]).lower()
            # A transfer's sent and received amounts, which differ between currencies.
            received = [r[6] or 0] if r[4] == 'Transfer' else []
            amounts = [abs(v['raw']), r[5] or 0, *received, *amounts_of]

            def found(word):
                if word in haystack:
                    return True
                number = word.replace(',', '')
                return bool(_AMOUNT.fullmatch(number)) and any(abs(a - float(number)) < 0.005 for a in amounts)

            if not all(found(w) for w in words):
                continue
        out.append(v)
    return out


def totals(conn, rows) -> dict:
    """Money in and out of the rows, and what their transfers add, in the
    base currency: {'in', 'out', 'net', 'transfers', 'transfer_count'}."""
    rates = Rates(conn)
    money_in = money_out = moved = 0.0
    count = 0
    for v in rows:
        if v['void']:
            continue
        value = v.get('counted', v['raw']) * rates.on(rates.account_currency.get(v['account_id']), v['date'])
        if v['type'] == 'Transfer':
            moved += value
            count += 1
        elif value >= 0:
            money_in += value
        else:
            money_out -= value
    return {'in': money_in, 'out': money_out, 'net': money_in - money_out, 'transfers': moved, 'transfer_count': count}


def report_entries(conn, ref, date_from, date_to, category, exact=False, ignored=()) -> tuple:
    """The rows behind a figure in the By category report, and their totals
    counted the report's way (a split row counts only its parts in the
    category), so the net is the figure."""
    lines = [x for x in flows(conn, ref, date_from, date_to, ignored=ignored)
             if _in_category(x['path'], category, exact)]
    rows = search(conn, ref, ids={x['id'] for x in lines})
    money_in = sum(x['amount'] for x in lines if x['amount'] >= 0)
    money_out = -sum(x['amount'] for x in lines if x['amount'] < 0)
    return rows, {'in': money_in, 'out': money_out, 'net': money_in - money_out, 'transfers': 0.0, 'transfer_count': 0}
