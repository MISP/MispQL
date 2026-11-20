# What kind of mistake an error is, independent of its message. MISP reports the same codes
# (and client_statement, for USE and SHOW DATABASES), and passes its own through for what it
# finds in a query: unknown_field, bad_type, ...
SYNTAX = 'syntax'  # the text does not follow the grammar
UNKNOWN_TABLE = 'unknown_table'
WRONG_TABLE = 'wrong_table'  # a field qualified with another table than the one queried
NOT_SORTABLE = 'not_sortable'
BAD_CLAUSE = 'bad_clause'  # a clause this statement cannot take, or a value it cannot take
MISSING_CLAUSE = 'missing_clause'  # a clause this statement needs
LIMIT_EXCEEDED = 'limit_exceeded'  # the statement is too long or nested too deep
UNKNOWN_DATABASE = 'unknown_database'  # USE naming no profile of the config: the tool's own


class MispQLError(Exception):
    """An error at a place in the statement text, given as character offsets."""

    def __init__(self, message, start, end=None, at_end=False, *, code):
        super().__init__(message)
        self.message = message
        self.code = code
        self.start = start
        self.end = start + 1 if end is None else end
        # The text ran out (open string, missing value): more input may complete it.
        self.at_end = at_end

    def render(self, text):
        line, column = position(text, self.start)
        line_start = self.start - column + 1
        line_end = text.find('\n', self.start)
        if line_end == -1:
            line_end = len(text)
        prefix = ''.join('\t' if c == '\t' else ' ' for c in text[line_start:self.start])
        width = max(1, min(self.end, line_end) - self.start)
        return (
            f'ERROR {line}:{column}: {self.message}\n'
            f'{text[line_start:line_end]}\n'
            f'{prefix}{"^" * width}'
        )


def position(text, offset):
    """1-based line and column of a character offset."""
    line = text.count('\n', 0, offset) + 1
    column = offset - (text.rfind('\n', 0, offset) + 1) + 1
    return line, column
