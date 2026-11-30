"""Print MISP's answer the way the statement asked for it."""
import csv
import io
import json

from mispql.client import chunks
from mispql.compiler import CountPlan, DescribePlan, ShowDatabasesPlan, ShowTablesPlan, WhoamiPlan
from mispql.replies import flatten
from mispql.tables import TABLES

CELL_WIDTH = 60
IDENTITY = ['database', 'url', 'email', 'role', 'org']  # SHOW DATABASES, WHOAMI


def write(plan, result, out):
    """Write `result` of `plan` to the binary stream `out`; returns warnings for stderr."""
    if isinstance(plan, CountPlan):
        out.write(f'{result}\n'.encode())
        return []
    if isinstance(plan, DescribePlan):
        renderer = _describe
    elif isinstance(plan, ShowTablesPlan):
        renderer = _show_tables
    elif isinstance(plan, ShowDatabasesPlan):
        renderer = _show_databases
    elif isinstance(plan, WhoamiPlan):
        renderer = _whoami
    elif plan.output == 'verbatim':
        for chunk in chunks(result):
            out.write(chunk)
        return []
    else:
        renderer = _RENDERERS[plan.output]
    text = io.TextIOWrapper(out, encoding='utf-8', newline='', write_through=True)
    try:
        return renderer(plan, result, text)
    finally:
        text.detach()


def _columns(flat_rows, wanted):
    """The wanted columns as the rows spell them, matched without regard to case, and warnings."""
    spelling = {}
    for row in flat_rows:
        for key in row:
            spelling.setdefault(key.lower(), key)
    columns = [spelling.get(name.lower(), name) for name in wanted]
    warnings = []
    if flat_rows:
        warnings = [f'no row has a column {name}' for name in wanted if name.lower() not in spelling]
    return columns, warnings


def _cells(flat_row, columns):
    by_name = {key.lower(): value for key, value in flat_row.items()}
    return [by_name.get(column.lower()) for column in columns]


def _all_columns(flat_rows):
    seen = {}
    for row in flat_rows:
        for key in row:
            seen.setdefault(key, None)
    return list(seen)


def _project(plan, flat_rows):
    """The header for the rows of a search, and warnings: the statement's columns, every key
    for FORMAT flat without them, the table's default columns otherwise."""
    if plan.columns is not None:
        return _columns(flat_rows, plan.columns)
    if plan.output == 'flat':
        return _all_columns(flat_rows), []
    columns, _ = _columns(flat_rows, TABLES[plan.table].columns)
    return columns, []


def _text(value):
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, list):
        return ','.join(_text(item) for item in value)
    return str(value)


def _default(plan, rows, out):
    if plan.columns is None:
        json.dump(rows, out, indent=2, ensure_ascii=False)
        out.write('\n')
        return []
    flat_rows = [flatten(row) for row in rows]
    columns, warnings = _project(plan, flat_rows)
    projected = [dict(zip(columns, _cells(row, columns))) for row in flat_rows]
    json.dump(projected, out, indent=2, ensure_ascii=False)
    out.write('\n')
    return warnings


def _flat(plan, rows, out):
    flat_rows = [flatten(row) for row in rows]
    columns, warnings = _project(plan, flat_rows)
    if not columns:
        return warnings
    writer = csv.writer(out, lineterminator='\n')
    writer.writerow(columns)
    for row in flat_rows:
        writer.writerow([_text(cell) for cell in _cells(row, columns)])
    return warnings


def _table(plan, rows, out):
    flat_rows = [flatten(row) for row in rows]
    columns, warnings = _project(plan, flat_rows)
    _box(columns, [[_text(cell) for cell in _cells(row, columns)] for row in flat_rows], out)
    return warnings


def _describe(plan, found, out):
    fields = found['fields']
    _box(['field', 'type', 'operators', 'level'],
         [[name, _text(info.get('type')), ' '.join(info.get('operators', [])), _text(info.get('level'))]
          for name, info in fields.items()], out, 'field')
    out.write(f'ORDER BY: {", ".join(TABLES[plan.table].sortable) or "none"}\n')
    out.write(f'limits: {", ".join(f"{name} {value}" for name, value in found["limits"].items())}\n')
    return []


def _show_tables(plan, tables, out):
    _box(['table'], [[table] for table in tables], out, 'table')
    return []


def _show_databases(plan, rows, out):
    _box(['', *IDENTITY], [['*' if row['current'] else '', *_identity(row)] for row in rows], out, 'database')
    return []


def _whoami(plan, row, out):
    _box(IDENTITY, [_identity(row)], out, None)
    return []


def _identity(row):
    if 'error' in row:
        return [row['database'], row['url'], f'({row["error"]})', '', '']
    return [row[column] for column in IDENTITY]


def _box(columns, rows, out, noun='row'):
    lines = [[_cut(cell) for cell in row] for row in rows]
    widths = [max([len(column)] + [len(line[i]) for line in lines]) for i, column in enumerate(columns)]
    rule = '+' + '+'.join('-' * (width + 2) for width in widths) + '+\n'
    out.write(rule)
    out.write(_table_line(columns, widths))
    out.write(rule)
    for line in lines:
        out.write(_table_line(line, widths))
    if lines:
        out.write(rule)
    if noun:
        out.write(f'{len(lines)} {noun}{"" if len(lines) == 1 else "s"}\n')


def _cut(text):
    text = text.replace('\r', '\\r').replace('\n', '\\n').replace('\t', '\\t')
    return text if len(text) <= CELL_WIDTH else text[:CELL_WIDTH - 1] + '…'


def _table_line(cells, widths):
    return '| ' + ' | '.join(cell.ljust(width) for cell, width in zip(cells, widths)) + ' |\n'


_RENDERERS = {'default': _default, 'flat': _flat, 'table': _table}
