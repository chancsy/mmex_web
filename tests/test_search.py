"""Search across accounts, and the report figures that open it.

    python -m unittest tests.test_search -v
"""

import html
import os
import random
import re
import shutil
import sqlite3
import tempfile
import unittest

from engine import core, reports, search
from tests import fixtures as fx
from tests.test_entry import BANK_ID, EntryTestsBase

CASH_EUR_ID = fx.ACCOUNT_IDS[fx.CASH_EUR]


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='mmex_web_search_')
        self.db = fx.build_db(os.path.join(self.tmp, 'money.mmb'), legacy=True)
        self.conn = sqlite3.connect(self.db)
        self.ref = core.Ref(self.conn)

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp)

    def ids(self, **filters):
        return sorted(v['id'] for v in search.search(self.conn, self.ref, **filters))

    def test_words_match_any_field_and_all_must(self):
        self.assertEqual(self.ids(text='diner'), [5001, 5002, 5004, 5005])
        self.assertEqual(self.ids(text='DINER takeaway'), [5001, 5002, 5005])
        self.assertEqual(self.ids(text='diner nothing'), [])

    def test_amounts(self):
        self.assertEqual(self.ids(text='12.50'), [5001])
        self.assertEqual(self.ids(text='100'), [5003])

    def test_filters(self):
        self.assertEqual(self.ids(kind='Deposit'), [5004])
        self.assertEqual(self.ids(status='R'), [5002])
        self.assertEqual(self.ids(date_from='2026-01-06', date_to='2026-01-07'), [5002, 5003])
        self.assertEqual(self.ids(account_id=CASH_EUR_ID), [5003])

    def test_the_payee_is_a_whole_name_or_a_wildcard_pattern(self):
        self.assertEqual(self.ids(payee='diner'), [5001, 5002, 5004, 5005])
        self.assertEqual(self.ids(payee='din'), [])
        for wanted in ('din*', '*ine*', 'd?ner'):
            self.assertEqual(self.ids(payee=wanted), [5001, 5002, 5004, 5005], wanted)
        for wanted in ('(', 'din.*', 'regex:din.*'):
            self.assertEqual(self.ids(payee=wanted), [], wanted)

    def test_notes_are_matched_whole_with_wildcards(self):
        everything = self.ids()
        for wanted in ('SEED', '*ee*', 'se?d'):
            self.assertEqual(self.ids(notes=wanted), everything, wanted)
        for wanted in ('see', 'regex:s.*d', '?seed'):
            self.assertEqual(self.ids(notes=wanted), [], wanted)

    def test_tags(self):
        names = [self.ref.tags[t]['name'] for t in (fx.TRIP, fx.RENO)]
        for link, (trans_id, tag_id) in enumerate(((5001, fx.TRIP), (5001, fx.RENO), (5002, fx.TRIP))):
            self.conn.execute("INSERT INTO TAGLINK_V1 (TAGLINKID, REFTYPE, REFID, TAGID) VALUES (?, 'Transaction', ?, ?)",
                              (link + 1, trans_id, tag_id))
        trip, reno = names
        self.assertEqual(self.ids(tag=trip.upper()), [5001, 5002])
        self.assertEqual(self.ids(tag=f'{trip} #{reno}'), [5001])
        self.assertEqual(self.ids(tag=f'{trip} | {reno}'), [5001, 5002])
        self.assertEqual(self.ids(tag=trip[:-1]), [])

    def test_the_amount_range_is_inclusive(self):
        self.assertEqual(self.ids(amount_min=8, amount_max=12.5), [5001, 5002])
        self.assertEqual(self.ids(amount_min=100), [5003])
        self.assertEqual(self.ids(amount_max=3.21), [5004])

    def test_fields_on_split_lines(self):
        self.split_5001()
        self.assertEqual(self.ids(notes='zebra'), [5001])
        self.assertEqual(self.ids(amount_min=7.5, amount_max=7.5), [5001])
        self.assertEqual(self.ids(category='Food:Takeaway', amount_min=7.5, amount_max=7.5), [])
        rows = search.search(self.conn, self.ref, category='Income:Interest', amount_max=7.5)
        self.assertEqual(sorted(v['id'] for v in rows), [5001, 5004])

    def test_one_split_line_has_to_meet_every_filter(self):
        self.split_5001()  # 5.00 Food:Takeaway "zebra", 7.50 Income:Interest
        self.conn.execute("INSERT INTO TAGLINK_V1 (TAGLINKID, REFTYPE, REFID, TAGID) VALUES (1, 'TransactionSplit', 2, ?)",
                          (fx.TRIP,))
        tag = self.ref.tags[fx.TRIP]['name']

        def out(**filters):
            return search.totals(self.conn, search.search(self.conn, self.ref, ids={5001}, **filters))['out']

        self.assertEqual(out(notes='zebra'), 5.0)
        self.assertEqual(out(notes='seed'), 12.5)  # the transaction's own note
        self.assertEqual(out(amount_min=5, amount_max=5), 5.0)
        self.assertEqual(out(amount_min=12.5), 12.5)
        self.assertEqual(out(tag=tag), 7.5)
        self.assertEqual(out(category='Food:Takeaway', notes='zebra'), 5.0)
        self.assertEqual(out(category='Food:Takeaway', notes='seed'), 5.0)
        for none in ({'category': 'Income:Interest', 'notes': 'zebra'}, {'category': 'Food:Takeaway', 'tag': tag},
                     {'notes': 'zebra', 'tag': tag}, {'notes': 'zebra', 'amount_min': 7.5, 'amount_max': 7.5}):
            self.assertEqual(self.ids(ids={5001}, **none), [], none)

    def test_patterns_agree_with_a_plain_reading_and_stay_quick(self):
        def plain(pattern, text):
            if not pattern:
                return not text
            if pattern[0] == '*':
                return plain(pattern[1:], text) or bool(text) and plain(pattern, text[1:])
            return bool(text) and pattern[0] in ('?', text[0]) and plain(pattern[1:], text[1:])

        rng = random.Random(1)
        for _ in range(3000):
            pattern = ''.join(rng.choice('ab*?') for _ in range(rng.randint(1, 7)))
            text = ''.join(rng.choice('ab') for _ in range(rng.randint(0, 7)))
            self.assertEqual(search._matcher(pattern)(text), plain(pattern, text), (pattern, text))
        self.assertFalse(search._matcher('*' * 60 + 'zzz')('a' * 5000))

    def test_stored_spaces_and_hashes_can_be_found(self):
        self.conn.execute("UPDATE PAYEE_V1 SET PAYEENAME = ' Diner' WHERE PAYEEID = ?", (fx.DINER,))
        self.conn.execute("UPDATE TAG_V1 SET TAGNAME = '#x' WHERE TAGID = ?", (fx.TRIP,))
        self.conn.execute("INSERT INTO TAGLINK_V1 (TAGLINKID, REFTYPE, REFID, TAGID) VALUES (1, 'Transaction', 5001, ?)",
                          (fx.TRIP,))
        self.ref = core.Ref(self.conn)
        self.assertEqual(self.ids(payee='Diner'), [5001, 5002, 5004, 5005])
        self.assertEqual(self.ids(tag='#x'), [5001])

    def test_categories_with_their_subcategories(self):
        takeaway = self.ids(category='Food:Takeaway')
        self.assertEqual(takeaway, [5001, 5002, 5005])
        self.assertTrue(set(takeaway) <= set(self.ids(category='Food')))
        self.assertEqual(self.ids(category='Food', exact=True), [])

    def test_a_transfer_is_shown_once_or_from_the_chosen_account(self):
        (out,), (into,) = (search.search(self.conn, self.ref, kind='Transfer', account_id=a) for a in (None, CASH_EUR_ID))
        self.assertEqual((out['account_id'], out['amount']), (BANK_ID, -100))
        self.assertEqual((into['account_id'], into['amount']), (CASH_EUR_ID, 100))

    def test_totals_leave_out_transfers_and_void_rows(self):
        t = search.totals(self.conn, search.search(self.conn, self.ref, account_id=BANK_ID))
        self.assertAlmostEqual(t['in'], 3.21)
        self.assertAlmostEqual(t['out'], 20.5)
        self.assertAlmostEqual(t['transfers'], -100)
        self.assertEqual(t['transfer_count'], 1)

    def split_5001(self):
        self.conn.execute("UPDATE CHECKINGACCOUNT_V1 SET CATEGID = -1 WHERE TRANSID = 5001")
        for split_id, category, amount, notes in ((1, fx.TAKEAWAY, 5.0, 'zebra'), (2, fx.INTEREST, 7.5, '')):
            self.conn.execute('INSERT INTO SPLITTRANSACTIONS_V1 (SPLITTRANSID, TRANSID, CATEGID, SPLITTRANSAMOUNT, NOTES) '
                              'VALUES (?, 5001, ?, ?, ?)', (split_id, category, amount, notes))

    def test_a_category_search_counts_only_the_matching_split_lines(self):
        self.split_5001()
        rows = search.search(self.conn, self.ref, category='food:takeaway')
        self.assertAlmostEqual(search.totals(self.conn, rows)['out'], 13.0)
        self.assertEqual(self.ids(text='zebra'), [5001])
        self.conn.execute("INSERT INTO TAGLINK_V1 (TAGLINKID, REFTYPE, REFID, TAGID) VALUES (1, 'TransactionSplit', 2, ?)",
                          (fx.TRIP,))
        name = self.ref.tags[fx.TRIP]['name']
        self.assertEqual(self.ids(text='#' + name), [5001])

    def test_the_received_amount_of_a_transfer_is_found(self):
        self.conn.execute('UPDATE CHECKINGACCOUNT_V1 SET TOTRANSAMOUNT = 137.25 WHERE TRANSID = 5003')
        self.assertEqual(self.ids(text='137.25'), [5003])

    def test_a_split_row_counts_only_its_part_in_a_report_figure(self):
        self.split_5001()
        rows, t = search.report_entries(self.conn, self.ref, '2026-01-01', '2026-01-31', 'Food:Takeaway')
        self.assertEqual(sorted(v['id'] for v in rows), [5001, 5002])
        self.assertAlmostEqual(t['net'], -13.0)
        lines = reports.flows(self.conn, self.ref, '2026-01-01', '2026-01-31')
        self.assertAlmostEqual(t['net'], sum(x['amount'] for x in lines if x['path'] == 'Food:Takeaway'))


class PageTests(EntryTestsBase):
    def net(self, page):
        return self.number(re.search(r'>Net</span><span class="num big[^"]*">(.*?)</span>', page).group(1))

    def number(self, text):
        return float(re.sub(r'[^\d.-]', '', re.sub(r'<[^>]*>', '', html.unescape(text))))

    def test_the_page(self):
        start = self.client.get('/search')
        self.assertIn('Searches every account', start.text)
        self.assertIn('class="iconlink" href="/search"', start.text)
        found = self.client.get('/search?q=diner')
        self.assertIn('4 transactions', found.text)
        self.assertAlmostEqual(self.net(found.text), -17.29)
        self.assertIn('Nothing matches', self.client.get('/search?q=zzz').text)

    def test_extra_address_parameters_are_not_passed_on(self):
        from web import pages
        size, pages.PAGE_SIZE = pages.PAGE_SIZE, 1
        try:
            r = self.client.get('/search?q=diner&endpoint=x&_anchor=y')
        finally:
            pages.PAGE_SIZE = size
        self.assertEqual(r.status_code, 200)
        self.assertIn('Older', r.text)

    def test_awkward_category_names_still_open_their_figure(self):
        conn = sqlite3.connect(self.db)
        conn.execute("INSERT INTO CATEGORY_V1 (CATEGID, CATEGNAME, ACTIVE, PARENTID) VALUES (9001, ' Padded', 1, -1)")
        conn.execute("INSERT INTO CATEGORY_V1 (CATEGID, CATEGNAME, ACTIVE, PARENTID) VALUES (9002, '(itself)', 1, 9001)")
        conn.execute('UPDATE CHECKINGACCOUNT_V1 SET CATEGID = 9001 WHERE TRANSID = 5001')
        conn.execute('UPDATE CHECKINGACCOUNT_V1 SET CATEGID = 9002 WHERE TRANSID = 5002')
        conn.commit()
        conn.close()
        self.test_every_report_figure_opens_to_its_own_total()

    def test_the_field_filters_on_the_page(self):
        r = self.client.get('/search?payee=Diner&min=8&max=12.50')
        self.assertIn('2 transactions', r.text)
        self.assertIn('<details class="morefilters" open>', r.text)
        self.assertIn('<option value="Diner">', r.text)
        self.assertIn('2 transactions', self.client.get('/search?q=diner&min=8&max=12.5').text)
        self.assertIn('5 transactions', self.client.get('/search?notes=*ee*').text)
        for query in ('min=abc', 'max=-1', 'min=nan', 'max=1e9', 'notes=' + 'a' * 1001):
            self.assertEqual(self.client.get('/search?' + query).status_code, 400, query)

    def test_bad_filters_are_refused(self):
        for query in ('status=x', 'type=x', 'from=yesterday', 'page=x', 'report=1&cat=Food'):
            self.assertEqual(self.client.get('/search?' + query).status_code, 400, query)
        self.assertEqual(self.client.get('/search?account=999').status_code, 404)

    def test_every_report_figure_opens_to_its_own_total(self):
        report = self.client.get('/reports/categories?end=2026-01&n=3').text
        links = re.findall(r'<a class="drill" href="([^"]+)">(.*?)</a>', report, re.S)
        self.assertGreater(len(links), 2)
        for href, figure in links:
            page = self.client.get(html.unescape(href))
            self.assertEqual(page.status_code, 200, href)
            self.assertIn('As the By category report counts it', page.text)
            self.assertAlmostEqual(self.net(page.text), self.number(figure), msg=href)


del EntryTestsBase  # imported as a base only; don't collect it twice
