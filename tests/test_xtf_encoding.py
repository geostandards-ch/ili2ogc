"""XTF 2.3 <-> XTF 2.4: `render_xtf(encoding=...)` and the `convert-xtf` command."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from interlis.builder.repository import ModelRepository
from interlis.cli import main, open_builder
from interlis.cli_style import ExitCode
from interlis.convert.ili_version import to_23, to_24
from interlis.convert.xtf_encoding import GEOMETRY_NS, ModelNames, NotRepresentable, recode_attribute
from interlis.convert.xtf_writer import render_xtf
from interlis.xtf.parse import RawNode, parse_xtf

FIXTURE = Path(__file__).parent / "fixtures" / "xtf_encoding"
ILI2C = Path("/ili2c/ili2c.jar")
STANDARD = Path("/ili2c/standard")
ILIVALIDATOR = Path(os.environ.get("ILIVALIDATOR_JAR", "/tmp/claude-1000/iv115/ilivalidator-1.15.1.jar"))
needs_ili2c = pytest.mark.skipif(not (ILI2C.exists() and shutil.which("java")), reason="ili2c or java not available")
needs_ilivalidator = pytest.mark.skipif(
    not (ILIVALIDATOR.exists() and shutil.which("java")), reason="ilivalidator or java not available"
)


@pytest.fixture(scope="module")
def names() -> ModelNames:
    repository = ModelRepository([FIXTURE])
    open_builder(repository)
    return ModelNames(repository=repository)


@pytest.fixture(scope="module")
def transfer23():
    return parse_xtf(FIXTURE / "enc23.xtf")


@pytest.fixture(scope="module")
def text24(transfer23, names) -> str:
    return render_xtf(transfer23, encoding="2.4", names=names)


def test_xtf_24_names_a_class_two_topics_share_after_its_topic(text24):
    assert "<Enc:Parcels.Parcel ili:tid=" in text24 and "<Enc:Buildings.Parcel ili:tid=" in text24
    assert '<Enc:Owner ili:tid="o1">' in text24 and "<Enc:Parcels ili:bid=" in text24


def test_xtf_24_geometry_follows_the_geometry_schema(text24):
    assert text24.count("<geom:exterior>") == 1 and text24.count("<geom:interior>") == 1
    # the outer boundary was two polylines in 2.3, it is one in 2.4
    exterior = text24[text24.index("<geom:exterior>") : text24.index("</geom:exterior>")]
    assert exterior.count("<geom:polyline>") == 1 and "<geom:arc>" in exterior and "<geom:r>50.000</geom:r>" in exterior


def test_xtf_24_references_use_ili_ref(text24):
    assert '<Enc:By ili:ref="o1"/>' in text24
    assert '<Enc:Left ili:ref="p1"/>' in text24


def _features(tmp_path: Path, xtf: Path, model: Path) -> list[dict]:
    out = tmp_path / (xtf.stem + ".json")
    assert main(["convert-jsonfg", str(xtf), "--model", str(model), "--crs", "EPSG:2056", "-o", str(out)]) == 0
    return json.loads(out.read_text())["features"]


def test_the_converted_transfer_gives_the_same_features(tmp_path, text24, names):
    converted = tmp_path / "enc24.xtf"
    converted.write_text(text24)
    model = FIXTURE / "Enc.ili"
    assert _features(tmp_path, converted, model) == _features(tmp_path, FIXTURE / "enc23.xtf", model)


def test_a_transfer_comes_back_from_2_4_as_it_was(tmp_path, text24, transfer23, names):
    converted = tmp_path / "enc24.xtf"
    converted.write_text(text24)
    back = render_xtf(parse_xtf(converted), encoding="2.3", names=names)
    again = tmp_path / "back23.xtf"
    again.write_text(back)
    before, after = transfer23, parse_xtf(again)
    assert [(o.tid, o.qualified_class) for b in after.baskets for o in b.objects] == [
        (o.tid, o.qualified_class) for b in before.baskets for o in b.objects
    ]
    assert _features(tmp_path, again, FIXTURE / "Enc.ili") == _features(
        tmp_path, FIXTURE / "enc23.xtf", FIXTURE / "Enc.ili"
    )


def test_xtf_24_needs_the_models(transfer23):
    with pytest.raises(NotRepresentable, match="models"):
        render_xtf(transfer23, encoding="2.4")


def _line_attribute_node() -> RawNode:
    polyline = RawNode("POLYLINE", None, {}, [RawNode("LINEATTR", None, {}, [])])
    return RawNode("Outline", None, {}, [RawNode("SURFACE", None, {}, [RawNode("BOUNDARY", None, {}, [polyline])])])


def test_the_line_attributes_of_2_3_are_refused_in_2_4_not_dropped(transfer23, names):
    transfer23.baskets[0].objects[0].attributes["Outline"] = [_line_attribute_node()]
    try:
        with pytest.raises(NotRepresentable, match="LINEATTR"):
            render_xtf(transfer23, encoding="2.4", names=names)
    finally:
        transfer23.baskets[0].objects[0].attributes["Outline"] = (
            parse_xtf(FIXTURE / "enc23.xtf").baskets[0].objects[0].attributes["Outline"]
        )


def test_a_2_4_only_geometry_is_refused_in_2_3(names):
    transfer = parse_xtf(FIXTURE / "enc23.xtf")
    multi = RawNode("multicoord", None, {}, [], ns=GEOMETRY_NS)
    transfer.baskets[1].objects[0].attributes["Footprint"] = [
        RawNode("Footprint", None, {}, [multi], ns="http://www.interlis.ch/xtf/2.4/Enc")
    ]
    with pytest.raises(NotRepresentable, match="multicoord"):
        render_xtf(transfer, encoding="2.3", names=names)


def test_a_class_element_with_its_topic_is_read_back_whole(tmp_path, text24):
    path = tmp_path / "enc24.xtf"
    path.write_text(text24)
    assert {o.qualified_class for b in parse_xtf(path).baskets for o in b.objects} == {
        "Enc.Parcels.Parcel",
        "Enc.Parcels.Owner",
        "Enc.Parcels.Neighbour",
        "Enc.Buildings.Parcel",
    }


def test_the_command_re_encodes_a_transfer(tmp_path, capsys):
    out = tmp_path / "enc24.xtf"
    assert main(["convert-xtf", str(FIXTURE / "enc23.xtf"), "--to", "2.4", "--repo", str(FIXTURE), "-o", str(out)]) == 0
    assert out.read_text().startswith('<?xml version="1.0" encoding="UTF-8"?>\n<ili:transfer')
    assert main(["convert-xtf", str(FIXTURE / "enc23.xtf"), "--to", "2.4"]) == ExitCode.INVALID
    assert "models are needed" in capsys.readouterr().err


@needs_ili2c
def test_the_element_names_are_the_ones_of_the_xml_schema_ili2c_derives(tmp_path, names):
    model = tmp_path / "m"
    model.mkdir()
    (model / "Enc.ili").write_text(to_24((FIXTURE / "Enc.ili").read_text()).text)
    out = tmp_path / "xsd"
    out.mkdir()
    run = subprocess.run(
        [
            "java",
            "-jar",
            str(ILI2C),
            "--modeldir",
            f"{model};{STANDARD}",
            "-oXSD",
            "--out",
            str(out),
            str(model / "Enc.ili"),
        ],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    declared = set(re.findall(r'<xsd:element name="([^"]+)" type="[^"]+Type"', (out / "Enc.xsd").read_text()))
    ours = {
        names.local_name(f"Enc.{q}")
        for q in ("Parcels.Parcel", "Parcels.Owner", "Parcels.Neighbour", "Buildings.Parcel", "Note")
    }
    ours |= {"Parcels", "Buildings"}
    assert ours <= declared


def _validate(xtf: Path, model_dir: Path, tmp_path: Path) -> tuple[int, str]:
    log = tmp_path / "iv.log"
    run = subprocess.run(
        [
            "java",
            f"-Djava.io.tmpdir={tmp_path}",
            "-jar",
            str(ILIVALIDATOR),
            "--modeldir",
            str(model_dir),
            "--log",
            str(log),
            str(xtf),
        ],
        capture_output=True,
        text=True,
    )
    return run.returncode, "\n".join(line for line in log.read_text().splitlines() if not line.startswith("Info"))


@needs_ilivalidator
def test_ilivalidator_accepts_the_transfer_in_both_encodings(tmp_path, text24):
    models23, models24 = tmp_path / "m23", tmp_path / "m24"
    models23.mkdir()
    models24.mkdir()
    shutil.copy(FIXTURE / "Enc.ili", models23)
    (models24 / "Enc.ili").write_text(to_24((FIXTURE / "Enc.ili").read_text()).text)
    converted = tmp_path / "enc24.xtf"
    converted.write_text(text24)
    assert _validate(FIXTURE / "enc23.xtf", models23, tmp_path) == (0, "")
    assert _validate(converted, models24, tmp_path) == (0, "")


def _class_of_first_feature(tmp_path: Path, xtf: Path, repo: Path, model: str) -> str:
    out = tmp_path / "out.json"
    assert main(["convert-jsonfg", str(xtf), "--model", str(model), "--repo", str(repo), "-o", str(out)]) == 0
    return json.loads(out.read_text())["features"][0]["x-interlis"]["class"]


def test_a_basket_of_an_extending_topic_holds_the_classes_it_inherits(tmp_path):
    assert _class_of_first_feature(tmp_path, FIXTURE / "ext24.xtf", FIXTURE, FIXTURE / "Ext.ili") == "Ext.Base.Item"


def test_a_basket_of_a_topic_extending_another_model_holds_its_classes_too(tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    (models / "Base.ili").write_text(
        'INTERLIS 2.4;\nMODEL Base (en) AT "http://x" VERSION "1" =\n  TOPIC T1 =\n    CLASS U =\n      N: TEXT*5;\n'
        "    END U;\n  END T1;\nEND Base.\n"
    )
    (models / "Over.ili").write_text(
        'INTERLIS 2.4;\nMODEL Over (en) AT "http://x" VERSION "1" =\n  IMPORTS Base;\n  TOPIC T3 EXTENDS Base.T1 =\n'
        "  END T3;\nEND Over.\n"
    )
    xtf = tmp_path / "t.xtf"
    xtf.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ili:transfer xmlns:ili="http://www.interlis.ch/xtf/2.4/INTERLIS" xmlns:Over="http://www.interlis.ch/xtf/2.4/Over"'
        ' xmlns:Base="http://www.interlis.ch/xtf/2.4/Base">\n'
        "<ili:headersection><ili:models><ili:model>Over</ili:model></ili:models>"
        "<ili:sender>t</ili:sender></ili:headersection>\n"
        '<ili:datasection><Over:T3 ili:bid="b"><Base:U ili:tid="u1"><Base:N>x</Base:N></Base:U></Over:T3>'
        "</ili:datasection>\n"
        "</ili:transfer>\n"
    )
    assert _class_of_first_feature(tmp_path, xtf, models, models / "Over.ili") == "Base.T1.U"


def test_an_oid_attribute_is_a_value_in_2_4_and_an_xml_attribute_in_2_3(tmp_path, text24, names):
    assert "<Enc:Code>CH12345678901234</Enc:Code>" in text24
    converted = tmp_path / "enc24.xtf"
    converted.write_text(text24)
    assert '<Code OID="CH12345678901234" />' in render_xtf(parse_xtf(converted), encoding="2.3", names=names)


CLIP = FIXTURE / "clip23.xtf"


@pytest.fixture(scope="module")
def clip_names() -> ModelNames:
    repository = ModelRepository([FIXTURE])
    open_builder(repository)
    return ModelNames(repository=repository)


def test_clipped_pieces_are_the_parts_of_a_multi_geometry_in_2_4(clip_names):
    text = render_xtf(parse_xtf(CLIP), encoding="2.4", names=clip_names)
    assert text.count("<geom:multipolyline>") == 1 and text.count("<geom:polyline>") == 5  # two lines, three rings
    assert text.count("<geom:multisurface>") == 1 and text.count("<geom:surface>") == 2
    assert text.count("<geom:interior>") == 1 and "CLIPPED" not in text
    assert 'ili:consistency="INCOMPLETE"' in text


def test_a_2_4_extract_comes_back_as_clipped_pieces(tmp_path, clip_names):
    back = tmp_path / "clip24.xtf"
    back.write_text(render_xtf(parse_xtf(CLIP), encoding="2.4", names=clip_names))
    text23 = render_xtf(parse_xtf(back), encoding="2.3", names=clip_names)
    assert text23.count("<CLIPPED>") == 4
    assert 'CONSISTENCY="INCOMPLETE"' in text23
    again = render_xtf(parse_xtf(CLIP), encoding="2.3", names=clip_names)
    assert _geometry_of(text23) == _geometry_of(again)


def _geometry_of(text: str) -> str:
    return re.sub(r"\s+", "", text[text.index("<Way>") : text.index("</Zone>")])


def test_a_multi_geometry_of_a_multi_attribute_has_no_2_3_form(tmp_path):
    (tmp_path / "Mu.ili").write_text(
        "INTERLIS 2.4;\nMODEL Mu (en) AT 'http://example.org' VERSION '1' =\n"
        "  DOMAIN LV95 = COORD 2460000.000 .. 2870000.000 [INTERLIS.m], 1045000.000 .. 1310000.000 [INTERLIS.m],"
        " ROTATION 2 -> 1;\n"
        "  TOPIC T = CLASS C = Way: MULTIPOLYLINE WITH (STRAIGHTS) VERTEX LV95; END C; END T;\nEND Mu.\n".replace(
            "'", '"'
        )
    )
    repository = ModelRepository([tmp_path])
    open_builder(repository)
    names = ModelNames(repository=repository)
    assert names.is_multi_geometry("Mu.T.C", "Way")
    node = RawNode("Way", None, {}, [RawNode("multipolyline", None, {}, [], ns=GEOMETRY_NS)], ns=names.namespace("Mu"))
    with pytest.raises(NotRepresentable, match="MULTI"):
        recode_attribute(node, "2.3", names, "Mu.T.C")


LINES = Path(__file__).parent / "fixtures" / "line_attributes"


@pytest.fixture(scope="module")
def models_lines(tmp_path_factory) -> tuple[Path, Path]:
    """The 2.3 and the converted 2.4 model of the line attribute fixture, each in its own directory."""
    base = tmp_path_factory.mktemp("lines")
    (base / "m23").mkdir()
    (base / "m24").mkdir()
    shutil.copy(LINES / "L.ili", base / "m23")
    (base / "m24" / "L.ili").write_text(to_24((LINES / "L.ili").read_text()).text)
    return base / "m23", base / "m24"


def _names(directory: Path) -> ModelNames:
    repository = ModelRepository([directory])
    open_builder(repository)
    return ModelNames(repository=repository)


def test_the_line_attributes_become_a_list_of_surface_edges_in_2_4(models_lines):
    text = render_xtf(parse_xtf(LINES / "data.xtf"), encoding="2.4", names=_names(models_lines[0]))
    assert text.count("<L:LandCover_Geometry_SurfaceEdge>") == 2
    assert "<L:LArt>welldefined</L:LArt>" in text and "<L:LArt>fuzzy</L:LArt>" in text
    assert text.count("<L:LineAttrs>") == 2
    assert text.index("</L:Geometry>") < text.index("<L:Geometry_Lines>")  # the surface stays whole, the pieces follow
    assert "LINEATTR" not in text


def test_the_line_attributes_come_back_from_2_4_as_they_were(tmp_path, models_lines):
    converted = tmp_path / "d24.xtf"
    converted.write_text(render_xtf(parse_xtf(LINES / "data.xtf"), encoding="2.4", names=_names(models_lines[0])))
    back = render_xtf(parse_xtf(converted), encoding="2.3", names=_names(models_lines[1]))
    original = render_xtf(parse_xtf(LINES / "data.xtf"), encoding="2.3", names=_names(models_lines[0]))
    assert back[back.index("<DATASECTION>") :] == original[original.index("<DATASECTION>") :]


def test_edges_that_are_not_the_boundary_are_refused_in_2_3(tmp_path, models_lines):
    converted = tmp_path / "d24.xtf"
    text = render_xtf(parse_xtf(LINES / "data.xtf"), encoding="2.4", names=_names(models_lines[0]))
    converted.write_text(text.replace("<geom:c1>10</geom:c1>", "<geom:c1>11</geom:c1>", 1))
    with pytest.raises(NotRepresentable, match="boundary"):
        render_xtf(parse_xtf(converted), encoding="2.3", names=_names(models_lines[1]))


@needs_ili2c
def test_ili2c_compiles_the_converted_line_attribute_model(models_lines):
    run = subprocess.run(
        ["java", "-jar", str(ILI2C), "--modeldir", str(models_lines[1]), str(models_lines[1] / "L.ili")],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr


@needs_ilivalidator
def test_ilivalidator_accepts_the_line_attributes_in_2_4(tmp_path, models_lines):
    converted = tmp_path / "d24.xtf"
    converted.write_text(render_xtf(parse_xtf(LINES / "data.xtf"), encoding="2.4", names=_names(models_lines[0])))
    assert _validate(converted, models_lines[1], tmp_path) == (0, "")


MULTI = FIXTURE / "multi"


@pytest.fixture(scope="module")
def models_multi(tmp_path_factory) -> tuple[Path, Path]:
    """The 2.4 model of the MULTI* fixture and its 2.3 conversion, each in its own directory."""
    base = tmp_path_factory.mktemp("multi")
    (base / "m24").mkdir()
    (base / "m23").mkdir()
    shutil.copy(MULTI / "Mu24.ili", base / "m24")
    result = to_23((MULTI / "Mu24.ili").read_text())
    assert result.ok
    (base / "m23" / "Mu24.ili").write_text(result.text)
    return base / "m24", base / "m23"


def test_a_multi_geometry_becomes_the_generated_structures_in_2_3(models_multi):
    text = render_xtf(parse_xtf(MULTI / "mu24.xtf"), encoding="2.3", names=_names(models_multi[0]))
    assert "<Mu24.T.Site_Zones_MultiSurface><Surfaces>" in text
    assert text.count("<Mu24.T.Site_Zones_SurfaceStructure><Surface><SURFACE>") == 2
    assert text.count("<Mu24.T.Site_Ways_LineStructure><Line><POLYLINE>") == 2
    assert text.count("<Mu24.T.Site_Posts_PointStructure><Point><COORD>") == 2
    assert not re.search(r"<multi(surface|polyline|coord)>", text, re.IGNORECASE)


def test_the_generated_structures_come_back_as_the_multi_geometry_in_2_4(tmp_path, models_multi):
    converted = tmp_path / "mu23.xtf"
    converted.write_text(render_xtf(parse_xtf(MULTI / "mu24.xtf"), encoding="2.3", names=_names(models_multi[0])))
    back = render_xtf(parse_xtf(converted), encoding="2.4", names=_names(models_multi[1]))
    original = render_xtf(parse_xtf(MULTI / "mu24.xtf"), encoding="2.4", names=_names(models_multi[0]))
    assert back == original


@needs_ili2c
def test_ili2c_compiles_the_converted_multi_model(models_multi):
    run = subprocess.run(
        ["java", "-jar", str(ILI2C), "--modeldir", str(models_multi[1]), str(models_multi[1] / "Mu24.ili")],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr


@needs_ilivalidator
def test_ilivalidator_accepts_the_multi_geometry_in_both_forms(tmp_path, models_multi):
    in_24 = tmp_path / "mu24.xtf"
    in_24.write_text(render_xtf(parse_xtf(MULTI / "mu24.xtf"), encoding="2.4", names=_names(models_multi[0])))
    in_23 = tmp_path / "mu23.xtf"
    in_23.write_text(render_xtf(parse_xtf(MULTI / "mu24.xtf"), encoding="2.3", names=_names(models_multi[0])))
    assert _validate(in_24, models_multi[0], tmp_path) == (0, "")
    assert _validate(in_23, models_multi[1], tmp_path) == (0, "")


@pytest.fixture(scope="module", params=["2.3", "2.4"])
def extract(request, clip_names, tmp_path_factory) -> Path:
    """The data extract of `clip23.xtf` in each encoding."""
    if request.param == "2.3":
        return CLIP
    path = tmp_path_factory.mktemp("extract") / "clip24.xtf"
    path.write_text(render_xtf(parse_xtf(CLIP), encoding="2.4", names=clip_names))
    return path


def test_the_pieces_of_an_extract_are_valid(extract, capsys):
    assert main(["validate-xtf", str(extract), "--repo", str(FIXTURE)]) == ExitCode.OK
    assert "0 error(s)" in capsys.readouterr().out


def test_the_pieces_of_an_extract_become_multi_geometries_in_json_fg(extract, tmp_path):
    out = tmp_path / "out.json"
    main(["convert-jsonfg", str(extract), "--repo", str(FIXTURE), "-o", str(out)])
    properties = json.loads(out.read_text())["features"][0]["properties"]
    assert properties["Way"]["type"] == "MultiLineString" and len(properties["Way"]["coordinates"]) == 2
    assert properties["Zone"]["type"] == "MultiPolygon" and len(properties["Zone"]["coordinates"]) == 2
    assert main(["validate-jsonfg", str(out), "--model", str(FIXTURE / "Clip.ili"), "--repo", str(FIXTURE)]) == 0


def test_a_geometry_in_several_pieces_is_not_inserted_in_a_single_geometry_column(extract, capsys):
    main(
        ["import-xtf", str(extract), "--model", str(FIXTURE / "Clip.ili"), "--repo", str(FIXTURE), "--crs", "EPSG:2056"]
    )
    captured = capsys.readouterr()
    assert "MULTI" not in captured.out
    assert "2 geometr(ies) cut into several pieces" in captured.out + captured.err


def test_a_multi_geometry_in_a_complete_basket_is_refused(tmp_path, clip_names, capsys):
    text = render_xtf(parse_xtf(CLIP), encoding="2.4", names=clip_names)
    path = tmp_path / "complete.xtf"
    path.write_text(text.replace(' ili:consistency="INCOMPLETE"', ""))
    assert main(["validate-xtf", str(path), "--repo", str(FIXTURE)]) != ExitCode.OK
    assert "found 'multisurface'" in capsys.readouterr().out
