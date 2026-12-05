"""Multi-file resolution (IMPORTS): load an imported model on demand from local directories.

Never touches the network during a build. Each loaded model keeps its own isolated SymbolTable, so short names
never become ambiguous between unrelated models; only fully qualified names cross files.
"""

import re
import warnings
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from interlis.builder.errors import BuildError
from interlis.runtime.parse import (
    ili_version,
    meta_attribute_comments,
    meta_attribute_comments_in_file,
    parse_file,
    parse_text,
)

# `CONTRACTED? (TYPE | REFSYSTEM | SYMBOLOGY)? MODEL Name`: MODEL is always directly followed by the Name,
# whatever optional keyword precedes it.
_MODEL_NAME_RE = re.compile(r"\bMODEL\s+([A-Za-z_][A-Za-z0-9_]*)")
# On blanked text (strings keep their quotes): from a model name to the opening quote of its VERSION string.
_MODEL_VERSION_RE = re.compile(r'[^=;]*?\bVERSION\s*"')
_STRING_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')
# On blanked text, right after a model header's `=`: the optional CHARSET clause, then the XMLNS string's quote.
_XMLNS_RE = re.compile(r'\s*(?:CHARSET\s*"[^"]*"\s*;\s*)?XMLNS\s*"')

# Strings, block comments and line comments, in one alternation so that a `!!` or `/*` inside a string
# literal is not taken for a comment (and the other way round).
_STRING_OR_COMMENT_RE = re.compile(r'"(?:[^"\\]|\\.)*"|/\*.*?\*/|!![^\n]*', re.DOTALL)


def _strip_strings_and_comments(text: str) -> str:
    """Blank out string literals and comments, so a prose "MODEL X" in a comment never indexes a model.

    Offsets are kept and strings keep their quotes, so a position found here reads the original text.
    """
    return _STRING_OR_COMMENT_RE.sub(
        lambda m: f'"{" " * (len(m.group(0)) - 2)}"' if m.group(0)[0] == '"' else " " * len(m.group(0)), text
    )


@dataclass(frozen=True)
class IndexedModel:
    """One file declaring a model: its INTERLIS language version and the model's own VERSION."""

    path: Path
    ili_version: str | None
    model_version: str | None


def _declared_models(text: str) -> Iterator[tuple[str, str | None]]:
    """Each (model name, VERSION string) a `.ili` text declares, from a text scan."""
    for name, version, _xmlns in _declared_model_headers(text):
        yield name, version


def _declared_model_headers(text: str) -> Iterator[tuple[str, str | None, str | None]]:
    """Each (model name, VERSION string, XMLNS string) a `.ili` text declares, from a text scan."""
    blanked = _strip_strings_and_comments(text)
    for match in _MODEL_NAME_RE.finditer(blanked):
        version = _MODEL_VERSION_RE.match(blanked, match.end())
        string = _STRING_RE.match(text, version.end() - 1) if version else None
        xmlns = None
        equals = blanked.find("=", version.end()) if version else -1
        if equals >= 0:
            clause = _XMLNS_RE.match(blanked, equals + 1)
            found = _STRING_RE.match(text, clause.end() - 1) if clause else None
            xmlns = found.group(1) if found else None
        yield match.group(1), string.group(1) if string else None, xmlns


def namespace_models(paths: Iterable[Path]) -> dict[str, str]:
    """`XMLNS` namespace -> model name, for each model of the `.ili` files and directories `paths` declaring one.

    A model without `XMLNS` takes the fixed namespace `http://www.interlis.ch/xtf/2.4/<ModelName>`, not listed here.
    """
    found: dict[str, str] = {}
    for path in paths:
        files = sorted(path.glob("*.ili")) if path.is_dir() else [path]
        for file in files:
            try:
                text = file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for name, _version, xmlns in _declared_model_headers(text):
                if xmlns:
                    found.setdefault(xmlns, name)
    return found


# The predefined "INTERLIS" namespace, built through the normal pipeline. ANYOID/UUIDOID/BOOLEAN are
# reserved tokens, so the builder synthesizes them (`_predefined_type`); the rest are declared here.
_PREDEFINED_MODEL_INTERNAL_NAME = "PredefinedInterlisNamespace"
_PREDEFINED_INTERLIS_SOURCE = f"""\
INTERLIS 2.4;

MODEL {_PREDEFINED_MODEL_INTERNAL_NAME} AT "http://www.interlis.ch" VERSION "2024-04-24" =

  DOMAIN
    NOOID = OID ANY;
    I32OID = OID 0..2147483647;
    STANDARDOID = OID TEXT*16;
    GregorianYear = 1582..2999;
    INTERLIS_1_DATE = TEXT*8;
    XMLDate = FORMAT INTERLIS.XMLDate "0001-01-01" .. "9999-12-31";
    XMLTime = FORMAT INTERLIS.XMLTime "00:00:00" .. "23:59:59";
    XMLDateTime = FORMAT INTERLIS.XMLDateTime "0001-01-01T00:00:00" .. "9999-12-31T23:59:59";

END {_PREDEFINED_MODEL_INTERNAL_NAME}.
"""
_BUILTIN_SOURCES = {"INTERLIS": _PREDEFINED_INTERLIS_SOURCE}


class ModelRepository:
    """Index a set of directories by declared MODEL/REFSYSTEM name and INTERLIS version, via a text scan.

    The declared name cannot be taken from the file name, which may differ from it. Among files declaring the same
    name, the one in the INTERLIS version of the importing file (or of the transfer) is taken, then the model
    VERSION a transfer header asks for (`expect_transfer`), then the first found in directory order.
    """

    def __init__(self, search_dirs: list[Path]):
        self._index: dict[str, Path] = {}
        # model name -> every file declaring it, in directory order
        self._variants: dict[str, list[IndexedModel]] = {}
        for directory in search_dirs:
            for path in sorted(Path(directory).glob("*.ili")):
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                version = ili_version(text)
                for name, model_version in _declared_models(text):
                    # first found wins: a text-scan false positive must not overwrite a correct entry
                    self._index.setdefault(name, path)
                    self._variants.setdefault(name, []).append(IndexedModel(path, version, model_version))
        # model name -> VERSION a transfer header declares for it
        self._expected_model_versions: dict[str, str] = {}
        # (model name, file) -> SymbolTable (possibly still being built), or None if failed (never retried)
        self._cache: dict[tuple[str, Path | None], Any] = {}
        self._prebuilt: dict[str, Any] = {}
        # INTERLIS version of each file being built, innermost last; the root's is kept for lookups after the build.
        self._versions: list[str | None] = []
        self._root_version: str | None = None
        self._reported_mixes: set[tuple[str | None, str]] = set()
        # Reverse of `_index`, built lazily: avoids O(index) stat calls per built model.
        self._names_by_path: dict[Path, list[str]] | None = None
        # Names actually asked for, as opposed to cached only because a sibling model of the same file was built.
        self._requested: set[str] = set()
        self._make_sub_builder = None  # injected by InterlisModelBuilder

    def path_for(self, model_name: str) -> Path | None:
        """Return the indexed `.ili` path for a MODEL/REFSYSTEM name, or None (predefined or absent from `--repo`).

        Among versions, the one of the file being built (else of the root build) is preferred.
        """
        entry = self.indexed(model_name)
        return entry.path if entry is not None else None

    def indexed(self, model_name: str) -> IndexedModel | None:
        """The file `path_for` picks, with its versions."""
        entries = self._variants.get(model_name)
        if not entries:
            return None
        wanted = self._wanted_version()
        candidates = [e for e in entries if e.ili_version == wanted] or entries
        expected = self._expected_model_versions.get(model_name)
        return next((e for e in candidates if e.model_version == expected), candidates[0])

    def expect_transfer(self, ili_version: str | None, model_versions: dict[str, str]) -> None:
        """Resolve models as a transfer needs them: in its encoding's INTERLIS version, at its header's VERSIONs."""
        self._root_version = ili_version
        self._expected_model_versions = dict(model_versions)

    @contextmanager
    def building(self, version: str | None) -> Iterator[None]:
        """Mark a file of INTERLIS `version` as being built: its IMPORTS resolve to models of that version."""
        if not self._versions:
            self._root_version = version
        self._versions.append(version)
        try:
            yield
        finally:
            self._versions.pop()

    def _wanted_version(self) -> str | None:
        return self._versions[-1] if self._versions else self._root_version

    def _warn_if_mixed(self, model_name: str, path: Path) -> None:
        """Warn when a model is imported from a file of another INTERLIS version than the importing one."""
        wanted = self._wanted_version()
        found = next((e.ili_version for e in self._variants.get(model_name, []) if e.path.resolve() == path), None)
        if wanted is None or found is None or wanted == found or (wanted, model_name) in self._reported_mixes:
            return
        self._reported_mixes.add((wanted, model_name))
        warnings.warn(
            f"[BUILD-ILI-VERSION-MIXED] an INTERLIS {wanted} model imports MODEL {model_name}, found only in "
            f"INTERLIS {found} ({path.name}) - ili2c compiles only models of one language version",
            stacklevel=2,
        )

    def declared_model_names(self, path: Path) -> list[str]:
        """Every MODEL/REFSYSTEM name indexed to `path`, in declaration order.

        One `.ili` can declare several models; a caller holding only the file needs them to reach the same built
        table as `--repo` resolution instead of building the file twice.
        """
        if self._names_by_path is None:
            by_path: dict[Path, list[str]] = {}
            for name, entries in self._variants.items():
                for entry in entries:
                    by_path.setdefault(entry.path.resolve(), []).append(name)
            self._names_by_path = by_path
        return self._names_by_path.get(path.resolve(), [])

    def register_prebuilt(self, model_name: str, symbol_table) -> None:
        """Register an already-built model (e.g. a root model) in the resolution cache, to avoid rebuilding it."""
        self._prebuilt[model_name] = symbol_table
        self._requested.add(model_name)

    def availability(self, model_name: str) -> str:
        """Return a model's status: 'builtin' | 'available' | 'indexed_but_failed' | 'missing'.

        Lets a header completeness check run independently of which models a DATASECTION actually references.
        """
        if model_name in _BUILTIN_SOURCES:
            return "builtin"
        if model_name not in self._variants and model_name not in self._prebuilt:
            return "missing"
        table = self._get_table(model_name)
        return "available" if table is not None else "indexed_but_failed"

    def bind_builder_factory(self, factory) -> None:
        """Inject the factory building imported files: `factory() -> InterlisModelBuilder` with `repository=self`."""
        self._make_sub_builder = factory

    def resolve_external(self, model_name: str, full_dotted_name: str, kind_hint) -> Any | None:
        table = self._get_table(model_name)
        if table is None:
            return None
        found = table.resolve(full_dotted_name, kind_hint=kind_hint)
        if found is not None:
            return found
        return self._resolve_via_topic_inheritance(table, full_dotted_name, kind_hint)

    def _resolve_via_topic_inheritance(self, table: Any, full_dotted_name: str, kind_hint) -> Any | None:
        """Resolve `<Model>.<Topic>.<Name>` when `<Name>` is only declared in a base topic (`TOPIC EXTENDS`).

        Cross-model counterpart of `ForwardRefResolver._resolve_via_topic_extends`; walks `DataUnit.Super`.
        """
        if "." not in full_dotted_name:
            return None
        topic_qualified, member_name = full_dotted_name.rsplit(".", 1)
        data_unit = getattr(table.resolve(topic_qualified), "_twin", None)
        visited: set[int] = set()
        while data_unit is not None and id(data_unit) not in visited:
            visited.add(id(data_unit))
            super_topic = getattr(getattr(data_unit, "Super", None), "_twin", None)
            if super_topic is None:
                return None
            elements = getattr(super_topic, "Element", None) or []
            if not isinstance(elements, list):
                elements = [elements]
            for element in elements:
                if getattr(element, "Name", None) != member_name:
                    continue
                if kind_hint is None:
                    return element
                hints = kind_hint if isinstance(kind_hint, list) else [kind_hint]
                if getattr(element, "_qualified_class", "").rsplit(".", 1)[-1] in hints:
                    return element
            data_unit = getattr(super_topic, "_twin", None)
        return None

    def symbol_table_for(self, model_name: str):
        """Return a loaded model's complete symbol table (same cache as `resolve_external`)."""
        return self._get_table(model_name)

    def loaded_models(self) -> dict[str, Any]:
        """Return `{model name: SymbolTable}` for every imported model a `build()` actually pulled in."""
        loaded = {name: table for (name, _), table in self._cache.items() if table is not None}
        loaded.update(self._prebuilt)
        return {name: table for name, table in loaded.items() if table is not None and name in self._requested}

    def _get_table(self, model_name: str):
        """Build (or return the cached) SymbolTable for `model_name`.

        Passes the file's `!!@Name=Value` meta-attribute comments to the sub-build so an imported model's own
        MetaAttributes (e.g. a domain's `!!@CRS=...`) are captured.
        """
        self._requested.add(model_name)
        if model_name in self._prebuilt:
            return self._prebuilt[model_name]
        sibling_names: list[str] = []
        path: Path | None = None
        if model_name in _BUILTIN_SOURCES:
            if (model_name, None) in self._cache:
                return self._cache[(model_name, None)]
            source = _BUILTIN_SOURCES[model_name]
            tree, syntax_errors = parse_text(source)
            meta_attributes = meta_attribute_comments(source)
        else:
            path = self.path_for(model_name)
            if path is None:
                return None
            path = path.resolve()
            self._warn_if_mixed(model_name, path)
            if (model_name, path) in self._cache:
                return self._cache[(model_name, path)]
            # One build populates every model the file declares, so they must share its table; two builds would
            # yield non-identical instances that an EXTENDS/REFERENCE TO resolved through one cannot find in the other.
            sibling_names = self.declared_model_names(path)
            for sibling in sibling_names:
                if (sibling, path) in self._cache:
                    self._cache[(model_name, path)] = self._cache[(sibling, path)]
                    return self._cache[(sibling, path)]
            tree, syntax_errors = parse_file(path)
            meta_attributes = meta_attribute_comments_in_file(path)
        if syntax_errors or self._make_sub_builder is None:
            self._cache[(model_name, path)] = None
            return None
        builder = self._make_sub_builder()
        # Anti-cycle guard: cache the still-empty table before `build()` so a circular import finds it instead of
        # reloading the same file endlessly.
        for name in {model_name, *sibling_names}:
            self._cache[(name, path)] = builder.symbol_table
        try:
            result = builder.build(tree, meta_attributes=meta_attributes)
        except BuildError:
            # Same policy as a syntax error: an imported model that fails to build degrades to None (as if absent)
            # rather than crashing the root build, and is never retried.
            for name in {model_name, *sibling_names}:
                self._cache[(name, path)] = None
            return None
        if model_name in _BUILTIN_SOURCES:
            # Restore the real model name over the internal one (see _PREDEFINED_INTERLIS_SOURCE) in the instance
            # and the table, and alias the bare name so an `Import` finds the Model instead of an unresolved reference.
            result.Name = model_name
            builder.symbol_table.rekey_model_prefix(_PREDEFINED_MODEL_INTERNAL_NAME, model_name)
            builder.symbol_table.register(model_name, result)
        return builder.symbol_table
