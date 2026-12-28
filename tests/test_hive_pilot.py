import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from integrations.hives import CANCEL, HOLD, HivePilot, TaskConflict


class HiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.now = int(datetime(2026, 12, 28, tzinfo=timezone.utc).timestamp() * 1000)
        self.grants = {(farm, agent, op) for farm in ('farm', 'other') for agent in ('a', 'b')
                       for op in (HOLD, CANCEL)}
        self.book = self.open()

    def open(self):
        return HivePilot(self.root, clock_ms=lambda: self.now,
                         allowed=lambda *args: args in self.grants)

    def task(self, name='order', actor='a', farm='farm', **change):
        data = dict(simulation=True, offer='hive2', start='2027-01-01', quantity=3,
                    expires_ms=self.now + 60000)
        if 'hold_id' in change:
            data = dict(simulation=True)
        data.update(change)
        return dict(version=1, task_id=name, issuer=actor, assignee=farm,
                    capability=CANCEL if 'hold_id' in data else HOLD, input=json.dumps(data),
                    budget=dict(max_runtime_ms=3000, max_output_bytes=1024))

    def send(self, task, actor='a', farm='farm', book=None):
        return (book or self.book).execute(task, farm=farm, actor=actor)

    def test_competing_connections_never_allocate_five_of_four(self):
        barrier = Barrier(2)

        def hold(book, actor, quantity, offer):
            barrier.wait(timeout=5)
            return self.send(self.task(actor=actor, quantity=quantity, offer=offer), actor, book=book)

        with ThreadPoolExecutor(max_workers=2) as executor:
            a = executor.submit(hold, self.book, 'a', 3, 'hive2')
            b = executor.submit(hold, self.open(), 'b', 2, 'hive3')
            results = [a.result(), b.result()]
        self.assertCountEqual([r['state'] for r in results], ['held', 'insufficient'])
        won = next(r for r in results if r['state'] == 'held')
        lost = next(r for r in results if r['state'] == 'insufficient')
        remaining = 4 - len(won['hives'])
        self.assertEqual(lost['available_at_decision'], remaining)
        self.assertNotIn('hives', lost)
        last = self.send(self.task('new-agreement', quantity=remaining))
        self.assertEqual(sorted(won['hives'] + last['hives']), [1, 2, 3, 4])

    def test_repeat_and_conflicting_reuse_across_restart(self):
        order = self.task()
        first = self.send(order)
        restarted = self.open()
        self.assertEqual(first, self.send(order, book=restarted))
        with self.assertRaises(TaskConflict):
            self.send(self.task(quantity=4), book=restarted)
        self.assertEqual(self.send(self.task('next', quantity=1))['hives'], [4])

    def test_same_ids_in_two_farms_and_unauthorized_cancellation(self):
        self.send(self.task())
        other = self.task(farm='other', quantity=4)
        self.assertEqual(self.send(other, farm='other')['state'], 'held')
        self.assertEqual(self.send(self.task('try', actor='b', hold_id='order'), 'b')['state'],
                         'unavailable')
        self.assertEqual(self.send(self.task('second', quantity=2))['state'], 'insufficient')
        self.assertEqual(self.send(self.task('stop', hold_id='order'))['state'], 'cancelled')
        self.assertEqual(self.send(self.task())['state'], 'cancelled')
        self.assertEqual(self.send(other, farm='other')['state'], 'held')
        self.assertEqual(self.send(self.task('again', quantity=4))['state'], 'held')
        self.assertEqual(self.send(self.task('second', quantity=2))['state'], 'insufficient')

    def test_adjacent_intervals_and_leap_day(self):
        first = self.task(start='2028-02-29', quantity=4, offer='hive3')
        self.assertEqual(self.send(first)['end'], '2031-02-28')
        self.assertEqual(self.send(self.task('overlap', start='2031-02-27'))['state'], 'insufficient')
        self.assertEqual(self.send(self.task('touch', start='2031-02-28'))['state'], 'held')

    def test_expired_request_cannot_reclaim_reallocated_units(self):
        task = self.task()
        self.send(task)
        self.now += 60000
        self.assertEqual(self.send(self.task('updated', quantity=4))['state'], 'held')
        self.assertEqual(self.send(task)['state'], 'expired')
        self.now -= 1
        self.assertEqual(self.send(task, book=self.open())['state'], 'expired')

    def test_local_calendar_deadline_and_strict_input(self):
        self.now += 14 * 3600 * 1000  # next day in Plastun
        for change in [dict(start='2026-12-28'), dict(start='2027-02-29'), dict(start='20270101'),
                       dict(expires_ms=self.now), dict(expires_ms=self.now+900001),
                       dict(offer='other'), dict(quantity=True), dict(quantity=0), dict(quantity=5),
                       dict(quantity=1.5), dict(simulation=False), dict(capacity=99)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.send(self.task(**change))
        self.assertEqual(self.send(self.task(start='2026-12-29'))['state'], 'held')

    def test_no_implicit_authority_or_unbounded_envelopes(self):
        task = self.task()
        for item in [dict(issuer='b'), dict(assignee='other'), dict(capability='payment')]:
            with self.assertRaises(PermissionError):
                self.send({**task, **item})
        for item in [dict(version=True), dict(version=2), dict(grants=['*']), dict(task_id=''),
                     dict(input=' ' * 1025), dict(input='{"quantity":1,' + task['input'][1:]),
                     dict(budget={**task['budget'], 'max_runtime_ms': 5001})]:
            with self.assertRaises(ValueError):
                self.send({**task, **item})
        self.send(task)
        self.grants.clear()
        with self.assertRaises(PermissionError):
            self.send(task)

    def test_receipt_and_slots_rollback_together(self):
        task = self.task(quantity=4)
        with self.assertRaisesRegex(ValueError, 'output budget'):
            self.send({**task, 'budget': {**task['budget'], 'max_output_bytes': 1}})
        with patch('integrations.hives.time.monotonic', side_effect=[0, 0, 0, 4]):
            with self.assertRaises(TimeoutError):
                self.send(task)
        with patch.object(self.book, 'allowed', side_effect=[True, True, False]):
            with self.assertRaises(PermissionError):
                self.send(task)
        self.assertEqual(self.send(self.task('independent', quantity=4))['state'], 'held')
        self.assertEqual(self.send(task)['state'], 'insufficient')
