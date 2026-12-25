"""Formulas in the amount boxes.

    python -m unittest tests.test_calc -v
"""

import unittest

from tests import fixtures as fx
from tests.test_entry import BANK_ID, CASH_USD_ID, EntryTestsBase
from web.calc import evaluate, is_formula
from web.entry import FormError, _amount


class EvaluateTests(unittest.TestCase):
    def test_sums(self):
        for text, want in (('12.50+3*2', 18.5), ('(80-5)/3', 25), ('2*(3+(4-1))', 12), ('10 - 2 - 3', 5),
                           ('100/8', 12.5), ('1,200+300', 1500), ('5*-2+20', 10), ('5-(-3)', 8), ('.5+1.', 1.5),
                           ('-(2-9)', 7)):
            self.assertAlmostEqual(evaluate(text), want, msg=text)

    def test_refused(self):
        for text in ('', '+5', '5+', '*3', '(1+2', '1+2)', '()', '2(3)', '1/0', '1/(2-2)', '10//3', '2**3', '5--3',
                     '1e5', 'RM12', '__import__("os")', '1..2', '1.2.3', '1+' * 60 + '1',
                     '\uff13+1', '\u0663+1'):
            with self.assertRaises(ValueError, msg=text):
                evaluate(text)

    def test_is_formula(self):
        self.assertTrue(is_formula('1+1'))
        self.assertTrue(is_formula('(5)'))
        self.assertFalse(is_formula('1,200.50'))
        self.assertFalse(is_formula('-5'))

    def test_form_amount(self):
        self.assertEqual(_amount('100/3', 'Amount'), 33.33)
        self.assertEqual(_amount(' 1,200.50 ', 'Amount'), 1200.5)
        for text, message in (('12.345', 'up to 2 decimals'), ('5-5', 'more than zero'), ('-5', 'positive amount'), ('1-3', 'more than zero'),
                              ('0.001*1', 'more than zero'), ('5+', 'sum like'), ('1/0', 'sum like')):
            with self.assertRaisesRegex(FormError, message, msg=text):
                _amount(text, 'Amount')


class PageTests(EntryTestsBase):
    def test_a_formula_is_saved_as_its_result(self):
        r = self.add(amount='12.50+3*2')
        self.assertEqual(r.status_code, 302, r.text)
        self.assertEqual(self.newest()[2], 18.5)

    def test_received_amount_too(self):
        r = self.add(type='Transfer', category='', payee='', to_account=str(CASH_USD_ID), amount='50*2',
                     to_amount='(100+10)*1')
        self.assertEqual(r.status_code, 302, r.text)
        self.assertEqual(self.newest()[2:4], (100, 110))

    def test_a_bad_formula_is_shown_back(self):
        before = fx.sha(self.db)
        r = self.add(amount='12+')
        self.assertEqual(r.status_code, 422)
        self.assertIn('value="12+"', r.text)
        self.assertEqual(fx.sha(self.db), before)

    def test_boxes_are_marked_for_the_script(self):
        self.assertEqual(self.client.get(f'/new?account={BANK_ID}').text.count('data-calc'), 2)


del EntryTestsBase  # imported as a base only; don't collect it twice

if __name__ == '__main__':
    unittest.main()
