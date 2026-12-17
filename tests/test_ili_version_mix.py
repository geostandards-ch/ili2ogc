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


def _transfer_23(model_version: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<TRANSFER xmlns="http://www.interlis.ch/INTERLIS2.3">\n'
        f'<HEADERSECTION SENDER="t" VERSION="2.3"><MODELS><MODEL NAME="Base" VERSION="{model_version}" '
        'URI="http://x"/></MODELS></HEADERSECTION>\n'
        '<DATASECTION><Base.T BID="b1"><Base.T.C TID="o1"><Old>x</Old></Base.T.C></Base.T></DATASECTION>'
        "</TRANSFER>\n"
    )


_TRANSFER_24 = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<ili:transfer xmlns:ili="http://www.interlis.ch/xtf/2.4/INTERLIS" '
    'xmlns="http://www.interlis.ch/xtf/2.4/Base"><ili:headersection><ili:models><ili:model>Base</ili:model>'
    '</ili:models></ili:headersection><ili:datasection><T ili:bid="b1"><C ili:tid="o1"><New>x</New></C></T>'
    "</ili:datasection></ili:transfer>\n"
)


@pytest.fixture
def two_23_versions(tmp_path: Path) -> list[Path]:
    """`Base` in INTERLIS 2.3 at VERSION "1" (attribute `Old`) and "2" (attribute `Other`), in two directories."""
    dirs = [tmp_path / "r1", tmp_path / "r2"]
    for directory, model_version, attribute in zip(dirs, ("1", "2"), ("Old", "Other"), strict=True):
        directory.mkdir()
        body = f"  TOPIC T = CLASS C = {attribute}: MANDATORY TEXT*10; END C; END T;"
        source = _model("2.3", "Base", body).replace('VERSION "1"', f'VERSION "{model_version}"')
        (directory / "Base.ili").write_text(source)
    return dirs


def test_the_repository_indexes_each_model_version(two_23_versions):
    entries = ModelRepository(two_23_versions)._variants["Base"]
    assert [(e.ili_version, e.model_version) for e in entries] == [("2.3", "1"), ("2.3", "2")]


@pytest.mark.parametrize("reverse", [False, True], ids=["v1-first", "v2-first"])
def test_validate_xtf_takes_the_header_model_version(two_23_versions, tmp_path, capsys, reverse):
    transfer = tmp_path / "data.xtf"
    transfer.write_text(_transfer_23("1"))
    dirs = two_23_versions[::-1] if reverse else two_23_versions
    code = main(["validate-xtf", str(transfer), *[a for d in dirs for a in ("--repo", str(d))]])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "1/1 header models resolved" in out


def test_validate_xtf_reports_a_header_version_not_in_the_repository(two_23_versions, tmp_path, capsys):
    transfer = tmp_path / "data.xtf"
    transfer.write_text(_transfer_23("3"))
    main(["validate-xtf", str(transfer), "--repo", str(two_23_versions[0])])
    out = capsys.readouterr().out
    assert "[XTF-HEADER-MODEL-VERSION] Base VERSION='3' not in --repo, validated against VERSION='1'" in out
    assert "0/1 header models resolved" in out


def test_validate_xtf_takes_the_encoding_version_and_reports_a_mixture(both_versions, tmp_path, capsys):
    transfer = tmp_path / "data.xtf"
    transfer.write_text(_TRANSFER_24)
    assert main(["validate-xtf", str(transfer), *[a for d in both_versions for a in ("--repo", str(d))]]) == 0
    assert "XTF-ILI-VERSION-MIXED" not in capsys.readouterr().err
    main(["validate-xtf", str(transfer), "--repo", str(both_versions[0])])
    assert "[XTF-ILI-VERSION-MIXED] data.xtf is encoded in INTERLIS 2.4" in capsys.readouterr().err


def test_an_xtf_24_transfer_states_its_version_through_its_namespace(tmp_path):
    from interlis.xtf.parse import parse_xtf

    path = tmp_path / "data.xtf"
    path.write_text(_TRANSFER_24)
    assert parse_xtf(path).ili_version == "2.4"
    path.write_text(_transfer_23("1"))
    assert parse_xtf(path).ili_version == "2.3"
