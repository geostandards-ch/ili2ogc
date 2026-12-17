"""Facade: an .ili file path (or raw source text) -> an ANTLR tree.

Runs the Lexer+Parser.
"""

import re
from pathlib import Path

from antlr4 import CommonTokenStream, InputStream
from antlr4.error.ErrorListener import ErrorListener

from interlis.antlr.InterlisLexer import InterlisLexer
from interlis.antlr.InterlisParser import InterlisParser

_META_ATTRIBUTE_PREFIX = "!!@"
DOC_COMMENT_PREFIX = "/**"
DOC_COMMENT_NAME = "\x00doc"
"""Pseudo meta-attribute name carrying a `/** ... */` documentation comment (never a real `!!@Name`)."""


def _doc_comment_text(comment: str) -> str:
    """The text of a `/** ... */` comment: delimiters and each line's leading `*` removed, whitespace collapsed."""
    lines = [line.strip().lstrip("*").strip() for line in comment[3:-2].splitlines()]
    return " ".join(line for line in lines if line)


# eCH-0117 SS4.2 Escape = '\' ('"' | '\' | 'u' HexDigit HexDigit HexDigit HexDigit)
_ESCAPE_RE = re.compile(r'\\(["\\]|u[0-9a-fA-F]{4})')


class SyntaxErrorCollector(ErrorListener):
    def __init__(self):
        super().__init__()
        self.errors: list[str] = []

    def syntaxError(self, recognizer, offendingSymbol, line, column, msg, e):
        self.errors.append(f"line {line}:{column} {msg}")


# Keywords INTERLIS 2.4 added: plain names in a 2.3 model (ili2c's 2.3 lexer does not reserve them).
KEYWORDS_SINCE_24 = frozenset(
    getattr(InterlisLexer, name)
    for name in (
        "CHARSET",
        "CONTEXT",
        "DATE",
        "DATETIME",
        "DEFERRED",
        "GENERIC",
        "GENERICS",
        "MULTIAREA",
        "MULTICOORD",
        "MULTIPOLYLINE",
        "MULTISURFACE",
        "NOINCREMENTALTRANSFER",
        "REFSYS",
        "TIMEOFDAY",
        "XMLNS",
    )
)
# Tokens an operand ends with: a sign right after one is a binary operator (`a-1` is `a - 1`), not part of a number.
_OPERAND_END = frozenset(
    getattr(InterlisLexer, name)
    for name in ("Name", "PosNumber", "Number", "Dec", "Float", "STRING", "RPAR", "RSBR", "THIS", "PI", "LNBASE")
)
_SIGNED = frozenset((InterlisLexer.Number, InterlisLexer.Dec, InterlisLexer.Float))
_VERSION_RE = re.compile(r"^\s*(?:!![^\n]*\n\s*|/\*.*?\*/\s*)*INTERLIS\s+(\d\.\d)", re.S)


def ili_version(text: str) -> str | None:
    """The INTERLIS language version a model file declares (`"2.3"`, `"2.4"`), or None."""
    match = _VERSION_RE.match(text)
    return match.group(1) if match else None


class _TokenSource:
    """The lexer's tokens with the two context-dependent rules a plain lexer cannot apply.

    A 2.3 model may use a 2.4-only keyword as a name; and the lexer reads `-1` as one signed number even where
    the `-` is a subtraction (`a-1`, eCH-0031 3.13 Term0 = Term1 { ( '+' | '-' ) Term1 }).
    """

    def __init__(self, lexer: InterlisLexer, version: str | None):
        self._lexer = lexer
        self._pending: list = []
        self._previous: int | None = None
        self._as_names = KEYWORDS_SINCE_24 if version == "2.3" else frozenset()

    def __getattr__(self, name: str):
        return getattr(self._lexer, name)

    def nextToken(self):
        token = self._pending.pop(0) if self._pending else self._lexer.nextToken()
        if token.type in self._as_names:
            token.type = InterlisLexer.Name
        if token.type in _SIGNED and token.text[:1] in "+-" and self._previous in _OPERAND_END:
            sign, number = token.clone(), token.clone()
            sign.type = InterlisLexer.PLUS if token.text[0] == "+" else InterlisLexer.MINUS
            sign.text, sign.stop = token.text[0], token.start
            number.text, number.start, number.column = token.text[1:], token.start + 1, token.column + 1
            if number.type == InterlisLexer.Number:
                number.type = InterlisLexer.PosNumber
            self._pending.insert(0, number)
            token = sign
        if token.channel == 0:
            self._previous = token.type
        return token


def _line_attribute_clauses(tokens: CommonTokenStream) -> list[str]:
    """One error per `LINE ATTRIBUTES` clause: the manual of 2.4 abolished line attributes, ili2c refuses them."""
    code = [t for t in tokens.tokens if t.channel == 0]
    return [
        f"line {a.line}:{a.column} [ILI-LINE-ATTRIBUTES-24] LINE ATTRIBUTES do not exist in INTERLIS 2.4"
        for a, b in zip(code, code[1:])
        if a.type == InterlisLexer.LINE and b.type == InterlisLexer.ATTRIBUTES
    ]


def _parse_stream(stream):
    lexer = InterlisLexer(stream)
    version = ili_version(str(stream))
    tokens = CommonTokenStream(_TokenSource(lexer, version))
    parser = InterlisParser(tokens)

    collector = SyntaxErrorCollector()
    parser.removeErrorListeners()
    parser.addErrorListener(collector)

    tree = parser.interlis2def()
    # The grammar is one superset of 2.3 and 2.4 so that 2.3 line attributes are read and validated; a file that
    # declares 2.4 may not use them.
    errors = [*collector.errors, *(_line_attribute_clauses(tokens) if version == "2.4" else [])]
    return tree, errors


def parse_file(path: Path):
    """Parse an .ili file, return (interlis2def tree, syntax error list); does not build.

    Falls back to ISO-8859-1 when the file is not valid UTF-8; latin-1 never fails to decode.
    """
    return _parse_stream(InputStream(read_ili_text(path)))


def read_ili_text(path: Path) -> str:
    """An .ili file's text: UTF-8, else ISO-8859-1 (see `parse_file`)."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="iso-8859-1")


def parse_text(text: str):
    """Do the same as `parse_file`, but from in-memory source text (e.g. the predefined INTERLIS model)."""
    return _parse_stream(InputStream(text))


def unquote_interlis_string(value: str) -> str:
    r"""Strip an INTERLIS `STRING` token's quoting and resolve its `\"`/`\\`/`\uXXXX` escapes.

    A bare (unquoted) value is returned as-is.
    """
    if len(value) < 2 or value[0] != '"' or value[-1] != '"':
        return value
    inner = value[1:-1]
    return _ESCAPE_RE.sub(
        lambda m: m.group(1) if m.group(1) in ('"', "\\") else chr(int(m.group(1)[1:], 16)),
        inner,
    )


def meta_attribute_comments(text: str) -> list[tuple[int, str, str]]:
    """Return every eCH-0117 `!!@Name=Value` meta-attribute comment as `(line, name, value)`, in source order.

    A `/** ... */` documentation comment is returned too, named `DOC_COMMENT_NAME`.

    These sit on the lexer's hidden channel, so a lex-only pass recovers them; one comment may carry several
    `;`-separated pairs. Which instance a triple belongs to is decided by the builder, not here.
    """
    stream = InputStream(text)
    lexer = InterlisLexer(stream)
    tokens = CommonTokenStream(lexer)
    tokens.fill()
    results: list[tuple[int, str, str]] = []
    for token in tokens.tokens:
        if token.channel == 0 or token.text is None:
            continue
        if token.text.startswith(DOC_COMMENT_PREFIX) and token.text.endswith("*/"):
            results.append((token.line, DOC_COMMENT_NAME, _doc_comment_text(token.text)))
            continue
        if not token.text.startswith(_META_ATTRIBUTE_PREFIX):
            continue
        body = token.text[len(_META_ATTRIBUTE_PREFIX) :]
        for pair in body.split(";"):
            if "=" not in pair:
                continue
            name, _, raw_value = pair.partition("=")
            name = name.strip()
            if not name:
                continue
            results.append((token.line, name, unquote_interlis_string(raw_value.strip())))
    return results


def meta_attribute_comments_in_file(path: Path) -> list[tuple[int, str, str]]:
    """Same as `meta_attribute_comments`, reading `path` (same encoding fallback as `parse_file`)."""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = path.read_text(encoding="iso-8859-1")
    return meta_attribute_comments(text)
