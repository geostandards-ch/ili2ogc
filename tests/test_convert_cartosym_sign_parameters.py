"""Drawing-rule sign parameters (`Rotation`, `Scale`, `Width`, `HatchAng`) reach the symbolizer, angles clockwise.

Signature angles are counterclockwise degrees (`Style_ANGLE`), `se:Rotation` clockwise degrees. The rules are the
reference manual's `RoadsExgm2ien` example with parameters added.
"""

import base64
import warnings
from pathlib import Path

import pytest
from conftest import build_from_file, build_from_text
from lxml import etree
from pycartosym.models.styles import Style, StylingRule, Symbolizer

from interlis.builder.repository import ModelRepository
from interlis.convert.cartosym import (
    SignLibrary,
    clockwise_degrees,
    font_symbol_text_to_graphic,
    graphic_to_style,
    paper_as_pixels,
    polyline_sign_object_to_stroke,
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


def test_a_symbol_scale_sizes_a_rendered_symbol_and_a_glyph(library):
    with paper_as_pixels(96):
        (image,) = symbol_sign_object_to_marker(library, library.by_name["GP"], scale=2.0).elements
        svg = base64.b64decode(image.image.uri.split(",", 1)[1]).decode()
        glyph = font_symbol_text_to_graphic(character="A", size=0.005)
    size = 2 * float(library.scalar(library.by_name["GP"], "Scale") or 1) * 96 / 0.0254
    assert f'width="{size:.6g}" height="{size:.6g}"' in svg
    assert glyph.font.size.value == pytest.approx(0.005 * 96 / 0.0254)


def test_a_rendered_symbol_gets_its_own_size_in_the_sld(library):
    with paper_as_pixels(96):
        marker = symbol_sign_object_to_marker(library, library.by_name["GP"], scale=0.02)
    rule = StylingRule(name="GP", symbolizer=Symbolizer(marker=marker))
    root = etree.fromstring(write_sld(Style(styling_rules=[rule])).encode())
    size = float(library.scalar(library.by_name["GP"], "Scale") or 1) * 0.02 * 96 / 0.0254
    assert float(root.findtext(".//se:PointSymbolizer/se:Graphic/se:Size", namespaces=_SE)) == pytest.approx(size, 1e-5)


def test_a_symbol_scale_an_external_image_cannot_carry_is_reported():
    library = SignLibrary(parse_xtf(_FIXTURES / "pycartosym_examples.xtf").baskets[0])
    (sign,) = [
        obj
        for obj in library.by_name.values()
        if obj.qualified_class.endswith("SymbolSign")
        and any(getattr(e, "image", None) for e in symbol_sign_object_to_marker(library, obj).elements or [])
    ]
    with pytest.warns(UserWarning, match="Scale has no counterpart for an external image"):
        symbol_sign_object_to_marker(library, sign, scale=2.0)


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


def _line_graphic(sign: str) -> MetaInstance:
    builder = build_from_text(
        f"""INTERLIS 2.4;
SYMBOLOGY MODEL Lines (en) AT "http://x" VERSION "1" =
  IMPORTS StandardSymbology;
  SIGN BASKET StandardSymbology ~ StandardSymbology.StandardSigns
    OBJECTS OF PolylineSign: continuous, dotted;
  TOPIC Data =
    CLASS Axis =
      Geometry: StandardSymbology.SS_Polyline;
      Breadth: 0.0 .. 10.0;
    END Axis;
  END Data;
  TOPIC Graphics =
    DEPENDS ON Data;
    GRAPHIC Axes BASED ON Data.Axis =
      Line OF StandardSymbology.StandardSigns.PolylineSign: (
        Sign := {{{sign}}};
        Geometry := Geometry;
        Width := Breadth;
        Priority := 110);
    END Axes;
  END Graphics;
END Lines.
""",
        repository=ModelRepository([_REPO]),
    )
    (graphic,) = [
        i
        for i in builder.symbol_table.all_registered()
        if isinstance(i, MetaInstance) and i._qualified_class.endswith(".Graphic")
    ]
    return graphic


def test_a_width_from_an_attribute_is_written_as_an_expression(library):
    with paper_as_pixels(96):
        style = graphic_to_style(_line_graphic("continuous"), library)
    root = etree.fromstring(write_sld(style).encode())
    (width,) = root.findall(".//se:LineSymbolizer//se:SvgParameter[@name='stroke-width']", _SE)
    assert width.findtext("ogc:Function/ogc:PropertyName", namespaces=_SE) == "Breadth"
    assert width.find("ogc:Function", _SE).get("name") == "Div"
    divisor = float(width.findtext("ogc:Function/ogc:Literal", namespaces=_SE))
    assert 1 / divisor == pytest.approx(96 / 0.0254)


def test_a_width_from_an_attribute_on_a_dashed_line_is_refused(library):
    with pytest.raises(UnsupportedExpressionError, match="dashed line"):
        graphic_to_style(_line_graphic("dotted"), library)


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (("<Offset>0.0</Offset>", "<Offset>0.5</Offset>"), "Offset 0.5 has no counterpart"),
        (
            ("<ili:Name>continuous</ili:Name>", '<ili:Name>continuous</ili:Name><StartSymbol ili:ref="NoP"/>'),
            "StartSymbol",
        ),
    ],
    ids=["offset", "start-symbol"],
)
def test_undrawn_polyline_parts_are_reported(tmp_path, edit, message):
    text = _SIGNS.read_text()
    assert edit[0] in text
    signs = tmp_path / "signs.xtf"
    signs.write_text(text.replace(edit[0], edit[1], 1))
    library = SignLibrary(parse_xtf(signs).baskets[0])
    with pytest.warns(UserWarning, match=message):
        polyline_sign_object_to_stroke(library, library.by_name["continuous"])


def test_a_zero_offset_is_not_reported(library):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        polyline_sign_object_to_stroke(library, library.by_name["continuous"])
