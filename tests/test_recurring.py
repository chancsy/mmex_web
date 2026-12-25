"""Recurring (scheduled) transactions: the repeat rules, the engine's ops and
the pages.

    python -m unittest tests.test_recurring -v
"""

import datetime
import html
import os
import re
import shutil
import sqlite3
import tempfile
import unittest

from engine import BackupPolicy, apply, preview, repeat, schedules, undo
from tests import fixtures as fx
from tests.fixtures import ACCOUNT_IDS, BANK, CASH_EUR, CASH_USD
from tests.test_entry import EntryTestsBase
from web import secrets_file

D = datetime.date
BANK_ID, CASH_EUR_ID = ACCOUNT_IDS[BANK], ACCOUNT_IDS[CASH_EUR]


def rent(**changes) -> dict:
    op = {'op': 'schedule_add', 'type': 'Withdrawal', 'date': '2026-01-31', 'due_date': '2026-01-31', 'account': BANK,
          'amount': 500, 'payee': 'Diner', 'category': 'Food:Takeaway', 'notes': 'rent', 'freq': repeat.MONTHLY}
    op.update(changes)
    return op


class RepeatTests(unittest.TestCase):
    def step(self, freq, day, num=-1):
        return repeat.next_date(repeat.make(0, freq, num), D.fromisoformat(day)).isoformat()

    def test_fixed_steps(self):
        for freq, want in ((repeat.DAILY, '2026-03-11'), (repeat.WEEKLY, '2026-03-17'), (repeat.FORTNIGHTLY, '2026-03-24'),
                           (repeat.FOUR_WEEKS, '2026-04-07'), (repeat.MONTHLY, '2026-04-10'), (repeat.TWO_MONTHS, '2026-05-10'),
                           (repeat.QUARTERLY, '2026-06-10'), (repeat.FOUR_MONTHS, '2026-07-10'),
                           (repeat.HALF_YEARLY, '2026-09-10'), (repeat.YEARLY, '2027-03-10')):
            self.assertEqual(self.step(freq, '2026-03-10'), want, repeat.FREQUENCIES[freq])

    def test_month_ends(self):
        self.assertEqual(self.step(repeat.MONTHLY, '2026-01-31'), '2026-02-28')
        self.assertEqual(self.step(repeat.MONTHLY, '2026-02-28'), '2026-03-28')
        self.assertEqual(self.step(repeat.YEARLY, '2028-02-29'), '2029-02-28')
        self.assertEqual(self.step(repeat.MONTH_LAST_DAY, '2026-02-28'), '2026-03-31')
        # 31 May 2026 is a Sunday: the Friday before.
        self.assertEqual(self.step(repeat.MONTH_LAST_BUSINESS_DAY, '2026-04-30'), '2026-05-29')

    def test_x_frequencies(self):
        self.assertEqual(self.step(repeat.EVERY_X_DAYS, '2026-03-10', 10), '2026-03-20')
        self.assertEqual(self.step(repeat.EVERY_X_MONTHS, '2026-03-10', 5), '2026-08-10')
        r = repeat.make(0, repeat.IN_X_DAYS, 3)
        self.assertEqual((r.num, r.x), (2, 3))
        self.assertEqual(repeat.advance(r), repeat.Repeat(0, repeat.ONCE, 1, -1))

    def test_stored_form(self):
        for repeats, num in ((3, -1), (203, 4), (111, 30), (14, 2)):
            self.assertEqual(repeat.encode(repeat.decode(repeats, num)), (repeats, num))
        self.assertEqual(repeat.decode(0, -1), repeat.Repeat(0, repeat.ONCE, 1, -1))
        self.assertEqual(repeat.decode(3, 0), repeat.Repeat())  # nonsense reads as a one-off
        self.assertEqual(repeat.advance(repeat.decode(3, 3)).num, 2)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='mmex_web_sched_')
        self.db = fx.build_db(os.path.join(self.tmp, 'money.mmb'), legacy=True)
        self.backups = BackupPolicy(os.path.join(self.tmp, 'bak'))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def run_op(self, op, ok=True):
        result = apply(self.db, {'ops': [op]}, self.backups)
        self.assertEqual(result.ok, ok, result.error)
        return result

    def scheds(self):
        return fx.q(self.db, 'SELECT BDID, TRANSDATE, NEXTOCCURRENCEDATE, REPEATS, NUMOCCURRENCES, TRANSAMOUNT '
                             'FROM BILLSDEPOSITS_V1 ORDER BY BDID')

    def rows(self):
        return fx.q(self.db, 'SELECT TRANSDATE, TRANSAMOUNT, NOTES, STATUS, PAYEEID, TOACCOUNTID FROM CHECKINGACCOUNT_V1 '
                             "WHERE NOTES <> 'seed' ORDER BY TRANSID")

    def add(self, **changes):
        self.run_op(rent(**changes))
        return self.scheds()[-1][0]

    def enter(self, sched_id, **changes):
        op = rent(op='schedule_enter', id=sched_id, **changes)
        for key in ('due_date', 'freq'):
            op.pop(key)
        return op

    def test_add(self):
        self.add(count=3, mode=2, tags=['trip'])
        (bdid, date, due, repeats, num, amount), = self.scheds()
        self.assertEqual((date, due, repeats, num, amount), ('2026-01-31T00:00:00', '2026-01-31', 203, 3, 500))
        self.assertEqual(fx.q(self.db, "SELECT REFID, TAGID FROM TAGLINK_V1 WHERE REFTYPE = 'RecurringTransaction'"),
                         [(bdid, fx.TRIP)])
        self.assertEqual(self.rows(), [])

    def test_bad_fields_are_refused(self):
        for changes in ({'freq': 99}, {'count': 0}, {'freq': repeat.EVERY_X_DAYS}, {'payee': 'Nobody'},
                        {'category': 'Nope'}, {'amount': -1}):
            self.run_op(rent(**changes), ok=False)
        self.assertEqual(self.scheds(), [])

    def test_enter_adds_and_moves_on(self):
        sched_id = self.add()
        result = self.run_op(self.enter(sched_id, date='2026-01-31', notes='January', status='R'))
        self.assertEqual(self.rows(), [('2026-01-31T00:00:00', 500, 'January', 'R', fx.DINER, -1)])
        self.assertEqual(self.scheds()[0][1:4], ('2026-02-28T00:00:00', '2026-02-28', 3))
        self.assertAlmostEqual(result.balances[0]['before'] - result.balances[0]['after'], 500)
        # The changes were for that one only.
        self.assertEqual(fx.q(self.db, 'SELECT NOTES FROM BILLSDEPOSITS_V1'), [('rent',)])

    def test_skip_moves_on_only(self):
        sched_id = self.add(count=2)
        self.run_op({'op': 'schedule_skip', 'id': sched_id})
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.scheds()[0][2:5], ('2026-02-28', 3, 1))

    def test_last_occurrence_removes_it(self):
        sched_id = self.add(freq=repeat.ONCE)
        self.run_op(self.enter(sched_id))
        self.assertEqual(self.scheds(), [])
        self.assertEqual(len(self.rows()), 1)

    def test_in_x_runs_twice(self):
        sched_id = self.add(freq=repeat.IN_X_DAYS, count=10)
        self.run_op(self.enter(sched_id))
        self.assertEqual(self.scheds()[0][2:5], ('2026-02-10', 0, 1))
        self.run_op(self.enter(sched_id, date='2026-02-10'))
        self.assertEqual(self.scheds(), [])

    def test_transfer(self):
        self.run_op({'op': 'schedule_add', 'type': 'Transfer', 'date': '2026-03-01', 'account': BANK,
                     'to_account': CASH_EUR, 'amount': 40, 'freq': repeat.WEEKLY})
        sched_id = self.scheds()[0][0]
        self.run_op({'op': 'schedule_enter', 'id': sched_id, 'type': 'Transfer', 'date': '2026-03-01', 'account': BANK,
                     'to_account': CASH_EUR, 'amount': 40})
        self.assertEqual(self.rows()[0][4:], (-1, CASH_EUR_ID))
        self.assertEqual(self.scheds()[0][2], '2026-03-08')

    def test_update_delete_and_stale(self):
        sched_id = self.add(mode=1)
        self.run_op(rent(op='schedule_update', id=sched_id, amount=550, expect={'amount': 500}, tags=['reno']))
        self.assertEqual(self.scheds()[0][3:], (103, -1, 550))  # MMEX's mode is kept
        self.run_op(rent(op='schedule_update', id=sched_id, expect={'amount': 500}), ok=False)
        self.run_op({'op': 'schedule_skip', 'id': sched_id, 'expect': {'due_date': '2000-01-01'}}, ok=False)
        self.run_op({'op': 'schedule_delete', 'id': sched_id, 'expect': {'amount': 550}})
        self.assertEqual(self.scheds(), [])
        self.assertEqual(fx.q(self.db, "SELECT * FROM TAGLINK_V1 WHERE REFTYPE = 'RecurringTransaction'"), [])

    def test_splits_attachments_and_custom_fields_are_left_to_mmex(self):
        sched_id = self.add()
        for sql, args in (('INSERT INTO BUDGETSPLITTRANSACTIONS_V1 (SPLITTRANSID, TRANSID) VALUES (1, ?)', (sched_id,)),
                          ("INSERT INTO ATTACHMENT_V1 (ATTACHMENTID, REFTYPE, REFID, FILENAME) VALUES (1, 'RecurringTransaction', ?, 'a.pdf')",
                           (sched_id,)),
                          ('INSERT INTO CUSTOMFIELDDATA_V1 (FIELDATADID, FIELDID, REFID) VALUES (1, 1, ?)', (-sched_id,))):
            conn = sqlite3.connect(self.db)
            conn.execute(sql, args)
            conn.commit()
            for op in (self.enter(sched_id), {'op': 'schedule_delete', 'id': sched_id}):
                self.assertIn('desktop MMEX', self.run_op(op, ok=False).error)
            for table in ('BUDGETSPLITTRANSACTIONS_V1', 'ATTACHMENT_V1', 'CUSTOMFIELDDATA_V1'):
                conn.execute(f'DELETE FROM {table}')
            conn.commit()
            conn.close()
        self.assertEqual(self.rows(), [])

    def sql(self, statement, *args):
        conn = sqlite3.connect(self.db)
        conn.execute(statement, args)
        conn.commit()
        conn.close()

    def test_a_split_schedule_cannot_be_edited(self):
        sched_id = self.add()
        self.sql('INSERT INTO BUDGETSPLITTRANSACTIONS_V1 (SPLITTRANSID, TRANSID) VALUES (1, ?)', sched_id)
        error = self.run_op(rent(op='schedule_update', id=sched_id, amount=999), ok=False).error
        self.assertIn('desktop MMEX', error)
        self.assertEqual(self.scheds()[0][5], 500)

    def test_legacy_columns_are_left_alone(self):
        sched_id = self.add()
        self.sql('UPDATE BILLSDEPOSITS_V1 SET SUBCATEGID = 7')
        for op in (rent(op='schedule_update', id=sched_id), {'op': 'schedule_skip', 'id': sched_id},
                   self.enter(sched_id, date='2026-02-28')):
            self.run_op(op)
            self.assertEqual(fx.q(self.db, 'SELECT SUBCATEGID FROM BILLSDEPOSITS_V1'), [(7,)], op['op'])

    def test_count_limits(self):
        for changes in ({'count': 10000}, {'freq': repeat.EVERY_X_DAYS, 'count': 10 ** 9}, {'count': True},
                        {'mode': True}):
            self.run_op(rent(**changes), ok=False)
        self.assertEqual(self.scheds(), [])
        # One written elsewhere that steps past the calendar is refused, not a crash.
        sched_id = self.add()
        self.sql('UPDATE BILLSDEPOSITS_V1 SET REPEATS = ?, NUMOCCURRENCES = ?', repeat.EVERY_X_MONTHS, 10 ** 6)
        self.assertIn('next date', self.run_op({'op': 'schedule_skip', 'id': sched_id}, ok=False).error)

    def test_update_without_a_count_keeps_it(self):
        sched_id = self.add(count=5)
        self.run_op(rent(op='schedule_update', id=sched_id, amount=1))
        self.assertEqual(self.scheds()[0][4], 5)

    def test_placeholders_come_from_the_payment_date(self):
        sched_id = self.add(notes='rent {YYYY}/{MM}', due_date='2026-02-05')
        self.run_op(self.enter(sched_id, notes='rent {YYYY}/{MM}', date='2026-02-03'))
        self.assertEqual(self.rows()[0][2], 'rent 2026/02')
        self.assertEqual(fx.q(self.db, 'SELECT NOTES FROM BILLSDEPOSITS_V1'), [('rent {YYYY}/{MM}',)])

    def test_preview_writes_nothing(self):
        sched_id = self.add()
        before = fx.sha(self.db)
        result = preview(self.db, {'ops': [self.enter(sched_id)]})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(fx.sha(self.db), before)

    def dump(self):
        out = fx.dump(self.db)
        out['schedules'] = self.scheds()
        out['links'] = fx.q(self.db, 'SELECT REFTYPE, REFID, TAGID FROM TAGLINK_V1 ORDER BY 1, 2, 3')
        out.pop('TAGLINK_V1')
        return out

    def test_every_op_undoes_and_redoes(self):
        ops = [rent(tags=['trip'], payee='New Landlord', create_payee=True)]
        sched_id = None
        for name in ('add', 'update', 'enter', 'skip', 'delete'):
            if name == 'update':
                ops = [rent(op='schedule_update', id=sched_id, amount=600, tags=['reno'])]
            elif name == 'enter':
                ops = [self.enter(sched_id, tags=['trip'])]
            elif name in ('skip', 'delete'):
                ops = [{'op': f'schedule_{name}', 'id': sched_id}]
            before = self.dump()
            result = self.run_op(ops[0])
            after = self.dump()
            back = undo(self.db, result.journal, self.backups, commit=True)
            self.assertTrue(back.ok, f'{name}: {back.error}')
            self.assertEqual(self.dump(), before, name)
            again = undo(self.db, back.journal, self.backups, commit=True)
            self.assertTrue(again.ok, f'{name}: {again.error}')
            self.assertEqual(self.dump(), after, name)
            sched_id = sched_id or self.scheds()[0][0]

    def test_payee_used_only_by_a_schedule_survives_undo(self):
        first = self.run_op(rent(payee='New Landlord', create_payee=True))
        self.run_op(rent(payee='New Landlord', amount=1))
        back = undo(self.db, first.journal, self.backups, commit=True)
        self.assertTrue(back.ok, back.error)
        self.assertEqual(len(fx.q(self.db, "SELECT 1 FROM PAYEE_V1 WHERE PAYEENAME = 'New Landlord'")), 1)

    def test_undo_refuses_a_changed_schedule(self):
        sched_id = self.add()
        skipped = self.run_op({'op': 'schedule_skip', 'id': sched_id})
        self.run_op({'op': 'schedule_skip', 'id': sched_id})
        self.assertFalse(undo(self.db, skipped.journal, self.backups, commit=True).ok)

    def test_due_count(self):
        self.add()
        self.add(date='2999-01-01', due_date='2999-01-01')
        conn = sqlite3.connect(self.db)
        self.assertEqual(schedules.due_count(conn, D(2026, 1, 30)), 0)
        self.assertEqual(schedules.due_count(conn, D(2026, 1, 31)), 1)
        conn.close()


class PageTests(EntryTestsBase):
    def form(self, **fields):
        data = {'type': 'Withdrawal', 'account': str(BANK_ID), 'payee': 'Diner', 'category': 'Food:Takeaway',
                'amount': '500', 'date': '2026-01-31', 'due_date': '2026-01-31', 'freq': str(repeat.MONTHLY),
                'count': '', 'notes': 'rent', 'status': '', 'csrf_token': self.token()}
        data.update(fields)
        return data

    def orig(self, page):
        return html.unescape(re.search(r'name="orig" value="([^"]*)"', page.text).group(1))

    def add_one(self, **fields):
        r = self.client.post('/recurring/new', data=self.form(**fields))
        self.assertEqual(r.status_code, 302, r.text)
        return fx.q(self.db, 'SELECT MAX(BDID) FROM BILLSDEPOSITS_V1')[0][0]

    def due(self):
        return fx.q(self.db, 'SELECT NEXTOCCURRENCEDATE FROM BILLSDEPOSITS_V1')[0][0]

    def added(self):
        return self.rows("NOTES <> 'seed'")

    def test_pages_need_login(self):
        self.assertEqual(self.app.test_client().get('/recurring').status_code, 302)

    def test_add_list_and_badge(self):
        self.assertIn('No recurring transactions', self.client.get('/recurring').text)
        self.assertIn('name="freq"', self.client.get('/recurring/new').text)
        self.add_one()
        page = self.client.get('/recurring').text
        self.assertIn('overdue', page)
        self.assertIn('class="badge" title="1 due"', page)
        self.assertIn('Added recurring', self.client.get('/history').text)

    def test_form_errors(self):
        for fields in ({'count': 'x'}, {'freq': str(repeat.EVERY_X_DAYS)}, {'due_date': ''}, {'payee': ''}):
            r = self.client.post('/recurring/new', data=self.form(**fields))
            self.assertEqual(r.status_code, 422, fields)
        self.assertEqual(fx.q(self.db, 'SELECT COUNT(*) FROM BILLSDEPOSITS_V1')[0][0], 0)

    def test_late_payment_date_asks_first(self):
        r = self.client.post('/recurring/new', data=self.form(date='2026-02-02'))
        self.assertIn('after the due date', r.text)
        self.assertEqual(fx.q(self.db, 'SELECT COUNT(*) FROM BILLSDEPOSITS_V1')[0][0], 0)
        self.add_one(date='2026-02-02', confirm_late='1')

    def test_enter_from_the_prefilled_form(self):
        sched_id = self.add_one(status='R')
        page = self.client.get(f'/recurring/{sched_id}/enter')
        self.assertIn('value="500.00"', page.text)
        self.assertIn('<option value="R" selected', page.text)
        data = self.form(orig=self.orig(page), notes='January', status='R')
        r = self.client.post(f'/recurring/{sched_id}/enter', data=data, follow_redirects=True)
        self.assertIn('Next due 2026-02-28', r.text)
        self.assertEqual(len(self.added()), 1)
        self.assertEqual(self.due(), '2026-02-28')
        # The same form again (a second tap) is refused.
        r = self.client.post(f'/recurring/{sched_id}/enter', data=dict(data, confirm_duplicate='1'))
        self.assertEqual(r.status_code, 409)
        self.assertEqual(len(self.added()), 1)

    def test_enter_warns_about_a_duplicate(self):
        sched_id = self.add_one()
        self.add(amount='500', date='2026-01-30')
        page = self.client.get(f'/recurring/{sched_id}/enter')
        data = self.form(orig=self.orig(page))
        r = self.client.post(f'/recurring/{sched_id}/enter', data=data)
        self.assertIn('Possible duplicate', r.text)
        self.assertEqual(self.due(), '2026-01-31')
        r = self.client.post(f'/recurring/{sched_id}/enter', data=dict(data, confirm_duplicate='1'))
        self.assertEqual(r.status_code, 302, r.text)
        self.assertEqual(self.due(), '2026-02-28')

    def test_skip_once_per_page_load_and_undo(self):
        self.add_one()
        sched_id = fx.q(self.db, 'SELECT BDID FROM BILLSDEPOSITS_V1')[0][0]
        data = {'orig': self.orig(self.client.get('/recurring')), 'csrf_token': self.token()}
        self.client.post(f'/recurring/{sched_id}/skip', data=data)
        self.assertEqual(self.due(), '2026-02-28')
        r = self.client.post(f'/recurring/{sched_id}/skip', data=data, follow_redirects=True)
        self.assertIn('has changed since', r.text)
        self.assertEqual(self.due(), '2026-02-28')
        write_id = re.search(r'/history/(\d+)/undo', self.client.get('/history').text).group(1)
        self.client.post(f'/history/{write_id}/undo', data={'csrf_token': self.token()})
        self.assertEqual(self.due(), '2026-01-31')

    def test_a_confirmation_does_not_outlive_its_warning(self):
        sched_id = self.add_one()
        self.add(amount='500', date='2026-01-30')
        data = self.form(orig=self.orig(self.client.get(f'/recurring/{sched_id}/enter')))
        url = f'/recurring/{sched_id}/enter'
        self.assertIn('name="confirm_duplicate"', self.client.post(url, data=data).text)
        r = self.client.post(url, data=dict(data, confirm_duplicate='1', confirm_late='1', amount='77+'))
        self.assertEqual(r.status_code, 422)
        self.assertNotIn('name="confirm_duplicate"', r.text)
        self.assertNotIn('name="confirm_late"', r.text)

    def test_late_and_duplicate_are_asked_together(self):
        sched_id = self.add_one()
        self.add(amount='500', date='2026-02-02')
        data = self.form(orig=self.orig(self.client.get(f'/recurring/{sched_id}/enter')), date='2026-02-02')
        r = self.client.post(f'/recurring/{sched_id}/enter', data=data)
        for wanted in ('name="confirm_late"', 'name="confirm_duplicate"', 'after the due date', 'Possible duplicate'):
            self.assertIn(wanted, r.text)
        r = self.client.post(f'/recurring/{sched_id}/enter',
                             data=dict(data, confirm_late='1', confirm_duplicate='1'))
        self.assertEqual(r.status_code, 302, r.text)

    def test_enter_undone_from_history(self):
        sched_id = self.add_one()
        data = self.form(orig=self.orig(self.client.get(f'/recurring/{sched_id}/enter')))
        self.client.post(f'/recurring/{sched_id}/enter', data=data)
        write_id = re.search(r'/history/(\d+)/undo', self.client.get('/history').text).group(1)
        self.client.post(f'/history/{write_id}/undo', data={'csrf_token': self.token()})
        self.assertEqual((self.added(), self.due()), ([], '2026-01-31'))

    def test_second_tap_on_the_last_occurrence(self):
        sched_id = self.add_one(freq=str(repeat.ONCE))
        data = self.form(orig=self.orig(self.client.get(f'/recurring/{sched_id}/enter')))
        self.assertEqual(self.client.post(f'/recurring/{sched_id}/enter', data=data).status_code, 302)
        self.assertEqual(self.client.post(f'/recurring/{sched_id}/enter', data=data).status_code, 404)
        self.assertEqual(len(self.added()), 1)

    def test_enter_keeps_the_schedules_status(self):
        sched_id = self.add_one()
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE BILLSDEPOSITS_V1 SET STATUS = 'V'")
        conn.commit()
        conn.close()
        page = self.client.get(f'/recurring/{sched_id}/enter')
        self.assertIn('<option value="V" selected', page.text)
        r = self.client.post(f'/recurring/{sched_id}/enter', data=self.form(orig=self.orig(page), status='V'))
        self.assertEqual(r.status_code, 302, r.text)
        self.assertEqual(self.added()[0][5], 'V')

    def test_split_schedule_pages(self):
        sched_id = self.add_one()
        conn = sqlite3.connect(self.db)
        conn.execute('INSERT INTO BUDGETSPLITTRANSACTIONS_V1 (SPLITTRANSID, TRANSID) VALUES (1, ?)', (sched_id,))
        conn.commit()
        conn.close()
        for action in ('edit', 'enter', 'delete'):
            r = self.client.get(f'/recurring/{sched_id}/{action}', follow_redirects=True)
            self.assertIn('desktop MMEX', r.text, action)
            self.assertNotIn('name="freq"', r.text, action)

    def test_amount_boxes_are_marked_for_sums(self):
        self.assertEqual(self.client.get('/recurring/new').text.count('data-calc'), 2)

    def test_placeholders_on_the_pages(self):
        sched_id = self.add_one(notes='rent {YYYY}/{MM}')
        enter = self.client.get(f'/recurring/{sched_id}/enter').text
        self.assertIn('data-template="rent {YYYY}/{MM}">rent 2026/01</textarea>', enter)
        edit = self.client.get(f'/recurring/{sched_id}/edit').text
        self.assertIn('>rent {YYYY}/{MM}</textarea>', edit)
        self.assertIn('data-notes-preview>Will enter as: <strong>rent 2026/01</strong>', edit)
        self.assertIn('data-notes-preview hidden>', self.client.get('/recurring/new').text)

    def test_filled_notes_are_remembered_across_an_error(self):
        sched_id = self.add_one(notes='rent {YYYY}/{MM}')
        data = self.form(orig=self.orig(self.client.get(f'/recurring/{sched_id}/enter')), notes='rent 2026/01',
                         notes_auto='rent 2026/01', date='')
        r = self.client.post(f'/recurring/{sched_id}/enter', data=data)
        self.assertEqual(r.status_code, 422)
        self.assertIn('name="notes_auto" value="rent 2026/01"', r.text)

    def test_number_has_a_limit(self):
        r = self.client.post('/recurring/new', data=self.form(count='10000'))
        self.assertEqual(r.status_code, 422)

    def test_edit_and_delete(self):
        sched_id = self.add_one()
        page = self.client.get(f'/recurring/{sched_id}/edit')
        r = self.client.post(f'/recurring/{sched_id}/edit', data=self.form(orig=self.orig(page), amount='550'))
        self.assertEqual(r.status_code, 302, r.text)
        self.assertEqual(fx.q(self.db, 'SELECT TRANSAMOUNT FROM BILLSDEPOSITS_V1'), [(550,)])
        page = self.client.get(f'/recurring/{sched_id}/delete')
        self.client.post(f'/recurring/{sched_id}/delete', data={'orig': self.orig(page), 'csrf_token': self.token()})
        self.assertEqual(fx.q(self.db, 'SELECT COUNT(*) FROM BILLSDEPOSITS_V1')[0][0], 0)
        self.assertEqual(self.client.get(f'/recurring/{sched_id}/edit').status_code, 404)

    def test_transfer_between_currencies(self):
        r = self.client.post('/recurring/new', data=self.form(type='Transfer', category='', payee='',
                                                             to_account=str(ACCOUNT_IDS[CASH_USD]), to_amount='540'))
        self.assertEqual(r.status_code, 302, r.text)
        self.assertEqual(fx.q(self.db, 'SELECT TRANSAMOUNT, TOTRANSAMOUNT, PAYEEID FROM BILLSDEPOSITS_V1'), [(500, 540, -1)])

    def test_the_queue_refuses_schedule_ops(self):
        token = secrets_file.set_token(os.path.join(self.data, 'secrets.json'), 'reconcile')
        app_client = self.app.test_client()
        r = app_client.post('/api/queue', json={'key': 'k', 'ops': [rent()]}, headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn('schedule ops', r.get_json()['error'])


del EntryTestsBase  # imported as a base only; don't collect it twice

if __name__ == '__main__':
    unittest.main()
