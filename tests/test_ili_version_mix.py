"""A model published in INTERLIS 2.3 and 2.4 is imported in the importing file's version; a mixture is reported."""

import warnings
from pathlib import Path

import pytest
from conftest import MAPPINGS_DIR, SPEC_DIR

from interlis.builder.model_builder import InterlisModelBuilder
from interlis.builder.repository import ModelRepository
from interlis.cli import main
from interlis.runtime.parse import ili_version, parse_text


def _model(version: str, name: str, body: str, imports: str = "") -> str:
    clause = f"  IMPORTS {imports};\n" if imports else ""
    return f'INTERLIS {version};\nMODEL {name} (en) AT "http://x" VERSION "1" =\n{clause}{body}\nEND {name}.\n'


def _base(version: str, attribute: str) -> str:
    return _model(version, "Base", f"  TOPIC T = CLASS C = {attribute}: TEXT*10; END C; END T;")


@pytest.fixture
def both_versions(tmp_path: Path) -> list[Path]:
    """`Base` in 2.3 (attribute `Old`) and in 2.4 (attribute `New`), in two directories."""
    dirs = [tmp_path / "v23", tmp_path / "v24"]
    for directory, version, attribute in zip(dirs, ("2.3", "2.4"), ("Old", "New"), strict=True):
        directory.mkdir()
        (directory / "Base.ili").write_text(_base(version, attribute))
    return dirs


def _build(src: str, dirs: list[Path]) -> tuple[InterlisModelBuilder, list[str]]:
    tree, errors = parse_text(src)
    assert not errors
    builder = InterlisModelBuilder(MAPPINGS_DIR, SPEC_DIR, repository=ModelRepository(dirs))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        builder.build(tree)
    return builder, [str(w.message) for w in caught if "BUILD-ILI-VERSION-MIXED" in str(w.message)]


def _base_attribute(builder: InterlisModelBuilder) -> str:
    base_class = builder.repository.resolve_external("Base", "Base.T.C", ["Class"])
    attributes = builder.repository.symbol_table_for("Base").all_registered()
    names = {
        getattr(a, "Name", None) for a in attributes if getattr(a, "_qualified_class", "").endswith(".AttrOrParam")
    }
    assert base_class is not None
    return (names & {"Old", "New"}).pop()


_IMPORTER_BODY = "  TOPIC U EXTENDS Base.T = END U;"


@pytest.mark.parametrize("version", ["2.3", "2.4"])
@pytest.mark.parametrize("reverse", [False, True], ids=["v23-first", "v24-first"])
def test_the_importing_version_is_chosen_whatever_the_directory_order(both_versions, version, reverse):
    dirs = both_versions[::-1] if reverse else both_versions
    builder, mixed = _build(_model(version, "Importer", _IMPORTER_BODY, "Base"), dirs)
    assert _base_attribute(builder) == ("Old" if version == "2.3" else "New")
    assert mixed == []


def test_a_model_found_only_in_another_version_is_reported_once(both_versions):
    body = "  TOPIC U EXTENDS Base.T = CLASS D EXTENDS Base.T.C = END D; END U;"
    builder, mixed = _build(_model("2.4", "Importer", body, "Base"), both_versions[:1])
    assert _base_attribute(builder) == "Old"
    (message,) = mixed
    assert "an INTERLIS 2.4 model imports MODEL Base, found only in INTERLIS 2.3" in message


def test_conversion_commands_print_the_mixture(both_versions, tmp_path, capsys):
    model = tmp_path / "Importer.ili"
    model.write_text(_model("2.4", "Importer", _IMPORTER_BODY, "Base"))
    main(["convert-cql2", str(model), "--repo", str(both_versions[0])])
    assert "[BUILD-ILI-VERSION-MIXED]" in capsys.readouterr().err
    main(["convert-cql2", str(model), "--repo", str(both_versions[0]), "-q"])
    assert "[BUILD-ILI-VERSION-MIXED]" not in capsys.readouterr().err


def test_ili_version_reads_the_header_after_comments():
    assert ili_version("!! comment\n/* block */\nINTERLIS 2.3;\nMODEL M") == "2.3"
    assert ili_version("MODEL M") is None
