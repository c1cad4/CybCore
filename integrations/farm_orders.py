"""Transactional exercise for counted goods. No network, identity service or payments."""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import time

from integrations.farm_tasks import TaskConflict, identifier, integer, keys, parse_task

HOLD = 'farm.goods.hold'
PRODUCTS = {'eggs': 10, 'honey_g': 500}
MAX_TIME = 2**53 - 1
DAY = 86_400_000


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


def _validate_stock(stock):
    keys(stock, 'simulation', 'lot', 'product', 'collected', 'committed', 'family',
         'waste', 'measured_ms', 'until_ms')
    identifier(stock['lot'])
    if stock['simulation'] is not True or stock['product'] not in tuple(PRODUCTS):
        raise ValueError('expected simulated goods')
    for field in ('collected', 'committed', 'family', 'waste'):
        n = stock[field]
        if type(n) is not int or not 0 <= n <= 1_000_000:
            raise ValueError('missing or invalid count')
    if stock['collected'] < stock['committed'] + stock['family'] + stock['waste']:
        raise ValueError('negative stock')
    for key in ('measured_ms', 'until_ms'):
        integer(stock[key], MAX_TIME)
    if not 0 < stock['until_ms'] - stock['measured_ms'] <= DAY:
        raise ValueError('invalid stock window')


class FarmPilot:
    """Use a fresh test directory. The caller supplies trusted policy, consent and time."""

    def __init__(self, directory, *, clock_ms, allowed, consented):
        self.path = Path(directory) / 'goods-simulation.sqlite3'
        self.clock, self.allowed, self.consented = clock_ms, allowed, consented
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS lots(
                    farm TEXT, lot TEXT, product TEXT NOT NULL, opening TEXT NOT NULL,
                    PRIMARY KEY(farm,lot));
                CREATE TABLE IF NOT EXISTS orders(
                    farm TEXT, buyer TEXT, task TEXT, lot TEXT NOT NULL, channel TEXT NOT NULL,
                    payload TEXT NOT NULL, units INTEGER NOT NULL, expires INTEGER NOT NULL,
                    state TEXT NOT NULL, free_at_decision INTEGER NOT NULL,
                    PRIMARY KEY(farm,buyer,task));
                CREATE INDEX IF NOT EXISTS usage ON orders(farm,lot,state);
                CREATE TABLE IF NOT EXISTS reviews(
                    farm TEXT, proof TEXT, buyer TEXT NOT NULL, task TEXT NOT NULL,
                    reviewer TEXT NOT NULL, outcome TEXT NOT NULL, at_ms INTEGER NOT NULL,
                    PRIMARY KEY(farm,proof), UNIQUE(farm,buyer,task));
            """)

    @contextmanager
    def _transaction(self, farm, actor, operation, *, consent_lot=None, timeout_ms=5000):
        identifier(farm)
        identifier(actor)
        end = time.monotonic() + timeout_ms / 1000

        def check():
            if self.allowed(farm, actor, operation) is not True:
                raise PermissionError('operation denied')
            if consent_lot and self.consented(farm, actor, consent_lot) is not True:
                raise PermissionError('consent required')
            if time.monotonic() >= end:
                raise TimeoutError('time budget exceeded')

        check()
        with closing(sqlite3.connect(self.path, timeout=timeout_ms / 1000)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            check()
            now = self.clock()
            integer(now, MAX_TIME)
            db.execute("UPDATE orders SET state='expired' WHERE farm=? AND state='held' AND expires<=?",
                       (farm, now))
            yield db, now
            check()  # Roll back all writes if the grant was withdrawn while processing.

    def record(self, stock, *, farm, operator):
        """One immutable opening per farm and lot. Replaying cannot replenish a sold batch."""
        _validate_stock(stock)
        payload = _encode(stock)
        with self._transaction(farm, operator, 'stock.record') as (db, now):
            if not stock['measured_ms'] <= now < stock['until_ms']:
                raise ValueError('stock not current')
            key = farm, stock['lot']
            prior = db.execute('SELECT opening FROM lots WHERE farm=? AND lot=?', key).fetchone()
            if prior and prior[0] != payload:
                raise TaskConflict('lot already recorded')
            if not prior:
                db.execute('INSERT INTO lots VALUES(?,?,?,?)', (*key, stock['product'], payload))

    @staticmethod
    def _balance(db, farm, lot, now):
        row = db.execute('SELECT opening FROM lots WHERE farm=? AND lot=?', (farm, lot)).fetchone()
        if not row:
            raise ValueError('missing stock')
        stock = json.loads(row[0])
        if not stock['measured_ms'] <= now < stock['until_ms']:
            raise ValueError('stock not current')
        held, issued = db.execute("""
            SELECT coalesce(sum(CASE WHEN state='held' THEN units ELSE 0 END),0),
                   coalesce(sum(CASE WHEN state='fulfilled' THEN units ELSE 0 END),0)
            FROM orders WHERE farm=? AND lot=?""", (farm, lot)).fetchone()
        free = stock['collected'] - stock['committed'] - stock['family'] - stock['waste'] - held - issued
        return dict(stock, held=held, issued=issued, free=free, pack=PRODUCTS[stock['product']])

    def snapshot(self, lot, *, farm, operator):
        identifier(lot)
        with self._transaction(farm, operator, 'stock.read') as (db, now):
            return self._balance(db, farm, lot, now)

    def hold(self, task, *, farm, buyer, channel):
        """A retry may switch transport, but must preserve the entire original task."""
        body = parse_task(task, farm, buyer, (HOLD,))
        keys(body, 'simulation', 'lot', 'product', 'pack', 'packs', 'expires_ms')
        identifier(body['lot'])
        integer(body['packs'], 100_000)
        integer(body['pack'], 500)
        integer(body['expires_ms'], MAX_TIME)
        if channel not in ('telegram', 'site') or body['product'] not in tuple(PRODUCTS):
            raise ValueError('invalid route or product')
        if PRODUCTS[body['product']] != body['pack']:
            raise ValueError('wrong unit size')
        key = farm, buyer, task['task_id']
        payload, budget = _encode(task), task['budget']
        with self._transaction(farm, buyer, HOLD, consent_lot=body['lot'],
                               timeout_ms=budget['max_runtime_ms']) as (db, now):
            old = db.execute('SELECT * FROM orders WHERE farm=? AND buyer=? AND task=?', key).fetchone()
            if old:
                if old['payload'] != payload:
                    raise TaskConflict('order changed')
                state, free = old['state'], old['free_at_decision']
            else:
                stock = self._balance(db, farm, body['lot'], now)
                if body['product'] != stock['product']:
                    raise ValueError('wrong lot')
                if not now < body['expires_ms'] <= min(now + 900_000, stock['until_ms']):
                    raise ValueError('invalid hold deadline')
                units = body['pack'] * body['packs']
                free = stock['free'] // stock['pack']
                state = 'held' if body['packs'] <= free else 'insufficient'
                db.execute('INSERT INTO orders VALUES(?,?,?,?,?,?,?,?,?,?)',
                           (*key, body['lot'], channel, payload, units, body['expires_ms'], state, free))
            result = dict(simulation=True, task_id=key[2], state=state)
            if state == 'insufficient':
                result['available_packs_at_decision'] = free
            if state == 'held':
                result.update(packs=body['packs'], expires_ms=body['expires_ms'])
            if len(json.dumps(result).encode()) > budget['max_output_bytes']:
                raise ValueError('output budget exceeded')
            if state == 'held' and self.clock() >= body['expires_ms']:
                raise TimeoutError('hold elapsed during decision')
            return result

    def review(self, *, farm, operator, buyer, order, proof, outcome):
        """Operator-only acknowledgement. A cancellation never creates positive history."""
        for name in (buyer, order, proof):
            identifier(name)
        if outcome not in ('fulfilled', 'cancelled') or operator == buyer:
            raise PermissionError('independent reviewer required')
        key = farm, buyer, order
        with self._transaction(farm, operator, 'stock.' + outcome) as (db, now):
            previous = db.execute('SELECT buyer,task,reviewer,outcome FROM reviews WHERE farm=? AND proof=?',
                                  (farm, proof)).fetchone()
            if previous:
                if tuple(previous) != (buyer, order, operator, outcome):
                    raise TaskConflict('proof already used')
                return outcome
            row = db.execute('SELECT lot,state,expires FROM orders WHERE farm=? AND buyer=? AND task=?',
                             key).fetchone()
            if not row or row['state'] != 'held':
                return 'unavailable'
            if outcome == 'fulfilled':
                if (self.allowed(farm, buyer, HOLD) is not True or
                        self.consented(farm, buyer, row['lot']) is not True):
                    raise PermissionError('consent required')
                self._balance(db, farm, row['lot'], now)
            db.execute('INSERT INTO reviews VALUES(?,?,?,?,?,?,?)',
                       (farm, proof, buyer, order, operator, outcome, now))
            db.execute('UPDATE orders SET state=? WHERE farm=? AND buyer=? AND task=?', (outcome, *key))
            if outcome == 'fulfilled':
                if (self.allowed(farm, buyer, HOLD) is not True or
                        self.consented(farm, buyer, row['lot']) is not True):
                    raise PermissionError('consent withdrawn')
                if self.clock() >= row['expires']:
                    raise TimeoutError('hold elapsed during review')
            return outcome

    def experience(self, lot, buyers, *, farm, operator):
        """Return bounded counts for consented buyers of the same product in this farm."""
        identifier(lot)
        if type(buyers) is not list or len(buyers) > 32:
            raise ValueError('invalid shortlist')
        for buyer in buyers:
            identifier(buyer)
        with self._transaction(farm, operator, 'stock.read') as (db, now):
            product = self._balance(db, farm, lot, now)['product']
            result = {}
            for buyer in set(buyers):
                if self.consented(farm, buyer, lot) is not True:
                    continue
                count, = db.execute("""
                    SELECT count(*) FROM reviews r JOIN orders o USING(farm,buyer,task)
                    JOIN lots l USING(farm,lot)
                    WHERE r.farm=? AND r.buyer=? AND l.product=? AND r.outcome='fulfilled'
                    AND r.at_ms BETWEEN ? AND ?""",
                    (farm, buyer, product, now - 30 * DAY, now)).fetchone()
                if count:
                    result[buyer] = count
            return result
