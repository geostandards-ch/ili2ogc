"""Rewrite an INTERLIS model file between 2.3 and 2.4, keeping its text and everything the source said.

The edit is made on the source text, token by token, so comments and layout survive. A 2.3 construct that 2.4
dropped is kept as a comment that names it, so that the reverse conversion restores it: `to_23(to_24(text))` is
`text` for a 2.3 model that `to_24` accepts.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from antlr4 import CommonTokenStream, InputStream, Token

from interlis.antlr.InterlisLexer import InterlisLexer
from interlis.runtime.parse import KEYWORDS_SINCE_24

# Stands in the 2.4 text for the 2.3 `LINE ATTRIBUTES <Structure>` clause, which 2.4 no longer has.
LINE_ATTRIBUTES_COMMENT = "/* 2.3: LINE ATTRIBUTES {structure} */"
LINE_ATTRIBUTES_COMMENT_RE = re.compile(r"/\* 2\.3: (LINE ATTRIBUTES [\w.]+) \*/")
# What replaces the clause: a structure of the pieces of the boundary (RM23's `SurfaceEdge`: a line and the structure
# of its line attributes) and a list of it beside the surface attribute. Both are removed again by `to_23`.
_GENERATED_STRUCTURE = "/* 2.3 generated structure */{text}/* 2.3 end */"
_GENERATED_ATTRIBUTE = "/* 2.3 generated attribute */{text}/* 2.3 end */"
_GENERATED_STRUCTURE_RE = re.compile(r"/\* 2\.3 generated structure \*/.*?/\* 2\.3 end \*/\n[ \t]*", re.DOTALL)
_GENERATED_ATTRIBUTE_RE = re.compile(r"\n[ \t]*/\* 2\.3 generated attribute \*/.*?/\* 2\.3 end \*/", re.DOTALL)
EDGE_SUFFIX, EDGES_SUFFIX = "_SurfaceEdge", "_Lines"
# Standing for a 2.4 MULTI* attribute type: CHBase's structures of 2.3 (CHBase_Part1_GEOMETRY_V1: `MultiSurface` is
# `Surfaces: BAG OF SurfaceStructure`, `SurfaceStructure` is `Surface: Surface`; likewise `MultiLine` and
# `MultiDirectedLine`). Points follow the federal models that publish them (ARE BaseModel_SectoralPlans:
# `MultiPoint` is `Points: BAG OF PointStructure`); no model has one for areas: `MultiArea` follows the pattern.
_GENERATED_MULTI = "/* 2.4 generated structure */{text}/* 2.4 end */"
_GENERATED_MULTI_RE = re.compile(r"/\* 2\.4 generated structure \*/.*?/\* 2\.4 end \*/\n[ \t]*", re.DOTALL)
_GENERIC_TOKENS = frozenset(getattr(InterlisLexer, name) for name in ("GENERIC", "GENERICS", "CONTEXT", "DEFERRED"))
_GENERIC_MESSAGE = (
    "{word} belongs to the generic coordinate domains of 2.4 (RM24 3.8.8), which have no 2.3 form when a model "
    "uses them: 2.3 fixes the concrete domain in the model (ABSTRACT, then EXTENDS) where 2.4 may leave the choice "
    "to the basket (ili:domains)"
)
_ADDED_ABSTRACT_RE = re.compile(r" \(ABSTRACT /\* 2\.4 added \*/\)|, ABSTRACT /\* 2\.4 added \*/")
_WAS = "/* 2.4 was: {text} */"
_WAS_RE = re.compile(r"/\* 2\.4 was: (.*?) \*/", re.DOTALL)
_GENERATED_CLASS = "/* 2.4 generated class */{text}/* 2.4 end */"
_GENERATED_CLASS_RE = re.compile(r"\n[ \t]*/\* 2\.4 generated class \*/.*?/\* 2\.4 end \*/", re.DOTALL)
_GENERATED_IMPORT_RE = re.compile(r"\n[ \t]*IMPORTS \w+; /\* 2\.4 generated import \*/")
_WITHOUT_REFSYS = " /* 2.4 without REFSYS */"
_WITHOUT_REFSYS_RE = re.compile(re.escape(_WITHOUT_REFSYS))
_MULTI_DOMAIN_RE = re.compile(r"/\* 2\.4 domain: (.*?) \*/", re.DOTALL)
_MULTI_TYPE_RE = re.compile(r"\w+ /\* 2\.4: (.*?) \*/", re.DOTALL)
_CRS_RE = re.compile(r"!!@\s*CRS\s*=\s*(EPSG:\d+)\s*$")
_HEADER_RE = re.compile(r"INTERLIS(\s+)2\.3")
_HEADER_24_RE = re.compile(r"INTERLIS(\s+)2\.4")
_OPENERS = (InterlisLexer.LPAR, InterlisLexer.LSBR, InterlisLexer.LCBR)
_CLOSERS = (InterlisLexer.RPAR, InterlisLexer.RSBR, InterlisLexer.RCBR)
_COORD_KINDS = (InterlisLexer.COORD, InterlisLexer.MULTICOORD)

Edit = tuple[int, int, str]  # replace text[start:end] by the string


@dataclass(frozen=True)
class ConversionNote:
    """One finding of a conversion: a stable id, the 1-based line it concerns and a message."""

    rule: str
    line: int
    message: str
    blocking: bool = False


@dataclass
class ConversionResult:
    """The converted text and what the conversion noted; `ok` is False when the 2.4 file would be invalid."""

    text: str
    notes: list[ConversionNote] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(note.blocking for note in self.notes)


def _tokens(text: str) -> list[Token]:
    stream = CommonTokenStream(InterlisLexer(InputStream(text)))
    stream.fill()
    return [token for token in stream.tokens if token.type != Token.EOF]


def to_24(text: str) -> ConversionResult:
    """Convert the text of an INTERLIS 2.3 model file to INTERLIS 2.4; a file that is not 2.3 is returned as is."""
    tokens = _tokens(text)
    code = [t for t in tokens if t.channel == Token.DEFAULT_CHANNEL]
    header = _HEADER_RE.match(text, code[0].start) if code and code[0].type == InterlisLexer.INTERLIS else None
    if header is None:
        return ConversionResult(text)
    edits: list[Edit] = [(header.start(), header.end(), "INTERLIS" + header.group(1) + "2.4")]
    notes: list[ConversionNote] = []
    for token in code:
        if token.type in KEYWORDS_SINCE_24:
            notes.append(
                ConversionNote(
                    "ILI-CONVERT-RESERVED-NAME",
                    token.line,
                    f"{token.text} is a name in this 2.3 model but a reserved word in 2.4; renaming it would change "
                    "the transfer element names, so it is left to the model's author",
                    blocking=True,
                )
            )
    _line_attributes(text, code, edits, notes)
    edits.extend(
        (m.start(), m.end(), m.group(1))
        for m in (*_MULTI_TYPE_RE.finditer(text), *_MULTI_DOMAIN_RE.finditer(text), *_WAS_RE.finditer(text))
    )
    edits.extend(
        (m.start(), m.end(), "") for m in (*_ADDED_ABSTRACT_RE.finditer(text), *_WITHOUT_REFSYS_RE.finditer(text))
    )
    edits.extend(
        (m.start(), m.end(), "")
        for m in (
            *_GENERATED_MULTI_RE.finditer(text),
            *_GENERATED_CLASS_RE.finditer(text),
            *_GENERATED_IMPORT_RE.finditer(text),
        )
    )
    _concrete_anyoid(code, notes)
    _refsys(text, tokens, code, edits, notes)
    out = text
    for start, end, replacement in sorted(edits, reverse=True):
        out = out[:start] + replacement + out[end:]
    return ConversionResult(out, notes)


def edge_structure_name(owner: str, attribute: str) -> str:
    """The structure that stands for the pieces of the boundary of `owner.attribute` (`owner` as written)."""
    return f"{owner}_{attribute}{EDGE_SUFFIX}"


def edges_attribute_name(attribute: str) -> str:
    """The attribute listing the pieces of the boundary of the surface attribute `attribute`."""
    return f"{attribute}{EDGES_SUFFIX}"


@dataclass(frozen=True)
class MultiShape:
    """The 2.3 structures standing for one kind of 2.4 multi geometry."""

    wrapper: str  # `MultiSurface`: holds the list
    items: str  # `Surfaces`: the BAG attribute of the wrapper
    part: str  # `SurfaceStructure`: one part
    member: str  # `Surface`: the geometry attribute of a part
    single: str  # the 2.3 type of a part


MULTI_SHAPES = {
    "MULTISURFACE": MultiShape("MultiSurface", "Surfaces", "SurfaceStructure", "Surface", "SURFACE"),
    "MULTIPOLYLINE": MultiShape("MultiLine", "Lines", "LineStructure", "Line", "POLYLINE"),
    "DIRECTED MULTIPOLYLINE": MultiShape(
        "MultiDirectedLine", "Lines", "DirectedLineStructure", "Line", "DIRECTED POLYLINE"
    ),
    "MULTIAREA": MultiShape("MultiArea", "Areas", "AreaStructure", "Area", "AREA"),
    "MULTICOORD": MultiShape("MultiPoint", "Points", "PointStructure", "Point", "COORD"),
}
_MULTI_TOKENS = {
    InterlisLexer.MULTISURFACE: "MULTISURFACE",
    InterlisLexer.MULTIPOLYLINE: "MULTIPOLYLINE",
    InterlisLexer.MULTIAREA: "MULTIAREA",
    InterlisLexer.MULTICOORD: "MULTICOORD",
}


def multi_structure_name(owner: str, attribute: str, base: str) -> str:
    """A generated structure of `owner.attribute`: `base` is a `MultiShape` name (wrapper or part)."""
    return f"{owner}_{attribute}_{base}"


def _multi_attributes(text: str, code: list[Token], edits: list[Edit], notes: list[ConversionNote]) -> set[int]:
    """Give each `Attr: [MANDATORY] [DIRECTED] MULTI... <type>` a structure of parts; the indexes of the tokens done.

    Only an attribute's own type: a MULTI* DOMAIN definition has no 2.3 form that its users could keep.
    """
    done: set[int] = set()
    for i, token in enumerate(code):
        kind = _MULTI_TOKENS.get(token.type)
        if kind is None:
            continue
        first = i - 1 if code[i - 1].type == InterlisLexer.DIRECTED else i
        colon = first - 1 - (code[first - 1].type == InterlisLexer.MANDATORY)
        end = i
        while end < len(code) and code[end].type != InterlisLexer.SEMI:
            end += 1
        original = text[code[first].start : code[end - 1].stop + 1]
        if code[colon].type != InterlisLexer.COLON or end >= len(code) or "*/" in original:
            continue
        if any(t.type == InterlisLexer.REFSYS for t in code[i:end]):
            continue
        where = _owner(code, colon)
        if where is None:
            continue
        owner, owner_start = where
        key = "DIRECTED MULTIPOLYLINE" if first != i else kind
        shape = MULTI_SHAPES[key]
        attribute, cls = code[colon - 1].text, code[owner + 1].text
        part = multi_structure_name(cls, attribute, shape.part)
        wrapper = multi_structure_name(cls, attribute, shape.wrapper)
        tail = text[token.stop + 1 : code[end - 1].stop + 1].strip() if end - 1 > i else ""
        indent = _indent(text, code[owner_start].start)
        body = (
            f"STRUCTURE {part} =\n{indent}  {shape.member}: {shape.single} {tail}".rstrip()
            + f";\n{indent}END {part};\n{indent}STRUCTURE {wrapper} =\n{indent}  {shape.items}: BAG {{1..*}} OF {part};"
            f"\n{indent}END {wrapper};"
        )
        start = code[owner_start].start
        edits.append((start, start, _GENERATED_MULTI.format(text=body) + "\n" + indent))
        edits.append((code[first].start, code[end - 1].stop + 1, f"{wrapper} /* 2.4: {original} */"))
        notes.append(
            ConversionNote(
                "ILI-CONVERT-MULTI-GEOMETRY",
                token.line,
                f"{original.split()[0 if first == i else 1]} does not exist in 2.3: the attribute {attribute} becomes "
                f"{wrapper} ({shape.items}: BAG OF {part}), after CHBase's structures",
            )
        )
        done.update(range(first, end))
    return done


def _multi_domains(text: str, code: list[Token], edits: list[Edit], notes: list[ConversionNote]) -> set[int]:
    """Replace each `Name [EXTENDS Base] = [DIRECTED] MULTI... <type>;` domain by the structures of its parts.

    The structure takes the domain's name, so every attribute typed with the domain keeps its text; its parts are
    `<Name>_SurfaceStructure` and so on. The structures go where the run of domain definitions ends.
    """
    done: set[int] = set()
    for i, token in enumerate(code):
        kind = _MULTI_TOKENS.get(token.type)
        if kind is None:
            continue
        first = i - 1 if code[i - 1].type == InterlisLexer.DIRECTED else i
        eq = first - 1
        if code[eq].type != InterlisLexer.EQ or code[eq - 1].type != InterlisLexer.Name:
            continue
        begin = eq - 1
        if code[begin - 1].type == InterlisLexer.EXTENDS or code[begin - 1].type == InterlisLexer.DOT:
            while code[begin - 1].type in (InterlisLexer.DOT, InterlisLexer.Name):
                begin -= 1
            if code[begin - 1].type != InterlisLexer.EXTENDS or code[begin - 2].type != InterlisLexer.Name:
                continue
            begin -= 2
        elif code[begin - 1].type not in (InterlisLexer.DOMAIN, InterlisLexer.SEMI):
            continue
        end = i
        while end < len(code) and code[end].type != InterlisLexer.SEMI:
            end += 1
        original = text[code[begin].start : code[end].stop + 1] if end < len(code) else "*/"
        if "*/" in original or any(t.type == InterlisLexer.REFSYS for t in code[i:end]):
            continue
        name = code[eq - 1].text
        shape = MULTI_SHAPES["DIRECTED MULTIPOLYLINE" if first != i else kind]
        part = f"{name}_{shape.part}"
        tail = text[token.stop + 1 : code[end - 1].stop + 1].strip() if end - 1 > i else ""
        stop = end + 1
        while stop < len(code) and code[stop].type == InterlisLexer.Name:  # the next definitions of the run
            while code[stop].type != InterlisLexer.SEMI:
                stop += 1
            stop += 1
        at = code[stop].start if stop < len(code) else code[end].stop + 1
        indent = _indent(text, at)
        body = (
            f"STRUCTURE {part} =\n{indent}  {shape.member}: {shape.single} {tail}".rstrip()
            + f";\n{indent}END {part};\n{indent}STRUCTURE {name} =\n{indent}  {shape.items}: BAG {{1..*}} OF {part};"
            f"\n{indent}END {name};"
        )
        edits.append((at, at, _GENERATED_MULTI.format(text=body) + "\n" + indent))
        edits.append((code[begin].start, code[end].stop + 1, f"/* 2.4 domain: {original} */"))
        notes.append(
            ConversionNote(
                "ILI-CONVERT-MULTI-GEOMETRY",
                token.line,
                f"the domain {name} ({kind}) does not exist in 2.3: it becomes the structure {name} "
                f"({shape.items}: BAG OF {part}), so that its users keep their text",
            )
        )
        done.update(range(begin, end + 1))
    return done


def _domain_defs(code: list[Token]) -> list[tuple[int, int, int]]:
    """Each domain definition of the file: (index of its name, of its `=`, of its closing `;`)."""
    defs: list[tuple[int, int, int]] = []
    i = 0
    while i < len(code):
        if code[i].type != InterlisLexer.DOMAIN:
            i += 1
            continue
        i += 1
        while i < len(code) and code[i].type == InterlisLexer.Name:
            end = i
            while end < len(code) and code[end].type != InterlisLexer.SEMI:
                end += 1
            eq = next((k for k in range(i, min(end, len(code))) if code[k].type == InterlisLexer.EQ), None)
            if eq is None or end >= len(code):
                break
            defs.append((i, eq, end))
            i = end + 1
    return defs


def _generic_domains(text: str, code: list[Token], edits: list[Edit], notes: list[ConversionNote]) -> set[int]:
    """Write the generic domains the file only builds other domains on as ABSTRACT ones (RM24 3.8.8, RM23 2.8.8).

    A generic coordinate domain with no CONTEXT is, as an ABSTRACT one, used only by what is itself abstract; the
    domains built on it (VERTEX, EXTENDS, a rotation) become ABSTRACT as 2.3 asks. A generic domain used by anything
    else (an attribute) is left to block the conversion, as its users would need the choice 2.3 cannot defer.
    """
    starts = [k for k, t in enumerate(code) if t.type == InterlisLexer.MODEL] or [0]
    done: set[int] = set()
    for lo, hi in zip(starts, [*starts[1:], len(code)]):  # a name means one domain per model
        done |= _generic_domains_of(text, code, lo, hi, edits, notes)
    return done


def _generic_domains_of(
    text: str, code: list[Token], lo: int, hi: int, edits: list[Edit], notes: list[ConversionNote]
) -> set[int]:
    defs = [d for d in _domain_defs(code) if lo <= d[0] < hi]
    generic = {
        code[b].text
        for b, eq, _ in defs
        if code[b + 1].type == InterlisLexer.LPAR and any(t.type == InterlisLexer.GENERIC for t in code[b + 1 : eq])
    }
    if not generic:
        return set()
    tainted = set(generic)
    taint = True
    while taint:
        taint = False
        for b, _, end in defs:
            name = code[b].text
            uses = any(
                code[k].type == InterlisLexer.Name and code[k].text in tainted and code[k - 1].type != InterlisLexer.DOT
                for k in range(b + 1, end)
            )
            if uses and name not in tainted:
                tainted.add(name)
                taint = True
    inside = {k for b, _, end in defs for k in range(b, end + 1)}
    done: set[int] = set()
    for b, eq, end in defs:
        name = code[b].text
        if name not in tainted:
            continue
        multi = next((k for k in range(eq, end) if code[k].type in _MULTI_TOKENS), None)
        if multi is not None and name in generic:  # a generic MULTICOORD has no data of its own
            original = text[code[b].start : code[end].stop + 1]
            edits.append((code[b].start, code[end].stop + 1, f"/* 2.4 domain: {original} */"))
            done.update(range(b, end + 1))
            continue
        for k in range(b, eq):
            if code[k].type == InterlisLexer.GENERIC:
                edits.append((code[k].start, code[k].stop + 1, "ABSTRACT /* 2.4: GENERIC */"))
                done.add(k)
        if name not in generic and not any(code[k].type == InterlisLexer.ABSTRACT for k in range(b, eq)):
            edits.append((code[b].stop + 1, code[b].stop + 1, " (ABSTRACT /* 2.4 added */)"))
        notes.append(
            ConversionNote(
                "ILI-CONVERT-GENERIC",
                code[b].line,
                f"the domain {name} is generic or built on one: it becomes ABSTRACT in 2.3, so that "
                "only abstract elements use it",
            )
        )
    for k in range(lo, hi):
        token = code[k]
        if k not in inside and token.type == InterlisLexer.Name and token.text in tainted:
            if code[k - 1].type != InterlisLexer.DOT:
                notes.append(
                    ConversionNote(
                        "ILI-CONVERT-GENERIC",
                        token.line,
                        f"{token.text} is generic and used outside the domain definitions: 2.3 would need an abstract "
                        "class with one extension per concrete domain, and the model names none",
                        blocking=True,
                    )
                )
    return done


def _owner(code: list[Token], index: int) -> tuple[int, int] | None:
    """The CLASS/STRUCTURE token holding the attribute at `index`, and where its declaration starts."""
    owner = index
    while owner > 0 and code[owner].type not in (InterlisLexer.CLASS, InterlisLexer.STRUCTURE):
        owner -= 1
    if code[owner].type not in (InterlisLexer.CLASS, InterlisLexer.STRUCTURE):
        return None
    start = owner
    while start > 0 and code[start - 1].type in (InterlisLexer.ABSTRACT, InterlisLexer.EXTENDED, InterlisLexer.FINAL):
        start -= 1
    return owner, start


def _line_attributes(text: str, code: list[Token], edits: list[Edit], notes: list[ConversionNote]) -> None:
    """Replace each `LINE ATTRIBUTES <Structure>` clause by a comment holding it, and add what carries it in 2.4.

    2.4 has no line attributes, but RM24 keeps RM23's `SurfaceEdge` (a line with its attributes) and `Lines`
    (RM24 3.14, inspections). So the surface attribute stays as it is and a list of `<Class>_<Attribute>_SurfaceEdge`
    follows it; that structure holds the line (`Geometry`) and the line attributes' structure (`LineAttrs`), the two
    attributes RM23 gives its `SurfaceEdge`.
    """
    for i in range(len(code) - 2):
        if code[i].type != InterlisLexer.LINE or code[i + 1].type != InterlisLexer.ATTRIBUTES:
            continue
        j = i + 2
        while j + 2 < len(code) and code[j + 1].type == InterlisLexer.DOT:
            j += 2
        structure = "".join(t.text for t in code[i + 2 : j + 1])
        edits.append((code[i].start, code[j].stop + 1, LINE_ATTRIBUTES_COMMENT.format(structure=structure)))
        where = _surface_attribute(code, i)
        if where is None:
            notes.append(
                ConversionNote(
                    "ILI-CONVERT-LINE-ATTRIBUTES",
                    code[i].line,
                    f"LINE ATTRIBUTES {structure}: the surface attribute was not found; kept as a comment",
                )
            )
            continue
        owner, attribute, surface, owner_start, end = where
        line_type = text[code[surface].stop + 1 : code[i].start].strip()
        edge = edge_structure_name(code[owner + 1].text, attribute)
        indent = _indent(text, code[owner_start].start)
        geometry = f"Geometry: POLYLINE {line_type}".rstrip()
        body = f"STRUCTURE {edge} =\n{indent}  {geometry};\n{indent}  LineAttrs: {structure};\n{indent}END {edge};"
        start = code[owner_start].start
        edits.append((start, start, _GENERATED_STRUCTURE.format(text=body) + "\n" + indent))
        after = code[end].stop + 1
        listing = f"{edges_attribute_name(attribute)}: LIST OF {edge};"
        edits.append(
            (after, after, "\n" + _indent(text, code[surface].start) + _GENERATED_ATTRIBUTE.format(text=listing))
        )
        notes.append(
            ConversionNote(
                "ILI-CONVERT-LINE-ATTRIBUTES",
                code[i].line,
                f"LINE ATTRIBUTES {structure} does not exist in 2.4: kept as a comment; the pieces of the boundary "
                f"are listed in {edges_attribute_name(attribute)} ({edge}), a proposal after RM23's SurfaceEdge",
            )
        )


def _indent(text: str, position: int) -> str:
    """The leading white space of the line holding `position`."""
    begin = text.rfind("\n", 0, position) + 1
    return text[begin : len(text) - len(text[begin:].lstrip(" \t"))] if text[begin:].lstrip(" \t") else ""


def _surface_attribute(code: list[Token], clause: int) -> tuple[int, str, int, int, int] | None:
    """For the clause at `clause`: (index of the CLASS/STRUCTURE token, attribute name, SURFACE/AREA, owner start,
    the `;` ending the attribute), or None.
    """
    colon = clause
    while colon > 0 and code[colon].type not in (InterlisLexer.COLON, InterlisLexer.SEMI):
        colon -= 1
    surface = colon + 1
    while surface < clause and code[surface].type not in (InterlisLexer.SURFACE, InterlisLexer.AREA):
        surface += 1
    if code[colon].type != InterlisLexer.COLON or surface >= clause:
        return None
    owner = colon
    while owner > 0 and code[owner].type not in (InterlisLexer.CLASS, InterlisLexer.STRUCTURE):
        owner -= 1
    end = clause
    while end < len(code) and code[end].type != InterlisLexer.SEMI:
        end += 1
    if code[owner].type not in (InterlisLexer.CLASS, InterlisLexer.STRUCTURE) or end >= len(code):
        return None
    start = owner
    while start > 0 and code[start - 1].type in (InterlisLexer.ABSTRACT, InterlisLexer.EXTENDED, InterlisLexer.FINAL):
        start -= 1
    return owner, code[colon - 1].text, surface, start, end


def _concrete_anyoid(code: list[Token], notes: list[ConversionNote]) -> None:
    """Note an `OID AS ANYOID` on a topic or class that is not ABSTRACT (2.4 makes ANYOID abstract)."""
    for i, token in enumerate(code):
        if token.type != InterlisLexer.OID or code[i + 1].type != InterlisLexer.AS:
            continue
        j = i + 2
        while code[j].type in (InterlisLexer.INTERLIS, InterlisLexer.DOT):
            j += 1
        if code[j].type != InterlisLexer.ANYOID:
            continue
        k = i
        while k > 0 and code[k].type not in (InterlisLexer.TOPIC, InterlisLexer.CLASS):
            k -= 1
        header = []
        while code[k].type != InterlisLexer.EQ:
            header.append(code[k].type)
            k += 1
        if InterlisLexer.ABSTRACT not in header:
            notes.append(
                ConversionNote(
                    "ILI-CONVERT-ANYOID-CONCRETE",
                    token.line,
                    "OID AS ANYOID on a concrete topic or class is not valid in 2.4 (ANYOID is abstract); kept",
                )
            )


def _refsys(text: str, tokens: list[Token], code: list[Token], edits: list[Edit], notes: list[ConversionNote]) -> None:
    """Add `REFSYS "EPSG:n"` to the coordinate domain a `!!@CRS=EPSG:n` comment sits above; the comment stays."""
    for token in tokens:
        if token.channel == Token.DEFAULT_CHANNEL or not (match := _CRS_RE.match(token.text or "")):
            continue
        start = next((n for n, t in enumerate(code) if t.tokenIndex > token.tokenIndex), None)
        end = None if start is None else _coordinate_definition_end(code, start)
        if end is None:
            notes.append(
                ConversionNote(
                    "ILI-CONVERT-CRS-NOT-PLACED",
                    token.line,
                    f"!!@CRS={match.group(1)[5:]} is not above a COORD domain with two axes: kept as a comment only",
                )
            )
        elif end is not False and _WITHOUT_REFSYS not in text[code[end - 1].stop + 1 : code[end].start]:
            edits.append((code[end].start, code[end].start, f' REFSYS "{match.group(1)}"'))


def _coordinate_definition_end(code: list[Token], start: int) -> int | bool | None:
    """Index of the `;` ending the domain definition at `start` if it reads `Name ... = COORD n, n ...;`.

    False when it already has a REFSYS clause, None when it is not such a definition.
    """
    i = start + 1 if code[start].type == InterlisLexer.DOMAIN else start
    while i < len(code) and code[i].type not in (InterlisLexer.EQ, InterlisLexer.SEMI):
        i += 1
    i += 1
    if i < len(code) and code[i].type == InterlisLexer.MANDATORY:
        i += 1
    if i >= len(code) or code[i].type not in _COORD_KINDS:
        return None
    depth, axes = 0, 1
    for j in range(i, len(code)):
        kind = code[j].type
        if kind in _OPENERS:
            depth += 1
        elif kind in _CLOSERS:
            depth -= 1
        elif kind == InterlisLexer.REFSYS:
            return False
        elif kind == InterlisLexer.COMMA and depth == 0:
            axes += 1
        elif kind == InterlisLexer.SEMI and depth == 0:
            return j if axes >= 2 else None
    return None


def to_23(
    text: str, bindings: Mapping[str, Sequence[str]] | None = None, others: Iterable[str] = ()
) -> ConversionResult:
    """Convert the text of an INTERLIS 2.4 model file to INTERLIS 2.3; a file that is not 2.4 is returned as is.

    A 2.4 file that uses a construct 2.3 lacks (its reserved words, e.g. MULTICOORD or GENERIC) is not converted.
    `bindings` names, for a model of generic domains, the models that give them their concrete form: a class with
    an attribute of one of its domains then becomes abstract, with one extension per concrete model. `others` are the
    texts of other model files: a class here that extends one of their rewritten classes gets its own extensions.
    """
    tokens = _tokens(text)
    code = [t for t in tokens if t.channel == Token.DEFAULT_CHANNEL]
    header = _HEADER_24_RE.match(text, code[0].start) if code and code[0].type == InterlisLexer.INTERLIS else None
    if header is None:
        return ConversionResult(text)
    edits: list[Edit] = [(header.start(), header.end(), "INTERLIS" + header.group(1) + "2.3")]
    notes: list[ConversionNote] = []
    context_bindings, converted = _contexts(text, code, edits, notes)
    bindings = {**context_bindings, **(bindings or {})}
    converted |= (
        _multi_attributes(text, code, edits, notes)
        | _multi_domains(text, code, edits, notes)
        | _generic_domains(text, code, edits, notes)
        | _deferred_generics(text, code, edits, notes, bindings)
    )
    if bindings:
        _bound_classes(text, code, edits, notes, bindings, _outer_index(others, bindings) if others else None)
    for k, token in enumerate(code):
        if token.type not in KEYWORDS_SINCE_24 or token.type == InterlisLexer.REFSYS or k in converted:
            continue
        generic = token.type in _GENERIC_TOKENS
        notes.append(
            ConversionNote(
                "ILI-CONVERT-GENERIC" if generic else "ILI-CONVERT-24-ONLY",
                token.line,
                (
                    _GENERIC_MESSAGE.format(word=token.text)
                    if generic
                    else f"{token.text} exists only in INTERLIS 2.4: the model cannot be written in 2.3"
                ),
                blocking=True,
            )
        )
    for match in LINE_ATTRIBUTES_COMMENT_RE.finditer(text):
        edits.append((match.start(), match.end(), match.group(1)))
    for pattern in (_GENERATED_STRUCTURE_RE, _GENERATED_ATTRIBUTE_RE):
        edits.extend((match.start(), match.end(), "") for match in pattern.finditer(text))
    _crs_comments(text, tokens, code, edits, notes)
    _mark_without_refsys(tokens, code, edits)
    out = text
    for start, end, replacement in sorted(edits, reverse=True):
        out = out[:start] + replacement + out[end:]
    return ConversionResult(out, notes)


@dataclass
class _Definition:
    """A CLASS or STRUCTURE of a file: where it is, who it extends, and its attributes of a bound generic domain."""

    start: int  # index of the CLASS/STRUCTURE token
    eq: int
    end: int  # index of the closing END
    name: str
    qualified: str  # Model.Topic.Name
    parent: str | None  # the base as written
    own: list[tuple[int, tuple[str, bool, str, str]]]  # (colon index, (attribute, mandatory, model, domain))


def _definitions(code: list[Token], bindings: Mapping[str, Sequence[str]]) -> list[_Definition]:
    """Every class and structure of the file, with the attributes typed by a domain of a bound generic model."""
    found = []
    models = _models(code)
    for i, token in enumerate(code):
        if token.type not in (InterlisLexer.CLASS, InterlisLexer.STRUCTURE) or code[i + 1].type != InterlisLexer.Name:
            continue
        eq = next((k for k in range(i, len(code)) if code[k].type == InterlisLexer.EQ), None)
        end = None if eq is None else _end_of(code, eq, code[i + 1].text)
        if end is None:
            continue
        parent = next(
            (
                "".join(t.text for t in code[k + 1 : k + 2 + 2 * _qualifier(code, k + 1)])
                for k in range(i, eq)
                if code[k].type == InterlisLexer.EXTENDS
            ),
            None,
        )
        model = next((m for m, lo, hi in models if lo <= i < hi), "")
        topic = next(
            (
                code[k + 1].text
                for k in range(i, 0, -1)
                if code[k].type == InterlisLexer.TOPIC
                and code[k - 1].type != InterlisLexer.DOT
                and (e := _end_of(code, k, code[k + 1].text)) is not None
                and e > i
            ),
            "",
        )
        own = [(c, (code[c - 1].text, m, mod, dom)) for c, m, mod, dom in _bound_attributes(code, eq, end, bindings)]
        found.append(_Definition(i, eq, end, code[i + 1].text, f"{model}.{topic}.{code[i + 1].text}", parent, own))
    return found


def _resolve(index: Mapping[str, list], reference: str, definition_qualified: str) -> list:
    """The attributes of the base `reference` (as written in the definition `definition_qualified`), if known."""
    matches = [k for k in index if k == reference or k.endswith("." + reference)]
    nearby = [k for k in matches if k.rsplit(".", 1)[0] == definition_qualified.rsplit(".", 1)[0]]
    chosen = nearby or matches
    return index[chosen[0]] if len(chosen) == 1 else []


def _outer_index(others: Iterable[str], bindings: Mapping[str, Sequence[str]]) -> dict[str, list]:
    """For the definitions of other model files that have, or inherit, a bound attribute: those attributes."""
    parsed = [_definitions(_tokens_of(t), bindings) for t in others if any(m in t for m in bindings)]
    index: dict[str, list] = {}
    for _ in range(4):  # a chain of bases across files
        before = len(index)
        for definitions in parsed:
            for d in definitions:
                used = [*(_resolve(index, d.parent, d.qualified) if d.parent else []), *(u for _, u in d.own)]
                if used:
                    index[d.qualified] = used
        if len(index) == before:
            break
    return index


def _bound_classes(
    text: str,
    code: list[Token],
    edits: list[Edit],
    notes: list[ConversionNote],
    bindings: Mapping[str, Sequence[str]],
    outer: Mapping[str, list] | None = None,
) -> None:
    """Make each class or structure with an attribute of a bound generic model's domain abstract, with one extension
    per bound model.

    2.4 leaves the concrete coordinate domain of such an attribute to the basket (`ili:domains`); 2.3 fixes it in the
    model: the definition and the attribute are ABSTRACT and a specialization per concrete model redefines the
    attribute (`<Name>_<ConcreteModel>`, a name proposed here: neither manual gives one). A definition that extends
    one of these inherits its abstract attributes, so it gets its own specializations. FINAL would forbid them: it is
    replaced by ABSTRACT.
    """
    imported = {t.text for n, t in enumerate(code) if t.type == InterlisLexer.Name and _in_imports(code, n)}
    index: dict[str, list] = dict(outer or {})
    needed: list[str] = []
    for d in _definitions(code, bindings):
        i, name, token = d.start, d.name, code[d.start]
        own = d.own
        used = [*(_resolve(index, d.parent, d.qualified) if d.parent else []), *(u for _, u in own)]
        if not used:
            continue
        index[d.qualified] = used
        end = d.end
        props = _properties(code, i + 2)
        if props is not None and any(t.type == InterlisLexer.FINAL for t in code[props[0] : props[1]]):
            _replace_final(code, props, edits)
            notes.append(
                ConversionNote(
                    "ILI-CONVERT-GENERIC",
                    token.line,
                    f"{name} was FINAL: it is ABSTRACT in 2.3, as its specializations need to extend it",
                )
            )
        else:
            _make_abstract(code, i + 1, edits)
        for colon, _ in own:
            _make_abstract(code, colon - 1, edits)
        concrete = sorted({m for _, _, model, _ in used for m in bindings[model]})
        indent = _indent(text, token.start)
        body = ""
        for model_name in concrete:
            redefined = "".join(
                f"\n{indent}  {attribute} (EXTENDED): {'MANDATORY ' if mandatory else ''}{model_name}.{domain};"
                for attribute, mandatory, model, domain in used
                if model_name in bindings[model]
            )
            sub = f"{name}_{model_name}"
            definition = f"{token.text} {sub} EXTENDS {name} ={redefined}\n{indent}END {sub};"
            body += "\n" + indent + _GENERATED_CLASS.format(text=definition)
            needed.append(model_name)
        edits.append((code[end + 2].stop + 1, code[end + 2].stop + 1, body))
        notes.append(
            ConversionNote(
                "ILI-CONVERT-GENERIC",
                token.line,
                (
                    (
                        f"{name} becomes abstract with one extension per concrete model ({', '.join(concrete)}): "
                        f"{', '.join(f'{name}_{m}' for m in concrete)}, names proposed here; its objects take the "
                        "extension of their basket's domain in the transfer"
                    )
                    if concrete
                    else f"{name} becomes abstract: no concrete model is known for its generic domains"
                ),
            )
        )
    header = next((n for n, t in enumerate(code) if t.type == InterlisLexer.MODEL), None)
    eq = (
        None
        if header is None
        else next((k for k in range(header, len(code)) if code[k].type == InterlisLexer.EQ), None)
    )
    if eq is not None:
        lines = "".join(
            f"\n  IMPORTS {m}; /* 2.4 generated import */" for m in dict.fromkeys(needed) if m not in imported
        )
        if lines:
            edits.append((code[eq].stop + 1, code[eq].stop + 1, lines))


def _context_entries(code: list[Token], at: int) -> tuple[list[tuple[str, list[str]]], int]:
    """The entries `Generic = Concrete {OR Concrete};` of the CONTEXT clause at `at`, and the index of its last `;`."""
    entries: list[tuple[str, list[str]]] = []
    j = at + 3  # CONTEXT Name =
    last = at + 2
    while j < len(code) and code[j].type == InterlisLexer.Name:
        semi = next((k for k in range(j, len(code)) if code[k].type == InterlisLexer.SEMI), None)
        eq = next((k for k in range(j, semi or j) if code[k].type == InterlisLexer.EQ), None)
        if semi is None or eq is None:
            break
        refs = "".join(t.text for t in code[eq + 1 : semi]).split("OR")
        entries.append(("".join(t.text for t in code[j:eq]), refs))
        last, j = semi, semi + 1
    return entries, last


def _contexts(
    text: str, code: list[Token], edits: list[Edit], notes: list[ConversionNote]
) -> tuple[dict[str, list[str]], set[int]]:
    """The bindings the CONTEXT clauses state (generic model -> concrete models); each clause becomes a comment.

    A context fixes, for a generic coordinate domain, one concrete domain or a choice among several made per basket
    (RM24 3.8.8): the same information as a binding, so 2.3 gets it from the specializations.
    """
    bindings: dict[str, list[str]] = {}
    done: set[int] = set()
    for i, token in enumerate(code):
        if token.type != InterlisLexer.CONTEXT or code[i + 1].type != InterlisLexer.Name:
            continue
        entries, last = _context_entries(code, i)
        if not entries:
            continue
        for generic, concretes in entries:
            models = bindings.setdefault(generic.split(".")[0], [])
            models.extend(m for m in (c.split(".")[0] for c in concretes) if m not in models)
        edits.append((token.start, code[last].stop + 1, _WAS.format(text=text[token.start : code[last].stop + 1])))
        done.update(range(i, last + 1))
        notes.append(
            ConversionNote(
                "ILI-CONVERT-GENERIC",
                token.line,
                f"CONTEXT {code[i + 1].text} is kept as a comment: its concrete models are the bindings of "
                f"{', '.join(bindings)}",
            )
        )
    return bindings, done


def _deferred_generics(
    text: str,
    code: list[Token],
    edits: list[Edit],
    notes: list[ConversionNote],
    bindings: dict[str, Sequence[str]],
) -> set[int]:
    """Comment out each `DEFERRED GENERICS ...;`; a generic model with no concrete model makes the topic abstract."""
    done: set[int] = set()
    for i, token in enumerate(code[:-1]):
        if token.type != InterlisLexer.DEFERRED or code[i + 1].type != InterlisLexer.GENERICS:
            continue
        end = next((k for k in range(i, len(code)) if code[k].type == InterlisLexer.SEMI), None)
        if end is None:
            continue
        models = {
            code[k].text
            for k in range(i + 2, end)
            if code[k].type == InterlisLexer.Name and code[k + 1].type == InterlisLexer.DOT
        }
        unbound = sorted(m for m in models if m not in bindings)
        if unbound:
            topic = next((k for k in range(i, 0, -1) if code[k].type == InterlisLexer.TOPIC), None)
            if topic is not None:
                _make_abstract(code, topic + 1, edits)
            for model in unbound:
                bindings[model] = []
            notes.append(
                ConversionNote(
                    "ILI-CONVERT-GENERIC",
                    token.line,
                    f"no concrete model is known for the generic domains of {', '.join(unbound)}: the topic and the "
                    "classes using them stay abstract, to be extended by a model that makes them concrete",
                )
            )
        edits.append((token.start, code[end].stop + 1, _WAS.format(text=text[token.start : code[end].stop + 1])))
        done.update(range(i, end + 1))
    return done


def discover_bindings(texts: Iterable[str]) -> dict[str, list[str]]:
    """The bindings the model files `texts` state: a CONTEXT's concrete models, else the models extending a generic one.

    A model of generic domains is bound to the models that define a domain extending one of them (CHBase V2's
    `Geometry_V2` to `GeometryCHLV95_V2`, `GeometryCHLV03_V2`). Only INTERLIS 2.4 files are read.
    """
    parsed = []
    for text in texts:
        if "INTERLIS 2.4" not in text[:2000] and "INTERLIS  2.4" not in text[:2000]:
            continue
        if not any(word in text for word in ("GENERIC", "CONTEXT", "EXTENDS")):
            continue
        parsed.append(_tokens_of(text))
    generics: dict[str, set[str]] = {}
    for code in parsed:
        for model, lo, hi in _models(code):
            for b, eq, _ in (d for d in _domain_defs(code) if lo <= d[0] < hi):
                if code[b + 1].type == InterlisLexer.LPAR and any(
                    t.type == InterlisLexer.GENERIC for t in code[b + 1 : eq]
                ):
                    generics.setdefault(model, set()).add(code[b].text)
    found: dict[str, list[str]] = {}
    contexts: dict[str, list[str]] = {}
    for code in parsed:
        for i, token in enumerate(code):
            if token.type == InterlisLexer.CONTEXT and code[i + 1].type == InterlisLexer.Name:
                for generic, concretes in _context_entries(code, i)[0]:
                    models = contexts.setdefault(generic.split(".")[0], [])
                    models.extend(m for m in (c.split(".")[0] for c in concretes) if m not in models)
        for model, lo, hi in _models(code):
            for b, eq, _ in (d for d in _domain_defs(code) if lo <= d[0] < hi):
                if (
                    code[b + 1].type == InterlisLexer.EXTENDS
                    and code[b + 3].type == InterlisLexer.DOT
                    and code[b + 4].text in generics.get(code[b + 2].text, ())
                ):
                    models = found.setdefault(code[b + 2].text, [])
                    if model not in models:
                        models.append(model)
    return {**found, **contexts}


def _tokens_of(text: str) -> list[Token]:
    return [t for t in _tokens(text) if t.channel == Token.DEFAULT_CHANNEL]


def _models(code: list[Token]) -> list[tuple[str, int, int]]:
    """Each MODEL of the file: (name, index of its MODEL token, index of the next one)."""
    starts = [k for k, t in enumerate(code) if t.type == InterlisLexer.MODEL and code[k + 1].type == InterlisLexer.Name]
    return [(code[a + 1].text, a, b) for a, b in zip(starts, [*starts[1:], len(code)])]


def _qualifier(code: list[Token], at: int) -> int:
    """How many `Name .` pairs precede the last name of the reference starting at `at`."""
    n = 0
    while code[at + 2 * n + 1].type == InterlisLexer.DOT:
        n += 1
    return n


def _replace_final(code: list[Token], props: tuple[int, int], edits: list[Edit]) -> None:
    """Replace FINAL in the properties at `props` by ABSTRACT (or drop it where ABSTRACT is already there)."""
    final = next(k for k in range(*props) if code[k].type == InterlisLexer.FINAL)
    if not any(t.type == InterlisLexer.ABSTRACT for t in code[props[0] : props[1]]):
        edits.append((code[final].start, code[final].stop + 1, "ABSTRACT /* 2.4: FINAL */"))
        return
    first, last = (final - 1, final) if code[final - 1].type == InterlisLexer.COMMA else (final, final + 1)
    original = ", FINAL" if first < final else "FINAL,"
    edits.append((code[first].start, code[last].stop + 1, _WAS.format(text=original)))


def _in_imports(code: list[Token], n: int) -> bool:
    """Whether the name at `n` sits in an IMPORTS statement."""
    k = n
    while k > 0 and code[k].type not in (InterlisLexer.SEMI, InterlisLexer.IMPORTS):
        k -= 1
    return code[k].type == InterlisLexer.IMPORTS


def _end_of(code: list[Token], eq: int, name: str) -> int | None:
    """Index of the `END` closing the definition of `name` that its `=` at `eq` opens."""
    for k in range(eq, len(code) - 2):
        if code[k].type == InterlisLexer.END and code[k + 1].text == name and code[k + 2].type == InterlisLexer.SEMI:
            return k
    return None


def _properties(code: list[Token], at: int) -> tuple[int, int] | None:
    """Range of the tokens inside the parenthesised properties starting at `at`, or None."""
    if code[at].type != InterlisLexer.LPAR:
        return None
    close = next((k for k in range(at, len(code)) if code[k].type == InterlisLexer.RPAR), None)
    return None if close is None else (at + 1, close)


def _make_abstract(code: list[Token], name: int, edits: list[Edit]) -> None:
    """Add ABSTRACT to the properties of the definition whose name token is at `name` (marked, to be undone)."""
    props = _properties(code, name + 1)
    if props is None:
        edits.append((code[name].stop + 1, code[name].stop + 1, " (ABSTRACT /* 2.4 added */)"))
    elif not any(t.type == InterlisLexer.ABSTRACT for t in code[props[0] : props[1]]):
        edits.append((code[props[1] - 1].stop + 1, code[props[1] - 1].stop + 1, ", ABSTRACT /* 2.4 added */"))


def _bound_attributes(
    code: list[Token], eq: int, end: int, bindings: Mapping[str, Sequence[str]]
) -> list[tuple[int, bool, str, str]]:
    """The attributes `Name: [MANDATORY] Model.Domain;` of a body, `Model` bound: (colon, mandatory, model, domain)."""
    found = []
    for k in range(eq + 1, end):
        if code[k].type != InterlisLexer.COLON or code[k - 1].type != InterlisLexer.Name:
            continue
        j = k + 1
        mandatory = code[j].type == InterlisLexer.MANDATORY
        j += mandatory
        if (
            code[j].text in bindings
            and code[j + 1].type == InterlisLexer.DOT
            and code[j + 2].type == InterlisLexer.Name
            and code[j + 3].type == InterlisLexer.SEMI
            and code[k - 2].type in (InterlisLexer.SEMI, InterlisLexer.EQ, InterlisLexer.ATTRIBUTE)
        ):
            found.append((k, mandatory, code[j].text, code[j + 2].text))
    return found


def _mark_without_refsys(tokens: list[Token], code: list[Token], edits: list[Edit]) -> None:
    """Mark a domain that has a `!!@CRS` comment but no REFSYS, so that going back to 2.4 does not add one."""
    for token in tokens:
        if token.channel == Token.DEFAULT_CHANNEL or not _CRS_RE.match(token.text or ""):
            continue
        start = next((n for n, t in enumerate(code) if t.tokenIndex > token.tokenIndex), None)
        end = None if start is None else _coordinate_definition_end(code, start)
        if type(end) is int and not any(code[k].type in _MULTI_TOKENS for k in range(start, end)):
            edits.append((code[end].start, code[end].start, _WITHOUT_REFSYS))


def _crs_comments(
    text: str, tokens: list[Token], code: list[Token], edits: list[Edit], notes: list[ConversionNote]
) -> None:
    """Replace each `REFSYS "EPSG:n"` clause by a `!!@CRS=EPSG:n` comment above its domain (kept if present)."""
    for n, token in enumerate(code):
        if token.type != InterlisLexer.REFSYS:
            continue
        epsg = code[n + 1].text.strip('"')
        first = n
        while first > 0 and code[first - 1].type not in (InterlisLexer.SEMI, InterlisLexer.DOMAIN):
            first -= 1
        previous = code[first - 1].tokenIndex if first else -1
        comments = [
            m.group(1)
            for t in tokens
            if previous < t.tokenIndex < code[first].tokenIndex and t.channel != Token.DEFAULT_CHANNEL
            if (m := _CRS_RE.match(t.text or ""))
        ]
        if comments and comments != [epsg]:
            notes.append(
                ConversionNote(
                    "ILI-CONVERT-CRS-CONFLICT",
                    token.line,
                    f'REFSYS "{epsg}" and !!@CRS={comments[0]} name different systems: 2.3 has only the comment',
                    blocking=True,
                )
            )
            continue
        edits.append((code[n - 1].stop + 1, code[n + 1].stop + 1, ""))
        if not comments:
            begin = text.rfind("\n", 0, code[first].start) + 1
            indent = text[begin : code[first].start]
            edits.append(
                (code[first].start, code[first].start, f"!!@CRS={epsg}\n{indent if not indent.strip() else ''}")
            )
