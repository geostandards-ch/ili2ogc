"""`convert-ili`: an INTERLIS 2.3 model becomes a 2.4 model, what 2.4 dropped is kept as a comment."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import build_from_text

from interlis.cli import main
from interlis.convert.ili_version import LINE_ATTRIBUTES_COMMENT_RE, to_23, to_24
from interlis.runtime.parse import ili_version, meta_attribute_comments, read_ili_text
from interlis.xtf.crs import resolve_crs
from interlis.xtf.schema import attributes_of, resolve_attribute

FIXTURES = Path(__file__).parent / "fixtures"
SOURCE = FIXTURES / "ili_convert" / "Convert23.ili"
ILI2C = Path("/ili2c/ili2c.jar")
STANDARD = Path("/ili2c/standard")
needs_ili2c = pytest.mark.skipif(
    not (ILI2C.exists() and shutil.which("java")), reason="ili2c (/ili2c/ili2c.jar) or java not available"
)


def _model(body: str, version: str = "2.3") -> str:
    return f'INTERLIS {version};\nMODEL M (en) AT "http://x" VERSION "1" =\n{body}\nEND M.\n'


def test_the_header_is_the_only_change_of_a_model_without_2_4_differences():
    source = _model("  TOPIC T = CLASS C = A: TEXT*10; END C; END T;")
    result = to_24(source)
    assert result.text == source.replace("INTERLIS 2.3;", "INTERLIS 2.4;")
    assert (result.ok, result.notes) == (True, [])


def test_a_model_that_is_not_2_3_is_returned_as_it_is():
    source = _model("  TOPIC T = CLASS C = A: TEXT*10; END C; END T;", "2.4")
    assert to_24(source).text == source


def test_the_crs_comment_gives_a_refsys_clause_and_stays():
    result = to_24(SOURCE.read_text())
    assert 'ROTATION 2 -> 1 REFSYS "EPSG:2056";' in result.text
    assert "!!@CRS=EPSG:2056" in result.text
    assert ili_version(result.text) == "2.4"


def test_the_refsys_of_the_converted_model_resolves_to_the_same_crs():
    source = _model(
        "  DOMAIN\n    !!@CRS=EPSG:2056\n    D = COORD 2460000.000 .. 2870000.000, 1045000.000 .. 1310000.000;\n"
        "  TOPIC T = CLASS A = G : D; END A; END T;"
    )
    found = []
    for text in (source, to_24(source).text):
        builder = build_from_text(text, meta_attributes=meta_attribute_comments(text))
        cls = next(
            c for c in builder.symbol_table.all_registered() if c._qualified_class.endswith(".Class") and c.Name == "A"
        )
        coord_type = resolve_attribute(attributes_of(cls)["G"]).type_instance
        found.append(resolve_crs(coord_type, symbol_table=builder.symbol_table, repository=None))
    assert [(f.epsg, f.provenance) for f in found] == [(2056, "annotation"), (2056, "refsys")]


def test_a_domain_that_already_has_a_refsys_is_left_alone():
    source = _model(
        '  DOMAIN\n    !!@CRS=EPSG:2056\n    D = COORD 1 .. 2, 3 .. 4 REFSYS "EPSG:2056";\n  TOPIC T = END T;'
    )
    assert to_24(source).text.count("REFSYS") == 1


@pytest.mark.parametrize(
    "domain",
    ["D = NUMERIC 1 .. 9", "D = COORD 1 .. 2"],
    ids=["not a coordinate", "one axis"],
)
def test_a_crs_comment_not_above_a_two_axis_coord_domain_is_noted(domain):
    result = to_24(_model(f"  DOMAIN\n    !!@CRS=EPSG:2056\n    {domain};\n  TOPIC T = END T;"))
    assert "REFSYS" not in result.text
    assert [n.rule for n in result.notes] == ["ILI-CONVERT-CRS-NOT-PLACED"]
    assert result.ok


def test_line_attributes_become_a_comment_the_reverse_conversion_can_read():
    result = to_24(SOURCE.read_text())
    assert "LINE ATTRIBUTES EdgeAttrs;" not in result.text
    assert LINE_ATTRIBUTES_COMMENT_RE.findall(result.text) == ["LINE ATTRIBUTES EdgeAttrs"]
    assert [(n.rule, n.line) for n in result.notes] == [("ILI-CONVERT-LINE-ATTRIBUTES", 20)]


def test_line_attributes_are_carried_in_2_4_by_a_structure_of_edges_and_a_list_of_it():
    source = (FIXTURES / "line_attributes" / "L.ili").read_text()
    result = to_24(source)
    assert "STRUCTURE LandCover_Geometry_SurfaceEdge =" in result.text
    assert "LineAttrs: LAttrs;" in result.text
    assert "Geometry: POLYLINE WITH (STRAIGHTS) VERTEX Point2D WITHOUT OVERLAPS > 0.100;" in result.text
    assert "Geometry_Lines: LIST OF LandCover_Geometry_SurfaceEdge;" in result.text
    assert to_23(result.text).text == source


def test_a_name_that_is_a_reserved_word_in_2_4_blocks_the_conversion():
    result = to_24(_model("  TOPIC T = CLASS C = CONTEXT: TEXT*10; END C; END T;"))
    assert not result.ok
    assert [n.rule for n in result.notes] == ["ILI-CONVERT-RESERVED-NAME"]


@pytest.mark.parametrize(("abstract", "noted"), [("", True), (" (ABSTRACT)", False)])
def test_anyoid_on_a_concrete_topic_is_noted(abstract, noted):
    result = to_24(_model(f"  TOPIC T{abstract} = OID AS INTERLIS.ANYOID; END T;"))
    assert [n.rule for n in result.notes] == (["ILI-CONVERT-ANYOID-CONCRETE"] if noted else [])
    assert result.ok


def test_the_command_writes_each_file_and_stops_at_a_blocking_note(tmp_path, capsys):
    good, bad = tmp_path / "Good.ili", tmp_path / "Bad.ili"
    good.write_text(_model("  TOPIC T = END T;"))
    bad.write_text(_model("  TOPIC T = CLASS C = GENERIC: TEXT*10; END C; END T;"))
    out = tmp_path / "out"
    assert main(["convert-ili", "--to", "2.4", str(good), str(bad), "-o", str(out)]) != 0
    assert [p.name for p in out.iterdir()] == ["Good.ili"]
    assert "[ILI-CONVERT-RESERVED-NAME]" in capsys.readouterr().err
    assert main(["convert-ili", "--to", "2.4", str(good), "-q"]) == 0
    assert capsys.readouterr().out.startswith("INTERLIS 2.4;")


def test_the_command_keeps_the_encoding_of_the_file(tmp_path):
    source = tmp_path / "Latin.ili"
    source.write_bytes(_model("  !! Straße\n  TOPIC T = END T;").encode("iso-8859-1"))
    target = tmp_path / "Latin24.ili"
    assert main(["convert-ili", "--to", "2.4", str(source), "-o", str(target), "-q"]) == 0
    assert target.read_bytes() == source.read_bytes().replace(b"2.3", b"2.4", 1)


def test_a_model_comes_back_from_2_4_as_it_was():
    source = SOURCE.read_text()
    back = to_23(to_24(source).text)
    assert (back.text, back.notes) == (source, [])


def test_a_refsys_without_a_comment_becomes_the_comment_above_its_domain():
    source = _model('  DOMAIN\n    D = COORD 1 .. 2, 3 .. 4 REFSYS "EPSG:2056";\n  TOPIC T = END T;', "2.4")
    assert "    !!@CRS=EPSG:2056\n    D = COORD 1 .. 2, 3 .. 4;" in to_23(source).text


def test_a_refsys_that_contradicts_the_comment_blocks_the_conversion_back():
    source = _model(
        '  DOMAIN\n    !!@CRS=EPSG:21781\n    D = COORD 1 .. 2, 3 .. 4 REFSYS "EPSG:2056";\n  TOPIC T = END T;', "2.4"
    )
    assert [n.rule for n in to_23(source).notes] == ["ILI-CONVERT-CRS-CONFLICT"]


@pytest.mark.parametrize("word", ["GENERIC", "CONTEXT"])
def test_a_generic_domain_construct_blocks_the_conversion_back(word):
    result = to_23(_model(f"  TOPIC T = CLASS C = A: {word}; END C; END T;", "2.4"))
    assert [n.rule for n in result.notes] == ["ILI-CONVERT-GENERIC"]
    assert not result.ok


def test_another_2_4_word_blocks_the_conversion_back():
    result = to_23(_model("  TOPIC T = CLASS C = A: DATE; END C; END T;", "2.4"))
    assert [n.rule for n in result.notes] == ["ILI-CONVERT-24-ONLY"]
    assert not result.ok


def _compiles(path: Path, model_dir: Path) -> bool:
    run = subprocess.run(
        ["java", "-jar", str(ILI2C), "--modeldir", f"{model_dir};{STANDARD}", str(path)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    return run.returncode == 0 and "compiler run done" in run.stdout + run.stderr


def _convert_all(source_dir: Path, target: Path) -> dict[str, Path]:
    """Convert the 2.3 models of `source_dir` and of ili2c's standard models into `target`; copy the others."""
    target.mkdir()
    for path in [*source_dir.iterdir(), *STANDARD.glob("*.ili")]:
        if path.is_file() and not (target / path.name).exists():
            text = read_ili_text(path) if path.suffix == ".ili" else None
            if text is not None and ili_version(text) == "2.3":
                (target / path.name).write_text(to_24(text).text, encoding="utf-8")
            elif path.parent == source_dir:
                shutil.copy(path, target / path.name)
    return {p.name: target / p.name for p in source_dir.glob("*.ili") if ili_version(read_ili_text(p)) == "2.3"}


@needs_ili2c
def test_ili2c_accepts_the_converted_model_and_the_model_converted_back(tmp_path):
    converted = _convert_all(SOURCE.parent, tmp_path / "out")
    assert _compiles(converted[SOURCE.name], tmp_path / "out")
    back = tmp_path / "back"
    back.mkdir()
    (back / SOURCE.name).write_text(to_23(converted[SOURCE.name].read_text()).text)
    assert _compiles(back / SOURCE.name, back)


_FIXTURE_MODELS = sorted(
    (p for p in FIXTURES.rglob("*.ili") if ili_version(read_ili_text(p)) == "2.3"), key=lambda p: p.as_posix()
)


@pytest.mark.parametrize("path", _FIXTURE_MODELS, ids=lambda p: p.relative_to(FIXTURES).as_posix())
def test_every_fixture_model_converted_to_2_4_and_back_is_unchanged(path):
    source = read_ili_text(path)
    forward = to_24(source)
    if forward.ok:
        back = to_23(forward.text)
        assert (back.text, back.ok) == (source, True)


_CORPUS = sorted(
    {p.parent for p in FIXTURES.rglob("*.ili") if ili_version(read_ili_text(p)) == "2.3"},
    key=lambda p: p.as_posix(),
)


@needs_ili2c
@pytest.mark.parametrize("directory", _CORPUS, ids=lambda p: p.relative_to(FIXTURES).as_posix())
def test_ili2c_still_compiles_every_fixture_model_it_compiled_in_2_3(directory, tmp_path):
    converted = _convert_all(directory, tmp_path / "out")
    for name, path in converted.items():
        if _compiles(directory / name, directory):
            assert _compiles(path, tmp_path / "out"), name


def test_multi_attribute_types_become_chbase_style_structures_in_2_3_and_come_back():
    source = (FIXTURES / "xtf_encoding" / "multi" / "Mu24.ili").read_text()
    result = to_23(source)
    assert result.ok
    assert {n.rule for n in result.notes} == {"ILI-CONVERT-MULTI-GEOMETRY"}
    assert "Surfaces: BAG {1..*} OF Site_Zones_SurfaceStructure;" in result.text
    assert "Zones: MANDATORY Site_Zones_MultiSurface /* 2.4: MULTISURFACE WITH" in result.text
    assert "Points: BAG {1..*} OF Site_Posts_PointStructure;" in result.text
    assert to_24(result.text).text == source


def test_a_multi_domain_becomes_a_structure_of_the_same_name_and_comes_back():
    source = _model(
        "  DOMAIN\n    Pts = MULTICOORD 0.000 .. 1.000 [INTERLIS.m], 0.000 .. 1.000 [INTERLIS.m];\n"
        "  TOPIC T = CLASS C = A: Pts; END C; END T;",
        "2.4",
    )
    result = to_23(source)
    assert result.ok
    assert "Points: BAG {1..*} OF Pts_PointStructure;" in result.text and "STRUCTURE Pts =" in result.text
    assert "CLASS C = A: Pts; END C;" in result.text
    assert to_24(result.text).text == source


def test_a_generic_multi_domain_used_by_an_attribute_blocks():
    result = to_23(
        _model(
            "  DOMAIN\n    Pts (GENERIC) = MULTICOORD NUMERIC, NUMERIC;\n  TOPIC T = CLASS C = A: Pts; END C; END T;",
            "2.4",
        )
    )
    assert not result.ok and {n.rule for n in result.notes} >= {"ILI-CONVERT-GENERIC"}


def test_generic_domains_become_abstract_and_come_back():
    source = _model(
        "  DOMAIN\n    Coord2 (GENERIC) = COORD NUMERIC, NUMERIC;\n"
        "    Surface = SURFACE WITH (STRAIGHTS) VERTEX Coord2 WITHOUT OVERLAPS > 0.001;",
        "2.4",
    )
    result = to_23(source)
    assert result.ok
    assert "Coord2 (ABSTRACT" in result.text and "Surface (ABSTRACT" in result.text
    assert "WITHOUT OVERLAPS > 0.001;" in result.text
    assert to_24(result.text).text == source


def test_a_crs_comment_without_refsys_survives_the_round_trip():
    source = _model("  DOMAIN\n    !!@CRS=EPSG:2056\n    D = COORD 1 .. 2, 3 .. 4;\n  TOPIC T = END T;", "2.4")
    back = to_24(to_23(source).text)
    assert back.text == source


_GENERIC_MODELS = {
    "G": 'INTERLIS 2.4;\nMODEL G (en) AT "http://x" VERSION "1" =\n  DOMAIN\n'
    "    Coord2 (GENERIC) = COORD NUMERIC, NUMERIC;\n"
    "    Line = POLYLINE WITH (STRAIGHTS) VERTEX Coord2;\nEND G.\n",
    "CH95": 'INTERLIS 2.4;\nMODEL CH95 (en) AT "http://x" VERSION "1" =\n  IMPORTS G;\n  DOMAIN\n'
    "    Coord2 EXTENDS G.Coord2 = COORD 2460000.000 .. 2870000.000 [INTERLIS.m], "
    "1045000.000 .. 1310000.000 [INTERLIS.m], ROTATION 2 -> 1;\n"
    "    Line EXTENDS G.Line = POLYLINE WITH (STRAIGHTS) VERTEX Coord2;\nEND CH95.\n",
    "CH03": 'INTERLIS 2.4;\nMODEL CH03 (en) AT "http://x" VERSION "1" =\n  IMPORTS G;\n  DOMAIN\n'
    "    Coord2 EXTENDS G.Coord2 = COORD 460000.000 .. 870000.000 [INTERLIS.m], "
    "45000.000 .. 310000.000 [INTERLIS.m], ROTATION 2 -> 1;\n"
    "    Line EXTENDS G.Line = POLYLINE WITH (STRAIGHTS) VERTEX Coord2;\nEND CH03.\n",
}
_BINDINGS = {"G": ["CH95", "CH03"]}
_USER_MODEL = _model(
    "  IMPORTS G;\n  TOPIC T =\n    CLASS C =\n      Name: TEXT*10;\n"
    "      Geom: MANDATORY G.Line;\n    END C;\n  END T;",
    "2.4",
)


def test_a_class_with_a_bound_generic_domain_gets_one_extension_per_concrete_model():
    result = to_23(_USER_MODEL, _BINDINGS)
    assert result.ok
    assert "CLASS C (ABSTRACT /* 2.4 added */) =" in result.text
    assert "Geom (ABSTRACT /* 2.4 added */): MANDATORY G.Line;" in result.text
    assert "CLASS C_CH95 EXTENDS C =" in result.text and "Geom (EXTENDED): MANDATORY CH95.Line;" in result.text
    assert "IMPORTS CH03; /* 2.4 generated import */" in result.text
    assert to_24(result.text).text == _USER_MODEL


def test_without_a_binding_the_class_is_left_as_it_is():
    assert to_23(_USER_MODEL).text.count("CLASS") == 1


def test_a_structure_gets_its_extensions_too():
    source = _USER_MODEL.replace("CLASS C =", "STRUCTURE C =")
    result = to_23(source, _BINDINGS)
    assert result.ok and "STRUCTURE C_CH95 EXTENDS C =" in result.text
    assert to_24(result.text).text == source


def test_a_final_class_becomes_abstract_and_final_comes_back():
    for props in ("(FINAL)", "(ABSTRACT, FINAL)", "(FINAL, ABSTRACT)"):
        source = _USER_MODEL.replace("CLASS C =", f"CLASS C {props} =")
        result = to_23(source, _BINDINGS)
        assert result.ok and "FINAL" not in re.sub(r"/\*.*?\*/", "", result.text)
        assert to_24(result.text).text == source, props


def test_a_class_extending_a_bound_class_gets_its_own_extensions():
    source = _USER_MODEL.replace("    END C;", "    END C;\n    CLASS D EXTENDS C =\n      X: TEXT*5;\n    END D;")
    result = to_23(source, _BINDINGS)
    assert result.ok
    assert "CLASS D_CH95 EXTENDS D =" in result.text and "Geom (EXTENDED): MANDATORY CH95.Line;" in result.text
    assert to_24(result.text).text == source


_CONTEXT = "  CONTEXT default =\n    G.Coord2 = CH95.Coord2 OR CH03.Coord2;\n"


def test_a_context_gives_the_bindings_and_comes_back():
    source = _USER_MODEL.replace("  TOPIC T =", _CONTEXT + "  TOPIC T =")
    result = to_23(source)
    assert result.ok and "CLASS C_CH03 EXTENDS C =" in result.text and "CONTEXT" in result.text
    assert to_24(result.text).text == source


def test_deferred_generics_without_a_known_concrete_model_leave_the_topic_abstract():
    source = _USER_MODEL.replace("  TOPIC T =\n", "  TOPIC T =\n    DEFERRED GENERICS G.Coord2;\n")
    bare = to_23(source)
    assert bare.ok and "TOPIC T (ABSTRACT /* 2.4 added */) =" in bare.text and "C_CH95" not in bare.text
    assert to_24(bare.text).text == source
    bound = to_23(source, _BINDINGS)
    assert bound.ok and "TOPIC T =" in bound.text and to_24(bound.text).text == source


def test_the_bindings_are_found_in_the_models_of_a_repository():
    from interlis.convert.ili_version import discover_bindings

    found = discover_bindings([*_GENERIC_MODELS.values(), _USER_MODEL])
    assert found == {"G": ["CH95", "CH03"]}
    context = discover_bindings(
        [*_GENERIC_MODELS.values(), _USER_MODEL.replace("  TOPIC T =", _CONTEXT + "  TOPIC T =")]
    )
    assert context == {"G": ["CH95", "CH03"]}


@needs_ili2c
def test_ili2c_compiles_the_converted_bound_models(tmp_path):
    for name, text in {**_GENERIC_MODELS, "M": _USER_MODEL}.items():
        converted = to_23(text, _BINDINGS)
        assert converted.ok, (name, converted.notes)
        (tmp_path / f"{name}.ili").write_text(converted.text)
    run = subprocess.run(
        ["java", "-jar", str(ILI2C), "--modeldir", f"{tmp_path};{STANDARD}", str(tmp_path / "M.ili")],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr


def _bound_names(tmp_path, user=_USER_MODEL):
    from interlis.builder.repository import ModelRepository
    from interlis.cli import open_builder
    from interlis.convert.xtf_encoding import ModelNames

    for name, text in {**_GENERIC_MODELS, "M": user}.items():
        (tmp_path / f"{name}.ili").write_text(text)
    repository = ModelRepository([tmp_path])
    open_builder(repository)
    return ModelNames(repository=repository, bindings=_BINDINGS)


def _bound_transfer(domains):
    from interlis.xtf.parse import RawNode, XtfBasket, XtfModelRef, XtfObject, XtfTransfer

    obj = XtfObject("1", "M.T.C", {"Name": [RawNode("Name", "a", {})]})
    basket = XtfBasket("b1", "M.T", None, None, [obj], domains=domains)
    return XtfTransfer(None, "2.4", [XtfModelRef("M", "1", None)], [basket])


def test_an_object_goes_to_the_extension_its_basket_selects_and_comes_back(tmp_path):
    from interlis.convert.xtf_writer import render_xtf
    from interlis.xtf.parse import parse_xtf

    names = _bound_names(tmp_path)
    transfer = _bound_transfer({"G.Coord2": "CH95.Coord2"})
    text_23 = render_xtf(transfer, encoding="2.3", names=names)
    assert "<M.T.C_CH95 TID=" in text_23
    path = tmp_path / "d23.xtf"
    path.write_text(text_23)
    text_24 = render_xtf(parse_xtf(path), encoding="2.4", names=names)
    assert 'ili:domains="G.Coord2=CH95.Coord2"' in text_24 and "C_CH95" not in text_24


def test_a_basket_that_selects_no_concrete_model_cannot_go_to_2_3(tmp_path):
    from interlis.convert.xtf_encoding import NotRepresentable
    from interlis.convert.xtf_writer import render_xtf

    with pytest.raises(NotRepresentable, match="ili:domains"):
        render_xtf(_bound_transfer({}), encoding="2.3", names=_bound_names(tmp_path))


def test_the_cli_binds_a_generic_model(tmp_path, capsys):
    source = tmp_path / "M.ili"
    source.write_text(_USER_MODEL)
    assert main(["convert-ili", "--to", "2.3", "--bind", "G=CH95,CH03", "-q", str(source)]) == 0
    assert "CLASS C_CH95 EXTENDS C =" in capsys.readouterr().out
    assert main(["convert-ili", "--to", "2.3", "--bind", "G", "-q", str(source)]) != 0


@needs_ili2c
def test_ili2c_compiles_inheritance_final_structure_and_context(tmp_path):
    user = _model(
        _CONTEXT + "  TOPIC T =\n    DEFERRED GENERICS G.Coord2;\n"
        "    STRUCTURE S (FINAL) =\n      Geom: G.Line;\n    END S;\n"
        "    CLASS C (FINAL) =\n      Geom: MANDATORY G.Line;\n      Part: S;\n    END C;\n"
        "    CLASS D EXTENDS C =\n      X: TEXT*5;\n    END D;\n  END T;",
        "2.4",
    ).replace('MODEL M (en) AT "http://x" VERSION "1" =\n', 'MODEL M (en) AT "http://x" VERSION "1" =\n  IMPORTS G;\n')
    for name, text in {**_GENERIC_MODELS, "M": user}.items():
        converted = to_23(text)
        assert converted.ok, (name, [n.message for n in converted.notes])
        (tmp_path / f"{name}.ili").write_text(converted.text)
    run = subprocess.run(
        ["java", "-jar", str(ILI2C), "--modeldir", f"{tmp_path};{STANDARD}", str(tmp_path / "M.ili")],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr


_STRUCTURED = _model(
    "  IMPORTS G;\n  TOPIC T =\n    STRUCTURE S =\n      Geom: G.Line;\n    END S;\n"
    "    CLASS C =\n      Part: S;\n    END C;\n    CLASS D EXTENDS C =\n      N: TEXT*5;\n    END D;\n  END T;",
    "2.4",
)
_XTF_24 = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<ili:transfer xmlns:ili="http://www.interlis.ch/xtf/2.4/INTERLIS" '
    'xmlns:M="http://www.interlis.ch/xtf/2.4/M" xmlns:geom="http://www.interlis.ch/geometry/1.0">'
    "<ili:headersection><ili:models><ili:model>M</ili:model></ili:models><ili:sender>x</ili:sender>"
    '</ili:headersection><ili:datasection><M:T ili:bid="b1" ili:domains="G.Coord2=CH03.Coord2">'
    '<M:D ili:tid="1"><M:Part><M:S/></M:Part><M:N>x</M:N></M:D></M:T></ili:datasection></ili:transfer>'
)


def test_structure_values_and_inherited_classes_follow_the_basket_choice(tmp_path):
    from interlis.convert.xtf_writer import render_xtf
    from interlis.xtf.parse import parse_xtf

    names = _bound_names(tmp_path, _STRUCTURED)
    source = tmp_path / "d24.xtf"
    source.write_text(_XTF_24)
    text_23 = render_xtf(parse_xtf(source), encoding="2.3", names=names)
    assert "<M.T.D TID" in text_23 and "<M.T.S_CH03" in text_23
    back = tmp_path / "d23.xtf"
    back.write_text(text_23)
    text_24 = render_xtf(parse_xtf(back), encoding="2.4", names=names)
    assert 'ili:domains="G.Coord2=CH03.Coord2"' in text_24 and "<M:S" in text_24 and "CH03>" not in text_24


def test_the_cli_finds_the_concrete_models_in_the_repository(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    for name in ("G", "CH95", "CH03"):
        (repo / f"{name}.ili").write_text(_GENERIC_MODELS[name])
    source = tmp_path / "M.ili"
    source.write_text(_USER_MODEL)
    assert main(["convert-ili", "--to", "2.3", "--repo", str(repo), "-q", str(source)]) == 0
    out = capsys.readouterr().out
    assert "CLASS C_CH95 EXTENDS C =" in out and "CLASS C_CH03 EXTENDS C =" in out
    assert main(["convert-ili", "--to", "2.3", "-q", str(source)]) == 0
    assert "C_CH95" not in capsys.readouterr().out


def test_a_class_extending_a_rewritten_class_of_another_file_gets_extensions():
    base = _model("  IMPORTS G;\n  TOPIC T =\n    CLASS C =\n      Geom: G.Line;\n    END C;\n  END T;", "2.4")
    child = (
        'INTERLIS 2.4;\nMODEL N (en) AT "http://x" VERSION "1" =\n  IMPORTS M;\n  TOPIC U EXTENDS M.T =\n'
        "    CLASS D EXTENDS M.T.C =\n      X: TEXT*5;\n    END D;\n  END U;\nEND N.\n"
    )
    result = to_23(child, _BINDINGS, [base])
    assert result.ok and "CLASS D_CH95 EXTENDS D =" in result.text and "Geom (EXTENDED): CH95.Line;" in result.text
    assert to_24(result.text).text == child
    assert "D_CH95" not in to_23(child, _BINDINGS).text


def test_one_concrete_model_needs_no_choice_in_the_basket(tmp_path):
    from interlis.convert.xtf_writer import render_xtf
    from interlis.xtf.parse import parse_xtf

    names = _bound_names(tmp_path)
    names.bindings = {"G": ["CH95"]}
    source = tmp_path / "d24.xtf"
    source.write_text(
        _XTF_24.replace(' ili:domains="G.Coord2=CH03.Coord2"', "").replace("<M:S/>", "").replace("M:D", "M:C")
    )
    assert "<M.T.C_CH95 " in render_xtf(parse_xtf(source), encoding="2.3", names=names)


@needs_ili2c
def test_ili2c_compiles_a_topic_left_abstract_without_known_concrete_models(tmp_path):
    user = _USER_MODEL.replace("  TOPIC T =\n", "  TOPIC T =\n    DEFERRED GENERICS G.Coord2;\n")
    for name, text in {"G": _GENERIC_MODELS["G"], "M": user}.items():
        converted = to_23(text)
        assert converted.ok, (name, [n.message for n in converted.notes])
        (tmp_path / f"{name}.ili").write_text(converted.text)
    run = subprocess.run(
        ["java", "-jar", str(ILI2C), "--modeldir", f"{tmp_path};{STANDARD}", str(tmp_path / "M.ili")],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr
