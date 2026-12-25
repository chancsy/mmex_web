"""An account's favourite star, the one setting that changes the MMEX file.

    python -m unittest tests.test_favourite -v
"""

import os
import re
import shutil
import sqlite3
import tempfile
import unittest

from engine import BackupPolicy, apply, undo
from tests import fixtures as fx
from tests.test_entry import BANK_ID, EntryTestsBase
from web import secrets_file


def flag(db):
    return fx.q(db, 'SELECT FAVORITEACCT FROM ACCOUNTLIST_V1 WHERE ACCOUNTID = ?', BANK_ID)[0][0]


def star(wanted):
    return {'ops': [{'op': 'account_favorite', 'account': fx.BANK, 'favorite': wanted}]}


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='mmex_web_fav_')
        self.db = fx.build_db(os.path.join(self.tmp, 'money.mmb'))
        self.backups = BackupPolicy(os.path.join(self.tmp, 'bak'))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_set_and_undo(self):
        before = flag(self.db)
        wanted = before.upper() != 'TRUE'
        result = apply(self.db, star(wanted), self.backups)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(flag(self.db), 'TRUE' if wanted else 'FALSE')
        undone = undo(self.db, result.journal, self.backups, commit=True)
        self.assertTrue(undone.ok, undone.error)
        self.assertEqual(flag(self.db), before)

    def test_redo_and_a_later_change(self):
        wanted = flag(self.db).upper() != 'TRUE'
        first = apply(self.db, star(wanted), self.backups)
        undone = undo(self.db, first.journal, self.backups, commit=True)
        redone = undo(self.db, undone.journal, self.backups, commit=True)
        self.assertTrue(redone.ok, redone.error)
        self.assertEqual(flag(self.db), 'TRUE' if wanted else 'FALSE')
        self.assertTrue(apply(self.db, star(not wanted), self.backups).ok)
        self.assertFalse(undo(self.db, first.journal, self.backups, commit=True).ok)

    def test_refused(self):
        same = flag(self.db).upper() == 'TRUE'
        for plan in (star(same), star('yes'),
                     {'ops': [{'op': 'account_favorite', 'account': 'Nope', 'favorite': True}]}):
            self.assertFalse(apply(self.db, plan, self.backups).ok, plan)


class PageTests(EntryTestsBase):
    url = f'/account/{BANK_ID}/favourite'

    def test_asks_first_then_writes_and_history_undoes_it(self):
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE ACCOUNTLIST_V1 SET FAVORITEACCT = 'FALSE'")
        conn.commit()
        conn.close()
        before = fx.sha(self.db)
        self.assertIn('Add to MMEX favourites', self.client.get(f'/account/{BANK_ID}').text)
        self.assertIn('changes your MMEX file', self.client.get(self.url + '?to=1').text)
        self.assertEqual(fx.sha(self.db), before)
        r = self.client.post(self.url, data={'to': '1', 'csrf_token': self.token()})
        self.assertEqual(r.status_code, 302, r.text)
        self.assertEqual(flag(self.db), 'TRUE')
        self.assertIn('Remove from MMEX favourites', self.client.get(f'/account/{BANK_ID}').text)
        history = self.client.get('/history').text
        self.assertIn('to favourites', history)
        write_id = re.search(r'/history/(\d+)/undo', history).group(1)
        self.client.post(f'/history/{write_id}/undo', data={'csrf_token': self.token()})
        self.assertNotEqual(flag(self.db), 'TRUE')

    def test_a_second_tap_is_quiet(self):
        data = {'to': '0', 'csrf_token': self.token()}
        self.client.post(self.url, data=data)
        before = fx.sha(self.db)
        r = self.client.post(self.url, data=data, follow_redirects=True)
        self.assertNotIn('banner error', r.text)
        self.assertEqual(fx.sha(self.db), before)

    def test_the_queue_refuses_account_ops(self):
        token = secrets_file.set_token(os.path.join(self.data, 'secrets.json'), 'reconcile')
        r = self.app.test_client().post('/api/queue', headers={'Authorization': f'Bearer {token}'}, json={
            'key': 'k', 'ops': [{'op': 'account_favorite', 'account': fx.BANK, 'favorite': False}]})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn('account ops', r.get_json()['error'])

    def test_bad_requests(self):
        self.assertEqual(self.client.get(self.url).status_code, 400)
        self.assertEqual(self.client.get('/account/999/favourite?to=1').status_code, 404)
        self.assertEqual(self.client.post(self.url, data={'to': '1'}).status_code, 400)  # no CSRF token


class ReadOnlyTests(EntryTestsBase):
    backups = False

    def test_no_button_and_no_write(self):
        self.assertNotIn('MMEX favourites', self.client.get(f'/account/{BANK_ID}').text)
        self.assertEqual(self.client.get(f'/account/{BANK_ID}/favourite?to=1').status_code, 403)


del EntryTestsBase  # imported as a base only; don't collect it twice
