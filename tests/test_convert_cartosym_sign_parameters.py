"""Drawing-rule sign parameters (`Rotation`, `Scale`, `Width`, `HatchAng`) reach the symbolizer, angles clockwise.

Signature angles are counterclockwise degrees (`Style_ANGLE`), `se:Rotation` clockwise degrees. The rules are the
reference manual's `RoadsExgm2ien` example with parameters added.
"""

from pathlib import Path

import pytest
from conftest import build_from_file, build_from_text
from lxml import etree

from interlis.builder.repository import ModelRepository
from interlis.convert.cartosym import (
    SignLibrary,
    clockwise_degrees,
    graphic_to_style,
    surface_sign_object_to_fill,
    symbol_sign_object_to_marker,
    write_sld,
)
from interlis.convert.constraint_eval import UnsupportedExpressionError
from interlis.metamodel.instance import MetaInstance
from interlis.xtf.parse import parse_xtf
from interlis.xtf.schema import attributes_of

_FIXTURES = Path(__file__).parent / "fixtures" / "cartosym"
_MODEL = _FIXTURES / "roadsexgm2ien" / "RoadsExgm2ien.ili"
_SIGNS = _FIXTURES / "roadsexgm2ien" / "RoadsExgm2ien_Symbols.xtf"
_REPO = _FIXTURES / "roadsexgm2ien_repo"
_SE = {"se": "http://www.opengis.net/se", "ogc": "http://www.opengis.net/ogc"}


@pytest.fixture(scope="module")
def library() -> SignLibrary:
    return SignLibrary(parse_xtf(_SIGNS).baskets[0])


def _graphic(tmp_path: Path, name: str, replacements: dict[str, str]) -> MetaInstance:
    text = _MODEL.read_text()
    for old, new in replacements.items():
        assert old in text
        text = text.replace(old, new)
    model = tmp_path / "RoadsExgm2ien.ili"
    model.write_text(text)
    builder = build_from_file(model, repository=ModelRepository([_REPO]))
    (graphic,) = [
        i
        for i in builder.symbol_table.all_registered()
        if isinstance(i, MetaInstance) and i._qualified_class.endswith(".Graphic") and i.Name == name
    ]
    return graphic


def _rule(style, name):
    return next(rule for rule in style.styling_rules if rule.name == name)


def _angle_attributes():
    model = build_from_text("""INTERLIS 2.4;
MODEL Angles (en) AT "http://x" VERSION "1" =
  IMPORTS Units;
  TOPIC T =
    CLASS A =
      Deg: 0.0 .. 359.9 CIRCULAR [Units.Angle_Degree];
      DegClockwise: 0.0 .. 359.9 CIRCULAR [Units.Angle_Degree] CLOCKWISE;
      Grad: 0.0 .. 399.9 CIRCULAR [Units.Gon];
    END A;
  END T;
END Angles.
""")
    return attributes_of(model.symbol_table.resolve("Angles.T.A"))


def test_a_literal_angle_turns_the_other_way():
    assert clockwise_degrees(30) == 330
    assert clockwise_degrees(0) == 0


def test_an_attribute_angle_keeps_its_unit_and_sense():
    attrs = _angle_attributes()
    assert clockwise_degrees({"property": "Deg"}, attrs) == {"op": "-", "args": [360, {"property": "Deg"}]}
    assert clockwise_degrees({"property": "DegClockwise"}, attrs) == {"property": "DegClockwise"}
    grad = {"op": "*", "args": [{"property": "Grad"}, 0.9]}
    assert clockwise_degrees({"property": "Grad"}, attrs) == {"op": "-", "args": [360, grad]}


def test_a_literal_text_rotation_is_written_clockwise(tmp_path, library):
    graphic = _graphic(tmp_path, "Text_Graphics", {"Rotation := NamOri;": "Rotation := 30;"})
    root = etree.fromstring(write_sld(graphic_to_style(graphic, library)).encode())
    assert root.findtext(".//se:TextSymbolizer//se:Rotation", namespaces=_SE) == "330"


def test_symbol_rotation_and_scale_reach_every_graphic():
    library = SignLibrary(parse_xtf(_FIXTURES / "square_diamond_symbols.xtf").baskets[0])
    for name in ("DiamondMark", "TriangleMark"):
        sign = library.by_name[name]
        plain = symbol_sign_object_to_marker(library, sign)
        turned = symbol_sign_object_to_marker(library, sign, scale=2.0, rotation=clockwise_degrees(90))
        for before, after in zip(plain.elements, turned.elements, strict=True):
            old = before.transform.orientation if before.transform is not None else 0
            assert after.transform.orientation == pytest.approx((old + 270) % 360)
            if hasattr(before, "width"):
                assert after.width.value == pytest.approx(2 * before.width.value)
            else:
                assert after.nodes[1].x.value == pytest.approx(2 * before.nodes[1].x.value)


def test_a_symbol_rule_rotation_reaches_an_image_symbol(tmp_path, library):
    graphic = _graphic(tmp_path, "Point_Graphics", {"Sign := {GP};": "Sign := {GP}; Rotation := 90;"})
    (element,) = _rule(graphic_to_style(graphic, library), "GP").symbolizer.marker.elements
    assert element.transform.orientation == 270


def test_a_symbol_scale_an_image_cannot_carry_is_reported(tmp_path, library):
    graphic = _graphic(tmp_path, "Point_Graphics", {"Sign := {GP};": "Sign := {GP}; Scale := 2;"})
    with pytest.warns(UserWarning, match="Scale has no counterpart"):
        graphic_to_style(graphic, library)


def test_a_symbol_rotation_from_an_attribute_is_written_on_each_point_graphic(library):
    style = graphic_to_style(
        _graphic_with_symbol_rotation_attribute(),
        library,
    )
    root = etree.fromstring(write_sld(style).encode())
    rotations = root.findall(".//se:PointSymbolizer/se:Graphic/se:Rotation", _SE)
    assert rotations
    for rotation in rotations:
        assert rotation.findtext(".//ogc:PropertyName", namespaces=_SE) == "Dir"


def _graphic_with_symbol_rotation_attribute() -> MetaInstance:
    builder = build_from_text(
        """INTERLIS 2.4;
SYMBOLOGY MODEL Dirs (en) AT "http://x" VERSION "1" =
  IMPORTS StandardSymbology, Units;
  TOPIC Data =
    CLASS Sign =
      Position: StandardSymbology.SS_Coord2;
      Dir: 0.0 .. 359.9 CIRCULAR [Units.Angle_Degree];
    END Sign;
  END Data;
  TOPIC Graphics =
    DEPENDS ON Data;
    GRAPHIC Signs BASED ON Data.Sign =
      GP OF StandardSymbology.StandardSigns.SymbolSign: (
        Sign := {GP};
        Geometry := Position;
        Rotation := Dir;
        Priority := 130);
    END Signs;
  END Graphics;
END Dirs.
""",
        repository=ModelRepository([_REPO]),
    )
    (graphic,) = [
        i
        for i in builder.symbol_table.all_registered()
        if isinstance(i, MetaInstance) and i._qualified_class.endswith(".Graphic")
    ]
    return graphic


def test_a_symbol_scale_from_an_attribute_is_refused(tmp_path, library):
    graphic = _graphic(tmp_path, "Point_Graphics", {"Sign := {GP};": "Sign := {GP}; Scale := Type;"})
    with pytest.raises(UnsupportedExpressionError, match="Scale"):
        graphic_to_style(graphic, library)


def test_the_width_parameter_replaces_the_line_width(tmp_path, library):
    graphic = _graphic(tmp_path, "Polyline_Graphics", {"Sign := {continuous};": "Sign := {continuous}; Width := 0.5;"})
    widths = {rule.name: rule.symbolizer.stroke.width for rule in graphic_to_style(graphic, library).styling_rules}
    assert widths["Street_precise"].value == pytest.approx(0.5)
    assert widths["Street_unprecise"] is None


def test_hatch_angle_turns_the_hatching_clockwise():
    library = SignLibrary(parse_xtf(_FIXTURES / "Surface_Hatching_Stipples_GS.xtf").baskets[0])
    fill = surface_sign_object_to_fill(library, library.by_name["fill"], clockwise_degrees(30))
    assert fill.pattern.transform.orientation == 330
