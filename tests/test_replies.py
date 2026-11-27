import json
import subprocess
import sys

import pytest

import mispql
from mispql import (SUPPORT_CHECK, ClientError, Exchange, MispQLError, NoComplexQueries, QueryErrors, Request,
                    check_support, sends_query)

SUPPORTED = {'tables': {'attributes': {'endpoint': '/attributes/restSearch',
                                       'fields': {'id': {'type': 'int', 'operators': ['='], 'level': ['attribute']}},
                                       'sortable': ['id']}},
             'limits': {'max_depth': 5}}
# As MISP answers SUPPORT_CHECK: without complex queries, and to a key that may not use them.
NOT_FOUND = b'{"name": "Not Found", "message": "Not Found", "url": "/attributes/queryDescribe"}'
NO_PERMISSION = (b'{"name": "You do not have permission to use this functionality.", '
                 b'"message": "You do not have permission to use this functionality.", '
                 b'"url": "/attributes/queryDescribe"}')
JSON = {'Content-Type': 'application/json'}


def plan_of(text, **options):
    [statement] = mispql.compile(text, **options)
    return statement.plan


def converse(exchange, *replies):
    """Hands `replies` (status, headers, body) to the exchange; returns the requests it asked for."""
    asked = []
    for status, headers, body in replies:
        asked.append(exchange.request)
        exchange.receive(status, headers, body)
    return asked


def ok(body, headers=None):
    return 200, headers or JSON, body


def as_json(data):
    return json.dumps(data).encode()


def test_compile_keeps_each_statement_where_it_is():
    text = 'SELECT * FROM events LIMIT 1;\n  DESCRIBE tags'
    first, second = mispql.compile(text)
    assert (text[first.start:first.end], text[second.start:second.end]) == ('SELECT * FROM events LIMIT 1',
                                                                            'DESCRIBE tags')
    assert isinstance(first.plan, mispql.SearchPlan) and isinstance(second.plan, mispql.DescribePlan)
    assert first.node.limit.value == 1
    assert mispql.compile('-- nothing') == []
    with pytest.raises(MispQLError) as exc:
        mispql.compile('SELECT * FROM events LIMIT 1; SELECT * FROM nowhere LIMIT 1')
    assert exc.value.start == 44


def test_flatten_fetches_events_without_their_records():
    """flatten: the caller flattens the rows, which drops an event's attributes, objects and reports."""
    assert 'metadata' not in plan_of('SELECT * FROM events LIMIT 5').body
    assert plan_of('SELECT * FROM events LIMIT 5', flatten=True).body['metadata'] == 1
    assert plan_of('SELECT * FROM events LIMIT 5 FORMAT table').body['metadata'] == 1
    # MISP's own formats are passed on as MISP builds them; other tables have no metadata switch.
    assert 'metadata' not in plan_of('SELECT * FROM events LIMIT 5 FORMAT stix2', flatten=True).body
    assert 'metadata' not in plan_of('SELECT * FROM attributes LIMIT 5', flatten=True).body


def test_sends_query():
    assert sends_query(plan_of('SELECT * FROM events WHERE id = 1'))
    assert sends_query(plan_of('SELECT COUNT(*) FROM tags WHERE id > 0'))
    assert not sends_query(plan_of('SELECT * FROM events ORDER BY id LIMIT 1'))
    assert not sends_query(plan_of('DESCRIBE events'))
    assert not sends_query(plan_of('SHOW TABLES'))


def test_a_where_is_sent_only_once_misp_lists_its_tables():
    plan = plan_of("SELECT * FROM attributes WHERE type = 'md5' LIMIT 2")
    exchange = Exchange(plan)
    assert exchange.request == SUPPORT_CHECK == Request('GET', '/attributes/queryDescribe')
    asked = converse(exchange, ok(as_json(SUPPORTED)), ok(as_json({'response': {'Attribute': [{'id': '1'}]}})))
    assert asked == [SUPPORT_CHECK, Request('POST', '/attributes/restSearch', plan.body)]
    assert (exchange.done, exchange.result, exchange.supported, exchange.request) == (True, [{'id': '1'}], True, None)


@pytest.mark.parametrize('status, body, message', [
    (404, NOT_FOUND, 'this MISP does not support complex queries: it would ignore the WHERE and answer as if '
                     'there were none (/attributes/queryDescribe: HTTP 404: Not Found)'),
    (403, NO_PERMISSION, 'this key may not use complex queries, or this MISP does not support them '
                         '(/attributes/queryDescribe: HTTP 403: You do not have permission to use this '
                         'functionality.)'),
    (500, b'<pre class="cake-error">Warning</pre>',
     'cannot tell whether this MISP supports complex queries (/attributes/queryDescribe: HTTP 500)'),
    (200, b'{"tables": {}}',
     'cannot tell whether this MISP supports complex queries (/attributes/queryDescribe: unexpected answer)'),
    (200, b'<html>login</html>',
     'cannot tell whether this MISP supports complex queries (/attributes/queryDescribe: unexpected answer)'),
])
def test_no_where_reaches_a_misp_that_does_not_list_its_tables(status, body, message):
    exchange = Exchange(plan_of('SELECT COUNT(*) FROM events WHERE id = -1'))
    with pytest.raises(NoComplexQueries) as exc:
        exchange.receive(status, JSON, body)
    assert (str(exc.value), exc.value.status) == (message, status)
    assert isinstance(exc.value, ClientError)
    assert (exchange.request, exchange.done, exchange.supported) == (None, False, False)
    with pytest.raises(RuntimeError):
        exchange.receive(200, JSON, b'4291')
    with pytest.raises(NoComplexQueries):
        check_support(status, body)
    check_support(200, as_json(SUPPORTED))


def test_the_check_can_be_left_to_the_caller():
    plan = plan_of('SELECT COUNT(*) FROM attributes WHERE id > 0')
    exchange = Exchange(plan, check_support=False)
    assert converse(exchange, ok(b'12')) == [Request('POST', '/attributes/restSearch', plan.body)]
    assert (exchange.result, exchange.supported) == (12, False)


def test_no_check_without_a_where():
    assert Exchange(plan_of('SELECT * FROM events ORDER BY id LIMIT 1')).request.method == 'POST'
    assert Exchange(plan_of('DESCRIBE events')).request == Request('GET', '/events/queryDescribe')


def test_counts():
    count = Exchange(plan_of('SELECT COUNT(*) FROM events WHERE id > 0'), check_support=False)
    converse(count, ok(b'{"response": []}', {'x-result-count': '4291'}))
    assert count.result == 4291
    count = Exchange(plan_of('SELECT COUNT(*) FROM tags WHERE id > 0'), check_support=False)
    converse(count, ok('73\n'))
    assert count.result == 73
    count = Exchange(plan_of('SELECT COUNT(*) FROM events WHERE id > 0'), check_support=False)
    with pytest.raises(ClientError, match='/events/restSearch: no count in the answer'):
        converse(count, ok(b'{"response": []}'))


DROPPED = 'MISP left out {} (warninglists, decaying or proposal blocking)'


def attributes(*ids):
    return as_json({'response': {'Attribute': [{'id': i} for i in ids]}})


APPLIED = {'X-Result-Offset': '4'}
NO_OFFSET = (r'^/attributes/restSearch: this MISP does not support OFFSET \(no X-Result-Offset in its answer\); '
             r'update MISP or leave OFFSET out$')


def test_offset_is_one_request_whose_rows_come_as_misp_sends_them():
    plan = plan_of('SELECT * FROM collections LIMIT 3 OFFSET 4')
    page = [{'Collection': {'id': i}, 'Orgc': {'name': 'CIRCL'}} for i in (5, 6)]
    exchange = Exchange(plan)
    asked = converse(exchange, ok(as_json({'response': page}), APPLIED))
    assert asked == [Request('POST', '/collections/restSearch', {'returnFormat': 'json', 'limit': 3, 'offset': 4})]
    assert exchange.result == [{'id': 5, 'Orgc': {'name': 'CIRCL'}}, {'id': 6, 'Orgc': {'name': 'CIRCL'}}]


@pytest.mark.parametrize('format, body', [('', attributes(5, 6, 7)), ('FORMAT csv', b'id\n1\n2\n3\n')])
def test_offset_fails_when_misp_does_not_apply_it(format, body):
    exchange = Exchange(plan_of(f'SELECT * FROM attributes LIMIT 3 OFFSET 4 {format}'))
    with pytest.raises(ClientError, match=NO_OFFSET):
        converse(exchange, ok(body, {'X-Result-Page-Limit': '2'}))
    assert (exchange.done, exchange.result) == (False, None)


@pytest.mark.parametrize('paging', ['LIMIT 3', 'LIMIT 3 OFFSET 0'])
def test_a_first_page_needs_no_x_result_offset(paging):
    exchange = Exchange(plan_of(f'SELECT * FROM attributes {paging}'))
    converse(exchange, ok(attributes(1)))
    assert (exchange.request, exchange.result) == (None, [{'id': 1}])
    assert exchange.plan.body['page'] == 1


def test_rows_misp_left_out_only_shorten_an_offset_page():
    exchange = Exchange(plan_of('SELECT * FROM attributes LIMIT 3 OFFSET 4'))
    asked = converse(exchange, ok(attributes(5, 7), {**APPLIED, 'X-Skipped-Elements-Count': '1'}))
    assert (len(asked), exchange.done, exchange.result) == (1, True, [{'id': 5}, {'id': 7}])
    assert exchange.warnings == [DROPPED.format('1 matching row') + '; a page can hold fewer rows than LIMIT']


def test_only_attributes_count_the_rows_misp_left_out():
    exchange = Exchange(plan_of('SELECT * FROM events LIMIT 3'))
    converse(exchange, ok(as_json({'response': [{'Event': {'id': 3}}]}), {'X-Skipped-Elements-Count': '1'}))
    assert (exchange.result, exchange.warnings) == ([{'id': 3}], [])


@pytest.mark.parametrize('text, body, warning', [
    ('SELECT * FROM attributes LIMIT 3 FORMAT csv', b'id\n1\n',
     DROPPED.format('2 matching rows') + '; a page can hold fewer rows than LIMIT'),
    ('SELECT * FROM attributes WHERE id > 0', attributes(1), DROPPED.format('2 matching rows')),
])
def test_rows_misp_left_out_are_warned_about(text, body, warning):
    exchange = Exchange(plan_of(text), check_support=False)
    converse(exchange, ok(body, {'X-Skipped-Elements-Count': '2'}))
    assert exchange.warnings == [warning]


@pytest.mark.parametrize('format, body, result', [
    ('', attributes(5, 6), [{'id': 5}, {'id': 6}]),
    ('FORMAT csv', b'id\n5\n6\n', b'id\n5\n6\n'),
])
def test_a_role_cap_only_shortens_an_offset_page(format, body, result):
    exchange = Exchange(plan_of(f'SELECT * FROM attributes LIMIT 3 OFFSET 4 {format}'))
    converse(exchange, ok(body, {'x-result-offset': '4', 'x-result-page-limit': '2'}))
    assert (exchange.result, exchange.warnings) == (result, ["MISP capped LIMIT 3 at 2 rows for this key's role"])


@pytest.mark.parametrize('applied', ['abc', '0', '-1'])
def test_offset_rejects_an_invalid_server_page_limit(applied):
    exchange = Exchange(plan_of('SELECT * FROM attributes LIMIT 3 OFFSET 4'))
    with pytest.raises(ClientError, match=r'^/attributes/restSearch: invalid X-Result-Page-Limit$'):
        converse(exchange, ok(attributes(5), {**APPLIED, 'X-Result-Page-Limit': applied}))


def test_offset_accepts_a_server_page_limit_equal_to_limit():
    exchange = Exchange(plan_of('SELECT * FROM attributes LIMIT 3 OFFSET 4'))
    converse(exchange, ok(attributes(5, 6, 7), {**APPLIED, 'X-Result-Page-Limit': '3'}))
    assert (exchange.result, exchange.warnings) == ([{'id': 5}, {'id': 6}, {'id': 7}], [])


@pytest.mark.parametrize('text, body, result', [
    ('SELECT * FROM attributes LIMIT 3', b'{"response": {"Attribute": [{"id": 1}]}}', [{'id': 1}]),
    ('SELECT * FROM attributes LIMIT 3 FORMAT csv', b'id\n1\n', b'id\n1\n'),
])
def test_first_page_can_use_a_smaller_server_limit_with_a_warning(text, body, result):
    exchange = Exchange(plan_of(text))
    converse(exchange, ok(body, {'X-Result-Page-Limit': '2'}))
    assert (exchange.result, exchange.warnings) == (result, ["MISP capped LIMIT 3 at 2 rows for this key's role"])
    exchange = Exchange(plan_of(text))
    converse(exchange, ok(body))
    assert (exchange.result, exchange.warnings) == (result, [])


def test_a_search_without_limit_warns_when_misp_caps_it():
    exchange = Exchange(plan_of('SELECT * FROM attributes WHERE id > 0'), check_support=False)
    converse(exchange, ok(b'{"response": {"Attribute": [{"id": 1}]}}', {'X-Result-Page-Limit': '100'}))
    assert exchange.warnings == ["MISP capped the search at 100 rows for this key's role"]


def test_describe_and_show_tables():
    describe = Exchange(plan_of('DESCRIBE attributes'))
    assert converse(describe, ok(as_json(SUPPORTED))) == [SUPPORT_CHECK]
    assert describe.result == {'fields': SUPPORTED['tables']['attributes']['fields'], 'limits': {'max_depth': 5}}
    tables = Exchange(plan_of('SHOW TABLES'))
    asked = converse(tables, ok(b'{}'), (403, JSON, NO_PERMISSION), *[(404, JSON, NOT_FOUND)] * 8, ok(b'{}'))
    assert [request.path for request in asked] == [table.discovery for table in mispql.TABLES.values()]
    assert tables.result == ['attributes', 'organisations']
    tables = Exchange(plan_of('SHOW TABLES'))
    with pytest.raises(ClientError) as exc:
        converse(tables, (403, JSON, NO_PERMISSION), *[(404, JSON, NOT_FOUND)] * 10)
    assert (str(exc.value), exc.value.status) == ('HTTP 403: You do not have permission to use this functionality.',
                                                  403)


def test_query_errors_point_at_the_statement():
    text = 'SELECT * FROM attributes\nWHERE nosuch = 1 LIMIT 1'
    [statement] = mispql.compile(text)
    exchange = Exchange(statement.plan, check_support=False)
    reply = {'name': 'Invalid query', 'message': '2 errors', 'errors': [
        {'path': 'query.<unknown>', 'code': 'unknown_field', 'message': 'unknown field'},
        {'path': 'limit', 'code': 'limit_exceeded', 'message': 'too many'}]}
    with pytest.raises(QueryErrors) as exc:
        converse(exchange, (400, JSON, as_json(reply)))
    assert [(e.message, text[e.start:e.end]) for e in exc.value.located(statement.plan, statement)] == [
        ('unknown field', 'nosuch'), ('too many', text)]


@pytest.mark.parametrize('body', [
    b'not json', b'{"response": {"Attribute": {"id": "1"}}}', b'{"response": {"Attribute": ["1"]}}',
    b'{"response": [{"Event": {"id": "1"}}]}', b'{"response": ["x"]}', None,
])
def test_rows_of_an_unexpected_shape(body):
    exchange = Exchange(plan_of('SELECT * FROM attributes LIMIT 1'))
    with pytest.raises(ClientError, match='/attributes/restSearch: unexpected answer'):
        converse(exchange, ok(body))


@pytest.mark.parametrize('status, body, error', [
    (400, b'{"errors": ["not an object"]}', 'HTTP 400'),
    (400, b'{"message": "The query parameter is only accepted as a JSON object in a POST body."}',
     'HTTP 400: The query parameter is only accepted as a JSON object in a POST body.'),
    (502, b'', 'HTTP 502'),
])
def test_refusals(status, body, error):
    exchange = Exchange(plan_of('SELECT * FROM events LIMIT 1'))
    with pytest.raises(ClientError) as exc:
        converse(exchange, (status, {}, body))
    assert (str(exc.value), exc.value.status) == (error, status)


def test_misp_formats_come_back_as_received():
    exchange = Exchange(plan_of('SELECT * FROM attributes LIMIT 5 FORMAT csv'))
    converse(exchange, ok(b'uuid,value\nabc,1.2.3.4\n', {'Content-Type': 'text/csv'}))
    assert exchange.result == b'uuid,value\nabc,1.2.3.4\n'


def test_statements_about_connections_are_not_for_misp():
    for text in ('SHOW DATABASES', 'USE other', 'WHOAMI'):
        with pytest.raises(TypeError):
            Exchange(plan_of(text))


def test_flatten():
    assert mispql.flatten({'id': '1', 'Event': {'Orgc': {'name': 'CIRCL'}}, 'Tag': [{'name': 'tlp:clear'}],
                           'Attribute': [{'id': '2'}]}) == {
        'id': '1', 'Event.Orgc.name': 'CIRCL', 'Tag': ['tlp:clear']}


def test_the_library_loads_neither_requests_nor_prompt_toolkit():
    code = ('import sys, mispql; mispql.compile("SELECT * FROM events WHERE id = 1"); '
            'print(sorted({"requests", "prompt_toolkit"} & set(sys.modules)))')
    result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True)
    assert result.stdout == '[]\n'
