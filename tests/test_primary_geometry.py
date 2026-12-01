"""`!!@primaryGeometry=true` (OGC 24-017r1 SS7.3.8) picks the JSON-FG `place` among several geometry attributes."""

from pathlib import Path

from conftest import build_from_file

from interlis.builder.repository import ModelRepository
from interlis.convert.jsonfg import transfer_to_feature_collection
from interlis.convert.jsonschema import convertible_roots, model_to_json_schema
from interlis.runtime.parse import meta_attribute_comments_in_file
from interlis.xtf.parse import parse_xtf

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "solid3d"

_MODEL = """INTERLIS 2.4;
MODEL Primary_V1 (en) AT "https://example.org/models/" VERSION "2026-12-01" =
  IMPORTS GeometryCHLV95_V2, Geometry3D_V2, ContextCHLV95_V2;
  TOPIC T =
    CLASS Building =
      {mark_anchor}Anchor: GeometryCHLV95_V2.Coord2;
      {mark}Volume: Geometry3D_V2.Solid3D;
      {mark_label}Label: TEXT*20;
    END Building;
  END T;
END Primary_V1.
"""

_TRIANGLE = (
    "<Geometry3D_V2.Triangle3D><Geometry><SURFACE><BOUNDARY><POLYLINE>"
    "<COORD><C1>2600000.000</C1><C2>1200000.000</C2><C3>500.000</C3></COORD>"
    "<COORD><C1>2600010.000</C1><C2>1200000.000</C2><C3>500.000</C3></COORD>"
    "<COORD><C1>2600005.000</C1><C2>1200008.000</C2><C3>500.000</C3></COORD>"
    "<COORD><C1>2600000.000</C1><C2>1200000.000</C2><C3>500.000</C3></COORD>"
    "</POLYLINE></BOUNDARY></SURFACE></Geometry></Geometry3D_V2.Triangle3D>"
)
_XTF = (
    '<?xml version="1.0" encoding="UTF-8"?><TRANSFER xmlns="http://www.interlis.ch/INTERLIS2.3">'
    '<HEADERSECTION SENDER="test" VERSION="2.3"><MODELS><MODEL NAME="Primary_V1" VERSION="2026-12-01" '
    'URI="https://example.org/models/"/></MODELS></HEADERSECTION><DATASECTION><Primary_V1.T BID="b1">'
    '<Primary_V1.T.Building TID="o1"><Anchor><COORD><C1>2600005.000</C1><C2>1200003.000</C2></COORD></Anchor>'
    "<Volume><Geometry3D_V2.Solid3D><OuterShell><Geometry3D_V2.SurfaceShell3D><Simplified>"
    f"{_TRIANGLE}</Simplified></Geometry3D_V2.SurfaceShell3D></OuterShell></Geometry3D_V2.Solid3D></Volume>"
    "</Primary_V1.T.Building></Primary_V1.T></DATASECTION></TRANSFER>"
)


def _build(tmp_path, mark="", mark_anchor="", mark_label="", events=None):
    model = tmp_path / "Primary_V1.ili"
    model.write_text(
        _MODEL.replace("{mark}", mark).replace("{mark_anchor}", mark_anchor).replace("{mark_label}", mark_label),
        encoding="utf-8",
    )
    xtf = tmp_path / "t.xtf"
    xtf.write_text(_XTF, encoding="utf-8")
    repository = ModelRepository([FIXTURE_DIR, tmp_path])
    builder = build_from_file(model, repository=repository, meta_attributes=meta_attribute_comments_in_file(model))
    feature = transfer_to_feature_collection(
        parse_xtf(xtf), symbol_table=builder.symbol_table, repository=repository, unmapped=events
    )["features"][0]
    schema = model_to_json_schema(convertible_roots(builder.symbol_table), symbol_table=builder.symbol_table)
    return feature, schema


def _roles(schema):
    building = next(v for k, v in schema["$defs"].items() if k.endswith("Building"))
    return {name: prop.get("x-ogc-role") for name, prop in building["properties"].items() if "format" in prop}


def test_designated_geometry_becomes_place(tmp_path):
    feature, schema = _build(tmp_path, "!!@primaryGeometry=true\n      ")
    assert feature["place"]["type"] == "Polyhedron"
    assert "Volume" not in feature["properties"]
    assert feature["properties"]["Anchor"]["type"] == "Point"
    assert _roles(schema) == {"Anchor": None, "Volume": "primary-geometry"}


def test_without_designation_the_first_geometry_stays_the_place(tmp_path):
    feature, schema = _build(tmp_path, "")
    assert feature["place"]["type"] == "Point"
    assert feature["properties"]["Volume"]["type"] == "Polyhedron"
    assert _roles(schema) == {"Anchor": None, "Volume": None}


def _rules(tmp_path, **marks):
    events = []
    feature, _ = _build(tmp_path, events=events, **marks)
    return feature, [(e.rule, e.element_path, e.detail) for e in events]


def test_two_designated_geometries_are_reported_and_ignored(tmp_path):
    feature, events = _rules(
        tmp_path, mark="!!@primaryGeometry=true\n      ", mark_anchor="!!@primaryGeometry=true\n      "
    )
    assert feature["place"]["type"] == "Point"  # first geometry: the designation is ignored
    assert [(rule, path) for rule, path, _ in events] == [("JSONFG-PRIMARY-GEOMETRY-INVALID", "Building.Anchor")]
    assert "only one allowed" in events[0][2]


def test_designation_on_a_non_geometry_attribute_is_reported(tmp_path):
    _, events = _rules(tmp_path, mark_label="!!@primaryGeometry=true\n      ")
    assert [(rule, path) for rule, path, _ in events] == [("JSONFG-PRIMARY-GEOMETRY-INVALID", "Building.Label")]
    assert "not a geometry" in events[0][2]


def test_value_other_than_true_or_false_is_reported(tmp_path):
    _, events = _rules(tmp_path, mark="!!@primaryGeometry=ture\n      ")
    assert [(rule, path) for rule, path, _ in events] == [("JSONFG-PRIMARY-GEOMETRY-INVALID", "Building.Volume")]
    assert "neither true nor false" in events[0][2]


def test_valid_designation_reports_nothing(tmp_path):
    assert _rules(tmp_path, mark="!!@primaryGeometry=true\n      ")[1] == []
