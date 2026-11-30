"""MISP's MispQL conformance suite, replayed on mispql.

MISP owns the suite; tests/conformance/ is a copy of it, taken at the MISP commit its
ORIGIN file names, and tools/sync_conformance.py refreshes it. A change to the language
goes into both implementations, its cases into MISP's suite, and the copy is synced in
the same change.

The cases are compared as MISP's own test compares them: as decoded JSON, with key order
and types. mispql's error messages are not compared: MISP's are fixed texts.
"""
import json
from dataclasses import fields
from pathlib import Path

import pytest

import mispql
from mispql import compiler, output, replies

SUITE = Path(__file__).parent / 'conformance'

KINDS = {
    mispql.SearchPlan: 'search', mispql.CountPlan: 'count', mispql.DescribePlan: 'describe',
    mispql.ShowTablesPlan: 'show_tables', mispql.ShowDatabasesPlan: 'show_databases',
    mispql.UsePlan: 'use', mispql.WhoamiPlan: 'whoami',
}

# Where mispql knowingly answers otherwise than the copy, and why: (part of the suite, case)
# -> reason. Strict, so the case fails once a sync settles it; a case the suite no longer
# has fails test_known_differences_are_in_the_suite. Either way, the entry goes.
SORT_NAMES = "ORDER BY takes MISP's own sort names in mispql; MISP's suite still refuses them"
KNOWN = {
    ('errors', 'SELECT * FROM events ORDER BY info LIMIT 1'): SORT_NAMES,
    ('errors', 'SELECT * FROM attributes ORDER BY Event.publish_timestamp LIMIT 1'): SORT_NAMES,
    ('errors', "SELECT * FROM events WHERE info = '\U0001f9a0' ORDER BY info LIMIT 1"): SORT_NAMES,
}


def _load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _cases(part, found):
    """pytest params from (case, id, values), the known differences marked."""
    return [pytest.param(*values, id=id_,
                         marks=[pytest.mark.xfail(strict=True, reason=KNOWN[part, case])]
                         if (part, case) in KNOWN else [])
            for case, id_, values in found]


def _compile_cases():
    return _cases('compile', [(path.stem, path.stem, (path,)) for path in sorted(SUITE.glob('compile/*.mql'))])


def _error_cases():
    return _cases('errors', [(case['statement'], f'{i:03d}', (case,))
                             for i, case in enumerate(_load(SUITE / 'errors.json'))])


def _server_error_cases():
    return _cases('server_errors', [(path.stem, path.stem, (_load(path),))
                                    for path in sorted(SUITE.glob('server_errors/*.json'))])


def _locate_cases():
    return _cases('locate', [(f'{i:03d}', f'{i:03d}', (case,)) for i, case in enumerate(_load(SUITE / 'locate.json'))])


def _rows_cases():
    return _cases('rows', [(path.stem, path.stem, (_load(path),)) for path in sorted(SUITE.glob('rows/*.json'))])


def _canon(value):
    """Decoded JSON in a form == compares strictly: objects keep their key order, and 1,
    1.0 and true stay apart."""
    if isinstance(value, dict):
        return ('{}', [(key, _canon(item)) for key, item in value.items()])
    if isinstance(value, list):
        return ('[]', [_canon(item) for item in value])
    return (type(value).__name__, value)


def _same(actual, expected, step=''):
    # Through JSON, as MISP would get it (tuples become lists); == first, for a readable diff.
    actual = json.loads(json.dumps(actual))
    assert actual == expected, step
    assert _canon(actual) == _canon(expected), f'{step}: same values, but not the same key order or types'


def _span(text, start, end):
    return {'start': start, 'end': end, 'fragment': text[start:end]}


def _plan(text, statement):
    plan = statement.plan
    data = {'kind': KINDS[type(plan)], 'start': statement.start, 'end': statement.end}
    data.update({f.name: getattr(plan, f.name) for f in fields(plan) if f.name != 'spans'})
    data['spans'] = {path: _span(text, *offsets) for path, offsets in plan.spans.items()}
    return data


def _one(text):
    [statement] = mispql.compile(text)
    return statement


def test_language_version():
    assert (SUITE / 'VERSION').read_text(encoding='utf-8').strip() == compiler.LANGUAGE


def test_origin_names_a_misp_commit():
    name, commit, path = (SUITE / 'ORIGIN').read_text(encoding='utf-8').split()
    assert (name, len(commit), path) == ('MISP', 40, 'app/Test/MispQL')


def test_known_differences_are_in_the_suite():
    present = {('compile', path.stem) for path in SUITE.glob('compile/*.mql')}
    present |= {('errors', case['statement']) for case in _load(SUITE / 'errors.json')}
    present |= {('server_errors', path.stem) for path in SUITE.glob('server_errors/*.json')}
    present |= {('locate', f'{i:03d}') for i, _ in enumerate(_load(SUITE / 'locate.json'))}
    present |= {('rows', path.stem) for path in SUITE.glob('rows/*.json')}
    assert set(KNOWN) <= present, 'a known difference names a case the suite no longer has: remove it'


@pytest.mark.parametrize('mql', _compile_cases())
def test_compile(mql):
    # newline='': a script's line ends are part of its offsets.
    with open(mql, encoding='utf-8', newline='') as f:
        text = f.read()
    expected = _load(mql.with_suffix('.json'))['statements']
    _same([_plan(text, statement) for statement in mispql.compile(text)], expected)


@pytest.mark.parametrize('case', _error_cases())
def test_error(case):
    text = case['statement']
    with pytest.raises(mispql.MispQLError) as raised:
        mispql.compile(text)
    error = raised.value
    assert (error.code, error.start, error.end) == (case['code'], case['start'], case['end']), error.message
    assert text[error.start:error.end] == case['fragment']


@pytest.mark.parametrize('case', _server_error_cases())
def test_server_error_paths(case):
    text = case['statement']
    statement = _one(text)
    _same(statement.plan.body, case['body'], 'body')
    errors = case['reply']['errors']
    located = replies.QueryErrors(errors).located(statement.plan, statement)
    _same({error['path']: _span(text, place.start, place.end) for error, place in zip(errors, located)},
          case['located'])


@pytest.mark.parametrize('case', _locate_cases())
def test_locate(case):
    text = case['statement']
    place = _one(text).plan.locate(case['path'])
    _same(place and _span(text, *place), case['located'])


@pytest.mark.parametrize('case', _rows_cases())
def test_rows(case):
    """The keys present in a case are the steps it checks."""
    plan = _one(case['statement']).plan if 'statement' in case else None
    steps = 0
    if 'reply' in case:
        reply = replies._Reply(200, {}, json.dumps(case['reply']))
        _same(replies._rows(plan, reply), case['rows'], 'unwrapping')
        steps += 1
    if 'rows' in case and 'flat' in case:
        _same([mispql.flatten(row) for row in case['rows']], case['flat'], 'flattening')
        steps += 1
    if 'flat' in case and 'columns' in case:
        columns, warnings = output._project(plan, case['flat'])
        _same(columns, case['columns'], 'columns')
        _same([output._cells(row, columns) for row in case['flat']], case['cells'], 'cells')
        _same(warnings, case['warnings'], 'warnings')
        steps += 1
    assert steps, 'the case checks no step'
