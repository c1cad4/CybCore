"""Offline Agent Task v1 pilot. Four synthetic hives, two rental terms.

The caller supplies the route, authenticated actor, policy and simulation clock.
There is no network transport, order fulfilment or payment capability here.
"""
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import time

HOLD = 'farm.hives.hold'
CANCEL = 'farm.hives.cancel'
TERMS = {'hive2': 2, 'hive3': 3}
HIVES = (1, 2, 3, 4)
FARM_ZONE = timezone(timedelta(hours=10))
MAX_HOLD_MS = 15 * 60_000
_ID = re.compile('[a-zA-Z0-9_-]{1,64}')


class TaskConflict(ValueError):
    """The caller must choose a new task id for different terms."""


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate input key')
    return obj


def _keys(obj, *names):
    if type(obj) is not dict or obj.keys() != set(names):
        raise ValueError('invalid fields')


def _identifier(value):
    if type(value) is not str or not _ID.fullmatch(value):
        raise ValueError('invalid identifier')


def _integer(n, maximum):
    if type(n) is not int or not 1 <= n <= maximum:
        raise ValueError('out of range')


def _validate(task, farm, actor):
    _keys(task, 'version', 'task_id', 'issuer', 'assignee', 'capability', 'input', 'budget')
    _integer(task['version'], 1)
    for name in (farm, actor, task['task_id']):
        _identifier(name)
    if task['assignee'] != farm or task['issuer'] != actor or task['capability'] not in (HOLD, CANCEL):
        raise PermissionError('wrong route, actor or operation')
    budget = task['budget']
    _keys(budget, 'max_runtime_ms', 'max_output_bytes')
    _integer(budget['max_runtime_ms'], 5000)
    _integer(budget['max_output_bytes'], 65536)
    raw = task['input']
    if type(raw) is not str or len(raw) > 1024 or len(raw.encode()) > 1024:
        raise ValueError('invalid input size')
    body = json.loads(raw, object_pairs_hook=_unique)
    if type(body) is not dict or body.get('simulation') is not True:
        raise ValueError('simulation only')
    if task['capability'] == CANCEL:
        _keys(body, 'simulation', 'hold_id')
        _identifier(body['hold_id'])
    else:
        _keys(body, 'simulation', 'offer', 'start', 'quantity', 'expires_ms')
        if type(body['offer']) is not str or body['offer'] not in TERMS:
            raise ValueError('unknown offer')
        _integer(body['quantity'], len(HIVES))
        _integer(body['expires_ms'], 2**53 - 1)
        if type(body['start']) is not str:
            raise ValueError('invalid start')
        start = date.fromisoformat(body['start'])
        if start.isoformat() != body['start'] or start.year > 9996:
            raise ValueError('invalid start')
        # An anniversary of Feb 29 falls on Feb 28 in a non-leap year.
        year = start.year + TERMS[body['offer']]
        try:
            end = start.replace(year=year)
        except ValueError:
            end = start.replace(year=year, day=28)
        body['end'] = end.isoformat()
    return body


class HivePilot:
    """One SQLite writer serializes selection and allocation across processes."""

    def __init__(self, directory, *, clock_ms, allowed):
        self.path = Path(directory) / 'hive-simulation.sqlite3'
        self.clock = clock_ms
        self.allowed = allowed
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS requests(
                    farm TEXT, actor TEXT, task TEXT, payload TEXT NOT NULL, receipt TEXT NOT NULL,
                    PRIMARY KEY(farm,actor,task));
                CREATE TABLE IF NOT EXISTS slots(
                    farm TEXT, actor TEXT, task TEXT, hive INTEGER, start TEXT NOT NULL,
                    end TEXT NOT NULL, expires INTEGER NOT NULL, state TEXT NOT NULL,
                    PRIMARY KEY(farm,actor,task,hive));
                CREATE INDEX IF NOT EXISTS availability ON slots(farm,state,start,end);
            """)

    def execute(self, task, *, farm, actor):
        """Return a simulation receipt. Process-local policy must explicitly allow each call."""
        started = time.monotonic()
        body = _validate(task, farm, actor)
        key = (farm, actor, task['task_id'])
        op = task['capability']
        seconds = task['budget']['max_runtime_ms'] / 1000
        payload = json.dumps(task, sort_keys=True, separators=(',', ':'))

        def check_access():
            if self.allowed(farm, actor, op) is not True:
                raise PermissionError('operation not allowed')
            if time.monotonic() - started >= seconds:
                raise TimeoutError('simulation time budget exceeded')

        check_access()
        with closing(sqlite3.connect(self.path, timeout=seconds)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            check_access()  # permission may have changed while waiting for the writer
            now = self.clock()
            _integer(now, 253402214399999)
            old = db.execute('SELECT payload, receipt FROM requests WHERE farm=? AND actor=? AND task=?',
                             key).fetchone()
            if old and payload != old[0]:
                raise TaskConflict('task id already used with different input')
            # Persist expiry so an older clock cannot resurrect a released slot.
            db.execute("UPDATE slots SET state='expired' WHERE farm=? AND state='held' AND expires<=?",
                       (farm, now))
            if old:
                result = json.loads(old[1])
                if result['state'] == 'held':
                    result['state'], = db.execute(
                        'SELECT state FROM slots WHERE farm=? AND actor=? AND task=? LIMIT 1', key
                    ).fetchone()
            else:
                if op == CANCEL:
                    changed = db.execute("""UPDATE slots SET state='cancelled'
                        WHERE farm=? AND actor=? AND task=? AND state='held'""",
                                         (farm, actor, body['hold_id'])).rowcount
                    decision = {'state': 'cancelled' if changed else 'unavailable'}
                else:
                    decision = self._hold(db, key, body, now)
                result = {'simulation': True, 'task_id': key[2], **decision}
                db.execute('INSERT INTO requests VALUES(?,?,?,?,?)', (*key, payload, json.dumps(result)))
            if len(json.dumps(result).encode()) > task['budget']['max_output_bytes']:
                raise ValueError('simulation output budget exceeded')
            check_access()  # any failure rolls back slots and receipt together
            return result

    @staticmethod
    def _hold(db, key, body, now):
        expires = body['expires_ms']
        today = datetime.fromtimestamp(now // 1000, FARM_ZONE).date().isoformat()
        if body['start'] < today or not now < expires <= now + MAX_HOLD_MS:
            raise ValueError('stale start or invalid hold deadline')
        # Both terms use the same physical slots. Adjacent half-open intervals are fine.
        busy = {row[0] for row in db.execute("""SELECT DISTINCT hive FROM slots
            WHERE farm=? AND state='held' AND start<? AND end>?""",
            (key[0], body['end'], body['start']))}
        free = [hive for hive in HIVES if hive not in busy]
        if len(free) < body['quantity']:
            return {'state': 'insufficient', 'available_at_decision': len(free)}
        chosen = free[:body['quantity']]
        db.executemany("INSERT INTO slots VALUES(?,?,?,?,?,?,?,'held')", [
            (*key, hive, body['start'], body['end'], expires) for hive in chosen
        ])
        return {'state': 'held', 'hives': chosen, 'start': body['start'],
                'end': body['end'], 'expires_ms': expires}
