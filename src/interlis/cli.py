"""INTERLIS runtime CLI: `interlis <command>`.

Thin entry point; the logic lives in interlis.runtime/interlis.builder. The grammar mapping data is read from the
installed package when present, else from the development checkout.
"""

import argparse
import contextlib
import functools
import importlib.resources
import json
import sys
import warnings
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from interlis.builder.forward_refs import SymbolTable
from interlis.builder.model_builder import InterlisModelBuilder
from interlis.builder.repository import ModelRepository, namespace_models
from interlis.cli_style import ExitCode, use_color
from interlis.cli_style import error as _error
from interlis.cli_style import warn as _warn
from interlis.convert import cartosym as _cartosym_mod
from interlis.convert import cql2 as _cql2_mod
from interlis.convert import ili_version as _ili_version_mod
from interlis.convert import jsonfg as _jsonfg_mod
from interlis.convert import jsonschema as _jsonschema_mod
from interlis.convert import sql as _sql_mod
from interlis.convert import xtf_encoding as _xtf_encoding_mod
from interlis.convert import xtf_writer as _xtf_writer_mod
from interlis.convert.jsonfg import transfer_to_feature_collection
from interlis.convert.jsonschema import model_to_json_schema
from interlis.convert.sql import build_tables, build_views, render_gpkg, render_postgresql
from interlis.convert.sql.ili2db import Ili2dbMeta, model_file
from interlis.convert.translation import (
    load_translation,
    rename_feature_collection,
    rename_json_schema,
    rename_sql_ddl,
)
from interlis.diagnostic_ids import REGISTRY
from interlis.diagnostics import (
    Diagnostic,
    DiagnosticBag,
    Location,
    builder_warnings_to_diagnostics,
    explain_rule,
    render_sarif,
    render_text,
    severity_for_class,
    similar_rules,
)
from interlis.metamodel.instance import MetaInstance
from interlis.runtime.parse import ili_version, meta_attribute_comments_in_file, parse_file, read_ili_text
from interlis.xtf.crs import fallback_crs
from interlis.xtf.jsonfg_validate import validate_jsonfg
from interlis.xtf.model_resolution import header_completeness, header_model_lookup, root_model_names
from interlis.xtf.parse import (
    class_topics,
    is_incremental,
    iter_objects,
    model_namespaces,
    parse_xtf,
    read_skeleton,
)
from interlis.xtf.validate import validate_stream, validate_transfer

_DEV_ROOT = Path(__file__).resolve().parent.parent.parent


@contextmanager
def _resource_dirs():
    """Yield (mappings_dir, spec_dir) as real `Path`s: the installed package's data if present, else the repo root."""
    spec_pkg = importlib.resources.files("interlis") / "spec_data" / "grammar" / "mapping"
    if spec_pkg.is_dir():
        with ExitStack() as stack:
            mappings_dir = stack.enter_context(
                importlib.resources.as_file(importlib.resources.files("interlis") / "mappings_data"),
            )
            spec_dir = stack.enter_context(importlib.resources.as_file(spec_pkg))
            yield mappings_dir, spec_dir
    else:
        yield _DEV_ROOT / "mappings", _DEV_ROOT / "spec/grammar/mapping"


def open_builder(repository: ModelRepository | None) -> InterlisModelBuilder:
    """Construct an `InterlisModelBuilder` from the packaged/dev-repo grammar+mapping resources.

    The constructor reads everything eagerly, so this scope can close right after - no timing change here.
    """
    with _resource_dirs() as (mappings_dir, spec_dir):
        return InterlisModelBuilder(mappings_dir, spec_dir, repository=repository)


def _build_reporting_input_problems(builder: InterlisModelBuilder, tree, *, quiet: bool = False) -> None:
    """Build `tree` without the builder's spec-gap noise, but print its input problems (class C, e.g. an import)."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        builder.build(tree)
    if quiet:
        return
    for diagnostic in builder_warnings_to_diagnostics(caught):
        if REGISTRY[diagnostic.rule][0] == "C":
            _warn(f"[{diagnostic.rule}] {diagnostic.message}")


def _tool_version() -> str:
    try:
        from importlib.metadata import version

        return version("interlis")
    except Exception:  # noqa: BLE001 - version metadata is best-effort, never a hard failure
        return "0"


def _package_version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("ili2ogc")
    except PackageNotFoundError:
        return "unknown"


def _write_text(path: str | Path, text: str, encoding: str = "utf-8") -> None:
    """Write `text` to `path`, creating its parent folder."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding=encoding)


def _open_output(path: str | Path):
    """Open `path` for writing text, creating its parent folder."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    return open(path, "w", encoding="utf-8")


def _add_diagnostic_args(subparser: argparse.ArgumentParser) -> None:
    """`--output-format` / `--report` / `--strict` - shared by convert/convert-sql/convert-jsonfg/validate."""
    subparser.add_argument(
        "--output-format",
        choices=("text", "sarif"),
        default="text",
        help="How diagnostics (NOT the primary output) are rendered on stderr. 'text' (default): "
        "one line per diagnostic, Ruff-style. 'sarif': a SARIF 2.1.0 log.",
    )
    subparser.add_argument(
        "--report",
        default=None,
        metavar="FILE",
        help="Also write a SARIF 2.1.0 diagnostics log to FILE, regardless of --output-format.",
    )
    subparser.add_argument(
        "--strict",
        action="store_true",
        help="Treat any diagnostic (note/warning) as a failure: exit 1 instead of 2.",
    )


def _finish(bag: DiagnosticBag, args: argparse.Namespace, *, extra_exit: int = 0) -> int:
    """Render `bag` per `args`, write `--report`, and return the exit code (0 clean, 2 degraded, 1 failed).

    A non-zero `extra_exit` from an earlier hard failure always wins.
    """
    fmt = getattr(args, "output_format", "text")
    report = getattr(args, "report", None)
    strict = getattr(args, "strict", False)
    if report is not None:
        _write_text(
            report,
            json.dumps(render_sarif(bag, tool_version=_tool_version()), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    if len(bag):
        if fmt == "sarif":
            print(
                json.dumps(render_sarif(bag, tool_version=_tool_version()), indent=2, ensure_ascii=False),
                file=sys.stderr,
            )
        else:
            print(render_text(bag, color=use_color(sys.stderr)), file=sys.stderr)
    return extra_exit or bag.exit_code(strict=strict)


def _describe(value, indent: int = 0, seen: set[int] | None = None) -> None:
    seen = seen if seen is not None else set()
    pad = "  " * indent
    if isinstance(value, MetaInstance):
        if id(value) in seen:
            print(f"{pad}<{value._qualified_class} Name={getattr(value, 'Name', None)!r}> (already shown)")
            return
        seen.add(id(value))
        name = getattr(value, "Name", None)
        short = value._qualified_class.rsplit(".", 1)[-1]
        suffix = f" Name={name!r}" if name is not None else ""
        kind = getattr(value, "Kind", None)
        if kind is not None:
            suffix += f" Kind={kind!r}"
        print(f"{pad}{short}{suffix}")
        for field, field_value in sorted(value.__dict__.items()):
            if field.startswith("_") or field in ("Name", "Kind"):
                continue
            _describe_field(field, field_value, indent + 1, seen)
        extra = value.model_extra or {}
        for field, field_value in sorted(extra.items()):
            _describe_field(field, field_value, indent + 1, seen)
    elif isinstance(value, list):
        for item in value:
            _describe(item, indent, seen)
    else:
        pass


def _describe_field(field: str, value, indent: int, seen: set[int]) -> None:
    pad = "  " * indent
    if isinstance(value, MetaInstance):
        print(f"{pad}{field}:")
        _describe(value, indent + 1, seen)
    elif isinstance(value, list) and value and isinstance(value[0], MetaInstance):
        print(f"{pad}{field}:")
        _describe(value, indent + 1, seen)
    elif value not in (None, [], {}, False):
        print(f"{pad}{field} = {value!r}")


def cmd_build(args: argparse.Namespace) -> int:
    path = Path(args.file)
    if not path.exists():
        _error(f"file not found: {path}")
        return ExitCode.NOT_FOUND

    tree, syntax_errors = parse_file(path)
    if syntax_errors:
        _error(f"{len(syntax_errors)} syntax error(s):")
        for e in syntax_errors:
            print(f"  {e}", file=sys.stderr)
        return ExitCode.INVALID

    repository = ModelRepository([Path(d) for d in args.repo]) if args.repo else None
    builder = open_builder(repository)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        model = builder.build(tree)

    _describe(model)

    if caught and not args.quiet:
        _warn(f"{len(caught)} warning(s):")
        for w in caught:
            print(f"  {w.message}", file=sys.stderr)

    return ExitCode.OK


# Every converter translates all five `View` formation laws, except the parts that stay a `-- NOTE`.
_SUPPORTED_VIEW_FORMATION_KINDS = _jsonschema_mod.SUPPORTED_VIEW_FORMATION_KINDS
_SQL_VIEW_FORMATION_KINDS = _SUPPORTED_VIEW_FORMATION_KINDS


def cmd_convert(args: argparse.Namespace) -> int:
    """Convert an .ili model to JSON Schema.

    Every Class, and every VIEW whatever its `FormationKind`, becomes a `$defs` entry; types outside the converter's
    coverage get an explicit `x-unsupported` marker.
    """
    path = Path(args.file)
    if not path.exists():
        _error(f"file not found: {path}")
        return ExitCode.NOT_FOUND

    tree, syntax_errors = parse_file(path)
    if syntax_errors:
        _error(f"{len(syntax_errors)} syntax error(s):")
        for e in syntax_errors:
            print(f"  {e}", file=sys.stderr)
        return ExitCode.INVALID

    repository = ModelRepository([Path(d) for d in args.repo]) if args.repo else None
    bag = DiagnosticBag()
    builder = open_builder(repository)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        # Pass this file's own `!!@Name=Value` meta-attributes so its MODEL-level metadata and a locally
        # declared CoordType's CRS are captured (an imported model's are handled by ModelRepository).
        root = builder.build(tree, meta_attributes=meta_attribute_comments_in_file(path))
    bag.extend(builder_warnings_to_diagnostics(caught, file=str(path)))

    roots = _jsonschema_mod.convertible_roots(builder.symbol_table)
    # `build()` returns the root Model only for a single-MODEL file; otherwise `x-meta` is omitted rather than
    # guessing which MODEL the metadata belongs to.
    root_model = (
        root if isinstance(root, MetaInstance) and root._qualified_class.rsplit(".", 1)[-1] == "Model" else None
    )
    schema = model_to_json_schema(roots, symbol_table=builder.symbol_table, model=root_model)
    bag.extend(_jsonschema_mod.collect_diagnostics(schema, file=str(path)))
    if args.lang:
        translation = load_translation(getattr(root_model, "Name", None) or "", args.lang, repository)
        if translation is None:
            _error(
                f"--lang {args.lang}: no TRANSLATION OF "
                f"{getattr(root_model, 'Name', path.stem)!r} for '{args.lang}' in --repo",
            )
            return ExitCode.NOT_FOUND
        schema = rename_json_schema(schema, translation)
    if args.schema_id and not args.collection:
        _error("--schema-id needs --collection")
        return ExitCode.INVALID
    if args.collection:
        try:
            schema = _jsonschema_mod.collection_schema(schema, args.collection, schema_id=args.schema_id)
        except KeyError:
            _error(f"--collection {args.collection}: no such class; available: {', '.join(schema.get('$defs', {}))}")
            return ExitCode.NOT_FOUND
    text = json.dumps(schema, indent=2, ensure_ascii=False)
    if args.output:
        _write_text(args.output, text + "\n", encoding="utf-8")
    else:
        print(text)
    return _finish(bag, args)


def _inherited_topic_classes(root_table) -> list[MetaInstance]:
    """Every non-abstract class of the base topics the root file's topics extend, transitively."""
    found: list[MetaInstance] = []
    visited: set[int] = set()
    for instance in root_table.all_registered():
        if not isinstance(instance, MetaInstance) or instance._qualified_class.rsplit(".", 1)[-1] != "SubModel":
            continue
        base = getattr(getattr(getattr(instance, "_twin", None), "Super", None), "_twin", None)
        while base is not None and id(base) not in visited:
            visited.add(id(base))
            elements = getattr(base, "Element", None) or []
            for element in elements if isinstance(elements, list) else [elements]:
                if (
                    isinstance(element, MetaInstance)
                    and element._qualified_class.rsplit(".", 1)[-1] == "Class"
                    and not getattr(element, "Abstract", False)
                ):
                    found.append(element)
            base = getattr(getattr(getattr(base, "_twin", None), "Super", None), "_twin", None)
    return found


def _fold_in_dependency_models(classes, views, root_table, repository, class_symbol_tables) -> None:
    """Append to `classes` (in place) the imported-model classes this conversion depends on.

    These are VIEW bases, cross-model reference targets and the STRUCTURE closure; only models on `--repo` count.
    """
    if repository is None:
        return
    from interlis.xtf.schema import nested_class, reference_target_classes, resolve_attribute, schema_members_of

    needed_ids: set[int] = {
        id(rbv.BaseView)
        for view in views
        for rbv in (getattr(view, "RenamedBaseView", None) or [])
        if isinstance(getattr(rbv, "BaseView", None), MetaInstance)
    }
    needed_ids.update(id(cls) for cls in _inherited_topic_classes(root_table))
    for cls in list(classes):
        try:
            members = schema_members_of(cls, root_table)
        except Exception:  # noqa: BLE001 - a resolution quirk here must never break the conversion
            continue
        for attr in members.values():
            resolved = resolve_attribute(attr)
            if resolved.type_kind in ("Class", "ReferenceType"):
                needed_ids.update(id(t) for t in reference_target_classes(resolved))
    if not needed_ids:
        return

    loaded: dict[int, tuple[MetaInstance, object]] = {}
    for model_table in repository.loaded_models().values():
        for instance in model_table.all_registered():
            if isinstance(instance, MetaInstance) and instance._qualified_class.rsplit(".", 1)[-1] == "Class":
                loaded.setdefault(id(instance), (instance, model_table))

    already_ids = {id(c) for c in classes}
    # A --catalog model comes from a separate builder (distinct instances), so dedup by Name too.
    already_names = {getattr(c, "Name", None) for c in classes}

    keep: dict[int, MetaInstance] = {}
    queue: list[MetaInstance] = [loaded[i][0] for i in needed_ids if i in loaded]
    while queue:
        cls = queue.pop()
        if id(cls) in keep or id(cls) in already_ids:
            continue
        if getattr(cls, "Abstract", False) and getattr(cls, "Kind", None) == "Class":
            continue  # never instantiated: its concrete subclasses hold the rows (and FK targets)
        keep[id(cls)] = cls
        model_table = loaded.get(id(cls), (None, root_table))[1]
        try:
            members = schema_members_of(cls, model_table)
        except Exception:  # noqa: BLE001 - a resolution quirk must never break the conversion
            continue
        for attr in members.values():
            resolved = resolve_attribute(attr)
            nested = nested_class(resolved)
            if isinstance(nested, MetaInstance):
                queue.append(nested)
            if resolved.type_kind in ("Class", "ReferenceType"):
                queue.extend(reference_target_classes(resolved))

    # Declaration order, not set/`id()` order: it decides which of two same-named classes keeps the unsuffixed name.
    position = {instance_id: n for n, instance_id in enumerate(loaded)}
    for instance_id, instance in sorted(keep.items(), key=lambda item: position.get(item[0], len(position))):
        if getattr(instance, "Name", None) in already_names:
            continue  # already in the conversion (typically via --catalog)
        already_ids.add(instance_id)
        classes.append(instance)
        if instance_id in loaded:
            class_symbol_tables.setdefault(instance_id, loaded[instance_id][1])


def _catalog_symbol_table(catalog_path: Path, repository: ModelRepository | None) -> SymbolTable | None:
    """The `--repo`-built table for a `--catalog` file, or `None` if the repository cannot reach it.

    Reusing it keeps class identity; a second build would yield classes that `EXTENDS`/`REFERENCE TO` never reach.
    """
    if repository is None:
        return None
    for model_name in repository.declared_model_names(catalog_path):
        table = repository.symbol_table_for(model_name)
        if table is not None:
            return table
    return None


def _ili2db_meta(path: Path, repository, classes, symbol_table, class_symbol_tables) -> Ili2dbMeta:
    """The T_ILI2DB_MODEL/INHERITANCE content: every .ili file the conversion read, and each class's base."""
    files = {path.resolve(): path}
    for name in (repository.loaded_models() if repository is not None else {}):
        found = repository.path_for(name)
        if found is not None:
            files.setdefault(found.resolve(), found)
    inheritance = []
    for cls in classes:
        table = class_symbol_tables.get(id(cls), symbol_table)
        this = table.qualified_name_of(cls)
        if this:
            base = getattr(cls, "Super", None)
            inheritance.append((this, table.qualified_name_of(base) if isinstance(base, MetaInstance) else None))
    return Ili2dbMeta(
        # One row per distinct model set: a model file variant (`_o1`) and its
        # --repo original declare the same models.
        models=list({m.model_name: m for m in reversed([model_file(f) for f in files.values()])}.values())[::-1],
        inheritance=inheritance,
    )


def _sql_schema(args: argparse.Namespace, bag: DiagnosticBag) -> SimpleNamespace | int:
    """Build `args.file` (and its `--catalog`/`--repo` models) into SQL tables, as `convert-sql` and `import` share.

    Returns the pieces both need, or an exit code when an input can't be read.
    """
    path = Path(args.file)
    if not path.exists():
        _error(f"file not found: {path}")
        return ExitCode.NOT_FOUND

    tree, syntax_errors = parse_file(path)
    if syntax_errors:
        _error(f"{len(syntax_errors)} syntax error(s):")
        for e in syntax_errors:
            print(f"  {e}", file=sys.stderr)
        return ExitCode.INVALID

    repository = ModelRepository([Path(d) for d in args.repo]) if args.repo else None
    builder = open_builder(repository)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        builder.build(tree, meta_attributes=meta_attribute_comments_in_file(path))
    bag.extend(builder_warnings_to_diagnostics(caught, file=str(path)))

    classes = [
        instance
        for instance in builder.symbol_table.all_registered()
        if isinstance(instance, MetaInstance) and instance._qualified_class.rsplit(".", 1)[-1] == "Class"
    ]
    views = [
        instance
        for instance in builder.symbol_table.all_registered()
        if isinstance(instance, MetaInstance)
        and instance._qualified_class.rsplit(".", 1)[-1] == "View"
        and getattr(instance, "FormationKind", None) in _SQL_VIEW_FORMATION_KINDS
    ]
    for instance in builder.symbol_table.all_registered():
        if (
            isinstance(instance, MetaInstance)
            and instance._qualified_class.rsplit(".", 1)[-1] == "View"
            and getattr(instance, "FormationKind", None) not in _SQL_VIEW_FORMATION_KINDS
        ):
            # Only a View whose `FormationKind` the builder never set reaches here.
            kind = str(getattr(instance, "FormationKind", None))
            bag.add(
                Diagnostic(
                    severity_for_class("A"),
                    "SQL-VIEW-FORMATION-UNSUPPORTED",
                    f"VIEW {getattr(instance, 'Name', '?')} (FormationKind={kind}): not translated to CREATE VIEW",
                    Location(file=str(path), element_path=getattr(instance, "Name", None)),
                )
            )

    # `id(cls) -> its own symbol table` for each `--catalog` class: its embedding association is declared there,
    # not in the root file's table.
    class_symbol_tables: dict[int, SymbolTable] = {}

    seen_catalog_paths: set[Path] = set()
    for catalog_arg in args.catalog:
        catalog_path = Path(catalog_arg)
        if not catalog_path.exists():
            _error(f"--catalog file not found: {catalog_path}")
            return ExitCode.NOT_FOUND
        catalog_path = catalog_path.resolve()
        if catalog_path == path.resolve() or catalog_path in seen_catalog_paths:
            continue  # the same file given twice (as `file` or across --catalog) would otherwise duplicate its table
        seen_catalog_paths.add(catalog_path)
        catalog_table = _catalog_symbol_table(catalog_path, repository)
        if catalog_table is None:
            catalog_tree, catalog_syntax_errors = parse_file(catalog_path)
            if catalog_syntax_errors:
                _error(f"{len(catalog_syntax_errors)} syntax error(s) in {catalog_path}:")
                for e in catalog_syntax_errors:
                    print(f"  {e}", file=sys.stderr)
                return ExitCode.INVALID
            catalog_builder = open_builder(repository)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                catalog_builder.build(catalog_tree, meta_attributes=meta_attribute_comments_in_file(catalog_path))
            catalog_table = catalog_builder.symbol_table
        catalog_classes = [
            instance
            for instance in catalog_table.all_registered()
            if isinstance(instance, MetaInstance) and instance._qualified_class.rsplit(".", 1)[-1] == "Class"
        ]
        classes.extend(catalog_classes)
        class_symbol_tables.update({id(instance): catalog_table for instance in catalog_classes})

    # Fold in the imported models this conversion depends on (VIEW bases, cross-model REFERENCE TO targets) that
    # `--repo` already resolved; `--catalog` is only needed for models `--repo` cannot reach.
    _fold_in_dependency_models(classes, views, builder.symbol_table, repository, class_symbol_tables)

    class_table_names: dict[int, str] = {}
    tables = build_tables(
        classes,
        symbol_table=builder.symbol_table,
        class_symbol_tables=class_symbol_tables,
        class_table_names=class_table_names,
        name_tables=tuple({id(t): t for t in (repository.loaded_models() if repository else {}).values()}.values()),
        repository=repository,
    )
    return SimpleNamespace(
        path=path,
        repository=repository,
        builder=builder,
        classes=classes,
        views=views,
        class_symbol_tables=class_symbol_tables,
        class_table_names=class_table_names,
        tables=tables,
    )


def _parse_epsg(value: str) -> int:
    """`EPSG:2056` or `2056` as 2056 (argparse `type=`)."""
    code = value.rsplit(":", 1)[-1].strip()
    if not code.isdigit() or (":" in value and value.split(":", 1)[0].strip().upper() != "EPSG"):
        raise argparse.ArgumentTypeError(f"{value!r} is not EPSG:<digits>")
    return int(code)


def _with_crs_fallback(command):
    """Run `command(args)` with `args.crs` as the CRS of coordinate domains that declare none."""

    @functools.wraps(command)
    def wrapper(args: argparse.Namespace) -> int:
        with fallback_crs(getattr(args, "crs", None)):
            return command(args)

    return wrapper


@_with_crs_fallback
def cmd_convert_sql(args: argparse.Namespace) -> int:
    """Convert an .ili model to SQL DDL, PostgreSQL or GeoPackage/SQLite.

    Untranslatable constructs become `-- NOTE` comments; `--catalog` files are appended to the converted classes.
    """
    bag = DiagnosticBag()
    schema = _sql_schema(args, bag)
    if isinstance(schema, int):
        return schema
    path, repository, builder = schema.path, schema.repository, schema.builder
    classes, views, class_symbol_tables = schema.classes, schema.views, schema.class_symbol_tables
    class_table_names, tables = schema.class_table_names, schema.tables
    sql_views = tuple(
        build_views(
            views,
            tables,
            symbol_table=builder.symbol_table,
            class_symbol_tables=class_symbol_tables,
            class_table_names=class_table_names,
        )
    )
    bag.extend(_sql_mod.collect_diagnostics(tables, sql_views, file=str(path), dialect=args.dialect))
    meta = _ili2db_meta(path, repository, classes, builder.symbol_table, class_symbol_tables)
    if args.basket_trigger and args.dialect == "gpkg":
        _error("--basket-trigger is PostgreSQL only.")
        return ExitCode.USAGE
    ddl = (
        render_gpkg(tables, sql_views, meta)
        if args.dialect == "gpkg"
        else render_postgresql(tables, sql_views, meta, basket_trigger=args.basket_trigger)
    )
    if args.lang:
        root_names = (
            builder.symbol_table.root_model_names() if hasattr(builder.symbol_table, "root_model_names") else []
        )
        base_name = next(iter(root_names), None) or path.stem
        translation = load_translation(base_name, args.lang, repository)
        if translation is None:
            _error(f"--lang {args.lang}: no TRANSLATION OF {base_name!r} for '{args.lang}' in --repo")
            return ExitCode.NOT_FOUND
        ddl = rename_sql_ddl(ddl, translation)
    if args.output:
        _write_text(args.output, ddl, encoding="utf-8")
    else:
        print(ddl, end="")
    return _finish(bag, args)


def _resolve_schema_model_path(
    xtf_path: Path,
    transfer,
    args: argparse.Namespace,
    repository: ModelRepository | None,
) -> tuple[Path, str | None] | ExitCode:
    """Resolve the .ili file describing `transfer`'s schema, or print an error and return an `ExitCode`.

    Uses an explicit `--model`, else the root models of the transfer looked up in `--repo`.
    """
    if args.model:
        model_path = Path(args.model)
        if not model_path.exists():
            _error(f".ili file not found: {model_path}")
            return ExitCode.NOT_FOUND
        return model_path, None
    if repository is None:
        _error("no --model given: --repo is required for schema auto-detection.")
        return ExitCode.USAGE
    for name in root_model_names(transfer):
        candidate = repository.path_for(name)
        if candidate is not None:
            return candidate, name
    header = header_model_lookup(transfer)
    _error(f"no root model of {xtf_path} is available in --repo. Required models (HEADERSECTION):")
    for name in root_model_names(transfer):
        version, uri = header.get(name, ["?", "?"])
        print(f"  {name} VERSION={version!r} URI={uri!r}", file=sys.stderr)
    return ExitCode.NOT_FOUND


def cmd_validate(args: argparse.Namespace) -> int:
    """Validate an .xtf transfer against its schema (types, MANDATORY, structure, TID/REF resolution, CONSTRAINTs)."""
    xtf_path = Path(args.xtf)
    if not xtf_path.exists():
        _error(f".xtf file not found: {xtf_path}")
        return ExitCode.NOT_FOUND

    transfer = read_skeleton(xtf_path) if args.stream else parse_xtf(xtf_path)
    repository = ModelRepository([Path(d) for d in args.repo]) if args.repo else None
    if repository is not None:
        repository.expect_transfer(transfer.ili_version, {m.name: m.version for m in transfer.models if m.version})

    resolved = _resolve_schema_model_path(xtf_path, transfer, args, repository)
    if isinstance(resolved, ExitCode):
        return resolved
    model_path, root_model_name = resolved
    model_language = ili_version(read_ili_text(model_path))
    if transfer.ili_version and model_language and model_language != transfer.ili_version and not args.quiet:
        _warn(
            f"[XTF-ILI-VERSION-MIXED] {xtf_path.name} is encoded in INTERLIS {transfer.ili_version}, its model "
            f"{model_path.name} is INTERLIS {model_language} - neither reference manual defines that encoding"
        )

    tree, syntax_errors = parse_file(model_path)
    if syntax_errors:
        _error(f"{len(syntax_errors)} syntax error(s) in {model_path}:")
        for e in syntax_errors:
            print(f"  {e}", file=sys.stderr)
        return ExitCode.INVALID

    builder = open_builder(repository)
    _build_reporting_input_problems(builder, tree, quiet=getattr(args, "quiet", False))

    if repository is not None and root_model_name is not None:
        # Avoids rebuilding the root model when header_completeness() checks it.
        repository.register_prebuilt(root_model_name, builder.symbol_table)

    # header_completeness needs a --repo (`--model` alone never resolved cross-model). Warnings are suppressed as
    # for the root build, so header models built here do not print UserWarnings even under -q.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        header_status = header_completeness(transfer, repository) if repository is not None else []
    incomplete = [s for s in header_status if s.status not in ("builtin", "available")]
    if incomplete and not args.quiet:
        print(
            f"Header models (HEADERSECTION/MODELS): "
            f"{len(header_status) - len(incomplete)}/{len(header_status)} resolved"
        )
        for s in incomplete:
            if s.status == "other_version":
                print(
                    f"  [XTF-HEADER-MODEL-VERSION] {s.name} VERSION={s.version!r} not in --repo, "
                    f"validated against VERSION={s.found_version!r}"
                )
                continue
            label = {"missing": "not in --repo", "indexed_but_failed": "found but failed to build"}[s.status]
            print(f"  [{label}] {s.name} VERSION={s.version!r} URI={s.uri!r}")
        print()

    catalogs = [parse_xtf(Path(c)) for c in args.catalog]
    if args.stream:
        issues = validate_stream(
            xtf_path,
            symbol_table=builder.symbol_table,
            repository=repository,
            catalogs=catalogs,
            check_constraints=not args.no_constraints,
        )
    else:
        issues = validate_transfer(
            transfer,
            symbol_table=builder.symbol_table,
            repository=repository,
            catalogs=catalogs,
            check_constraints=not args.no_constraints,
        )

    header_suffix = (
        f" - {len(header_status) - len(incomplete)}/{len(header_status)} header models resolved"
        if header_status
        else ""
    )
    return _report_issues(issues, args, xtf_path, header_suffix)


def _report_issues(issues, args: argparse.Namespace, source: Path, header_suffix: str = "") -> int:
    """Print validation issues and their summary, write the SARIF report if asked, and return the exit code."""
    counts: dict[str, int] = {}
    for issue in issues:
        counts[issue.severity] = counts.get(issue.severity, 0) + 1
        if args.quiet or (issue.severity == "info" and not args.verbose):
            continue
        print(f"[{issue.severity:7s}] {issue.qualified_class}[{issue.object_tid}].{issue.attribute}: {issue.message}")

    print(
        f"\n{len(issues)} issue(s): "
        f"{counts.get('error', 0)} error(s), {counts.get('warning', 0)} warning(s), "
        f"{counts.get('info', 0)} info(s){'' if args.verbose else ' (hidden, --verbose to show)'}"
        f"{header_suffix}",
    )

    if getattr(args, "output_format", "text") == "sarif" or getattr(args, "report", None):
        bag = DiagnosticBag()
        bag.extend(issue.to_diagnostic(file=str(source)) for issue in issues)
        report = getattr(args, "report", None)
        if report is not None:
            _write_text(
                report,
                json.dumps(render_sarif(bag, tool_version=_tool_version()), indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        if getattr(args, "output_format", "text") == "sarif":
            print(
                json.dumps(render_sarif(bag, tool_version=_tool_version()), indent=2, ensure_ascii=False),
                file=sys.stderr,
            )

    if counts.get("error"):
        return ExitCode.ERROR
    if getattr(args, "strict", False) and len(issues):
        return ExitCode.ERROR
    return ExitCode.OK


def cmd_validate_jsonfg(args: argparse.Namespace) -> int:
    """Validate a JSON-FG file against an .ili model: properties, geometry, then the model's constraints."""
    json_path = Path(args.jsonfg)
    if not json_path.exists():
        _error(f"JSON-FG file not found: {json_path}")
        return ExitCode.NOT_FOUND
    model_path = Path(args.model)
    if not model_path.exists():
        _error(f".ili file not found: {model_path}")
        return ExitCode.NOT_FOUND
    try:
        document = json.loads(json_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        _error(f"{json_path} is not valid JSON: {exc}")
        return ExitCode.INVALID

    tree, syntax_errors = parse_file(model_path)
    if syntax_errors:
        _error(f"{len(syntax_errors)} syntax error(s) in {model_path}:")
        for e in syntax_errors:
            print(f"  {e}", file=sys.stderr)
        return ExitCode.INVALID
    repository = ModelRepository([Path(d) for d in args.repo]) if args.repo else None
    builder = open_builder(repository)
    _build_reporting_input_problems(builder, tree, quiet=getattr(args, "quiet", False))
    issues = validate_jsonfg(
        document,
        symbol_table=builder.symbol_table,
        repository=repository,
        catalogs=[parse_xtf(Path(c)) for c in args.catalog],
        check_constraints=not args.no_constraints,
    )
    return _report_issues(issues, args, json_path)


def cmd_fetch_models(args: argparse.Namespace) -> int:
    """Download the models FILEs need, transitively, into a directory to pass as `--repo` afterwards."""
    from interlis.builder.fetch import fetch_models

    paths = [Path(f) for f in args.files]
    for path in paths:
        if not path.exists():
            _error(f"file not found: {path}")
            return ExitCode.NOT_FOUND
    downloaded, missing = fetch_models(paths, Path(args.output), repo_dirs=[Path(d) for d in args.repo])
    for line in downloaded:
        print(f"fetched {line}", file=sys.stderr)
    for line in missing:
        print(f"missing {line}", file=sys.stderr)
    return ExitCode.NOT_FOUND if missing else ExitCode.OK


def _table_resolver(schema: SimpleNamespace):
    """`qualified_class -> (class, table name, its symbol table)` for the classes `schema` has a table for."""
    from interlis.xtf.schema import home_symbol_table, resolve_class

    names = schema.class_table_names
    by_qualified = {
        name: names[id(cls)]
        for cls in schema.classes
        if id(cls) in names
        and (name := schema.class_symbol_tables.get(id(cls), schema.builder.symbol_table).qualified_name_of(cls))
    }

    def table_of(qualified_class: str):
        root = schema.builder.symbol_table
        cls = resolve_class(qualified_class, symbol_table=root, repository=schema.repository)
        if cls is None:
            return None
        home = home_symbol_table(qualified_class, symbol_table=root, repository=schema.repository)
        table = names.get(id(cls)) or by_qualified.get(home.qualified_name_of(cls) or "")
        return (cls, table, home) if table else None

    return table_of


def _column_renamer(schema: SimpleNamespace):
    """`(qualified_class, properties) -> properties` keyed by the SQL column `convert-sql` gives each attribute.

    Geometry columns and references stay out: the first travels as the Feature's geometry, the second holds a
    row id in the database, not the TID a transfer carries.
    """
    from interlis.convert.sql.data import _at

    table_of = _table_resolver(schema)
    by_name = {t.name: t for t in schema.tables}

    def rename(qualified_class: str, properties: dict) -> dict:
        found = table_of(qualified_class)
        table = by_name.get(found[1]) if found else None
        if table is None:
            return properties
        references = {fk.columns[0] for fk in table.foreign_keys if len(fk.columns) == 1}
        renamed = {}
        for column in table.columns:
            if not column.source or column.geometry_type or column.name in references:
                continue
            value = _at(properties, column.source)
            if value is not None and not isinstance(value, (dict, list)):
                renamed[column.name] = value
        return renamed

    return rename


@_with_crs_fallback
def cmd_import(args: argparse.Namespace) -> int:
    """Write the objects of XTF transfers as PostgreSQL INSERTs into the schema `convert-sql MODEL` creates."""
    from interlis.convert.sql.data import transfer_inserts
    from interlis.xtf.parse import parse_xtf

    bag = DiagnosticBag()
    args.file, args.catalog = args.model, []
    schema = _sql_schema(args, bag)
    if isinstance(schema, int):
        return schema
    transfers = []
    for xtf in args.xtf:
        if not Path(xtf).exists():
            _error(f"file not found: {xtf}")
            return ExitCode.NOT_FOUND
        transfers.append(Path(xtf) if args.stream else parse_xtf(Path(xtf)))
    table_of = _table_resolver(schema)

    options = {
        "dataset": args.dataset or Path(args.xtf[0]).stem,
        "attachment": ", ".join(Path(x).name for x in args.xtf),
    }
    if args.stream:
        with _open_output(args.output) if args.output else contextlib.nullcontext(sys.stdout) as out:
            _sql, counts, notes = transfer_inserts(transfers, schema.tables, table_of, out=out, **options)
    else:
        sql, counts, notes = transfer_inserts(transfers, schema.tables, table_of, **options)
        if args.output:
            _write_text(args.output, sql, encoding="utf-8")
        else:
            sys.stdout.write(sql)
    for note in notes:
        print(f"note {note}", file=sys.stderr)
    print(", ".join(f"{n} {t}" for t, n in counts.items()), file=sys.stderr)
    return ExitCode.OK


def _stream_feature_collection(
    xtf_path: Path,
    output: str | None,
    *,
    symbol_table,
    repository: ModelRepository | None,
    include_child_rows: bool,
    unmapped: list,
) -> None:
    """Write `xtf_path` as a JSON-FG FeatureCollection one Feature at a time, in two passes (flat memory)."""

    def objects():
        for _basket, obj in iter_objects(xtf_path):
            yield obj

    def features(sink: list | None):
        return _jsonfg_mod.iter_features(
            objects(),
            symbol_table=symbol_table,
            repository=repository,
            include_child_rows=include_child_rows,
            unmapped=sink,
        )

    # Pass 1 only collects what the collection root hoists (featureType, coordRefSys, geometry kinds): flat memory.
    feature_types: set[str] = set()
    crs_values: set[str] = set()
    place_types: set[str] = set()
    for feature in features(None):
        feature_types.add(feature["featureType"])
        if "coordRefSys" in feature:
            crs_values.add(feature["coordRefSys"])
        place_types |= _jsonfg_mod.place_type_names(feature.get("place"))
    conforms_to = [_jsonfg_mod.CONF_CORE, _jsonfg_mod.CONF_TYPES_SCHEMAS]
    if place_types & _jsonfg_mod.CIRCULAR_ARC_TYPES:
        conforms_to.append(_jsonfg_mod.CONF_CIRCULAR_ARCS)
    if place_types & _jsonfg_mod.POLYHEDRA_TYPES:
        conforms_to.append(_jsonfg_mod.CONF_POLYHEDRA)
    root: dict[str, object] = {"type": "FeatureCollection", "conformsTo": conforms_to}
    if len(feature_types) == 1:
        root["featureType"] = next(iter(feature_types))
    if len(crs_values) == 1:
        root["coordRefSys"] = next(iter(crs_values))
    root[_jsonfg_mod.INTERLIS_KEY] = _jsonfg_mod.transfer_header(read_skeleton(xtf_path))
    hoisted = [key for key in ("featureType", "coordRefSys") if key in root]

    with _open_output(output) if output else contextlib.nullcontext(sys.stdout) as out:
        head = json.dumps(root, ensure_ascii=False, indent=2)
        out.write(head[: head.rindex("\n}")] + ',\n  "features": [')
        first = True
        for feature in features(unmapped):
            for key in hoisted:
                feature.pop(key, None)
            out.write(("" if first else ",") + "\n" + json.dumps(feature, ensure_ascii=False))
            first = False
        out.write("\n  ]\n}\n")


def _write_change_requests(
    objects, output: str | None, *, symbol_table, repository, unmapped: list, body_profile: str, rename_properties=None
) -> list[str]:
    """Write `{"requests": [...]}`, one OGC API Features Part 4 request per object, as they are produced.

    Returns the TIDs of the `DeleteObject`s that had no collection to be addressed to.
    """
    skipped: list[str] = []
    with _open_output(output) if output else contextlib.nullcontext(sys.stdout) as out:
        out.write('{\n  "requests": [')
        first = True
        for request in _jsonfg_mod.iter_change_requests(
            objects,
            symbol_table=symbol_table,
            repository=repository,
            unmapped=unmapped,
            skipped=skipped,
            body_profile=body_profile,
            rename_properties=rename_properties,
        ):
            out.write(("" if first else ",") + "\n" + json.dumps(request, ensure_ascii=False))
            first = False
        out.write("\n  ]\n}\n")
    return skipped


@_with_crs_fallback
def cmd_convert_jsonfg(args: argparse.Namespace) -> int:
    """Convert an .xtf transfer to a JSON-FG FeatureCollection.

    A VIEW is skipped with a diagnostic when its base model is not on `--repo` or it needs an unsupported construct.
    """
    xtf_path = Path(args.xtf)
    if not xtf_path.exists():
        _error(f".xtf file not found: {xtf_path}")
        return ExitCode.NOT_FOUND
    if missing := next((c for c in args.catalog if not Path(c).exists()), None):
        _error(f"--catalog file not found: {missing}")
        return ExitCode.NOT_FOUND

    if args.stream and (args.lang or args.feature_schema_url):
        _error("--stream cannot be combined with --lang or --feature-schema-url (they need the whole collection).")
        return ExitCode.USAGE
    transfer = read_skeleton(xtf_path) if args.stream else parse_xtf(xtf_path)
    repository = ModelRepository([Path(d) for d in args.repo]) if args.repo else None

    resolved = _resolve_schema_model_path(xtf_path, transfer, args, repository)
    if isinstance(resolved, ExitCode):
        return resolved
    model_path, _root_model_name = resolved

    tree, syntax_errors = parse_file(model_path)
    if syntax_errors:
        _error(f"{len(syntax_errors)} syntax error(s) in {model_path}:")
        for e in syntax_errors:
            print(f"  {e}", file=sys.stderr)
        return ExitCode.INVALID

    bag = DiagnosticBag()
    builder = open_builder(repository)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        # Capture the schema model's own `!!@` meta-attributes so a locally declared CoordType resolves a CRS.
        builder.build(tree, meta_attributes=meta_attribute_comments_in_file(model_path))
    bag.extend(builder_warnings_to_diagnostics(caught, file=str(model_path)))

    unmapped: list[_jsonfg_mod.UnmappedValue] = []
    if is_incremental(xtf_path if args.stream else transfer):
        if args.lang:
            _error("--lang cannot be combined with an incremental transfer (it writes requests, not a collection).")
            return ExitCode.USAGE
        objects = (
            (o for _b, o in iter_objects(xtf_path)) if args.stream else (o for b in transfer.baskets for o in b.objects)
        )
        rename = None
        if args.request_body == "geojson":
            args.file, args.catalog = str(model_path), []
            schema = _sql_schema(args, bag)
            if isinstance(schema, int):
                return schema
            rename = _column_renamer(schema)
        skipped = _write_change_requests(
            objects,
            args.output,
            symbol_table=builder.symbol_table,
            repository=repository,
            unmapped=unmapped,
            body_profile=args.request_body,
            rename_properties=rename,
        )
        bag.extend(_jsonfg_mod.change_diagnostics(skipped, file=str(xtf_path)))
        bag.extend(_jsonfg_mod.collect_diagnostics(unmapped, file=str(xtf_path)))
        return _finish(bag, args)

    candidate_views = [
        instance
        for instance in builder.symbol_table.all_registered()
        if isinstance(instance, MetaInstance) and instance._qualified_class.rsplit(".", 1)[-1] == "View"
    ]
    views = []
    for view in candidate_views:
        skip = _jsonfg_mod.view_skip_diagnostic(view, file=str(model_path))
        if skip is not None:
            bag.add(skip)
            continue
        views.append(view)

    if args.stream and views:
        _warn("--stream: the model has VIEWs, which need every object - not streamed.")
        transfer, args.stream = parse_xtf(xtf_path), False
    if args.stream:
        _stream_feature_collection(
            xtf_path,
            args.output,
            symbol_table=builder.symbol_table,
            repository=repository,
            include_child_rows=args.include_child_rows,
            unmapped=unmapped,
        )
        bag.extend(_jsonfg_mod.collect_diagnostics(unmapped, file=str(xtf_path)))
        return _finish(bag, args)
    collection = transfer_to_feature_collection(
        transfer,
        symbol_table=builder.symbol_table,
        repository=repository,
        views=views,
        schema_url=args.feature_schema_url,
        include_child_rows=args.include_child_rows,
        unmapped=unmapped,
        catalogs=[parse_xtf(Path(c)) for c in args.catalog],
    )
    bag.extend(_jsonfg_mod.collect_diagnostics(unmapped, file=str(xtf_path)))
    if args.lang:
        root_names = (
            builder.symbol_table.root_model_names() if hasattr(builder.symbol_table, "root_model_names") else []
        )
        base_name = next(iter(root_names), None) or model_path.stem
        translation = load_translation(base_name, args.lang, repository)
        if translation is None:
            _error(f"--lang {args.lang}: no TRANSLATION OF {base_name!r} for '{args.lang}' in --repo")
            return ExitCode.NOT_FOUND
        collection = rename_feature_collection(collection, translation)
    text = json.dumps(collection, indent=2, ensure_ascii=False)
    if args.output:
        _write_text(args.output, text + "\n", encoding="utf-8")
    else:
        print(text)
    return _finish(bag, args)


def _model_names(
    repo_dirs: list[str], repository: ModelRepository | None, tables: dict[str, Any]
) -> _xtf_encoding_mod.ModelNames:
    """The models' element names and namespaces (XTF 2.4), from the `--repo` directories and models already built."""
    declared = {model: uri for uri, model in namespace_models([Path(d) for d in repo_dirs]).items()}
    return _xtf_encoding_mod.ModelNames(tables=dict(tables), repository=repository, declared_namespaces=declared)


def cmd_write_xtf(args: argparse.Namespace) -> int:
    """Write one `VIEW TOPIC` VIEW's data as an .xtf transfer, evaluated against a source .xtf.

    `--view` picks the VIEW when the model declares several. An INSPECTION of a SURFACE/AREA/POLYLINE has no
    XTF-transferable shape (ValueError), and a VIEW declared in a plain `TOPIC` is refused.
    """
    model_path = Path(args.model)
    if not model_path.exists():
        _error(f".ili file not found: {model_path}")
        return ExitCode.NOT_FOUND
    xtf_path = Path(args.xtf)
    if not xtf_path.exists():
        _error(f".xtf file not found: {xtf_path}")
        return ExitCode.NOT_FOUND

    tree, syntax_errors = parse_file(model_path)
    if syntax_errors:
        _error(f"{len(syntax_errors)} syntax error(s) in {model_path}:")
        for e in syntax_errors:
            print(f"  {e}", file=sys.stderr)
        return ExitCode.INVALID

    repository = ModelRepository([Path(d) for d in args.repo]) if args.repo else None
    builder = open_builder(repository)
    _build_reporting_input_problems(builder, tree, quiet=getattr(args, "quiet", False))

    candidate_views = [
        inst
        for inst in builder.symbol_table.all_registered()
        if isinstance(inst, MetaInstance) and inst._qualified_class.rsplit(".", 1)[-1] == "View"
    ]
    if args.view:
        candidate_views = [v for v in candidate_views if getattr(v, "Name", None) == args.view]
        if not candidate_views:
            _error(f"no VIEW named {args.view!r} in {model_path}")
            return ExitCode.NOT_FOUND
    elif not candidate_views:
        _error(f"no VIEW found in {model_path}")
        return ExitCode.NOT_FOUND
    elif len(candidate_views) > 1:
        names = ", ".join(sorted(getattr(v, "Name", None) or "?" for v in candidate_views))
        _error(f"{len(candidate_views)} VIEWs in {model_path} - pick one with --view: {names}")
        return ExitCode.USAGE
    view = candidate_views[0]
    view_name = getattr(view, "Name", None)

    qualified_view = builder.symbol_table.qualified_name_of(view)
    topic_instance = builder.symbol_table.resolve(qualified_view.rsplit(".", 1)[0]) if qualified_view else None
    # `ViewUnit` lives on the DataUnit twin, not the registered SubModel, so reach it via `_twin`.
    data_unit = getattr(topic_instance, "_twin", None)
    if not getattr(data_unit, "ViewUnit", False):
        _error(
            f"VIEW {view_name!r} is declared in a plain TOPIC, not a VIEW TOPIC - refman SS4182/SS4728: "
            "it would never actually be transferred (ili2c compiles it silently absent from the generated "
            "schema). Declare its enclosing TOPIC as `VIEW TOPIC` instead."
        )
        return ExitCode.INVALID

    reason = _jsonfg_mod.unsupported_view_reason(view)
    if reason is not None:
        _error(f"cannot evaluate VIEW {view_name!r}: {reason}")
        return ExitCode.INVALID

    transfer = parse_xtf(xtf_path)
    bid = args.bid or view_name or "view"
    unmapped: list[_jsonfg_mod.UnmappedValue] = []
    encoding = args.encoding or ili_version(read_ili_text(model_path)) or "2.3"
    view_model = qualified_view.split(".", 1)[0] if qualified_view else None
    names = _model_names(args.repo, repository, {view_model: builder.symbol_table} if view_model else {})
    try:
        text = _xtf_writer_mod.write_xtf(
            view,
            transfer,
            bid=bid,
            symbol_table=builder.symbol_table,
            repository=repository,
            sender=args.sender,
            merge_with_source=args.merge_with_source,
            catalogs=[parse_xtf(Path(c)) for c in args.catalog],
            unmapped=unmapped,
            encoding=encoding,
            names=names,
        )
    except ValueError as exc:
        _error(str(exc))
        return ExitCode.INVALID
    for note in unmapped:
        _warn(f"{note.rule} {note.element_path}: {note.detail}")

    if args.output:
        _write_text(args.output, text + "\n", encoding="utf-8")
    else:
        print(text)
    return ExitCode.OK


def cmd_convert_sld(args: argparse.Namespace) -> int:
    """Convert an .ili `GRAPHIC`'s `DrawingRule`s to SLD, one file per `GRAPHIC`.

    `Sign` parameters resolve against `--sign-xtf` when given, else stay unresolved. A GRAPHIC citing an attribute its
    base does not declare is refused (exit 1); one with no SLD-representable symbolizer is skipped with a diagnostic.
    """
    if args.dpi and args.paper_units:
        _error("--dpi and --paper-units both say how to write paper lengths: use one.")
        return ExitCode.USAGE
    model_path = Path(args.model)
    if not model_path.exists():
        _error(f".ili file not found: {model_path}")
        return ExitCode.NOT_FOUND

    tree, syntax_errors = parse_file(model_path)
    if syntax_errors:
        _error(f"{len(syntax_errors)} syntax error(s) in {model_path}:")
        for e in syntax_errors:
            print(f"  {e}", file=sys.stderr)
        return ExitCode.INVALID

    repository = ModelRepository([Path(d) for d in args.repo]) if args.repo else None
    builder = open_builder(repository)
    _build_reporting_input_problems(builder, tree, quiet=getattr(args, "quiet", False))

    graphics = [
        inst
        for inst in builder.symbol_table.all_registered()
        if isinstance(inst, MetaInstance) and inst._qualified_class.rsplit(".", 1)[-1] == "Graphic"
    ]
    if args.graphic:
        graphics = [g for g in graphics if getattr(g, "Name", None) == args.graphic]
        if not graphics:
            _error(f"no GRAPHIC named {args.graphic!r} in {model_path}")
            return ExitCode.NOT_FOUND
    elif not graphics:
        _error(f"no GRAPHIC found in {model_path}")
        return ExitCode.NOT_FOUND

    sign_library = None
    if args.sign_xtf:
        sign_xtf_path = Path(args.sign_xtf)
        if not sign_xtf_path.exists():
            _error(f".xtf file not found: {sign_xtf_path}")
            return ExitCode.NOT_FOUND
        transfer = parse_xtf(sign_xtf_path)
        if transfer.baskets:
            sign_library = _cartosym_mod.SignLibrary(transfer.baskets[0])

    if len(graphics) > 1 and not args.output:
        names = ", ".join(sorted(getattr(g, "Name", None) or "?" for g in graphics))
        _error(f"{len(graphics)} GRAPHICs in {model_path} - pick one with --graphic, or pass -o DIR: {names}")
        return ExitCode.USAGE

    rendered: dict[str, str] = {}
    refused = 0
    for graphic in graphics:
        name = getattr(graphic, "Name", None) or "graphic"
        problems = _cartosym_mod.graphic_attribute_problems(graphic, builder.symbol_table, repository)
        for problem in problems:
            _error(f"GRAPHIC {name!r}: {problem}")
        if problems:
            refused += 1
            continue
        try:
            with (
                _cartosym_mod.paper_as_pixels(args.dpi or None)
                if not args.paper_units
                else _cartosym_mod.paper_as_millimetres()
            ):
                style = _cartosym_mod.graphic_to_style(
                    graphic, sign_library, builder.symbol_table, repository, scale_parameter=args.scale_parameter
                )
                rendered[name] = _cartosym_mod.write_sld(style)
        except (NotImplementedError, _cql2_mod.UnsupportedExpressionError) as exc:
            _warn(f"GRAPHIC {name!r}: {exc} - skipped")
    if refused and not rendered:
        return ExitCode.INVALID
    if not rendered:
        _error("no GRAPHIC produced any SLD-representable content")
        return ExitCode.INVALID

    if args.output:
        out_path = Path(args.output)
        if len(rendered) == 1 and not out_path.is_dir():
            (text,) = rendered.values()
            _write_text(out_path, text + "\n")
        else:
            out_path.mkdir(parents=True, exist_ok=True)
            for name, text in rendered.items():
                _write_text(out_path / f"{name}.sld", text + "\n")
    else:
        (text,) = rendered.values()
        print(text)
    return ExitCode.INVALID if refused else ExitCode.OK


def _read_exact(path: Path) -> tuple[str, str]:
    """The text of `path` as written (line endings kept) and the encoding it was decoded with."""
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("iso-8859-1"), "iso-8859-1"


def _repository_texts(directories: list[str]) -> list[str]:
    """The text of every .ili file under the `--repo` directories."""
    return [read_ili_text(path) for d in directories for path in sorted(Path(d).rglob("*.ili"))]


def _bindings(args: argparse.Namespace, texts: list[str]) -> dict[str, list[str]] | None:
    """The generic-domain bindings found in the model `texts`, then `--bind` over them (None if one is malformed)."""
    explicit = _parse_bindings(args.bind)
    return None if explicit is None else {**_ili_version_mod.discover_bindings(texts), **explicit}


def _parse_bindings(values: list[str]) -> dict[str, list[str]] | None:
    """`--bind GENERIC_MODEL=MODEL[,MODEL...]` as {generic model: [models]}; None (after the error) if malformed."""
    bindings: dict[str, list[str]] = {}
    for binding in values:
        generic, _, concrete = binding.partition("=")
        if not generic or not concrete:
            _error(f"--bind expects GENERIC_MODEL=MODEL[,MODEL...], got {binding!r}")
            return None
        bindings.setdefault(generic, []).extend(concrete.split(","))
    return bindings


def cmd_convert_ili(args: argparse.Namespace) -> int:
    """Rewrite INTERLIS model files between 2.3 and 2.4, changing only what the language change needs."""
    paths = [Path(f) for f in args.files]
    missing = [p for p in paths if not p.is_file()]
    for path in missing:
        _error(f"file not found: {path}")
    if missing:
        return ExitCode.NOT_FOUND
    others = [read_ili_text(path) for path in paths] + _repository_texts(args.repo)
    bindings = _bindings(args, others) if args.to == "2.3" else {}
    if bindings is None:
        return ExitCode.USAGE
    if args.to == "2.4":
        convert = _ili_version_mod.to_24
    else:

        def convert(text: str):
            return _ili_version_mod.to_23(text, bindings, others)

    if len(paths) > 1 and not args.output:
        _error("several files need -o DIR")
        return ExitCode.USAGE
    code = ExitCode.OK
    for path in paths:
        text, encoding = _read_exact(path)
        result = convert(text)
        for note in result.notes:
            if not args.quiet:
                print(f"{path}:{note.line}: [{note.rule}] {note.message}", file=sys.stderr)
        if not result.ok:
            code = ExitCode.INVALID
        elif not args.output:
            sys.stdout.write(result.text)
        else:
            target = Path(args.output) / path.name if len(paths) > 1 else Path(args.output)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(result.text.encode(encoding))
    return code


def cmd_convert_xtf(args: argparse.Namespace) -> int:
    """Re-encode an .xtf transfer as XTF 2.3 or XTF 2.4, value for value."""
    path = Path(args.file)
    if not path.is_file():
        _error(f"file not found: {path}")
        return ExitCode.NOT_FOUND
    transfer = parse_xtf(path)
    repository = ModelRepository([Path(d) for d in args.repo]) if args.repo else None
    if repository is not None:
        open_builder(repository)  # wires the repository to build the models it is asked for
    names = _model_names(args.repo, repository, {}) if repository is not None else None
    bindings = _bindings(args, _repository_texts(args.repo))
    if bindings is None:
        return ExitCode.USAGE
    if names is not None:
        names.bindings = bindings
    try:
        text = _xtf_writer_mod.render_xtf(transfer, encoding=args.to, names=names)
    except ValueError as exc:
        _error(str(exc))
        return ExitCode.INVALID
    if args.output:
        _write_text(args.output, text + "\n", encoding="utf-8")
    else:
        print(text)
    return ExitCode.OK


def cmd_convert_cql2(args: argparse.Namespace) -> int:
    """Compile every per-Feature CONSTRAINT of an .ili model to a CQL2-JSON filter (OGC API - Features Part 3).

    Only a plain `SimpleConstraint` qualifies; population/basket-level constraints and expressions outside
    `constraint_eval.py`'s scope are skipped with a diagnostic.
    """
    path = Path(args.file)
    if not path.exists():
        _error(f"file not found: {path}")
        return ExitCode.NOT_FOUND

    tree, syntax_errors = parse_file(path)
    if syntax_errors:
        _error(f"{len(syntax_errors)} syntax error(s):")
        for e in syntax_errors:
            print(f"  {e}", file=sys.stderr)
        return ExitCode.INVALID

    repository = ModelRepository([Path(d) for d in args.repo]) if args.repo else None
    builder = open_builder(repository)
    _build_reporting_input_problems(builder, tree, quiet=getattr(args, "quiet", False))

    roots = [
        inst
        for inst in builder.symbol_table.all_registered()
        if isinstance(inst, MetaInstance) and inst._qualified_class.rsplit(".", 1)[-1] in ("Class", "View")
    ]

    result: dict[str, list[dict[str, Any]]] = {}
    for root in roots:
        entries: list[dict[str, Any]] = []
        is_view = root._qualified_class.rsplit(".", 1)[-1] == "View"
        if is_view and not args.quiet and not getattr(root, "Constraint", None):
            _warn(f"{getattr(root, 'Name', '?')}: a VIEW has no constraints of its own - convert the base model")
        for constraint in getattr(root, "Constraint", None) or []:
            label = f"{getattr(root, 'Name', '?')}.{getattr(constraint, 'Name', None) or '?'}"
            reason = _cql2_mod.cql2_unsupported_reason(constraint)
            if reason is not None:
                if not args.quiet:
                    _warn(f"{label}: skipped - {reason}")
                continue
            try:
                filt = _cql2_mod.constraint_to_cql2(constraint)
            except _cql2_mod.UnsupportedExpressionError as exc:
                if not args.quiet:
                    _warn(f"{label}: skipped - {exc}")
                continue
            entries.append({"name": getattr(constraint, "Name", None), "filter": filt})
        if entries:
            result[getattr(root, "Name", "?")] = entries

    text = json.dumps(result, indent=2, ensure_ascii=False)
    if args.output:
        _write_text(args.output, text + "\n", encoding="utf-8")
    else:
        print(text)
    return ExitCode.OK


# Former command names, still accepted for one release; the value is the name to use instead.
_DEPRECATED_COMMANDS = {"convert": "convert-jsonschema", "import": "import-xtf", "validate": "validate-xtf"}


class _ExplainAction(argparse.Action):
    """`--explain ID`: describe a diagnostic id and exit, before the required command is checked (as `--version`)."""

    def __call__(self, parser, namespace, values, option_string=None):
        text = explain_rule(values)
        if text is None:
            close = similar_rules(values)
            hint = f" - did you mean {', '.join(close)}?" if close else ""
            _error(f"unknown diagnostic id {values!r}{hint}")
            parser.exit(ExitCode.NOT_FOUND)
        print(text)
        parser.exit(ExitCode.OK)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="interlis", description="Pure-Python INTERLIS runtime.")
    parser.add_argument("--version", action="version", version=f"ili2ogc {_package_version()}")
    parser.add_argument(
        "--explain",
        action=_ExplainAction,
        metavar="ID",
        help="Describe a diagnostic id as printed in a diagnostic (e.g. JSONFG-GEOM-NO-CRS): its class, what it "
        "means and what to do, then exit. Case does not matter.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    build_parser = subparsers.add_parser("build", help="Parse an .ili file and print the built model.")
    build_parser.add_argument("file", help="Path to the .ili file to build.")
    build_parser.add_argument("-q", "--quiet", action="store_true", help="Don't print warnings.")
    build_parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory of .ili models used to resolve references to imported models "
        "(IMPORTS) - repeatable. Absent by default: no cross-file resolution (V1 behavior).",
    )
    build_parser.set_defaults(func=cmd_build)

    convert_parser = subparsers.add_parser(
        "convert-jsonschema",
        aliases=["convert"],
        help="Convert an .ili model to JSON Schema (the name `convert` is deprecated).",
    )
    convert_parser.add_argument("file", help="Path to the .ili file to convert.")
    convert_parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory of .ili models used to resolve references to imported models (IMPORTS) - repeatable.",
    )
    convert_parser.add_argument(
        "--lang",
        default=None,
        metavar="CODE",
        help="Rename output identifiers through a `TRANSLATION OF` model for this language (e.g. `fr`), "
        "found by name in --repo. The input .ili and the transfer format are unchanged.",
    )
    convert_parser.add_argument(
        "--collection",
        default=None,
        metavar="CLASS",
        help="Write only this class, as the standalone schema OGC API Schemas serves at "
        "/collections/{id}/schema: structures inlined, reference properties marked with x-ogc-role and "
        "x-ogc-collectionId (the target class name, i.e. each class is a collection).",
    )
    convert_parser.add_argument(
        "--schema-id",
        default=None,
        metavar="URI",
        help="With --collection: the schema's $id, the HTTP(S) URI it is served at.",
    )
    convert_parser.add_argument("-o", "--output", default=None, metavar="FILE", help="Write to FILE instead of stdout.")
    _add_diagnostic_args(convert_parser)
    convert_parser.set_defaults(func=cmd_convert)

    convert_sql_parser = subparsers.add_parser(
        "convert-sql",
        help=(
            "Convert an .ili model to SQL DDL (CREATE TABLE + UNIQUE/FOREIGN KEY/CHECK, "
            "and CREATE VIEW for Projection/Join VIEWs)."
        ),
    )
    convert_sql_parser.add_argument("file", help="Path to the .ili file to convert.")
    convert_sql_parser.add_argument(
        "--dialect",
        choices=("postgresql", "gpkg"),
        default="postgresql",
        help="Target SQL dialect. 'postgresql' (default): CREATE TABLE + a separate ALTER TABLE ... ADD CONSTRAINT "
        "pass for FOREIGN KEY. 'gpkg': GeoPackage/SQLite - everything declared INLINE at CREATE TABLE time "
        "(SQLite can't add a constraint to an existing table), plus gpkg_contents/gpkg_geometry_columns/"
        "gpkg_spatial_ref_sys bootstrap rows - assumes the target .gpkg already has the standard GeoPackage "
        "system tables (created by GDAL beforehand).",
    )
    convert_sql_parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory of .ili models used to resolve IMPORTS - repeatable. An imported model this conversion "
        "actually depends on (a VIEW's JOIN OF/PROJECTION OF base classes, or a cross-model REFERENCE TO "
        "target) is folded into the output as CREATE TABLEs automatically when found here, so its CREATE "
        "VIEW / FOREIGN KEY can be generated without also listing it via --catalog.",
    )
    convert_sql_parser.add_argument(
        "--basket-trigger",
        action="store_true",
        help="PostgreSQL only: add a BEFORE INSERT trigger per class table that fills a NULL t_basket with the newest "
        "basket of the table's topic. For a client that cannot name the basket (an OGC API Features POST); an "
        "insert naming one, as import-xtf does, is untouched.",
    )
    convert_sql_parser.add_argument(
        "--crs",
        type=_parse_epsg,
        default=None,
        metavar="EPSG:CODE",
        help="CRS for a coordinate domain that declares none (no !!@CRS=EPSG:xxxx on it or its EXTENDS chain, no "
        "CONTEXT): used and reported as CRS-DEFAULT-APPLIED. Never applied to an ambiguous, invalid or unbound "
        "domain. Without it such a geometry gets no CRS.",
    )
    convert_sql_parser.add_argument(
        "--catalog",
        action="append",
        default=[],
        metavar="FILE.ili",
        help="Additional .ili model whose own classes also become tables in this SAME conversion (repeatable) - "
        "typically a catalogue/reference model (e.g. a value-list Class hierarchy) that another Class in "
        "'file' points to via REFERENCE TO. Without this, a REFERENCE TO a class from a model not converted "
        "in the SAME run keeps its column but drops the FOREIGN KEY constraint (the target table doesn't "
        "exist in this conversion's own output). Also required to turn a VIEW into a CREATE VIEW: pass the "
        "base model(s) the VIEW's JOIN OF/PROJECTION OF classes come from, else the VIEW is emitted as a "
        "'-- NOTE' comment instead.",
    )
    convert_sql_parser.add_argument(
        "--lang",
        default=None,
        metavar="CODE",
        help="Rename tables/columns/views through a `TRANSLATION OF` model for this language (e.g. `fr`), "
        "found by name in --repo. Identifier-level: a base name that would translate two different ways "
        "across classes is left untranslated.",
    )
    convert_sql_parser.add_argument(
        "-o", "--output", default=None, metavar="FILE", help="Write to FILE instead of stdout."
    )
    _add_diagnostic_args(convert_sql_parser)
    convert_sql_parser.set_defaults(func=cmd_convert_sql)

    fetch_models_parser = subparsers.add_parser(
        "fetch-models",
        help="Download the models .ili files or .xtf transfers need (their IMPORTS, or the models their header "
        "names, transitively) from models.interlis.ch, models.geo.admin.ch and models.kgk-cgc.ch, into a "
        "directory to pass as --repo afterwards. The only command that goes online.",
    )
    fetch_models_parser.add_argument("files", nargs="+", metavar="FILE", help=".ili model or .xtf transfer.")
    fetch_models_parser.add_argument(
        "-o", "--output", required=True, metavar="DIR", help="Where the models go; one already there is kept."
    )
    fetch_models_parser.add_argument(
        "--repo", action="append", default=[], metavar="DIR", help="Local models not to download (repeatable)."
    )
    fetch_models_parser.set_defaults(func=cmd_fetch_models)

    import_parser = subparsers.add_parser(
        "import-xtf",
        aliases=["import"],
        help="Write the objects of XTF transfers as PostgreSQL INSERTs into the schema `convert-sql MODEL` "
        "creates (ili2db layout: dataset, baskets, TIDs, references by t_id), as one dataset "
        "(the name `import` is deprecated).",
    )
    import_parser.add_argument(
        "xtf", nargs="+", help="Transfer(s), e.g. data and its catalogues: references across them resolve."
    )
    import_parser.add_argument(
        "--stream",
        action="store_true",
        help="Read the transfers twice and write each statement as it is produced (flat memory, about twice the "
        "time). The SQL is identical.",
    )
    import_parser.add_argument(
        "--crs",
        type=_parse_epsg,
        default=None,
        metavar="EPSG:CODE",
        help="CRS for a coordinate domain that declares none (no !!@CRS=EPSG:xxxx on it or its EXTENDS chain, no "
        "CONTEXT): used and reported as CRS-DEFAULT-APPLIED. Never applied to an ambiguous, invalid or unbound "
        "domain. Without it such a geometry gets no CRS.",
    )
    import_parser.add_argument(
        "--model", required=True, metavar="FILE.ili", help="The model given to convert-sql for this schema."
    )
    import_parser.add_argument(
        "--repo", action="append", default=[], metavar="DIR", help="Directory of .ili models (repeatable)."
    )
    import_parser.add_argument(
        "--dataset",
        default=None,
        help="Dataset name (default: the first transfer's name). A transfer with UPDATE/DELETE objects is replayed "
        "like REST calls on this EXISTING dataset: INSERT = POST (409 if the TID exists), UPDATE = PUT (replaced in "
        "place, 404 if absent), DELETE = DELETE (404 if absent); any failure rolls the whole script back.",
    )
    import_parser.add_argument("-o", "--output", default=None, metavar="FILE", help="Write to FILE instead of stdout.")
    import_parser.set_defaults(func=cmd_import)

    validate_parser = subparsers.add_parser(
        "validate-xtf",
        aliases=["validate"],
        help="Validate an .xtf file against an .ili file's schema (the name `validate` is deprecated).",
    )
    validate_parser.add_argument("xtf", help="Path to the .xtf file to validate.")
    validate_parser.add_argument(
        "--model",
        default=None,
        help="Path to the .ili file describing the expected schema. Omitted: auto-detected from the "
        "transfer's own HEADERSECTION/DATASECTION (requires --repo).",
    )
    validate_parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory of .ili models to resolve the schema's IMPORTS (repeatable).",
    )
    validate_parser.add_argument(
        "--catalog",
        action="append",
        default=[],
        metavar="FILE.xtf",
        help="Additional catalogue .xtf file (repeatable) - its objects also count for TID/REF "
        "resolution (EXTERNAL references not included in the main transfer).",
    )
    validate_parser.add_argument(
        "--no-constraints",
        action="store_true",
        help="Skip the model's CONSTRAINTs (MANDATORY, plausibility, UNIQUE); by default they are evaluated.",
    )
    validate_parser.add_argument(
        "--stream",
        action="store_true",
        help="Read the transfer a few times and hold one object at a time (flat memory). CONSTRAINTs that need no "
        "other object are evaluated (MANDATORY and plausibility on the object's own attributes, UNIQUE - memory "
        "grows with its distinct keys); those following a reference, EXISTENCE, SET and role cardinalities are "
        "reported as not evaluated.",
    )
    validate_parser.add_argument("-q", "--quiet", action="store_true", help="Only print the final summary.")
    validate_parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Also print 'info'-severity issues (unresolved references, constraints not evaluated).",
    )
    _add_diagnostic_args(validate_parser)
    validate_parser.set_defaults(func=cmd_validate)

    validate_jsonfg_parser = subparsers.add_parser(
        "validate-jsonfg",
        help="Validate a JSON-FG file against an .ili model: properties (JSON Schema), geometry, constraints.",
    )
    validate_jsonfg_parser.add_argument("jsonfg", help="Path to the JSON-FG file (a FeatureCollection) to validate.")
    validate_jsonfg_parser.add_argument(
        "--model",
        required=True,
        help="Path to the .ili file describing the expected schema (a JSON-FG file does not name its model).",
    )
    validate_jsonfg_parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory of .ili models to resolve the schema's IMPORTS (repeatable).",
    )
    validate_jsonfg_parser.add_argument(
        "--catalog",
        action="append",
        default=[],
        metavar="FILE.xtf",
        help="Additional catalogue .xtf file (repeatable) - its objects also count for reference resolution.",
    )
    validate_jsonfg_parser.add_argument(
        "--no-constraints",
        action="store_true",
        help="Skip the model's CONSTRAINTs (MANDATORY, plausibility, UNIQUE); by default they are evaluated.",
    )
    validate_jsonfg_parser.add_argument("-q", "--quiet", action="store_true", help="Only print the final summary.")
    validate_jsonfg_parser.add_argument(
        "-v", "--verbose", action="store_true", help="Also print 'info'-severity issues."
    )
    _add_diagnostic_args(validate_jsonfg_parser)
    validate_jsonfg_parser.set_defaults(func=cmd_validate_jsonfg)

    convert_jsonfg_parser = subparsers.add_parser(
        "convert-jsonfg",
        help="Convert an .xtf transfer to a JSON-FG FeatureCollection.",
    )
    convert_jsonfg_parser.add_argument(
        "xtf",
        help="Path to the .xtf file to convert. An incremental transfer (UPDATE baskets, UPDATE/DELETE objects) "
        'is written as {"requests": [...]}: OGC API Features Part 4 requests in file order (INSERT = POST '
        "/collections/{class}/items, UPDATE = PUT .../items/{tid}, DELETE = DELETE .../items/{tid}), each POST/PUT "
        "carrying its JSON-FG Feature.",
    )
    convert_jsonfg_parser.add_argument(
        "--request-body",
        choices=("jsonfg", "geojson"),
        default="jsonfg",
        help="Body of the POST/PUT requests written for an incremental transfer. 'jsonfg' (default): the JSON-FG "
        "Feature (application/vnd.ogc.fg+json, geometry in `place`). 'geojson': a plain GeoJSON Feature "
        "(application/geo+json, `place` as `geometry`, its CRS in a Content-Crs header) - what pygeoapi accepts - "
        "with the properties keyed by the SQL column `convert-sql` gives each attribute (references left out).",
    )
    convert_jsonfg_parser.add_argument(
        "--crs",
        type=_parse_epsg,
        default=None,
        metavar="EPSG:CODE",
        help="CRS for a coordinate domain that declares none (no !!@CRS=EPSG:xxxx on it or its EXTENDS chain, no "
        "CONTEXT): used and reported as CRS-DEFAULT-APPLIED. Never applied to an ambiguous, invalid or unbound "
        "domain. Without it such a geometry gets no CRS.",
    )
    convert_jsonfg_parser.add_argument(
        "--model",
        default=None,
        help="Path to the .ili file describing the expected schema. Omitted: auto-detected from the "
        "transfer's own HEADERSECTION/DATASECTION (requires --repo).",
    )
    convert_jsonfg_parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory of .ili models to resolve the schema's IMPORTS (repeatable).",
    )
    convert_jsonfg_parser.add_argument(
        "--catalog",
        action="append",
        default=[],
        metavar="FILE.xtf",
        help="Additional catalogue .xtf file (repeatable) - its objects also count for reference resolution "
        "(a VIEW attribute that follows a reference into a catalogue not included in the main transfer).",
    )
    convert_jsonfg_parser.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="FILE",
        help="Write to FILE instead of stdout.",
    )
    convert_jsonfg_parser.add_argument(
        "--lang",
        default=None,
        metavar="CODE",
        help="Rename `featureType` and `properties` keys through a `TRANSLATION OF` model for this "
        "language (e.g. `fr`), found by name in --repo. The .xtf wire tags stay in the base language.",
    )
    convert_jsonfg_parser.add_argument(
        "--feature-schema-url",
        default=None,
        metavar="URL",
        help="URL/path of the companion 'interlis convert-jsonschema' JSON Schema output for the same .ili model - "
        "when given, populates the JSON-FG 'featureSchema' member (clause 13). "
        "Omitted: 'featureSchema' is not emitted.",
    )
    convert_jsonfg_parser.add_argument(
        "--include-child-rows",
        action="store_true",
        help="Also emit one Feature per BAG/LIST OF occurrence, with its own 'featureType' matching a "
        "'interlis convert-sql' child table name - loaded into that same "
        "table by GDAL's own featureType-based table splitting, in the SAME 'ogr2ogr -append' as the main data. "
        "Omitted (default): BAG/LIST occurrences stay inlined as a plain JSON array property, as before.",
    )
    convert_jsonfg_parser.add_argument(
        "--stream",
        action="store_true",
        help="Write the FeatureCollection feature by feature, so memory stays flat on a very large transfer. Each "
        "Feature keeps its own 'featureType' and 'coordRefSys' (they are not hoisted to the collection). A model with "
        "VIEWs is not streamed (they need every object); not combinable with --lang or --feature-schema-url.",
    )
    _add_diagnostic_args(convert_jsonfg_parser)
    convert_jsonfg_parser.set_defaults(func=cmd_convert_jsonfg)

    write_xtf_parser = subparsers.add_parser(
        "write-xtf",
        help="Write one VIEW TOPIC VIEW's data as an .xtf transfer, evaluated against a source .xtf.",
    )
    write_xtf_parser.add_argument("model", help="Path to the VIEW TOPIC .ili model declaring the VIEW to write.")
    write_xtf_parser.add_argument("xtf", help="Path to the source .xtf the VIEW is evaluated against.")
    write_xtf_parser.add_argument(
        "--view",
        default=None,
        metavar="NAME",
        help="Name of the VIEW to write, when the model declares more than one. "
        "Omitted: used automatically if the model declares exactly one VIEW.",
    )
    write_xtf_parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory of .ili models to resolve the VIEW model's IMPORTS (its base model - repeatable).",
    )
    write_xtf_parser.add_argument(
        "--catalog",
        action="append",
        default=[],
        metavar="FILE.xtf",
        help="Additional catalogue .xtf file (repeatable) - its objects also count for reference resolution "
        "(a VIEW attribute that follows a reference into a catalogue not included in the source transfer).",
    )
    write_xtf_parser.add_argument(
        "--bid",
        default=None,
        metavar="ID",
        help="Basket id (BID) for the new VIEW TOPIC basket. Omitted: the VIEW's own name.",
    )
    write_xtf_parser.add_argument(
        "--sender",
        default="ili2ogc",
        metavar="NAME",
        help="HEADERSECTION SENDER value for the written .xtf. Refman eCH-0031 V2.1.0 SS4.3.4 leaves it "
        "optional, but a real ili2c-compiled schema for a simple transfer marks it required (verified "
        "empirically) and every real .xtf this runtime has read always carries one - defaults to "
        "'ili2ogc' rather than omitting it.",
    )
    write_xtf_parser.add_argument(
        "--merge-with-source",
        action="store_true",
        help="Append the new VIEW basket to a copy of the SOURCE .xtf's own baskets/models instead of writing "
        "a standalone VIEW-only transfer (both are valid per refman eCH-0031 V2.1.0 SS4.3.5 - see "
        "convert/xtf_writer.py's write_xtf docstring). Omitted (default): a standalone transfer with only "
        "the new VIEW basket.",
    )
    write_xtf_parser.add_argument(
        "--encoding",
        choices=["2.3", "2.4"],
        default=None,
        help="XTF encoding to write. Omitted: that of the model's INTERLIS version (a 2.4 transfer is looked up "
        "against 2.4 models only).",
    )
    write_xtf_parser.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="FILE",
        help="Write to FILE instead of stdout.",
    )
    write_xtf_parser.set_defaults(func=cmd_write_xtf)

    convert_sld_parser = subparsers.add_parser(
        "convert-sld",
        help="Convert an .ili GRAPHIC's DrawingRules to SLD (OGC Styled Layer Descriptor) - one file per GRAPHIC. "
        "A rule's Priority sets its drawing pass; MinScaleDenominator/MaxScaleDenominator set its scale range.",
    )
    convert_sld_parser.add_argument("model", help="Path to the .ili file declaring the GRAPHIC(s) to convert.")
    convert_sld_parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory of .ili models to resolve the model's IMPORTS (its base model - repeatable).",
    )
    convert_sld_parser.add_argument(
        "--sign-xtf",
        default=None,
        metavar="FILE",
        help="Path to an .xtf whose first basket is a real SIGN BASKET data section, resolving any "
        "Sign := {name} PARAMETER assignment. Omitted: such assignments are left unresolved.",
    )
    convert_sld_parser.add_argument(
        "--graphic",
        default=None,
        metavar="NAME",
        help="Name of the GRAPHIC to convert, when the model declares more than one. Omitted: every "
        "GRAPHIC in the model is converted.",
    )
    convert_sld_parser.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="FILE_OR_DIR",
        help="Write to FILE when exactly one GRAPHIC is converted (stdout if omitted), or to DIR "
        "(one <GraphicName>.sld per GRAPHIC) when more than one is - required in that case.",
    )
    convert_sld_parser.add_argument(
        "--dpi",
        type=float,
        default=0.0,
        metavar="N",
        help="For a symbology whose lengths are metres on paper at scale 1.0 (0.0002 = a 0.2 mm line): write them as "
        "pixels at this resolution (96: 0.2 mm = 0.756 px; dashes become DLength x width): an SLD number has no unit "
        "and the raw metres draw nothing. Default 0 keeps the raw numbers (right for models that give ground metres).",
    )
    convert_sld_parser.add_argument(
        "--paper-units",
        action="store_true",
        help="For a symbology whose lengths are metres on paper at scale 1.0: write them as millimetres (0.0002 -> "
        "0.2 mm), which the SLD writer turns into pixels at 0.28 mm per pixel; dashes become DLength x width. Use "
        "--dpi instead to pick another resolution. Default keeps the raw numbers, as ground metres.",
    )
    convert_sld_parser.add_argument(
        "--scale-parameter",
        metavar="NAME",
        default=_cartosym_mod.DEFAULT_SCALE_PARAMETER,
        help="Name of the run-time parameter (model-level PARAMETER section) that holds the display scale "
        "denominator. A drawing rule filtering on it (WHERE PARAMETER ScaleDenominator < 500000) gets an SLD scale "
        "range (se:MinScaleDenominator/se:MaxScaleDenominator). A rule comparing any other run-time parameter is "
        "skipped with a warning. Default: %(default)s.",
    )
    convert_sld_parser.set_defaults(func=cmd_convert_sld)

    convert_cql2_parser = subparsers.add_parser(
        "convert-cql2",
        help="Compile every per-Feature CONSTRAINT of an .ili model to a CQL2-JSON filter.",
    )
    convert_cql2_parser.add_argument("file", help="Path to the .ili file to convert.")
    convert_cql2_parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory of .ili models used to resolve references to imported models (IMPORTS) - repeatable.",
    )
    convert_cql2_parser.add_argument(
        "-o", "--output", default=None, metavar="FILE", help="Write to FILE instead of stdout."
    )
    convert_cql2_parser.add_argument(
        "-q", "--quiet", action="store_true", help="Don't print a warning for each skipped CONSTRAINT."
    )
    convert_cql2_parser.set_defaults(func=cmd_convert_cql2)

    convert_ili_parser = subparsers.add_parser(
        "convert-ili",
        help="Rewrite INTERLIS model files between 2.3 and 2.4, keeping what the target lacks as comments.",
    )
    convert_ili_parser.add_argument("files", nargs="+", metavar="FILE", help="Path(s) of the .ili file(s) to convert.")
    convert_ili_parser.add_argument(
        "--to",
        choices=["2.3", "2.4"],
        required=True,
        help="Target INTERLIS version; a file already in it is copied as it is.",
    )
    convert_ili_parser.add_argument(
        "-o",
        "--output",
        default=None,
        metavar="PATH",
        help="Write to this file (one input) or to this directory under each file's own name (several). "
        "Omitted: stdout.",
    )
    convert_ili_parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory of .ili models - repeatable. With --to 2.3 it tells which models make a generic coordinate "
        "domain concrete (a CONTEXT, else the models whose domains extend it, like CHBase V2's "
        "GeometryCHLV95_V2 for Geometry_V2): a class with an attribute of such a domain becomes abstract, with one "
        "extension per model (<Class>_<Model>, a name proposed here).",
    )
    convert_ili_parser.add_argument(
        "--bind",
        action="append",
        default=[],
        metavar="GENERIC_MODEL=MODEL[,MODEL...]",
        help="With --to 2.3: state the concrete models of a generic model yourself, instead of --repo finding them. "
        "Repeatable.",
    )
    convert_ili_parser.add_argument("-q", "--quiet", action="store_true", help="Don't print the notes.")
    convert_ili_parser.set_defaults(func=cmd_convert_ili)

    convert_xtf_parser = subparsers.add_parser(
        "convert-xtf",
        help="Re-encode an .xtf transfer as XTF 2.3 or XTF 2.4.",
    )
    convert_xtf_parser.add_argument("file", help="Path to the .xtf transfer.")
    convert_xtf_parser.add_argument(
        "--to",
        choices=["2.3", "2.4"],
        required=True,
        help="Target XTF encoding; the models' INTERLIS version "
        "should be the same (a 2.4 transfer is looked up against 2.4 models only).",
    )
    convert_xtf_parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="DIR",
        help="Directory of the .ili models of the transfer - repeatable. Needed for XTF 2.4, which names its "
        "elements by model, and to re-code a value read from an XTF 2.4 file.",
    )
    convert_xtf_parser.add_argument(
        "-o", "--output", default=None, metavar="FILE", help="Write to FILE instead of stdout."
    )
    convert_xtf_parser.add_argument(
        "--bind",
        action="append",
        default=[],
        metavar="GENERIC_MODEL=MODEL[,MODEL...]",
        help="State the concrete models of a generic model yourself, instead of --repo finding them (as in "
        "convert-ili). An object whose class has an attribute of a generic domain goes to 2.3 under the extension "
        "its basket's ili:domains selects, and back to 2.4 under its own class with the ili:domains set. Repeatable.",
    )
    convert_xtf_parser.set_defaults(func=cmd_convert_xtf)

    args = parser.parse_args(argv)
    if args.command in _DEPRECATED_COMMANDS:
        print(
            f"warning: 'interlis {args.command}' is deprecated, use 'interlis {_DEPRECATED_COMMANDS[args.command]}'",
            file=sys.stderr,
        )
    with model_namespaces(_namespace_lookup(args)), class_topics(_class_topic_lookup(args)):
        return args.func(args)


def _namespace_lookup(args: argparse.Namespace) -> Callable[[str], str | None]:
    """The model of an `XMLNS` namespace, from the `--repo` directories and `--model` file, scanned on first need."""
    paths = [Path(d) for d in getattr(args, "repo", None) or []]
    model = getattr(args, "model", None)
    if isinstance(model, str) and model.endswith(".ili"):
        paths.append(Path(model))
    table: dict[str, str] | None = None

    def lookup(uri: str) -> str | None:
        nonlocal table
        if uri.startswith(("http://www.interlis.ch/xtf/2.4/", "http://www.interlis.ch/geometry/")):
            return None  # the fixed rule or a predefined namespace: no scan needed
        if table is None:
            table = namespace_models(paths)
        return table.get(uri)

    return lookup


def _class_topic_lookup(args: argparse.Namespace) -> Callable[[str, str], str | None]:
    """The topic defining a class, from the `--repo` directories and `--model` file, built on first need."""
    dirs = [Path(d) for d in getattr(args, "repo", None) or []]
    model = getattr(args, "model", None)
    if isinstance(model, str) and model.endswith(".ili"):
        dirs.append(Path(model).parent)
    names: _xtf_encoding_mod.ModelNames | None = None

    def lookup(model_name: str, tag: str) -> str | None:
        nonlocal names
        if not dirs:
            return None
        if names is None:
            repository = ModelRepository(dirs)
            open_builder(repository)
            names = _xtf_encoding_mod.ModelNames(repository=repository)
        try:
            parts = names.qualified_name(model_name, tag).split(".")
        except _xtf_encoding_mod.NotRepresentable:
            return None
        return parts[1] if len(parts) == 3 else None

    return lookup


if __name__ == "__main__":
    sys.exit(main())
