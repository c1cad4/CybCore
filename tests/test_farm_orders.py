from concurrent.futures import ThreadPoolExecutor
import json
import tempfile
from threading import Barrier
import unittest

from integrations.farm_orders import DAY, HOLD, FarmPilot, TaskConflict


class FarmOrders(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.now = 1798416000000
        self.opt_in = {(farm, buyer, lot) for farm in ('farm', 'other')
                       for buyer in ('a', 'b') for lot in ('batch', 'next', 'honey')}
        self.book = self.open()
        self.stock = dict(simulation=True, lot='batch', product='eggs', collected=150, committed=20,
                          family=10, waste=0, measured_ms=self.now, until_ms=self.now+DAY)
        self.context = dict(farm='farm', operator='owner')
        self.book.record(self.stock, **self.context)

    def open(self):
        return FarmPilot(self.folder, clock_ms=lambda: self.now,
                         allowed=lambda farm, actor, op: actor in ('a', 'b') if op == HOLD else actor == 'owner',
                         consented=lambda *key: key in self.opt_in)

    def task(self, buyer='a', number='one', farm='farm', **change):
        body = dict(simulation=True, lot='batch', product='eggs', pack=10, packs=8,
                    expires_ms=self.now+600000)
        body.update(change)
        return dict(version=1, task_id=number, issuer=buyer, assignee=farm, capability=HOLD,
                    input=json.dumps(body), budget=dict(max_runtime_ms=3000, max_output_bytes=1024))

    def place(self, task, channel='site', book=None):
        return (book or self.book).hold(task, farm=task['assignee'], buyer=task['issuer'], channel=channel)

    def review(self, state='fulfilled', **changes):
        args = dict(**self.context, buyer='a', order='one', proof='receipt', outcome=state)
        return self.book.review(**(args | changes))

    def balance(self):
        return self.book.snapshot('batch', **self.context)

    def history(self, lot='batch'):
        return self.book.experience(lot, ['a', 'b'], **self.context)

    def test_telegram_and_site_share_one_order_and_reject_changed_terms(self):
        self.assertEqual(self.balance()['free'], 120)
        reply = self.place(self.task(), 'telegram')
        self.assertEqual(reply, self.place(self.task(), 'site', self.open()))
        with self.assertRaises(TaskConflict):
            self.place(self.task(packs=4))
        self.book.record(self.stock, **self.context)
        with self.assertRaises(TaskConflict):
            self.book.record(dict(self.stock, collected=175), **self.context)
        self.assertEqual(self.balance()['free'], 40)
        declined = self.place(self.task('b', packs=7))
        self.assertEqual(declined['available_packs_at_decision'], 4)
        self.assertEqual(self.balance()['held'], 80)
        self.assertEqual(self.place(self.task('b', 'new', packs=4))['state'], 'held')
        self.assertEqual(self.balance()['free'], 0)

    def test_two_writers_never_overbook(self):
        barrier = Barrier(2)
        def compete(buyer, packs):
            book = self.open()
            barrier.wait(timeout=4)
            return self.place(self.task(buyer, packs=packs), book=book)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(compete, buyer, qty) for buyer, qty in [('a', 8), ('b', 7)]]
            self.assertCountEqual([f.result()['state'] for f in futures], ['held', 'insufficient'])
        self.assertIn(self.balance()['free'], [40, 50])

    def test_issued_does_not_release_goods_or_learn_twice(self):
        self.place(self.task())
        self.assertEqual(self.history(), {})
        self.assertEqual(self.review(), 'fulfilled')
        self.book = self.open()
        self.assertEqual(self.review(), 'fulfilled')
        self.assertEqual(self.review(proof='different'), 'unavailable')
        self.assertEqual(self.review('cancelled', proof='late'), 'unavailable')
        self.assertEqual(self.place(self.task())['state'], 'fulfilled')
        self.assertEqual(self.history(), {'a': 1})
        self.assertEqual(self.balance()['issued'], 80)
        self.assertEqual(self.balance()['held'], 0)
        self.assertEqual(self.balance()['free'], 40)
        self.place(self.task('b', packs=2))
        with self.assertRaises(TaskConflict):
            self.review(buyer='b')
        self.assertEqual(self.history(), {'a': 1})

    def test_expiry_cancellation_and_revocation(self):
        first = self.task()
        self.place(first)
        self.opt_in.remove(('farm', 'a', 'batch'))
        with self.assertRaises(PermissionError):
            self.place(first)
        with self.assertRaises(PermissionError):
            self.review()
        self.assertEqual(self.review('cancelled'), 'cancelled')
        self.assertEqual(self.balance()['free'], 120)
        second = self.task('b')
        self.place(second)
        self.now += 600000
        self.assertEqual(self.review(buyer='b', proof='late'), 'unavailable')
        self.now -= 1
        self.assertEqual(self.place(second)['state'], 'expired')
        self.assertEqual(self.balance()['free'], 120)
        self.assertFalse(self.history())

    def test_permissions_before_commit_and_mismatched_issuer(self):
        with self.assertRaises(PermissionError):
            self.book.hold(self.task(), farm='farm', buyer='b', channel='telegram')
        with self.assertRaises(PermissionError):
            self.book.snapshot('batch', farm='farm', operator='a')
        with self.assertRaises(PermissionError):
            self.review(operator='a')
        checks = iter([True, True, False])
        self.book.consented = lambda *args: next(checks)
        with self.assertRaises(PermissionError):
            self.place(self.task())
        self.book = self.open()
        self.assertEqual(self.balance()['free'], 120)
        self.place(self.task(packs=4))
        checks = iter([True, False])
        self.book.consented = lambda *args: next(checks)
        with self.assertRaises(PermissionError):
            self.review()
        self.book = self.open()
        self.assertEqual(self.balance()['held'], 40)
        self.assertFalse(self.history())

    def test_no_transfer_between_products_farms_or_nonconsenting_buyers(self):
        self.book.record(self.stock, farm='other', operator='owner')
        self.place(self.task())
        self.review()
        self.book.record(dict(self.stock, lot='honey', product='honey_g', collected=1800), **self.context)
        self.assertFalse(self.history('honey'))
        self.assertEqual(self.book.snapshot('batch', farm='other', operator='owner')['free'], 120)
        self.assertFalse(self.book.experience('batch', ['a'], farm='other', operator='owner'))
        self.assertEqual(self.place(self.task(farm='other', packs=12))['state'], 'held')
        with self.assertRaises(ValueError):
            self.place(self.task(number='wrong', lot='honey'))
        self.place(self.task(number='jar', product='honey_g', lot='honey', pack=500, packs=3))
        self.assertEqual(self.book.snapshot('honey', **self.context)['free'], 270)
        self.opt_in.remove(('farm', 'a', 'batch'))
        self.assertFalse(self.history())
        self.now += DAY * 31
        self.book.record(dict(self.stock, lot='next', measured_ms=self.now, until_ms=self.now+DAY),
                         **self.context)
        self.assertFalse(self.history('next'))

    def test_missing_zero_and_stale_inventory_are_distinct(self):
        with self.assertRaisesRegex(ValueError, 'missing'):
            self.book.snapshot('next', **self.context)
        for change in [dict(collected=None), dict(collected=1), dict(waste=-1), dict(simulation=False),
                       dict(committed=True), dict(measured_ms=self.now+1), dict(until_ms=self.now+DAY+1)]:
            with self.assertRaises(ValueError):
                self.book.record(dict(self.stock, lot='next', **change), **self.context)
        self.book.record(dict(self.stock, lot='next', collected=0, family=0, committed=0), **self.context)
        self.assertEqual(self.place(self.task(lot='next'))['available_packs_at_decision'], 0)
        self.now += DAY
        with self.assertRaisesRegex(ValueError, 'current'):
            self.place(self.task(number='later'))

    def test_invalid_input_or_output_budget_preserves_stock(self):
        for change in [dict(packs=True), dict(pack=1), dict(packs=0), dict(packs=1.5), dict(agent='a'),
                       dict(expires_ms=self.now), dict(expires_ms=self.now+900001), dict(simulation=False)]:
            with self.assertRaises(ValueError):
                self.place(self.task(**change))
        task = self.task()
        task['budget']['max_output_bytes'] = 8
        with self.assertRaisesRegex(ValueError, 'budget'):
            self.place(task)
        self.assertEqual(self.balance()['free'], 120)
        self.assertEqual(self.place(self.task(packs=12))['state'], 'held')

    def test_hold_permission_revoked_before_delivery_and_reservation_deadline(self):
        self.place(self.task())
        self.book.allowed = lambda farm, actor, op: actor == 'owner'
        with self.assertRaises(PermissionError):
            self.review()
        self.assertEqual(self.review('cancelled'), 'cancelled')
        self.book = self.open()
        ticks = iter([self.now, self.now + 600000])
        self.book.clock = lambda: next(ticks)
        with self.assertRaises(TimeoutError):
            self.place(self.task('b'))
        self.book = self.open()
        self.assertEqual(self.balance()['free'], 120)
        self.assertEqual(self.history(), {})
