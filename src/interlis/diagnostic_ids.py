"""Stable identifiers for every converter/builder diagnostic; never rename one.

`REGISTRY` maps id -> (klass, one_line). `klass` is "A" (not yet implemented), "B" (cannot be expressed in the
target) or "C" (missing input, e.g. no `--repo`).
"""

from __future__ import annotations

REGISTRY: dict[str, tuple[str, str]] = {
    # -- convert-sql: CREATE TABLE ---------------------------------------
    "SQL-STRUCT-NESTED-DEEP": ("A", "STRUCTURE nested more than two levels deep is not flattened"),
    "SQL-VIEW-JOIN-ASSOCIATION": (
        "B",
        "JOIN OF without WHERE (a cross product in INTERLIS) joined along the association linking its bases",
    ),
    "SQL-GEOM-ARCS-STROKED": (
        "B",
        "geometry admits ARCS but the column is linear: stroke arc segments on load (ST_CurveToLine)",
    ),
    "SQL-GPKG-GEOM-SPLIT": (
        "B",
        "GeoPackage allows one geometry column per table: each further one moves to a 1:1 side table",
    ),
    "SQL-ASSOC-ROLES-UNRESOLVED": (
        "C",
        "link table of an association whose roles did not resolve (its base association's model is missing)",
    ),
    "SQL-STRUCT-ABSTRACT": ("A", "ABSTRACT structure attribute with no concrete subclass in scope for a table"),
    "SQL-ATTR-TYPE-UNMAPPED": (
        "A",
        "a RESOLVED attribute type has no column in the mapped scalar/geometry/reference/structure set",
    ),
    "SQL-BAGLIST-ELEMENT-UNMAPPED": ("A", "BAG/LIST OF an ABSTRACT structure with no concrete subclass in scope"),
    "SQL-BAGLIST-ELEMENT-UNRESOLVED": ("C", "BAG/LIST OF element type did not resolve - provide its model via --repo"),
    "SQL-REF-TARGET-UNRESOLVED": (
        "C",
        "REFERENCE TO / role target did not resolve - provide its model via --repo/--catalog",
    ),
    "SQL-GEOM-CRS-UNDECLARED": (
        "B",
        "geometry column dropped: its coordinate domain and its ancestors carry no !!@CRS (a CRS is never guessed)",
    ),
    "SQL-GEOM-NO-CRS": (
        "C",
        "geometry column dropped: its domain's base model or CONTEXT is not available - provide it via --repo",
    ),
    "SQL-FK-CROSS-MODEL-DROPPED": (
        "C",
        "FOREIGN KEY target lives in a model not in this conversion - pass it via --catalog",
    ),
    # -- convert-sql: UNIQUE -------------------------------------------------
    "SQL-UNIQUE-BASKET": ("A", "basket-scoped UNIQUE (no per-attribute path) is not generated"),
    "SQL-UNIQUE-CROSS-REF": ("A", "UNIQUE navigating a '->' reference is not a plain SQL table constraint"),
    "SQL-UNIQUE-LOCAL-UNSUPPORTED": (
        "A",
        "UNIQUE (LOCAL) path shape outside the single-role-hop + attribute-list form",
    ),
    "SQL-UNIQUE-COL-UNMAPPED": ("A", "UNIQUE references a column whose attribute type was not mapped"),
    # -- convert-sql: CHECK / CONSTRAINT ----------------------------------
    "SQL-CHECK-EXPR-UNSUPPORTED": (
        "B",
        "CONSTRAINT expression needs object-graph/aggregate/function context a per-row CHECK cannot express",
    ),
    "SQL-CONSTRAINT-NOT-ROWLOCAL": ("B", "CONSTRAINT is not a row-local MANDATORY CONSTRAINT - no CHECK generated"),
    "SQL-CONSTRAINT-PLAUSIBILITY": (
        "B",
        "percentage-based plausibility CONSTRAINT - a population ratio, not a per-row CHECK",
    ),
    "SQL-CONSTRAINT-SET": ("B", "SET CONSTRAINT is a whole-population check - no per-row CHECK can express it"),
    "SQL-CONSTRAINT-EXISTENCE": ("B", "EXISTENCE CONSTRAINT is a cross-class check - no per-row CHECK can express it"),
    # -- convert-sql: CREATE VIEW --------------------------------------------
    "SQL-VIEW-BASE-MISSING": (
        "C",
        "a VIEW base/join/navigation target table is not in this conversion - pass its model via --repo/--catalog",
    ),
    "SQL-VIEW-EXPR-UNTRANSLATABLE": (
        "B",
        "a VIEW attribute/WHERE expression is outside the path/constant/DEFINED/relational subset a SQL view can carry",
    ),
    "SQL-VIEW-ATTR-DROPPED": (
        "A",
        "an ALL OF pass-through attribute could not be projected as a single column and was dropped",
    ),
    "SQL-VIEW-NO-ATTRS": ("B", "a VIEW has no projectable ATTRIBUTE definitions - nothing to SELECT"),
    "SQL-VIEW-CONSTRAINT-DROPPED": (
        "B",
        "a VIEW-level UNIQUE/SET/EXISTENCE/CONSTRAINT cannot be carried onto a CREATE VIEW",
    ),
    "SQL-VIEW-FORMATION-UNSUPPORTED": (
        "A",
        "an AGGREGATION/INSPECTION VIEW member cannot be expressed in SQL (user FUNCTION, ArcPoint, THISAREA/THATAREA, "
        "a path deeper than the emitted child tables, a PostGIS-only AREA INSPECTION in a GeoPackage)",
    ),
    "SQL-VIEW-JOIN-UNLINKED": (
        "B",
        "a WHERE-less JOIN OF has 2+ bases with no direct association to join on - a comma-join would silently "
        "produce a Cartesian product",
    ),
    # -- convert (.ili -> JSON Schema) -------------------------------------
    "JSONSCHEMA-CLASS-UNRESOLVED": (
        "C",
        "a nested-structure Class is not reachable from the given roots - provide its model via --repo",
    ),
    "JSONSCHEMA-TYPE-UNSUPPORTED": ("A", "an attribute type is outside the mapped set - marked x-unsupported"),
    # -- convert-jsonfg (.xtf -> JSON-FG) --------------------------------
    "JSONFG-TYPE-UNSUPPORTED": ("A", "an attribute's type did not resolve - its wire value is passed through untyped"),
    "JSONFG-GEOMETRY-UNREADABLE": ("A", "a geometry value could not be read (e.g. a custom LINE FORM) - left out"),
    "JSONFG-PRIMARY-GEOMETRY-INVALID": (
        "C",
        "a !!@primaryGeometry designation is ignored: several attributes marked, a value other than true/false, "
        "or not a geometry",
    ),
    "JSONFG-MULTIVALUE-UNRESOLVED": ("C", "a BAG/LIST OF element type did not resolve - provide its model via --repo"),
    "JSONFG-VIEW-BASE-MISSING": ("C", "a VIEW base model is not resolvable - provide it via --repo"),
    "JSONFG-VIEW-WHERE-UNSUPPORTED": (
        "B",
        "a VIEW WHERE clause needs arithmetic/function-call context the evaluator does not support",
    ),
    "JSONFG-GEOM-NO-CRS": (
        "C",
        "a geometry is left out: its domain's base model or CONTEXT is not available - provide it via --repo",
    ),
    "JSONFG-GEOM-CRS-UNDECLARED": (
        "B",
        "a geometry is left out: its coordinate domain and its ancestors carry no !!@CRS (a CRS is never guessed)",
    ),
    # -- convert-ili ------------------------------------------------------
    "ILI-CONVERT-RESERVED-NAME": (
        "B",
        "a 2.3 name is a reserved word of 2.4: the 2.4 file would be invalid, the name is not renamed",
    ),
    "ILI-CONVERT-LINE-ATTRIBUTES": (
        "B",
        "LINE ATTRIBUTES has no 2.4 form: kept as a comment, its lines listed in a generated SurfaceEdge structure",
    ),
    "ILI-CONVERT-GENERIC": (
        "B",
        "a generic coordinate domain (GENERIC, CONTEXT, DEFERRED GENERICS) has no 2.3 form: the basket picks it",
    ),
    "ILI-CONVERT-MULTI-GEOMETRY": (
        "B",
        "a 2.4 MULTI* attribute type has no 2.3 form: it becomes a generated structure of parts, after CHBase's",
    ),
    "ILI-CONVERT-ANYOID-CONCRETE": ("B", "OID AS ANYOID on a concrete topic or class is invalid in 2.4: kept"),
    "ILI-CONVERT-24-ONLY": ("B", "a 2.4 reserved word is used: the model cannot be written in 2.3"),
    "ILI-CONVERT-CRS-CONFLICT": ("B", "REFSYS and !!@CRS name different systems: 2.3 keeps only the comment"),
    "ILI-CONVERT-CRS-NOT-PLACED": ("C", "a !!@CRS comment is not above a COORD domain with two axes: no REFSYS added"),
    "CRS-ANNOTATION-INVALID": ("C", "a domain's !!@CRS value is not EPSG:<digits> - no CRS is assumed"),
    "CRS-REFSYS-ANNOTATION-CONFLICT": (
        "B",
        "a domain's REFSYS and its !!@CRS name different EPSG codes - the REFSYS clause is used",
    ),
    "CRS-ANNOTATION-DUPLICATE": ("C", "a domain carries several !!@CRS annotations - no CRS is assumed"),
    "CRS-ANNOTATION-DISTANT": ("C", "a !!@CRS sits several lines above its domain (comments or blank lines between)"),
    "CRS-DEFAULT-APPLIED": ("C", "a domain declares no !!@CRS: the CRS given with --crs was used instead"),
    "CRS-CONTEXT-AMBIGUOUS": (
        "B",
        "a CONTEXT binds a generic domain to several OR-ed concrete domains - choosing one would invent a CRS",
    ),
    "JSONFG-DELETEOBJECT-NO-COLLECTION": (
        "B",
        "a DeleteObject names no class, so no OGC API collection to address its DELETE to - left out",
    ),
    "JSONFG-VIEW-PATH-UNRESOLVED": (
        "C",
        "a VIEW attribute path crosses a reference whose target is not in the transfer - pass it via --catalog",
    ),
    "JSONFG-VIEW-INSPECTION-GAP": ("A", "an INSPECTION VIEW's '-> attribute' path was not built by the model builder"),
    "JSONFG-VIEW-FORMATION-UNSUPPORTED": (
        "B",
        "an AGGREGATION column is a user FUNCTION over the implicit AGGREGATES bag (declared without a body - needs an "
        "external function engine), or an INSPECTION attribute reads a member the element type does not offer",
    ),
    # -- builder ----------------------------------------------------------
    "BUILD-TYPE-UNRESOLVED": (
        "A",
        "the model builder produced no Type instance for an attribute "
        "(unresolved cross-model name, or a predefined type not yet materialised)",
    ),
    "BUILD-SPEC-GAP-ALT-ABSENT": ("A", "a grammar alternative had no mapping rule and was treated as absent"),
    "BUILD-TRANSLATION-MISMATCH": (
        "B",
        "a TRANSLATION OF model's element count differs from its base - only the common prefix is aligned",
    ),
    "BUILD-IMPORT-INDIRECT": (
        "C",
        "a name qualified with a model its MODEL does not import (only imported indirectly) - add the IMPORTS",
    ),
    "BUILD-ILI-VERSION-MIXED": (
        "C",
        "a model imports a model found only in another INTERLIS version (2.3 vs 2.4) - ili2c refuses the mixture",
    ),
    "XTF-ILI-VERSION-MIXED": (
        "C",
        "a transfer encoded in one INTERLIS version (2.3/2.4) validated against a model of the other",
    ),
    "XTF-HEADER-MODEL-VERSION": (
        "C",
        "the model VERSION an XTF 2.3 header names is not in --repo; another version of the model is used",
    ),
    "ILI-LINE-ATTRIBUTES-24": (
        "B",
        "a model declaring INTERLIS 2.4 uses LINE ATTRIBUTES, which 2.4 abolished (ili2c: unexpected token LINE)",
    ),
    "BUILD-TRANSLATION-BASE-MISSING": (
        "C",
        "a TRANSLATION OF base model did not resolve - provide its directory via --repo",
    ),
}


def note(rule: str, message: str) -> str:
    """Return a `-- NOTE` body prefixed with its stable rule id: ``[RULE-ID] message``."""
    return f"[{rule}] {message}"
