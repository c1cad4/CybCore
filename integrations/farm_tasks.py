"""Shared validation for the offline farm profiles of Agent Task v1."""
import json
import re


_ID = re.compile('[a-zA-Z0-9_-]{1,64}')


class TaskConflict(ValueError):
    """The caller must choose a new task id for different terms."""


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate input key')
    return obj


def keys(obj, *names):
    if type(obj) is not dict or obj.keys() != set(names):
        raise ValueError('invalid fields')


def identifier(value):
    if type(value) is not str or not _ID.fullmatch(value):
        raise ValueError('invalid identifier')


def integer(n, maximum):
    if type(n) is not int or not 1 <= n <= maximum:
        raise ValueError('out of range')


def parse_task(task, farm, actor, operations):
    keys(task, 'version', 'task_id', 'issuer', 'assignee', 'capability', 'input', 'budget')
    integer(task['version'], 1)
    for name in (farm, actor, task['task_id']):
        identifier(name)
    if task['assignee'] != farm or task['issuer'] != actor or task['capability'] not in operations:
        raise PermissionError('wrong route, actor or operation')
    budget = task['budget']
    keys(budget, 'max_runtime_ms', 'max_output_bytes')
    integer(budget['max_runtime_ms'], 5000)
    integer(budget['max_output_bytes'], 65536)
    raw = task['input']
    if type(raw) is not str or len(raw) > 1024 or len(raw.encode()) > 1024:
        raise ValueError('invalid input size')
    body = json.loads(raw, object_pairs_hook=unique)
    if type(body) is not dict or body.get('simulation') is not True:
        raise ValueError('simulation only')
    return body
