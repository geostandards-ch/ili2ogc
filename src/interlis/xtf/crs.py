"""Coordinate reference system of a coordinate domain, shared by the converters and the validators.

From the domain's `REFSYS "EPSG:<n>"` (RM24 3.8.8), else its `!!@CRS=EPSG:<n>` (the only way in INTERLIS 2.3);
a generic domain's comes through `EXTENDS`, the basket's `ili:domains` or a `CONTEXT`. Never guessed.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass

from interlis.builder.forward_refs import SymbolTable
from interlis.builder.repository import ModelRepository
from interlis.metamodel.instance import MetaInstance

CRS_URI_PREFIX = "http://www.opengis.net/def/crs/EPSG/0/"

_FALLBACK: ContextVar[int | None] = ContextVar("_FALLBACK", default=None)
# The current basket's `ili:domains`: generic domain qualified name -> concrete domain qualified name.
_ASSIGNED: ContextVar[dict[str, str] | None] = ContextVar("_ASSIGNED", default=None)

_CONTEXT_CLASS = "IlisMeta16.ModelData.Context"
_MODEL_CLASS = "IlisMeta16.ModelData.Model"


@dataclass(frozen=True)
class CrsResolution:
    """The CRS of a coordinate domain, or the reason it has none.

    `provenance` is "refsys", "annotation", "extends", "context", "basket" or "cli"; `warnings` are
    `(rule, detail)` findings.
    """

    epsg: int | None = None
    provenance: str | None = None
    domain: MetaInstance | None = None
    reason: str | None = None
    detail: str = ""
    warnings: tuple[tuple[str, str], ...] = ()

    @property
    def uri(self) -> str | None:
        """The `http://www.opengis.net/def/crs/EPSG/0/<code>` URI, or `None` when unresolved."""
        return None if self.epsg is None else f"{CRS_URI_PREFIX}{self.epsg}"


@contextlib.contextmanager
def fallback_crs(epsg: int | None) -> Iterator[None]:
    """Within the block, a domain that declares no `!!@CRS` gets `epsg` (the user's `--crs`).

    Other failures (ambiguous context, bad annotation, unbound generic domain) stay unresolved.
    """
    token = _FALLBACK.set(epsg)
    try:
        yield
    finally:
        _FALLBACK.reset(token)


@contextlib.contextmanager
def assigned_domains(assignments: dict[str, str] | None) -> Iterator[None]:
    """Within the block, a generic domain the basket's `ili:domains` assigns takes that concrete domain."""
    token = _ASSIGNED.set(assignments or None)
    try:
        yield
    finally:
        _ASSIGNED.reset(token)


def _lookup_domain(name: str, symbol_table: SymbolTable | None, repository: ModelRepository | None) -> object:
    found = symbol_table.resolve(name) if symbol_table is not None else None
    if found is None and repository is not None and "." in name:
        found = repository.resolve_external(name.split(".", 1)[0], name, ["CoordType", "Domain"])
    return found


def _assigned_concrete(
    domain: MetaInstance, symbol_table: SymbolTable | None, repository: ModelRepository | None
) -> tuple[MetaInstance | None, str | None]:
    """`(concrete domain, assignment text)` the current basket's `ili:domains` gives `domain` or an ancestor.

    `(None, text)` when the assignment names a domain that does not resolve; `(None, None)` when none applies.
    """
    assignments = _ASSIGNED.get()
    if assignments is None:
        return None, None
    chain = _chain(domain)
    for generic_name, concrete_name in assignments.items():
        generic = _lookup_domain(generic_name, symbol_table, repository)
        if generic is not None and any(generic is c for c in chain):
            concrete = _lookup_domain(concrete_name, symbol_table, repository)
            return (concrete if isinstance(concrete, MetaInstance) else None), f"{generic_name}={concrete_name}"
    return None, None


def _name_of(domain: MetaInstance) -> str:
    return getattr(domain, "Name", None) or "<anonymous>"


def _own_annotation(domain: MetaInstance) -> CrsResolution | None:
    """The CRS declared on `domain` itself: its `REFSYS`, else its `!!@CRS` annotation; `None` if neither."""
    annotation = _own_crs_annotation(domain)
    raw = getattr(domain, "RefSys", None)
    if raw is None:
        return annotation
    scheme, _, code = raw.partition(":")
    if scheme.strip().upper() != "EPSG" or not code.strip().isdigit():
        return CrsResolution(
            reason="invalid-annotation",
            domain=domain,
            detail=f'domain {_name_of(domain)}: REFSYS "{raw}" is not EPSG:<digits>',
        )
    epsg = int(code.strip())
    warnings = ()
    if annotation is not None and annotation.epsg not in (None, epsg):
        warnings = (
            (
                "CRS-REFSYS-ANNOTATION-CONFLICT",
                f'domain {_name_of(domain)}: REFSYS "{raw}" kept over !!@CRS=EPSG:{annotation.epsg}',
            ),
        )
    return CrsResolution(epsg=epsg, provenance="refsys", domain=domain, warnings=warnings)


def _own_crs_annotation(domain: MetaInstance) -> CrsResolution | None:
    """The `!!@CRS` annotation on `domain` itself, a failed resolution if it is unusable, `None` if absent."""
    annotations = [m for m in getattr(domain, "MetaAttribute", None) or [] if getattr(m, "Name", None) == "CRS"]
    if not annotations:
        return None
    if len(annotations) > 1:
        values = ", ".join(str(a.Value) for a in annotations)
        return CrsResolution(
            reason="duplicate-annotation",
            domain=domain,
            detail=f"domain {_name_of(domain)} carries {len(annotations)} !!@CRS annotations ({values})",
        )
    raw = annotations[0].Value
    scheme, _, code = (raw or "").partition(":")
    if scheme.strip().upper() != "EPSG" or not code.strip().isdigit():
        return CrsResolution(
            reason="invalid-annotation",
            domain=domain,
            detail=f"domain {_name_of(domain)}: !!@CRS={raw} is not EPSG:<digits>",
        )
    gap = getattr(annotations[0], "_line_gap", None)
    warnings = ()
    if gap is not None and gap > 1:
        warnings = (
            (
                "CRS-ANNOTATION-DISTANT",
                f"domain {_name_of(domain)}: !!@CRS={raw} sits {gap} lines above it (comments or blank lines between)",
            ),
        )
    return CrsResolution(epsg=int(code.strip()), provenance="annotation", domain=domain, warnings=warnings)


def _along_extends(domain: MetaInstance) -> CrsResolution | None:
    """The first annotation on `domain` or an ancestor of its `EXTENDS` chain, `None` if the chain has none."""
    seen: set[int] = set()
    current: MetaInstance | None = domain
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        found = _own_annotation(current)
        if found is not None:
            if found.epsg is not None and current is not domain:
                return CrsResolution(
                    epsg=found.epsg,
                    provenance="extends",
                    domain=current,
                    warnings=found.warnings,
                )
            return found
        parent = getattr(current, "Super", None)
        if parent is None:
            return None
        if not isinstance(parent, MetaInstance):
            return CrsResolution(
                reason="unresolved-super",
                detail=f"domain {_name_of(current)} extends a domain whose model is not available",
            )
        current = parent
    return None


def _chain(domain: MetaInstance) -> list[MetaInstance]:
    """`domain` then each ancestor of its `EXTENDS` chain that resolved (cycle-safe)."""
    out: list[MetaInstance] = []
    current: MetaInstance | None = domain
    while isinstance(current, MetaInstance) and all(current is not seen for seen in out):
        out.append(current)
        current = getattr(current, "Super", None)
    return out


def context_instances(symbol_table: SymbolTable | None, repository: ModelRepository | None) -> list[MetaInstance]:
    """Every `Context` declared in a MODEL that is actually imported, without duplicates.

    Sibling models in one file share a symbol table, so only the imported model's own contexts are kept.
    """
    models: list[MetaInstance] = []
    if symbol_table is not None:
        models.extend(
            inst
            for inst in symbol_table.all_registered()
            if isinstance(inst, MetaInstance) and inst._qualified_class == _MODEL_CLASS
        )
    if repository is not None:
        for model_name, table in repository.loaded_models().items():
            if table is None:
                continue
            model = table.resolve(model_name, kind_hint="Model")
            if isinstance(model, MetaInstance):
                models.append(model)
    seen: set[int] = set()
    contexts: list[MetaInstance] = []
    for model in models:
        for element in getattr(model, "Element", None) or []:
            if (
                isinstance(element, MetaInstance)
                and element._qualified_class == _CONTEXT_CLASS
                and id(element) not in seen
            ):
                seen.add(id(element))
                contexts.append(element)
    return contexts


def context_binding(
    domain: MetaInstance | None, symbol_table: SymbolTable | None, repository: ModelRepository | None
) -> list[MetaInstance] | None:
    """The concrete domains a `CONTEXT` binds `domain` (or an ancestor) to, `None` if none does.

    Several entries are OR-ed alternatives, which makes the binding ambiguous.
    """
    if domain is None:
        return None
    candidates = _chain(domain)
    for context in context_instances(symbol_table, repository):
        for generic_def in getattr(context, "GenericDef", None) or []:
            domains = getattr(generic_def, "GenericDomain", None) or []
            if not domains or not any(domains[0] is c for c in candidates):
                continue
            links = getattr(generic_def, "ConcreteForGeneric", None) or []
            return [
                c
                for link in links
                for c in (getattr(link, "ConcreteDomain", None) or [])
                if isinstance(c, MetaInstance)
            ]
    return None


def context_concrete_domain(
    domain: MetaInstance | None, symbol_table: SymbolTable | None, repository: ModelRepository | None
) -> MetaInstance | None:
    """The concrete domain of `domain`: the basket's `ili:domains`, else a single `CONTEXT` binding, else `None`."""
    if domain is None or not any(getattr(d, "Generic", False) for d in _chain(domain)):
        return None  # only a GENERIC domain is bound; checked first as validators call this per value
    assigned, _ = _assigned_concrete(domain, symbol_table, repository)
    if assigned is not None:
        return assigned
    binding = context_binding(domain, symbol_table, repository)
    return binding[0] if binding is not None and len(binding) == 1 else None


def resolve_crs(
    coord_type: MetaInstance | None,
    *,
    symbol_table: SymbolTable | None = None,
    repository: ModelRepository | None = None,
) -> CrsResolution:
    """`_resolve`, then the `--crs` fallback for a domain declaring none."""
    found = _resolve(coord_type, symbol_table=symbol_table, repository=repository)
    fallback = _FALLBACK.get()
    if fallback is None or found.reason != "undeclared":
        return found
    return CrsResolution(
        epsg=fallback,
        provenance="cli",
        domain=found.domain,
        warnings=(("CRS-DEFAULT-APPLIED", f"{found.detail}; --crs EPSG:{fallback} used"),),
    )


def _resolve(
    coord_type: MetaInstance | None,
    *,
    symbol_table: SymbolTable | None = None,
    repository: ModelRepository | None = None,
) -> CrsResolution:
    """Resolve a domain's CRS: its own `!!@CRS`, else its `EXTENDS` chain's, else its `CONTEXT`'s.

    A missing, duplicated or malformed annotation, or an ambiguous `CONTEXT`, gives an unresolved result.
    """
    if coord_type is None:
        return CrsResolution(reason="unresolved-type", detail="vertex CoordType not resolved")
    direct = _along_extends(coord_type)
    if direct is not None:
        return direct
    assigned, assignment = _assigned_concrete(coord_type, symbol_table, repository)
    if assignment is not None:
        if assigned is None:
            return CrsResolution(
                reason="generic-unbound",
                domain=coord_type,
                detail=f"the basket's ili:domains {assignment} names a domain that is not available",
            )
        concrete = _along_extends(assigned)
        if concrete is None or concrete.epsg is None:
            return concrete or CrsResolution(
                reason="undeclared",
                domain=assigned,
                detail=f"{_name_of(assigned)}, assigned by the basket's ili:domains, declares no CRS",
            )
        return CrsResolution(
            epsg=concrete.epsg, provenance="basket", domain=concrete.domain, warnings=concrete.warnings
        )
    binding = context_binding(coord_type, symbol_table, repository)
    if binding is not None:
        if len(binding) != 1:
            names = ", ".join(_name_of(c) for c in binding) or "no domain"
            return CrsResolution(
                reason="ambiguous-context",
                domain=coord_type,
                detail=f"a CONTEXT binds {_name_of(coord_type)} to {names}: choosing one would invent a CRS",
            )
        concrete = _along_extends(binding[0])
        if concrete is None:
            return CrsResolution(
                reason="undeclared",
                domain=binding[0],
                detail=f"{_name_of(binding[0])}, the CONTEXT's concrete domain, has no !!@CRS",
            )
        if concrete.epsg is None:
            return concrete
        return CrsResolution(
            epsg=concrete.epsg, provenance="context", domain=concrete.domain, warnings=concrete.warnings
        )
    if getattr(coord_type, "Generic", None):
        return CrsResolution(
            reason="generic-unbound",
            domain=coord_type,
            detail=f"generic domain {_name_of(coord_type)} is bound by no CONTEXT in scope",
        )
    return CrsResolution(
        reason="undeclared",
        domain=coord_type,
        detail=f"domain {_name_of(coord_type)} and its ancestors carry no !!@CRS",
    )


def reason_rule(reason: str, converter: str) -> str:
    """The diagnostic id of an unresolved `CrsResolution.reason` for `converter` (`"SQL"` or `"JSONFG"`)."""
    if reason in ("unresolved-type", "unresolved-super", "generic-unbound"):
        return f"{converter}-GEOM-NO-CRS"
    if reason == "undeclared":
        return f"{converter}-GEOM-CRS-UNDECLARED"
    return {
        "ambiguous-context": "CRS-CONTEXT-AMBIGUOUS",
        "invalid-annotation": "CRS-ANNOTATION-INVALID",
        "duplicate-annotation": "CRS-ANNOTATION-DUPLICATE",
    }[reason]


def crs_uri(
    coord_type: MetaInstance | None,
    *,
    symbol_table: SymbolTable | None = None,
    repository: ModelRepository | None = None,
) -> str | None:
    """`resolve_crs(...).uri`: the JSON-FG `coordRefSys` URI, `None` when unresolved."""
    return resolve_crs(coord_type, symbol_table=symbol_table, repository=repository).uri


__all__ = [
    "CRS_URI_PREFIX",
    "CrsResolution",
    "assigned_domains",
    "context_binding",
    "context_concrete_domain",
    "context_instances",
    "crs_uri",
    "fallback_crs",
    "reason_rule",
    "resolve_crs",
]
