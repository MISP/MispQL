"""Export mispql's test cases as data, for MISP's MispQL conformance suite.

    python tools/export_spec.py --out DIR

Runs the tests of the language, records what they hand to mispql (statements to parse,
rows to render, MISP replies to unwrap, error paths to place) and writes each case, with
mispql's answer to it, into DIR, which must be empty or absent. README.md in DIR lists
the files. Needs mispql's development dependencies: pip install -e '.[dev]'.
"""
import argparse
import copy
import json
import re
import sys
import unicodedata
from dataclasses import fields
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TESTS = REPO / 'tests'
sys.path.insert(0, str(REPO))

try:
    import pytest
except ImportError:
    sys.exit("export_spec.py: needs pytest: pip install -e '.[dev]'")

import mispql  # noqa: E402
from mispql import client, compiler, lexer, output, parser  # noqa: E402
from mispql.errors import MispQLError  # noqa: E402

LANGUAGE = '1.0'
TEST_FILES = ('test_lexer.py', 'test_parser.py', 'test_compiler.py', 'test_output.py', 'test_client.py',
              'test_site.py')
KINDS = {
    compiler.SearchPlan: 'search', compiler.CountPlan: 'count', compiler.DescribePlan: 'describe',
    compiler.ShowTablesPlan: 'show_tables', compiler.ShowDatabasesPlan: 'show_databases',
    compiler.UsePlan: 'use', compiler.WhoamiPlan: 'whoami',
}
# The length limit's own cases are a megabyte each: left out, MISP tests its limit itself.
LONGEST = 1 << 16

# The functions as mispql defines them, before the recorder wraps them.
parse, compile_statement, tokenize = parser.parse, compiler.compile_statement, lexer.tokenize
write, flatten, columns, all_columns, cells = (output.write, output.flatten, output._columns,
                                               output._all_columns, output._cells)
unwrap, post, locate = client.Client.rows, client.Client.post, compiler.Plan.locate

README = f"""\
# MispQL {LANGUAGE} conformance cases

Exported from mispql 1.x's tests. Every offset (`start`, `end`) counts Unicode code
points of the statement text; `fragment` is the text between them. Compare the JSON as
decoded data, not as text.

- `VERSION`: the language version.
- `compile/<case>.mql`: a statement, or a script of several. Some hold characters an
  editor may change unseen (no-break spaces, combining accents): edit them with care.
- `compile/<case>.json`: `statements`, one plan per statement, in order: `kind`
  (`search`, `count`, `describe`, `show_tables`, `show_databases`, `use`, `whoami`),
  the statement's `start` and `end`, the plan's fields, and `spans`: the text each path
  of the request body comes from (`<unknown>` names the field of a condition).
- `errors.json`: statements refused before anything is sent. `code`, `start` and `end`
  are binding; `mispql_message` is mispql's wording, which quotes the input where MISP's
  messages do not. The first error of the script is the one recorded: every statement is
  parsed before any is compiled. Not exported, as each case is a megabyte: a text longer
  than 1048576 code points is refused before the lexer runs (`limit_exceeded`, from
  offset 1048576 to the end of the text).
- `server_errors/<case>.json`: a statement, the `body` it compiles to, MISP's 400 `reply`
  to that body, and `located`: the text each error path of the reply points at.
- `locate.json`: an error `path` and the text it points at, through the longest prefix
  of the path that the plan knows; `null` where none is known (mispql then points at the
  whole statement).
- `rows/<case>.json`: what happens to MISP's rows. The keys present are the steps the
  case checks:
  - `reply`, MISP's answer, gives `rows`: its `response` holds the rows under the table's
    row key, or is a list of objects each holding one row under the row key, whose other
    keys join the row unless the row has them already;
  - `rows` flattened give `flat`: nested objects become dotted keys (an empty one leaves
    none), a list under a `Tag` key, at any depth, the names of its tags; other lists are
    kept when not empty and holding no object or list, and are left out otherwise;
  - `flat` gives the header `columns`, the `cells` and the `warnings`. The columns wanted
    are the statement's column list or, for `FORMAT table` without one, the table's
    default columns; each is spelled as the rows first spell it, matched without regard
    to case. For `FORMAT flat` without a column list, the header is every key of `flat`
    in the order first seen. `cells` holds, per row, the value under each header column
    (matched without regard to case) or null. `warnings` come with a column list only,
    when there are rows: `no row has a column <name>` for each column no row has.
- `source` names the mispql test a case comes from.
"""


class Recorder:
    """A pytest plugin noting, test by test, what the tests hand to mispql."""

    def __init__(self):
        self.test = None
        self.modules = {}
        self.parsed = []  # (test, text)
        self.written = []  # (test, text, plan, rows, header, warnings)
        self.flattened = []  # (test, row): flatten() called by a test itself
        self.unwrapped = []  # (test, text, reply, rows)
        self.located = []  # (test, text, path, span)
        # Statements and plans by id(), with the text they come from; holding the objects
        # keeps the ids from being reused.
        self.texts = {}
        self.header = None
        self.writing = False
        self.response = None

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_protocol(self, item):
        self.test = f'{item.path.name}::{item.originalname}'
        self.modules[item.path.name] = item.module
        if self.test == 'test_lexer.py::test_errors':
            # Lexer cases are fragments, not statements: only their errors are the
            # statement's errors too, since the lexer reads all of the text first.
            self.parsed.append((self.test, item.callspec.params['text']))
        yield
        self.test = None

    def text_of(self, obj):
        return self.texts.get(id(obj), (None, None))[1]

    def install(self):
        """Wrap mispql's functions; done before the tests import them."""
        recorder = self

        def parse_(text):
            if recorder.test:
                recorder.parsed.append((recorder.test, text))
            statements = parse(text)
            for statement in statements:
                recorder.texts[id(statement)] = (statement, text)
            return statements

        def compile_statement_(statement):
            plan = compile_statement(statement)
            recorder.texts[id(plan)] = (plan, recorder.text_of(statement))
            return plan

        def write_(plan, result, out):
            recorder.header, recorder.writing = None, True
            try:
                warnings = write(plan, result, out)
            finally:
                recorder.writing = False
            if recorder.test and isinstance(plan, compiler.SearchPlan) and plan.output != 'verbatim':
                recorder.written.append((recorder.test, recorder.text_of(plan), plan, copy.deepcopy(result),
                                         recorder.header, warnings))
            return warnings

        def flatten_(row, prefix=''):
            if recorder.test and not recorder.writing and not prefix:
                recorder.flattened.append((recorder.test, copy.deepcopy(row)))
            return flatten(row, prefix)

        def columns_(flat_rows, wanted):
            recorder.header, warnings = columns(flat_rows, wanted)
            return recorder.header, warnings

        def all_columns_(flat_rows):
            recorder.header = all_columns(flat_rows)
            return recorder.header

        def post_(self, endpoint, body, stream=False):
            recorder.response = post(self, endpoint, body, stream)
            return recorder.response

        def unwrap_(self, plan, body):
            rows = unwrap(self, plan, body)
            if recorder.test:
                # A copy: the caller may extend the list with the next page.
                recorder.unwrapped.append((recorder.test, recorder.text_of(plan), recorder.response.json(),
                                           copy.deepcopy(rows)))
            return rows

        def locate_(self, path):
            span = locate(self, path)
            if recorder.test:
                recorder.located.append((recorder.test, recorder.text_of(self), path, span))
            return span

        parser.parse, compiler.compile_statement = parse_, compile_statement_
        output.write, output.flatten, output._columns, output._all_columns = write_, flatten_, columns_, all_columns_
        client.Client.post, client.Client.rows, compiler.Plan.locate = post_, unwrap_, locate_

    @staticmethod
    def uninstall():
        parser.parse, compiler.compile_statement = parse, compile_statement
        output.write, output.flatten, output._columns, output._all_columns = write, flatten, columns, all_columns
        client.Client.post, client.Client.rows, compiler.Plan.locate = post, unwrap, locate


def pipeline(text):
    """Each statement with its plan, or the first MispQLError: what mispql checks before sending."""
    return [(statement, compile_statement(statement)) for statement in parse(text)]


def span(text, start, end):
    return {'start': start, 'end': end, 'fragment': text[start:end]}


def plan_data(text, statement, plan):
    data = {'kind': KINDS[type(plan)], 'start': statement.start, 'end': statement.end}
    data.update({f.name: getattr(plan, f.name) for f in fields(plan) if f.name != 'spans'})
    data['spans'] = {path: span(text, *offsets) for path, offsets in plan.spans.items()}
    return data


class Names:
    """File names from test names: test_parser.py::test_precedence -> parser_precedence_01."""

    def __init__(self):
        self.counts = {}

    def __call__(self, test):
        module, function = test.split('::')
        stem = f'{module.removeprefix("test_").removesuffix(".py")}_{function.removeprefix("test_")}'
        self.counts[stem] = self.counts.get(stem, 0) + 1
        return f'{stem}_{self.counts[stem]:02d}'


def statements_and_errors(recorder):
    """compile/ and errors.json: the goldens, then every other text a test parsed, once."""
    compiled, errors, seen, name = {}, [], set(), Names()
    for path in sorted((TESTS / 'golden').glob('*.mql')):
        text = path.read_text(encoding='utf-8')
        compiled[path.stem] = (text, [plan_data(text, *pair) for pair in pipeline(text)], None)
        seen.add(text)
    for test, text in recorder.parsed:
        if text in seen or len(text) > LONGEST:
            continue
        seen.add(text)
        try:
            pairs = pipeline(text)
        except MispQLError as e:
            if test.startswith('test_lexer.py'):
                with pytest.raises(MispQLError) as lexed:
                    tokenize(text)
                assert vars(lexed.value) == vars(e), text
            errors.append({'statement': text, 'code': e.code, **span(text, e.start, e.end),
                           'mispql_message': e.message, 'source': test})
            continue
        compiled[name(test)] = (text, [plan_data(text, *pair) for pair in pairs], test)
    return compiled, errors


def server_errors(recorder):
    """server_errors/: the captured replies, with the text test_compiler.py expects each path to point at."""
    found = {}
    for case, expected in sorted(recorder.modules['test_compiler.py'].LOCATED.items()):
        capture = json.loads((TESTS / 'server_errors' / f'{case}.json').read_text(encoding='utf-8'))
        text = capture['statement']
        [(_, plan)] = pipeline(text)
        assert plan.body == capture['body'], case
        located = {error['path']: span(text, *plan.locate(error['path'])) for error in capture['reply']['errors']}
        assert {path: place['fragment'] for path, place in located.items()} == expected, case
        found[case] = {**capture, 'located': located, 'source': 'test_compiler.py::test_server_error_paths'}
    return found


def located_paths(recorder):
    """locate.json: the paths test_locate places on its statement."""
    found = []
    for test, text, path, place in recorder.located:
        if test == 'test_compiler.py::test_locate':
            entry = {'statement': text, 'path': path, 'located': place and span(text, *place), 'source': test}
            if entry not in found:
                found.append(entry)
    return found


def rows(recorder):
    """rows/: replies unwrapped, rows flattened, rows rendered on columns."""
    cases = []
    for test, text, reply, unwrapped in recorder.unwrapped:
        cases.append((test, {'statement': text, 'reply': reply, 'rows': unwrapped}))
    for test, row in recorder.flattened:
        cases.append((test, {'rows': [row], 'flat': [flatten(row)]}))
    for test, text, plan, found, header, warnings in recorder.written:
        if header is None:
            continue  # SELECT * as JSON: the rows as MISP sent them, nothing to check
        flat = [flatten(row) for row in found]
        cases.append((test, {'statement': text, 'rows': found, 'flat': flat, 'columns': header,
                             'cells': [cells(row, header) for row in flat], 'warnings': warnings}))
    unique, seen, name = {}, set(), Names()
    for test, case in cases:
        if case.get('statement') is not None and len(pipeline(case['statement'])) != 1:
            continue
        key = json.dumps(case, sort_keys=True)
        if key not in seen:
            seen.add(key)
            unique[name(test)] = {**case, 'source': test}
    return unique


# JSON keeps these as \u escapes: separators, controls and combining marks would be hard to
# see in a file, and an editor could change them unseen.
HIDDEN = re.compile(r'[^\x20-\x7e\n]')


def dump(data):
    text = json.dumps(data, indent=2, ensure_ascii=False)
    return HIDDEN.sub(_escape, text) + '\n'


def _escape(match):
    c = match.group()
    if c.isprintable() and not unicodedata.category(c).startswith('M'):
        return c
    return json.dumps(c)[1:-1]


def main():
    arguments = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    arguments.add_argument('--out', required=True, type=Path, help='the directory to write; empty or absent')
    out = arguments.parse_args().out
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        sys.exit(f'export_spec.py: {out} is not an empty directory')
    if not Path(mispql.__file__).resolve().is_relative_to(REPO):
        sys.exit(f'export_spec.py: mispql is imported from {mispql.__file__}, not from {REPO}')

    recorder = Recorder()
    recorder.install()
    try:
        status = pytest.main([*(str(TESTS / name) for name in TEST_FILES), '-q', '-p', 'no:cacheprovider'],
                             plugins=[recorder])
    finally:
        recorder.uninstall()
    if status != 0:
        sys.exit('export_spec.py: the tests failed; nothing written')

    compiled, errors = statements_and_errors(recorder)
    replies, located, row_cases = server_errors(recorder), located_paths(recorder), rows(recorder)

    for directory in ('compile', 'server_errors', 'rows'):
        (out / directory).mkdir(parents=True)
    (out / 'VERSION').write_text(f'{LANGUAGE}\n', encoding='utf-8')
    (out / 'README.md').write_text(README, encoding='utf-8')
    for case, (text, statements, source) in compiled.items():
        (out / 'compile' / f'{case}.mql').write_text(text, encoding='utf-8', newline='')
        data = {'statements': statements, **({'source': source} if source else {})}
        (out / 'compile' / f'{case}.json').write_text(dump(data), encoding='utf-8')
    (out / 'errors.json').write_text(dump(errors), encoding='utf-8')
    (out / 'locate.json').write_text(dump(located), encoding='utf-8')
    for directory, cases in (('server_errors', replies), ('rows', row_cases)):
        for case, data in cases.items():
            (out / directory / f'{case}.json').write_text(dump(data), encoding='utf-8')
    print(f'{out}: {len(compiled)} compile cases, {len(errors)} errors, {len(replies)} server errors, '
          f'{len(located)} located paths, {len(row_cases)} rows cases')


if __name__ == '__main__':
    main()
