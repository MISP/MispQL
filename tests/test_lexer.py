import pytest

from mispql.errors import MispQLError, position
from mispql.lexer import MAX_INT, MAX_LENGTH, WHITESPACE, tokenize


def kinds_values(text):
    return [(t.kind, t.value) for t in tokenize(text)][:-1]


def test_keywords_are_case_insensitive():
    assert kinds_values('select Select SELECT') == [('KEYWORD', 'SELECT')] * 3


def test_bare_names_are_lowercased_quoted_names_kept():
    assert kinds_values('Type `Type` `a``b` `select`') == [
        ('NAME', 'type'), ('NAME', 'Type'), ('NAME', 'a`b'), ('NAME', 'select'),
    ]


@pytest.mark.parametrize('text, value', [
    ("'abc'", 'abc'),
    ('"abc"', 'abc'),
    ("'it''s'", "it's"),
    ('"say ""hi"""', 'say "hi"'),
    ('"it\'s"', "it's"),
    (r"'C:\Windows\temp\n'", r'C:\Windows\temp\n'),
    ("''", ''),
    ("'two\nlines'", 'two\nlines'),
])
def test_strings(text, value):
    assert kinds_values(text) == [('STRING', value)]


def test_numbers_and_symbols():
    assert kinds_values('id>=-5 <> != <= = ( ) , . * ; <') == [
        ('NAME', 'id'), ('SYMBOL', '>='), ('SYMBOL', '-'), ('INT', 5), ('SYMBOL', '<>'),
        ('SYMBOL', '!='), ('SYMBOL', '<='), ('SYMBOL', '='), ('SYMBOL', '('), ('SYMBOL', ')'),
        ('SYMBOL', ','), ('SYMBOL', '.'), ('SYMBOL', '*'), ('SYMBOL', ';'), ('SYMBOL', '<'),
    ]


def test_comments_are_skipped():
    assert kinds_values("a -- b 'c\n-- whole line\nd--e") == [
        ('NAME', 'a'), ('NAME', 'd'),
    ]


def test_spans_and_eof():
    tokens = tokenize("SELECT 'x' -- tail")
    assert [(t.start, t.end) for t in tokens] == [(0, 6), (7, 10), (10, 10)]
    assert tokens[-1].kind == 'EOF'
    assert tokenize('')[0].kind == 'EOF'


@pytest.mark.parametrize('text, line, column, message, at_end', [
    ("a = 'open", 1, 5, 'string not closed', True),
    ('a = "open', 1, 5, 'string not closed', True),
    ('`open', 1, 1, 'name not closed', True),
    ('``', 1, 1, 'empty name', False),
    ('a ! b', 1, 3, "unexpected character '!': use != or NOT", False),
    ('a = {', 1, 5, "unexpected character '{'", False),
    ('ts >= 7d', 1, 7, "7d must be quoted: '7d'", False),
    ('x = 1.5', 1, 5, 'only whole numbers are supported', False),
    ("a = 1\n  b # c", 2, 5, "unexpected character '#'", False),
    # Not Unicode White_Space: str.isspace() takes U+001C-U+001F, but they separate nothing.
    ('SELECT\x1c*', 1, 7, "unexpected character '\x1c'", False),
    ('SELECT\x1f*', 1, 7, "unexpected character '\x1f'", False),
    ('SELECT\u200b*', 1, 7, "unexpected character '\u200b'", False),
    ('\ufeffSELECT *', 1, 1, "unexpected character '\ufeff'", False),
    # Columns count code points: a letter with its accent apart is two, an emoji one.
    ("info = 'café' AND événement = 1", 1, 19, "unexpected character 'é'", False),
    ("info = 'cafe\u0301' é", 1, 16, "unexpected character 'é'", False),
    ("info = '🦠' 🦠", 1, 12, "unexpected character '🦠'", False),
    ("info = '日本語'\n  AND x = ¤", 2, 11, "unexpected character '¤'", False),
    ('id = 9223372036854775808', 1, 6, 'number too large: at most 9223372036854775807', False),
    ('id = -9223372036854775808', 1, 7, 'number too large: at most 9223372036854775807', False),
    ('id = 18446744073709551616', 1, 6, 'number too large: at most 9223372036854775807', False),
    (f'id = {"9" * 5000}', 1, 6, 'number too large: at most 9223372036854775807', False),
    ('id = 99999999999999999999.5', 1, 6, 'only whole numbers are supported', False),
    ('id = 99999999999999999999d', 1, 6, "99999999999999999999d must be quoted: '99999999999999999999d'", False),
])
def test_errors(text, line, column, message, at_end):
    with pytest.raises(MispQLError) as exc:
        tokenize(text)
    assert exc.value.message == message
    assert exc.value.code == 'syntax'
    assert position(text, exc.value.start) == (line, column)
    assert exc.value.at_end is at_end


def test_whitespace_is_unicode_white_space():
    assert len(WHITESPACE) == 25
    for c in WHITESPACE:
        assert kinds_values(f'{c}a{c}b{c}') == [('NAME', 'a'), ('NAME', 'b')], hex(ord(c))
    for c in map(chr, range(0x110000)):
        assert (c in WHITESPACE) == (c.isspace() and c not in '\x1c\x1d\x1e\x1f'), hex(ord(c))


def test_integers_up_to_64_bits():
    assert kinds_values(f'{MAX_INT} -{MAX_INT}') == [('INT', MAX_INT), ('SYMBOL', '-'), ('INT', MAX_INT)]
    assert kinds_values('0000000000000000000000000000001 0') == [('INT', 1), ('INT', 0)]


def test_length():
    text = "'" + 'é' * (MAX_LENGTH - 2) + "'"
    assert [t.kind for t in tokenize(text)] == ['STRING', 'EOF']
    with pytest.raises(MispQLError) as exc:
        tokenize(text + ' ')
    assert (exc.value.code, exc.value.start, exc.value.end) == ('limit_exceeded', MAX_LENGTH, MAX_LENGTH + 1)
    assert exc.value.message == 'too long: at most 1048576 characters'
    with pytest.raises(MispQLError) as exc:
        tokenize('a' * (3 * MAX_LENGTH))
    assert (exc.value.start, exc.value.end) == (MAX_LENGTH, 3 * MAX_LENGTH)
