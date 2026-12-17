""".xtf -> JSON-FG, Feature/FeatureCollection + single-attribute geometry.

See docs/jsonfg-conversion-strategy.md for the design decision and scope
(JSON-FG "core" + "types-schemas" requirements classes only).
"""

from types import SimpleNamespace

from conftest import build_from_text

from interlis.convert.geometry_kinds import geometry_format
from interlis.convert.jsonfg import (
    CONF_CIRCULAR_ARCS,
    CONF_CORE,
    CONF_POLYHEDRA,
    CONF_TYPES_SCHEMAS,
    UnmappedValue,
    _attribute_value,
    _child_row_features,
    _recording,
    object_to_feature,
    transfer_to_feature_collection,
)
from interlis.runtime.parse import meta_attribute_comments
from interlis.xtf.parse import RawNode, XtfBasket, XtfObject, XtfTransfer
from interlis.xtf.schema import ResolvedAttribute, attributes_of, resolve_attribute

_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  TOPIC T =
    CLASS A =
      Age : 0 .. 130;
      Height : 0.000 .. 999.999;
      Code : TEXT*20;
      Active : BOOLEAN;
      Ref : REFERENCE TO A;
    END A;
  END T;
END Foo.
"""


def _build(src: str, *, capture_meta: bool = False):
    return build_from_text(src, meta_attributes=meta_attribute_comments(src) if capture_meta else None)


def _resolved_class(builder, name: str):
    return builder.symbol_table.resolve(name)


def _node(tag: str, text: str) -> RawNode:
    return RawNode(tag=tag, text=text, attrib={}, children=[])


def _ref_node(tag: str, target: str) -> RawNode:
    return RawNode(tag=tag, text=None, attrib={"REF": target}, children=[])


def _wrap(tag: str, *children: RawNode) -> RawNode:
    return RawNode(tag=tag, text=None, attrib={}, children=list(children))


def _coord(c1: str, c2: str) -> RawNode:
    return _wrap("COORD", _node("C1", c1), _node("C2", c2))


def _coord3(c1: str, c2: str, c3: str) -> RawNode:
    return _wrap("COORD", _node("C1", c1), _node("C2", c2), _node("C3", c3))


_REF_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  TOPIC T =
    CLASS Item =
      Code : TEXT*10;
    END Item;
    CLASS Location =
      Name : TEXT*20;
    END Location;
    CLASS Indicator =
      Value : TEXT*20;
    END Indicator;
    ASSOCIATION Location_Indicator =
      rLocation (EXTERNAL) -<#> Location;
      rIndicator -- {0..*} Indicator;
    END Location_Indicator;
    STRUCTURE ItemRef =
      Reference : MANDATORY REFERENCE TO Item;
    END ItemRef;
    STRUCTURE PlainWrapper =
      Sub : TEXT*10;
    END PlainWrapper;
    STRUCTURE sCode =
      Code : ( aa, bb );
    END sCode;
    STRUCTURE sOther =
      Other : ( xx, yy );
    END sOther;
    DOMAIN RestrictedCode = CLASS RESTRICTION ( sCode; sOther );
    CLASS Holder =
      DirectRef : REFERENCE TO Item;
      CatalogRef : ItemRef;
      NoRefStruct : PlainWrapper;
      Restricted : RestrictedCode;
    END Holder;
  END T;
END Foo.
"""

_MULTI_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  TOPIC T =
    STRUCTURE LocalisedText =
      Language : TEXT*2;
      Text : TEXT*100;
    END LocalisedText;
    STRUCTURE MultilingualText =
      LocalisedText : BAG {1..*} OF LocalisedText;
    END MultilingualText;
    CLASS Facility =
      Codes : BAG {0..*} OF TEXT*5;
      Name : MultilingualText;
    END Facility;
  END T;
END Foo.
"""


_GEOM_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  DOMAIN
    !!@CRS=EPSG:2056
    Coord2D = COORD 2000000.000 .. 3000000.000, 1000000.000 .. 1400000.000;
    !!@CRS=EPSG:2056
    MultiCoord2D = MULTICOORD 2000000.000 .. 3000000.000, 1000000.000 .. 1400000.000;
    NoCrsCoord = COORD 0.000 .. 1000.000, 0.000 .. 1000.000;
    !!@CRS=EPSG:21781
    Coord2DOther = COORD 400000.000 .. 900000.000, 0.000 .. 400000.000;
    Line = POLYLINE WITH (STRAIGHTS, ARCS) VERTEX Coord2D;
    MultiLine = MULTIPOLYLINE WITH (STRAIGHTS, ARCS) VERTEX Coord2D;
    Poly = SURFACE WITH (STRAIGHTS) VERTEX Coord2D WITHOUT OVERLAPS > 0.001;
    PolyArc = SURFACE WITH (STRAIGHTS, ARCS) VERTEX Coord2D WITHOUT OVERLAPS > 0.001;
    MultiPolyArc = MULTISURFACE WITH (STRAIGHTS, ARCS) VERTEX Coord2D WITHOUT OVERLAPS > 0.001;
  TOPIC T =
    CLASS APoint =
      Geom : MANDATORY Coord2D;
    END APoint;
    CLASS AMultiPoint =
      Geom : MANDATORY MultiCoord2D;
    END AMultiPoint;
    CLASS ALine =
      Geom : MANDATORY Line;
    END ALine;
    CLASS AMultiLine =
      Geom : MANDATORY MultiLine;
    END AMultiLine;
    CLASS APoly =
      Geom : MANDATORY Poly;
    END APoly;
    CLASS APolyArc =
      Geom : MANDATORY PolyArc;
    END APolyArc;
    CLASS AMultiPolyArc =
      Geom : MANDATORY MultiPolyArc;
    END AMultiPolyArc;
    CLASS ANoCrs =
      Geom : MANDATORY NoCrsCoord;
    END ANoCrs;
    CLASS ATwoGeoms =
      Point : MANDATORY Coord2D;
      Area : Poly;
    END ATwoGeoms;
    CLASS ATwoGeomsDiffCrs =
      PointA : MANDATORY Coord2D;
      PointB : MANDATORY Coord2DOther;
    END ATwoGeomsDiffCrs;
    STRUCTURE CaptureInfo =
      At : MANDATORY Coord2D;
      Line : Line;
      Recorded : INTERLIS.XMLDate;
    END CaptureInfo;
    CLASS AWithNestedGeom =
      Geom : MANDATORY Coord2D;
      Info : MANDATORY CaptureInfo;
      LastChange : INTERLIS.XMLDateTime;
    END AWithNestedGeom;
  END T;
END Foo.
"""


def test_scalar_properties_id_and_metadata():
    builder = _build(_MODEL)
    cls = _resolved_class(builder, "A")
    obj = XtfObject(
        tid="obj-1",
        qualified_class="Foo.T.A",
        attributes={
            "Age": [_node("Age", "42")],
            "Height": [_node("Height", "1.75")],
            "Code": [_node("Code", "hello")],
            "Active": [_node("Active", "true")],
        },
    )
    feature = object_to_feature(obj, cls)
    assert feature["type"] == "Feature"
    assert feature["id"] == "obj-1"
    assert feature["featureType"] == "A"
    assert feature["geometry"] is None
    assert feature["conformsTo"] == [CONF_CORE, CONF_TYPES_SCHEMAS]
    assert feature["properties"] == {"Age": 42, "Height": 1.75, "Code": "hello", "Active": True}


def test_decimal_text_in_an_integer_domain_stays_a_number():
    """eCH-0031 4.3.11.4 lets a sender transfer more precision than the domain defines (`10.0`, `1.0e1`, `7.5`)."""
    builder = _build(_MODEL)
    cls = _resolved_class(builder, "A")

    def age(text):
        obj = XtfObject(tid="o", qualified_class="Foo.T.A", attributes={"Age": [_node("Age", text)]})
        return object_to_feature(obj, cls)["properties"]["Age"]

    assert age("10.0") == 10 and isinstance(age("10.0"), int)
    assert age("1.0e1") == 10 and isinstance(age("1.0e1"), int)
    assert age("7.5") == 7.5
    assert age("n/a") == "n/a"


def test_boolean_false_and_integer_vs_number_typing():
    builder = _build(_MODEL)
    cls = _resolved_class(builder, "A")
    obj = XtfObject(
        tid="obj-2",
        qualified_class="Foo.T.A",
        attributes={
            "Age": [_node("Age", "7")],
            "Height": [_node("Height", "2")],
            "Active": [_node("Active", "false")],
        },
    )
    feature = object_to_feature(obj, cls)
    assert feature["properties"]["Age"] == 7
    assert isinstance(feature["properties"]["Age"], int)
    assert feature["properties"]["Height"] == 2.0
    assert isinstance(feature["properties"]["Height"], float)
    assert feature["properties"]["Active"] is False


def test_missing_tid_omits_id():
    builder = _build(_MODEL)
    cls = _resolved_class(builder, "A")
    obj = XtfObject(tid=None, qualified_class="Foo.T.A", attributes={})
    feature = object_to_feature(obj, cls)
    assert "id" not in feature


def test_reference_node_flattened_to_leaf_text_yields_the_text():
    """A reference/CLASS-RESTRICTION node an exporter flattened to leaf text (`<Ref>obj-1</Ref>`, no `REF` attribute)
    yields that text - the OID/code string, mirroring the JSON Schema pipeline's `type: string` for the same construct,
    not left out.
    """
    builder = _build(_MODEL)
    cls = _resolved_class(builder, "A")
    obj = XtfObject(
        tid="obj-3",
        qualified_class="Foo.T.A",
        attributes={"Ref": [_node("Ref", "obj-1")]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["properties"]["Ref"] == "obj-1"


def test_unknown_attribute_name_skipped():
    builder = _build(_MODEL)
    cls = _resolved_class(builder, "A")
    obj = XtfObject(
        tid="obj-4",
        qualified_class="Foo.T.A",
        attributes={"NotInSchema": [_node("NotInSchema", "x")]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["properties"] == {}


def test_coord_attribute_becomes_place_point_with_crs():
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "APoint")
    obj = XtfObject(
        tid="p-1",
        qualified_class="Foo.T.APoint",
        attributes={"Geom": [_wrap("Geom", _coord("2600000.0", "1200000.0"))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"] == {"type": "Point", "coordinates": [2600000.0, 1200000.0]}
    assert feature["coordRefSys"] == "http://www.opengis.net/def/crs/EPSG/0/2056"
    assert "Geom" not in feature["properties"]
    assert feature["geometry"] is None


def test_multicoord_attribute_becomes_place_multipoint():
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "AMultiPoint")
    obj = XtfObject(
        tid="mp-1",
        qualified_class="Foo.T.AMultiPoint",
        attributes={
            "Geom": [
                _wrap(
                    "Geom",
                    _wrap(
                        "MULTICOORD",
                        _coord("2600000.0", "1200000.0"),
                        _coord("2600100.0", "1200100.0"),
                    ),
                )
            ]
        },
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"] == {
        "type": "MultiPoint",
        "coordinates": [[2600000.0, 1200000.0], [2600100.0, 1200100.0]],
    }
    assert "Geom" not in feature["properties"]


def test_polyline_attribute_becomes_place_linestring():
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ALine")
    obj = XtfObject(
        tid="l-1",
        qualified_class="Foo.T.ALine",
        attributes={
            "Geom": [
                _wrap(
                    "Geom",
                    _wrap(
                        "POLYLINE",
                        _coord("2600000.0", "1200000.0"),
                        _coord("2600100.0", "1200100.0"),
                    ),
                )
            ]
        },
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"] == {
        "type": "LineString",
        "coordinates": [[2600000.0, 1200000.0], [2600100.0, 1200100.0]],
    }


def test_surface_attribute_becomes_place_polygon_outer_ring_first():
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "APoly")
    outer = _wrap(
        "BOUNDARY",
        _wrap(
            "POLYLINE",
            _coord("0.0", "0.0"),
            _coord("10.0", "0.0"),
            _coord("10.0", "10.0"),
            _coord("0.0", "0.0"),
        ),
    )
    hole = _wrap(
        "BOUNDARY",
        _wrap(
            "POLYLINE",
            _coord("1.0", "1.0"),
            _coord("2.0", "1.0"),
            _coord("2.0", "2.0"),
            _coord("1.0", "1.0"),
        ),
    )
    obj = XtfObject(
        tid="s-1",
        qualified_class="Foo.T.APoly",
        attributes={"Geom": [_wrap("Geom", _wrap("SURFACE", outer, hole))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"]["type"] == "Polygon"
    rings = feature["place"]["coordinates"]
    assert len(rings) == 2
    assert rings[0][0] == [0.0, 0.0]  # outer ring listed first, eCH-0031 order-only convention
    assert rings[1][0] == [1.0, 1.0]


def test_polyline_pure_arc_becomes_bare_circular_string():
    """A POLYLINE = COORD then a single ARC, no other straight segment -> a bare `CircularString`, not wrapped in
    `CompoundCurve`.
    """
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ALine")
    arc = _wrap(
        "ARC", _node("C1", "2600100.0"), _node("C2", "1200100.0"), _node("A1", "2600050.0"), _node("A2", "1200050.0")
    )
    obj = XtfObject(
        tid="l-2",
        qualified_class="Foo.T.ALine",
        attributes={"Geom": [_wrap("Geom", _wrap("POLYLINE", _coord("2600000.0", "1200000.0"), arc))]},
    )
    feature = object_to_feature(obj, cls)
    assert "Geom" not in feature["properties"]
    assert feature["place"] == {
        "type": "CircularString",
        "coordinates": [[2600000.0, 1200000.0], [2600050.0, 1200050.0], [2600100.0, 1200100.0]],
    }
    assert CONF_CIRCULAR_ARCS in feature["conformsTo"]
    assert feature["geometry"]["type"] == "LineString"  # the WGS 84 fallback, stroked
    assert len(feature["geometry"]["coordinates"]) >= 2  # these three points are collinear: a straight line


def test_polyline_straight_then_arc_then_straight_becomes_compound_curve():
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ALine")
    arc = _wrap(
        "ARC", _node("C1", "2600100.0"), _node("C2", "1200100.0"), _node("A1", "2600050.0"), _node("A2", "1200050.0")
    )
    obj = XtfObject(
        tid="l-4",
        qualified_class="Foo.T.ALine",
        attributes={
            "Geom": [
                _wrap(
                    "Geom",
                    _wrap(
                        "POLYLINE",
                        _coord("2600000.0", "1200000.0"),
                        arc,
                        _coord("2600200.0", "1200200.0"),
                    ),
                )
            ]
        },
    )
    feature = object_to_feature(obj, cls)
    place = feature["place"]
    assert place["type"] == "CompoundCurve"
    assert place["geometries"] == [
        {
            "type": "CircularString",
            "coordinates": [[2600000.0, 1200000.0], [2600050.0, 1200050.0], [2600100.0, 1200100.0]],
        },
        {"type": "LineString", "coordinates": [[2600100.0, 1200100.0], [2600200.0, 1200200.0]]},
    ]
    assert CONF_CIRCULAR_ARCS in feature["conformsTo"]


def test_custom_line_form_segment_is_left_out_and_recorded():
    """A POLYLINE segment that's neither COORD nor ARC (a custom LINE FORM) has no GeoJSON form: never guessed."""
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ALine")
    custom = _wrap("CustomForm", _node("X", "1"))
    obj = XtfObject(
        tid="l-5",
        qualified_class="Foo.T.ALine",
        attributes={"Geom": [_wrap("Geom", _wrap("POLYLINE", _coord("2600000.0", "1200000.0"), custom))]},
    )
    events: list[UnmappedValue] = []
    with _recording(events):
        feature = object_to_feature(obj, cls)
    assert "place" not in feature
    assert "Geom" not in feature["properties"]
    assert [(e.rule, e.element_path, e.tid) for e in events] == [("JSONFG-GEOMETRY-UNREADABLE", "ALine.Geom", "l-5")]


def test_unresolved_type_value_is_passed_through_untyped():
    """No `x-unsupported` marker: a scalar stays its text, a structure `{attribute: value}`, a reference its REF."""
    attr = SimpleNamespace(Name="X")
    unresolved = ResolvedAttribute(attr=attr, type_instance=None, type_kind=None, mandatory=False)
    events: list[UnmappedValue] = []
    with _recording(events):
        scalar = _attribute_value(unresolved, [_node("X", "12")])
        structure = _attribute_value(unresolved, [_wrap("X", _wrap("M.S", _node("A", "1"), _ref_node("B", "t9")))])
        reference = _attribute_value(unresolved, [_wrap("X", _wrap("M.Ref", _ref_node("Reference", "t1")))])
    assert scalar == "12"
    assert structure == {"A": "1", "B": "t9"}
    assert reference == "t1"
    assert {e.rule for e in events} == {"JSONFG-TYPE-UNSUPPORTED"}


def test_polyline_two_chained_arcs_become_one_circular_string():
    """Two consecutive ARC segments share their common endpoint - one 5-position `CircularString`, JSON-FG SS7.5.1."""
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ALine")
    arc1 = _wrap("ARC", _node("C1", "2.0"), _node("C2", "0.0"), _node("A1", "1.0"), _node("A2", "1.0"))
    arc2 = _wrap("ARC", _node("C1", "4.0"), _node("C2", "0.0"), _node("A1", "3.0"), _node("A2", "1.0"))
    obj = XtfObject(
        tid="l-6",
        qualified_class="Foo.T.ALine",
        attributes={"Geom": [_wrap("Geom", _wrap("POLYLINE", _coord("0.0", "0.0"), arc1, arc2))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"] == {
        "type": "CircularString",
        "coordinates": [[0.0, 0.0], [1.0, 1.0], [2.0, 0.0], [3.0, 1.0], [4.0, 0.0]],
    }


def test_surface_arc_boundary_becomes_curve_polygon():
    """A SURFACE whose (sole) boundary mixes an ARC with straight segments -> a `CurvePolygon` wrapping a
    `CompoundCurve` ring.
    """
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "APolyArc")
    arc = _wrap("ARC", _node("C1", "10.0"), _node("C2", "0.0"), _node("A1", "5.0"), _node("A2", "5.0"))
    boundary = _wrap("BOUNDARY", _wrap("POLYLINE", _coord("0.0", "0.0"), arc, _coord("0.0", "0.0")))
    obj = XtfObject(
        tid="s-2",
        qualified_class="Foo.T.APolyArc",
        attributes={"Geom": [_wrap("Geom", _wrap("SURFACE", boundary))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"] == {
        "type": "CurvePolygon",
        "geometries": [
            {
                "type": "CompoundCurve",
                "geometries": [
                    {"type": "CircularString", "coordinates": [[0.0, 0.0], [5.0, 5.0], [10.0, 0.0]]},
                    {"type": "LineString", "coordinates": [[10.0, 0.0], [0.0, 0.0]]},
                ],
            },
        ],
    }
    assert CONF_CIRCULAR_ARCS in feature["conformsTo"]


def test_multipolyline_with_one_arc_part_becomes_multi_curve():
    """One straight + one curved part in a MULTIPOLYLINE -> `MultiCurve`.

    Every part is a full geometry object (SS7.5.4).
    """
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "AMultiLine")
    straight = _wrap("POLYLINE", _coord("0.0", "0.0"), _coord("1.0", "0.0"))
    arc = _wrap("ARC", _node("C1", "12.0"), _node("C2", "10.0"), _node("A1", "11.0"), _node("A2", "11.0"))
    curved = _wrap("POLYLINE", _coord("10.0", "10.0"), arc)
    obj = XtfObject(
        tid="ml-1",
        qualified_class="Foo.T.AMultiLine",
        attributes={"Geom": [_wrap("Geom", _wrap("MULTIPOLYLINE", straight, curved))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"] == {
        "type": "MultiCurve",
        "geometries": [
            {"type": "LineString", "coordinates": [[0.0, 0.0], [1.0, 0.0]]},
            {"type": "CircularString", "coordinates": [[10.0, 10.0], [11.0, 11.0], [12.0, 10.0]]},
        ],
    }
    assert CONF_CIRCULAR_ARCS in feature["conformsTo"]


def test_multisurface_with_one_curved_part_becomes_multi_surface():
    """One straight `Polygon` + one curved `CurvePolygon` part in a MULTISURFACE -> `MultiSurface` (SS7.5.5)."""
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "AMultiPolyArc")
    straight_boundary = _wrap(
        "BOUNDARY",
        _wrap(
            "POLYLINE",
            _coord("0.0", "0.0"),
            _coord("1.0", "0.0"),
            _coord("1.0", "1.0"),
            _coord("0.0", "0.0"),
        ),
    )
    arc = _wrap("ARC", _node("C1", "20.0"), _node("C2", "10.0"), _node("A1", "15.0"), _node("A2", "15.0"))
    curved_boundary = _wrap("BOUNDARY", _wrap("POLYLINE", _coord("10.0", "10.0"), arc, _coord("10.0", "10.0")))
    straight_surface = _wrap("SURFACE", straight_boundary)
    curved_surface = _wrap("SURFACE", curved_boundary)
    obj = XtfObject(
        tid="ms-1",
        qualified_class="Foo.T.AMultiPolyArc",
        attributes={"Geom": [_wrap("Geom", _wrap("MULTISURFACE", straight_surface, curved_surface))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"] == {
        "type": "MultiSurface",
        "geometries": [
            {"type": "Polygon", "coordinates": [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 0.0]]]},
            {
                "type": "CurvePolygon",
                "geometries": [
                    {
                        "type": "CompoundCurve",
                        "geometries": [
                            {"type": "CircularString", "coordinates": [[10.0, 10.0], [15.0, 15.0], [20.0, 10.0]]},
                            {"type": "LineString", "coordinates": [[20.0, 10.0], [10.0, 10.0]]},
                        ],
                    },
                ],
            },
        ],
    }
    assert CONF_CIRCULAR_ARCS in feature["conformsTo"]


def test_missing_crs_meta_keeps_geometry_value_in_properties():
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ANoCrs")
    obj = XtfObject(
        tid="nc-1",
        qualified_class="Foo.T.ANoCrs",
        attributes={"Geom": [_wrap("Geom", _coord("100.0", "200.0"))]},
    )
    feature = object_to_feature(obj, cls)
    assert "place" not in feature
    assert feature["properties"]["Geom"] == {"type": "Point", "coordinates": [100.0, 200.0]}


def test_multi_geometry_class_gets_geometry_collection_place():
    """A class with 2 resolvable geometry attributes (real corpus shape: `Station`, point + area) bundles both into one
    `GeometryCollection` - no "primary" is picked.
    """
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ATwoGeoms")
    outer = _wrap(
        "BOUNDARY",
        _wrap(
            "POLYLINE",
            _coord("0.0", "0.0"),
            _coord("10.0", "0.0"),
            _coord("10.0", "10.0"),
            _coord("0.0", "0.0"),
        ),
    )
    obj = XtfObject(
        tid="tg-1",
        qualified_class="Foo.T.ATwoGeoms",
        attributes={
            "Point": [_wrap("Point", _coord("2600000.0", "1200000.0"))],
            "Area": [_wrap("Area", _wrap("SURFACE", outer))],
        },
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"] == {
        "type": "GeometryCollection",
        "geometries": [
            {"type": "Point", "coordinates": [2600000.0, 1200000.0]},
            {"type": "Polygon", "coordinates": [[[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 0.0]]]},
        ],
    }
    assert feature["coordRefSys"] == "http://www.opengis.net/def/crs/EPSG/0/2056"
    assert "Point" not in feature["properties"]
    assert "Area" not in feature["properties"]


def test_multi_geometry_class_with_only_one_attribute_populated():
    """Only one of the two geometry-typed attributes has a wire value - unchanged single-geometry behaviour, no
    collection wrapping.
    """
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ATwoGeoms")
    obj = XtfObject(
        tid="tg-2",
        qualified_class="Foo.T.ATwoGeoms",
        attributes={"Point": [_wrap("Point", _coord("2600000.0", "1200000.0"))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"] == {"type": "Point", "coordinates": [2600000.0, 1200000.0]}
    assert "Area" not in feature["properties"]


def test_multi_geometry_class_with_mismatched_crs_gets_no_place():
    """No real corpus evidence of this ever occurring.

    Defensive coverage only (RULE #5: never guess which CRS wins).
    """
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ATwoGeomsDiffCrs")
    obj = XtfObject(
        tid="tg-3",
        qualified_class="Foo.T.ATwoGeomsDiffCrs",
        attributes={
            "PointA": [_wrap("PointA", _coord("2600000.0", "1200000.0"))],
            "PointB": [_wrap("PointB", _coord("600000.0", "200000.0"))],
        },
    )
    feature = object_to_feature(obj, cls)
    assert "place" not in feature
    assert "coordRefSys" not in feature
    assert feature["properties"]["PointA"] == {"type": "Point", "coordinates": [2600000.0, 1200000.0]}
    assert feature["properties"]["PointB"] == {"type": "Point", "coordinates": [600000.0, 200000.0]}


def test_without_meta_capture_crs_is_unresolved():
    """`meta_attributes` is opt-in on the `.ili` side - without it, even a CRS-carrying domain yields no place."""
    builder = _build(_GEOM_MODEL, capture_meta=False)
    cls = _resolved_class(builder, "APoint")
    obj = XtfObject(
        tid="p-2",
        qualified_class="Foo.T.APoint",
        attributes={"Geom": [_wrap("Geom", _coord("2600000.0", "1200000.0"))]},
    )
    feature = object_to_feature(obj, cls)
    assert "place" not in feature
    assert feature["properties"]["Geom"] == {"type": "Point", "coordinates": [2600000.0, 1200000.0]}


def test_nested_geometry_and_formatted_type_in_a_structure_and_top_level():
    """A CoordType/LineType nested inside a STRUCTURE becomes a plain GeoJSON geometry object in `properties` (the
    Feature's own `place` is still just the top-level `Geom`). A FormattedType value passes through as its ISO string,
    nested or top-level.
    """
    builder = _build(_GEOM_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "AWithNestedGeom")
    obj = XtfObject(
        tid="w-1",
        qualified_class="Foo.T.AWithNestedGeom",
        attributes={
            "Geom": [_wrap("Geom", _coord("2600000.0", "1200000.0"))],
            "Info": [
                _wrap(
                    "Info",
                    _wrap(
                        "CaptureInfo",
                        _wrap("At", _coord("2600500.0", "1200500.0")),
                        _wrap(
                            "Line",
                            _wrap("POLYLINE", _coord("2600000.0", "1200000.0"), _coord("2601000.0", "1201000.0")),
                        ),
                        _node("Recorded", "2024-03-01"),
                    ),
                )
            ],
            "LastChange": [_node("LastChange", "2024-03-01T09:30:00")],
        },
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"] == {"type": "Point", "coordinates": [2600000.0, 1200000.0]}
    assert "Geom" not in feature["properties"]  # the one that became `place`
    info = feature["properties"]["Info"]
    assert info["At"] == {"type": "Point", "coordinates": [2600500.0, 1200500.0]}
    assert info["Line"]["type"] == "LineString"
    assert info["Recorded"] == "2024-03-01"
    assert feature["properties"]["LastChange"] == "2024-03-01T09:30:00"


def test_standalone_false_omits_conforms_to():
    builder = _build(_MODEL)
    cls = _resolved_class(builder, "A")
    obj = XtfObject(tid="obj-5", qualified_class="Foo.T.A", attributes={})
    feature = object_to_feature(obj, cls, standalone=False)
    assert "conformsTo" not in feature
    assert feature["type"] == "Feature"
    assert feature["featureType"] == "A"


def test_schema_url_populates_feature_schema_as_string():
    builder = _build(_MODEL)
    cls = _resolved_class(builder, "A")
    obj = XtfObject(tid="obj-6", qualified_class="Foo.T.A", attributes={})
    feature = object_to_feature(obj, cls, schema_url="schema.json")
    assert feature["featureSchema"] == "schema.json#/$defs/A"


def test_without_schema_url_omits_feature_schema():
    builder = _build(_MODEL)
    cls = _resolved_class(builder, "A")
    obj = XtfObject(tid="obj-7", qualified_class="Foo.T.A", attributes={})
    feature = object_to_feature(obj, cls)
    assert "featureSchema" not in feature


def test_standalone_false_omits_feature_schema_even_with_schema_url():
    """The "featureSchema" member stays root-object-only here, same stance as "conformsTo" - never duplicated per nested
    Feature.
    """
    builder = _build(_MODEL)
    cls = _resolved_class(builder, "A")
    obj = XtfObject(tid="obj-8", qualified_class="Foo.T.A", attributes={})
    feature = object_to_feature(obj, cls, standalone=False, schema_url="schema.json")
    assert "featureSchema" not in feature


def test_transfer_to_feature_collection_wraps_features_without_per_feature_conforms_to():
    builder = _build(_MODEL)
    basket = XtfBasket(
        bid="b1",
        qualified_topic="Foo.T",
        kind=None,
        endstate=None,
        objects=[
            XtfObject(tid="c-1", qualified_class="Foo.T.A", attributes={"Age": [_node("Age", "1")]}),
            XtfObject(tid="c-2", qualified_class="Foo.T.A", attributes={"Age": [_node("Age", "2")]}),
        ],
    )
    transfer = XtfTransfer(sender=None, ili_version=None, models=[], baskets=[basket])
    collection = transfer_to_feature_collection(transfer, symbol_table=builder.symbol_table)
    assert collection["type"] == "FeatureCollection"
    assert collection["conformsTo"] == [CONF_CORE, CONF_TYPES_SCHEMAS]
    assert len(collection["features"]) == 2
    assert all("conformsTo" not in f for f in collection["features"])
    assert {f["id"] for f in collection["features"]} == {"c-1", "c-2"}
    # homogeneous collection (clause 13 Recommendation A): featureType hoisted too
    assert collection["featureType"] == "A"


def test_transfer_to_feature_collection_skips_unresolvable_class():
    builder = _build(_MODEL)
    basket = XtfBasket(
        bid="b1",
        qualified_topic="Foo.T",
        kind=None,
        endstate=None,
        objects=[XtfObject(tid="u-1", qualified_class="Foo.T.DoesNotExist", attributes={})],
    )
    transfer = XtfTransfer(sender=None, ili_version=None, models=[], baskets=[basket])
    collection = transfer_to_feature_collection(transfer, symbol_table=builder.symbol_table)
    assert collection["features"] == []
    assert "featureType" not in collection


def test_transfer_to_feature_collection_no_hoisted_featuretype_when_heterogeneous():
    builder = _build("""INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  TOPIC T =
    CLASS A =
      Age : 0 .. 130;
    END A;
    CLASS B =
      Age : 0 .. 130;
    END B;
  END T;
END Foo.
""")
    basket = XtfBasket(
        bid="b1",
        qualified_topic="Foo.T",
        kind=None,
        endstate=None,
        objects=[
            XtfObject(tid="a-1", qualified_class="Foo.T.A", attributes={}),
            XtfObject(tid="b-1", qualified_class="Foo.T.B", attributes={}),
        ],
    )
    transfer = XtfTransfer(sender=None, ili_version=None, models=[], baskets=[basket])
    collection = transfer_to_feature_collection(transfer, symbol_table=builder.symbol_table)
    assert "featureType" not in collection
    assert {f["featureType"] for f in collection["features"]} == {"A", "B"}


def test_transfer_to_feature_collection_schema_url_homogeneous_is_a_string():
    builder = _build(_MODEL)
    basket = XtfBasket(
        bid="b1",
        qualified_topic="Foo.T",
        kind=None,
        endstate=None,
        objects=[
            XtfObject(tid="c-1", qualified_class="Foo.T.A", attributes={}),
            XtfObject(tid="c-2", qualified_class="Foo.T.A", attributes={}),
        ],
    )
    transfer = XtfTransfer(sender=None, ili_version=None, models=[], baskets=[basket])
    collection = transfer_to_feature_collection(transfer, symbol_table=builder.symbol_table, schema_url="schema.json")
    assert collection["featureSchema"] == "schema.json#/$defs/A"
    assert all("featureSchema" not in f for f in collection["features"])


def test_transfer_to_feature_collection_schema_url_heterogeneous_is_an_object():
    builder = _build("""INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  TOPIC T =
    CLASS A =
      Age : 0 .. 130;
    END A;
    CLASS B =
      Age : 0 .. 130;
    END B;
  END T;
END Foo.
""")
    basket = XtfBasket(
        bid="b1",
        qualified_topic="Foo.T",
        kind=None,
        endstate=None,
        objects=[
            XtfObject(tid="a-1", qualified_class="Foo.T.A", attributes={}),
            XtfObject(tid="b-1", qualified_class="Foo.T.B", attributes={}),
        ],
    )
    transfer = XtfTransfer(sender=None, ili_version=None, models=[], baskets=[basket])
    collection = transfer_to_feature_collection(transfer, symbol_table=builder.symbol_table, schema_url="schema.json")
    assert collection["featureSchema"] == {"A": "schema.json#/$defs/A", "B": "schema.json#/$defs/B"}


def test_transfer_to_feature_collection_without_schema_url_omits_feature_schema():
    builder = _build(_MODEL)
    basket = XtfBasket(
        bid="b1",
        qualified_topic="Foo.T",
        kind=None,
        endstate=None,
        objects=[XtfObject(tid="c-1", qualified_class="Foo.T.A", attributes={})],
    )
    transfer = XtfTransfer(sender=None, ili_version=None, models=[], baskets=[basket])
    collection = transfer_to_feature_collection(transfer, symbol_table=builder.symbol_table)
    assert "featureSchema" not in collection


def test_plain_reference_to_becomes_string_oid():
    builder = _build(_REF_MODEL)
    cls = _resolved_class(builder, "Holder")
    obj = XtfObject(
        tid="h-1",
        qualified_class="Foo.T.Holder",
        attributes={"DirectRef": [_wrap("DirectRef", _ref_node("Item", "tgt-1"))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["properties"]["DirectRef"] == "tgt-1"


def test_catalog_reference_structure_becomes_string_oid():
    """1-own-attribute STRUCTURE wrapping a REFERENCE TO.

    Real corpus pattern, RoadTrafficAccidentLocation_V2's AccidentType/
    RoadType/... attributes - the REF is findable 2 levels deep, same
    extract_reference search as a plain REFERENCE TO, no special-casing
    needed.
    """
    builder = _build(_REF_MODEL)
    cls = _resolved_class(builder, "Holder")
    obj = XtfObject(
        tid="h-2",
        qualified_class="Foo.T.Holder",
        attributes={"CatalogRef": [_wrap("CatalogRef", _wrap("ItemRefWrapper", _ref_node("Reference", "tgt-2")))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["properties"]["CatalogRef"] == "tgt-2"


def test_class_restriction_domain_flattened_on_the_wire_becomes_a_string():
    """`DOMAIN X = CLASS RESTRICTION (...)` (real corpus: RoadTrafficCensus_V1_1's `Owner`/`Canton`) that an exporter
    flattened to a leaf scalar (`<Restricted>aa</Restricted>`) becomes that string, like the JSON Schema `type: string`.
    """
    builder = _build(_REF_MODEL)
    cls = _resolved_class(builder, "Holder")
    obj = XtfObject(
        tid="h-3",
        qualified_class="Foo.T.Holder",
        attributes={"Restricted": [_node("Restricted", "aa")]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["properties"]["Restricted"] == "aa"


def test_genuine_structure_without_ref_recurses_into_nested_object():
    builder = _build(_REF_MODEL)
    cls = _resolved_class(builder, "Holder")
    obj = XtfObject(
        tid="h-3",
        qualified_class="Foo.T.Holder",
        attributes={"NoRefStruct": [_wrap("NoRefStruct", _wrap("PlainWrapperWrapper", _node("Sub", "hello")))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["properties"]["NoRefStruct"] == {"Sub": "hello"}


_MIXED_STRUCTURE_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  TOPIC T =
    CLASS Item =
      Code : TEXT*10;
    END Item;
    STRUCTURE OnlyRef =
      To : REFERENCE TO Item;
    END OnlyRef;
    STRUCTURE RefAndMore =
      To : REFERENCE TO Item;
      Note : TEXT*20;
    END RefAndMore;
    CLASS Holder =
      Plain : OnlyRef;
      Rich : RefAndMore;
    END Holder;
  END T;
END Foo.
"""


def test_structure_with_a_reference_among_other_attributes_keeps_every_attribute():
    """Only a structure reduced to one reference is written as the bare OID; the others stay objects."""
    builder = _build(_MIXED_STRUCTURE_MODEL)
    cls = _resolved_class(builder, "Holder")
    obj = XtfObject(
        tid="h-1",
        qualified_class="Foo.T.Holder",
        attributes={
            "Plain": [_wrap("Plain", _wrap("OnlyRef", _ref_node("To", "i-1")))],
            "Rich": [_wrap("Rich", _wrap("RefAndMore", _ref_node("To", "i-1"), _node("Note", "n")))],
        },
    )
    properties = object_to_feature(obj, cls)["properties"]
    assert properties["Plain"] == "i-1"
    assert properties["Rich"] == {"To": "i-1", "Note": "n"}


def test_embedded_role_absent_without_symbol_table():
    builder = _build(_REF_MODEL)
    cls = _resolved_class(builder, "Indicator")
    obj = XtfObject(
        tid="i-1",
        qualified_class="Foo.T.Indicator",
        attributes={"Value": [_node("Value", "v")], "rLocation": [_ref_node("rLocation", "loc-1")]},
    )
    feature = object_to_feature(obj, cls)
    assert set(feature["properties"]) == {"Value"}


def test_embedded_role_becomes_string_oid_with_symbol_table():
    builder = _build(_REF_MODEL)
    cls = _resolved_class(builder, "Indicator")
    obj = XtfObject(
        tid="i-2",
        qualified_class="Foo.T.Indicator",
        attributes={"Value": [_node("Value", "v")], "rLocation": [_ref_node("rLocation", "loc-1")]},
    )
    feature = object_to_feature(obj, cls, symbol_table=builder.symbol_table)
    assert feature["properties"]["rLocation"] == "loc-1"
    assert feature["properties"]["Value"] == "v"


def test_multivalue_of_scalars_becomes_array():
    builder = _build(_MULTI_MODEL)
    cls = _resolved_class(builder, "Facility")
    obj = XtfObject(
        tid="f-1",
        qualified_class="Foo.T.Facility",
        attributes={"Codes": [_wrap("Codes", _node("Item", "AA"), _node("Item", "BB"))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["properties"]["Codes"] == ["AA", "BB"]


def test_multivalue_of_structures_becomes_array_of_nested_objects():
    """Real corpus pattern: Facility.Name (MultilingualText) -> BAG OF LocalisedText.

    Each occurrence itself a structure with own scalar attributes -
    2-level recursion, already_unwrapped correctly distinguishing the
    container level from the occurrence level.
    """
    builder = _build(_MULTI_MODEL)
    cls = _resolved_class(builder, "Facility")
    localised_en = _wrap("LocalisedText", _node("Language", "en"), _node("Text", "Hello"))
    localised_fr = _wrap("LocalisedText", _node("Language", "fr"), _node("Text", "Bonjour"))
    name_wire = _wrap("Name", _wrap("MultilingualText", _wrap("LocalisedText", localised_en, localised_fr)))
    obj = XtfObject(tid="f-2", qualified_class="Foo.T.Facility", attributes={"Name": [name_wire]})
    feature = object_to_feature(obj, cls)
    assert feature["properties"]["Name"] == {
        "LocalisedText": [
            {"Language": "en", "Text": "Hello"},
            {"Language": "fr", "Text": "Bonjour"},
        ],
    }


_CHILD_ROWS_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  TOPIC T =
    STRUCTURE LocalisedText =
      Language : TEXT*2;
      Text : MANDATORY TEXT*100;
    END LocalisedText;
    CLASS Parcel =
      ParcelNr : MANDATORY 0 .. 999999;
      Tags : BAG {0..*} OF TEXT*5;
      Names : LIST {0..*} OF LocalisedText;
    END Parcel;
  END T;
END Foo.
"""


def test_child_row_features_scalar_bag_gets_a_value_property_and_parent_fk():
    """Matches convert/sql.py's parcel_tags child table exactly (see tests/test_convert_sql.py's _CHILD_TABLE_MODEL,
    same shape).
    """
    builder = _build(_CHILD_ROWS_MODEL)
    cls = _resolved_class(builder, "Parcel")
    obj = XtfObject(
        tid="p-1",
        qualified_class="Foo.T.Parcel",
        attributes={
            "ParcelNr": [_node("ParcelNr", "42")],
            "Tags": [_wrap("Tags", _node("TEXT", "AA"), _node("TEXT", "BB"))],
        },
    )
    rows = _child_row_features(obj, cls, symbol_table=builder.symbol_table)
    tags = [r for r in rows if r["featureType"] == "parcel_tags"]
    assert [r["properties"] for r in tags] == [
        {"parcel_fk": "p-1", "value": "AA"},
        {"parcel_fk": "p-1", "value": "BB"},
    ]
    assert tags[0]["id"] == "p-1_Tags_0"
    assert tags[0]["geometry"] is None
    assert "seq" not in tags[0]["properties"]  # BAG - no ordering


def test_child_row_features_list_of_structure_spreads_members_and_gets_seq():
    builder = _build(_CHILD_ROWS_MODEL)
    cls = _resolved_class(builder, "Parcel")
    en = _wrap("LocalisedText", _node("Language", "en"), _node("Text", "Hello"))
    fr = _wrap("LocalisedText", _node("Language", "fr"), _node("Text", "Bonjour"))
    obj = XtfObject(
        tid="p-2",
        qualified_class="Foo.T.Parcel",
        attributes={
            "ParcelNr": [_node("ParcelNr", "1")],
            "Names": [_wrap("Names", en, fr)],
        },
    )
    rows = _child_row_features(obj, cls, symbol_table=builder.symbol_table)
    names = [r for r in rows if r["featureType"] == "parcel_names"]
    assert [r["properties"] for r in names] == [
        {"parcel_fk": "p-2", "seq": 0, "Language": "en", "Text": "Hello"},
        {"parcel_fk": "p-2", "seq": 1, "Language": "fr", "Text": "Bonjour"},
    ]


def test_child_row_features_never_produced_by_default():
    """`include_child_rows` is opt-in - zero behavior change for every existing caller (RULE: additive, not a silent
    behavior shift).
    """
    builder = _build(_CHILD_ROWS_MODEL)
    obj = XtfObject(
        tid="p-3",
        qualified_class="Foo.T.Parcel",
        attributes={
            "ParcelNr": [_node("ParcelNr", "1")],
            "Tags": [_wrap("Tags", _node("TEXT", "AA"))],
        },
    )
    basket = XtfBasket(bid="b1", qualified_topic="Foo.T", kind=None, endstate=None, objects=[obj])
    transfer = XtfTransfer(sender=None, ili_version=None, models=[], baskets=[basket])
    collection = transfer_to_feature_collection(transfer, symbol_table=builder.symbol_table)
    assert len(collection["features"]) == 1
    # Homogeneous collection: hoisted to the collection, removed from the feature
    # (same pattern as "coordRefSys" - matches core/examples/airports.json).
    assert collection["featureType"] == "Parcel"
    assert "featureType" not in collection["features"][0]


def test_transfer_to_feature_collection_include_child_rows_appends_them():
    builder = _build(_CHILD_ROWS_MODEL)
    obj = XtfObject(
        tid="p-4",
        qualified_class="Foo.T.Parcel",
        attributes={
            "ParcelNr": [_node("ParcelNr", "1")],
            "Tags": [_wrap("Tags", _node("TEXT", "AA"), _node("TEXT", "BB"))],
        },
    )
    basket = XtfBasket(bid="b1", qualified_topic="Foo.T", kind=None, endstate=None, objects=[obj])
    transfer = XtfTransfer(sender=None, ili_version=None, models=[], baskets=[basket])
    collection = transfer_to_feature_collection(transfer, symbol_table=builder.symbol_table, include_child_rows=True)
    feature_types = [f["featureType"] for f in collection["features"]]
    assert feature_types == ["Parcel", "parcel_tags", "parcel_tags"]
    # Heterogeneous featureTypes - collection-level "featureType" correctly omitted
    # (matches the pre-existing rule, not a new one).
    assert "featureType" not in collection
    # No longer duplicated on the parent too - convert/sql.py's "parcel" table has no
    # "tags" column to receive it anyway.
    assert "Tags" not in collection["features"][0]["properties"]


def test_transfer_to_feature_collection_hoists_uniform_coord_ref_sys():
    """Matches the JSON-FG Standard's own official example verbatim.

    core/examples/airports.json (opengeospatial/ogc-feat-geo-json):
    "coordRefSys" declared once on the collection, entirely absent from
    each nested Feature - not just an optimization, what
    /req/core/same-crs actually requires.
    """
    builder = _build(_GEOM_MODEL, capture_meta=True)
    basket = XtfBasket(
        bid="b1",
        qualified_topic="Foo.T",
        kind=None,
        endstate=None,
        objects=[
            XtfObject(
                tid="p-1",
                qualified_class="Foo.T.APoint",
                attributes={"Geom": [_wrap("Geom", _coord("2600000.0", "1200000.0"))]},
            ),
            XtfObject(
                tid="p-2",
                qualified_class="Foo.T.APoint",
                attributes={"Geom": [_wrap("Geom", _coord("2650000.0", "1250000.0"))]},
            ),
        ],
    )
    transfer = XtfTransfer(sender=None, ili_version=None, models=[], baskets=[basket])
    collection = transfer_to_feature_collection(transfer, symbol_table=builder.symbol_table)
    assert collection["coordRefSys"] == "http://www.opengis.net/def/crs/EPSG/0/2056"
    assert all("coordRefSys" not in f for f in collection["features"])
    assert all(f["place"]["type"] == "Point" for f in collection["features"])


# --- Solid3D -> Polyhedron (RULE #7 exception, synthetic - see
# docs/dev-notes/solid3d-polyhedron-mapping.md) -----------------------------
#
# Matched by Name ("Solid3D") + its distinctive "OuterShell" attribute
# (_is_solid3d), not by qualified model path - see the dev-note for why.
# These fixtures reproduce the shape of the real, published
# Geometry3D_V2.Solid3D (CHBase Part VIII) inline rather than importing it,
# same as every other geometry fixture in this file.

_SOLID3D_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  DOMAIN
    !!@CRS=EPSG:2056
    Coord3D = COORD 2000000.000 .. 3000000.000, 1000000.000 .. 1400000.000, -1000.000 .. 9000.000;
    SolidSurface = SURFACE WITH (STRAIGHTS) VERTEX Coord3D WITHOUT OVERLAPS > 0.001;
  TOPIC T =
    STRUCTURE Triangle3D =
      Geometry : MANDATORY SolidSurface;
    END Triangle3D;
    STRUCTURE SurfaceShell3D =
      Simplified : BAG {1..*} OF Triangle3D;
    END SurfaceShell3D;
    STRUCTURE Solid3D =
      OuterShell : MANDATORY SurfaceShell3D;
      InnerShells : BAG {0..*} OF SurfaceShell3D;
    END Solid3D;
    CLASS ASolid =
      Volume : MANDATORY Solid3D;
    END ASolid;
  END T;
END Foo.
"""

_SOLID3D_NO_CRS_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  DOMAIN
    Coord3D = COORD 2000000.000 .. 3000000.000, 1000000.000 .. 1400000.000, -1000.000 .. 9000.000;
    SolidSurface = SURFACE WITH (STRAIGHTS) VERTEX Coord3D WITHOUT OVERLAPS > 0.001;
  TOPIC T =
    STRUCTURE Triangle3D =
      Geometry : MANDATORY SolidSurface;
    END Triangle3D;
    STRUCTURE SurfaceShell3D =
      Simplified : BAG {1..*} OF Triangle3D;
    END SurfaceShell3D;
    STRUCTURE Solid3D =
      OuterShell : MANDATORY SurfaceShell3D;
      InnerShells : BAG {0..*} OF SurfaceShell3D;
    END Solid3D;
    CLASS ASolid =
      Volume : MANDATORY Solid3D;
    END ASolid;
  END T;
END Foo.
"""


def _triangle_wire(*points: RawNode) -> RawNode:
    return _wrap("Triangle3D", _wrap("Geometry", _wrap("SURFACE", _wrap("BOUNDARY", _wrap("POLYLINE", *points)))))


def _solid3d_volume_wire() -> RawNode:
    outer_triangle_1 = _triangle_wire(
        _coord3("2600000.0", "1200000.0", "500.0"),
        _coord3("2600010.0", "1200000.0", "500.0"),
        _coord3("2600005.0", "1200008.0", "500.0"),
        _coord3("2600000.0", "1200000.0", "500.0"),
    )
    outer_triangle_2 = _triangle_wire(
        _coord3("2600000.0", "1200000.0", "500.0"),
        _coord3("2600005.0", "1200008.0", "500.0"),
        _coord3("2600005.0", "1200003.0", "508.0"),
        _coord3("2600000.0", "1200000.0", "500.0"),
    )
    inner_triangle = _triangle_wire(
        _coord3("2600002.0", "1200002.0", "501.0"),
        _coord3("2600004.0", "1200002.0", "501.0"),
        _coord3("2600003.0", "1200003.0", "501.0"),
        _coord3("2600002.0", "1200002.0", "501.0"),
    )
    return _wrap(
        "Volume",
        _wrap(
            "Solid3D",
            _wrap(
                "OuterShell",
                _wrap("SurfaceShell3D", _wrap("Simplified", outer_triangle_1, outer_triangle_2)),
            ),
            _wrap(
                "InnerShells",
                _wrap("SurfaceShell3D", _wrap("Simplified", inner_triangle)),
            ),
        ),
    )


def test_solid3d_attribute_becomes_place_polyhedron_with_crs():
    builder = _build(_SOLID3D_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ASolid")
    obj = XtfObject(tid="s-1", qualified_class="Foo.T.ASolid", attributes={"Volume": [_solid3d_volume_wire()]})
    feature = object_to_feature(obj, cls)
    assert feature["place"]["type"] == "Polyhedron"
    assert feature["coordRefSys"] == "http://www.opengis.net/def/crs/EPSG/0/2056"
    assert "Volume" not in feature["properties"]
    shells = feature["place"]["coordinates"]
    assert len(shells) == 2  # OuterShell, then one InnerShells occurrence
    outer_shell, inner_shell = shells
    assert len(outer_shell) == 2  # the 2 Simplified triangles
    assert len(inner_shell) == 1
    assert outer_shell[0] == [
        [
            [2600000.0, 1200000.0, 500.0],
            [2600010.0, 1200000.0, 500.0],
            [2600005.0, 1200008.0, 500.0],
            [2600000.0, 1200000.0, 500.0],
        ]
    ]
    assert CONF_POLYHEDRA in feature["conformsTo"]


def test_solid3d_without_resolvable_crs_stays_a_nested_structure_property():
    """Same conservative "no CRS -> no place" policy as any 2D geometry attribute (`_place_and_crs`).

    Like a top-level CoordType/LineType (which also keeps its converted
    GeoJSON value in this case, never left out), a
    Solid3D that can't become `place` keeps a useful representation in
    `properties` - here its full nested-STRUCTURE value rather than a
    flat geometry object.
    """
    builder = _build(_SOLID3D_NO_CRS_MODEL)
    cls = _resolved_class(builder, "ASolid")
    obj = XtfObject(tid="s-2", qualified_class="Foo.T.ASolid", attributes={"Volume": [_solid3d_volume_wire()]})
    feature = object_to_feature(obj, cls)
    assert "place" not in feature
    assert "coordRefSys" not in feature
    assert feature["properties"]["Volume"]["OuterShell"]["Simplified"][0]["Geometry"]["type"] == "Polygon"
    assert CONF_POLYHEDRA not in feature["conformsTo"]


def test_transfer_to_feature_collection_hoists_polyhedra_conforms_to():
    builder = _build(_SOLID3D_MODEL, capture_meta=True)
    basket = XtfBasket(
        bid="b1",
        qualified_topic="Foo.T",
        kind=None,
        endstate=None,
        objects=[XtfObject(tid="s-1", qualified_class="Foo.T.ASolid", attributes={"Volume": [_solid3d_volume_wire()]})],
    )
    transfer = XtfTransfer(sender=None, ili_version=None, models=[], baskets=[basket])
    collection = transfer_to_feature_collection(transfer, symbol_table=builder.symbol_table)
    assert CONF_POLYHEDRA in collection["conformsTo"]
    assert collection["features"][0]["place"]["type"] == "Polyhedron"


_SOLID3D_WITH_ANCHOR_MODEL = _SOLID3D_MODEL.replace(
    "Volume : MANDATORY Solid3D;",
    "Anchor : MANDATORY Coord3D;\n      Volume : MANDATORY Solid3D;",
)


def test_geometry_collection_never_holds_a_polyhedron():
    """The JSON-FG schema limits a `GeometryCollection` to the six GeoJSON types: with a Polyhedron among the geometry
    attributes, the first one is the `place` and the other stays in `properties`.
    """
    builder = _build(_SOLID3D_WITH_ANCHOR_MODEL, capture_meta=True)
    basket = XtfBasket(
        bid="b1",
        qualified_topic="Foo.T",
        kind=None,
        endstate=None,
        objects=[
            XtfObject(
                tid="s-1",
                qualified_class="Foo.T.ASolid",
                attributes={
                    "Anchor": [_wrap("Anchor", _coord3("2600000.0", "1200000.0", "500.0"))],
                    "Volume": [_solid3d_volume_wire()],
                },
            )
        ],
    )
    transfer = XtfTransfer(sender=None, ili_version=None, models=[], baskets=[basket])
    collection = transfer_to_feature_collection(transfer, symbol_table=builder.symbol_table)
    feature = collection["features"][0]
    assert feature["place"]["type"] == "Point"
    assert feature["properties"]["Volume"]["type"] == "Polyhedron"


_SOLID3D_BEFORE_ANCHOR_MODEL = _SOLID3D_MODEL.replace(
    "Volume : MANDATORY Solid3D;",
    "Volume : MANDATORY Solid3D;\n      Anchor : MANDATORY Coord3D;",
)


def test_place_geometry_follows_schema_declaration_order():
    """The geometry that becomes the `place` is the first one in schema declaration order, not the first shape
    category.
    """
    builder = _build(_SOLID3D_BEFORE_ANCHOR_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ASolid")
    obj = XtfObject(
        tid="s-3",
        qualified_class="Foo.T.ASolid",
        attributes={
            "Volume": [_solid3d_volume_wire()],
            "Anchor": [_wrap("Anchor", _coord3("2600000.0", "1200000.0", "500.0"))],
        },
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"]["type"] == "Polyhedron"
    assert feature["properties"]["Anchor"]["type"] == "Point"
    assert CONF_POLYHEDRA in feature["conformsTo"]


# --- PolylineStraight3D/CompositeCurve3D -> LineString (RULE #7 exception,
# synthetic - see docs/dev-notes/curve3d-mapping.md) -------------------------
#
# Matched by Name ("PolylineStraight3D"/"CompositeCurve3D") + shape
# (_is_curve3d), same approach as _is_solid3d. `Pipe3D` (`EXTENDS
# CompositeCurve3D`, no JSON-FG target) is excluded by construction: its
# `Name` is "Pipe3D", never "CompositeCurve3D".

_CURVE3D_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  DOMAIN
    !!@CRS=EPSG:2056
    Coord3D = COORD 2000000.000 .. 3000000.000, 1000000.000 .. 1400000.000, -1000.000 .. 9000.000;
    Line3D = POLYLINE WITH (STRAIGHTS) VERTEX Coord3D WITHOUT OVERLAPS > 0.001;
  TOPIC T =
    STRUCTURE PolylineStraight3D =
      Geometry : MANDATORY Line3D;
    END PolylineStraight3D;
    STRUCTURE CompositeCurve3D =
      Simplified : LIST {1..*} OF PolylineStraight3D;
    END CompositeCurve3D;
    CLASS ARoad =
      Axis : MANDATORY CompositeCurve3D;
    END ARoad;
    CLASS ASegment =
      Axis : MANDATORY PolylineStraight3D;
    END ASegment;
  END T;
END Foo.
"""

_CURVE3D_NO_CRS_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  DOMAIN
    Coord3D = COORD 2000000.000 .. 3000000.000, 1000000.000 .. 1400000.000, -1000.000 .. 9000.000;
    Line3D = POLYLINE WITH (STRAIGHTS) VERTEX Coord3D WITHOUT OVERLAPS > 0.001;
  TOPIC T =
    STRUCTURE PolylineStraight3D =
      Geometry : MANDATORY Line3D;
    END PolylineStraight3D;
    STRUCTURE CompositeCurve3D =
      Simplified : LIST {1..*} OF PolylineStraight3D;
    END CompositeCurve3D;
    CLASS ARoad =
      Axis : MANDATORY CompositeCurve3D;
    END ARoad;
  END T;
END Foo.
"""


def _polyline_segment_wire(*points: RawNode) -> RawNode:
    return _wrap("PolylineStraight3D", _wrap("Geometry", _wrap("POLYLINE", *points)))


def test_composite_curve3d_attribute_becomes_place_linestring_with_crs():
    builder = _build(_CURVE3D_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ARoad")
    segment_1 = _polyline_segment_wire(
        _coord3("2600000.0", "1200000.0", "500.0"), _coord3("2600010.0", "1200000.0", "505.0")
    )
    segment_2 = _polyline_segment_wire(
        _coord3("2600010.0", "1200000.0", "505.0"), _coord3("2600010.0", "1200010.0", "510.0")
    )
    obj = XtfObject(
        tid="r-1",
        qualified_class="Foo.T.ARoad",
        attributes={"Axis": [_wrap("Axis", _wrap("CompositeCurve3D", _wrap("Simplified", segment_1, segment_2)))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"] == {
        "type": "LineString",
        "coordinates": [
            [2600000.0, 1200000.0, 500.0],
            [2600010.0, 1200000.0, 505.0],
            [2600010.0, 1200010.0, 510.0],
        ],
    }
    assert feature["coordRefSys"] == "http://www.opengis.net/def/crs/EPSG/0/2056"
    assert "Axis" not in feature["properties"]
    assert CONF_POLYHEDRA not in feature["conformsTo"]
    assert CONF_CIRCULAR_ARCS not in feature["conformsTo"]


def test_composite_curve3d_keeps_a_non_matching_joint_instead_of_guessing():
    """RULE #5: the shared-joint dedup only fires on an EXACT match - a model violation is surfaced, not hidden."""
    builder = _build(_CURVE3D_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ARoad")
    segment_1 = _polyline_segment_wire(
        _coord3("2600000.0", "1200000.0", "500.0"), _coord3("2600010.0", "1200000.0", "505.0")
    )
    segment_2 = _polyline_segment_wire(
        _coord3("2699999.0", "1200000.0", "505.0"), _coord3("2600010.0", "1200010.0", "510.0")
    )
    obj = XtfObject(
        tid="r-2",
        qualified_class="Foo.T.ARoad",
        attributes={"Axis": [_wrap("Axis", _wrap("CompositeCurve3D", _wrap("Simplified", segment_1, segment_2)))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"]["coordinates"] == [
        [2600000.0, 1200000.0, 500.0],
        [2600010.0, 1200000.0, 505.0],
        [2699999.0, 1200000.0, 505.0],
        [2600010.0, 1200010.0, 510.0],
    ]


def test_polyline_straight3d_attribute_becomes_place_linestring_with_crs():
    builder = _build(_CURVE3D_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ASegment")
    obj = XtfObject(
        tid="s-1",
        qualified_class="Foo.T.ASegment",
        attributes={
            "Axis": [
                _wrap(
                    "Axis",
                    _wrap(
                        "PolylineStraight3D",
                        _wrap(
                            "Geometry",
                            _wrap(
                                "POLYLINE",
                                _coord3("2600000.0", "1200000.0", "500.0"),
                                _coord3("2600010.0", "1200000.0", "505.0"),
                            ),
                        ),
                    ),
                )
            ]
        },
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"] == {
        "type": "LineString",
        "coordinates": [[2600000.0, 1200000.0, 500.0], [2600010.0, 1200000.0, 505.0]],
    }
    assert feature["coordRefSys"] == "http://www.opengis.net/def/crs/EPSG/0/2056"


def test_composite_curve3d_without_resolvable_crs_stays_a_nested_structure_property():
    builder = _build(_CURVE3D_NO_CRS_MODEL)
    cls = _resolved_class(builder, "ARoad")
    segment = _polyline_segment_wire(
        _coord3("2600000.0", "1200000.0", "500.0"), _coord3("2600010.0", "1200000.0", "505.0")
    )
    obj = XtfObject(
        tid="r-3",
        qualified_class="Foo.T.ARoad",
        attributes={"Axis": [_wrap("Axis", _wrap("CompositeCurve3D", _wrap("Simplified", segment)))]},
    )
    feature = object_to_feature(obj, cls)
    assert "place" not in feature
    assert "coordRefSys" not in feature
    assert feature["properties"]["Axis"]["Simplified"][0]["Geometry"]["type"] == "LineString"


# --- Tin3D/SurfaceShell3D/CompositeSurface3D -> MultiPolygon (RULE #7
# exception, synthetic - see docs/dev-notes/composite-surface3d-mapping.md) -
#
# Matched by Name ("Tin3D"/"SurfaceShell3D"/"CompositeSurface3D") + shape
# (_is_composite_surface3d), same approach as _is_solid3d.

_COMPOSITE_SURFACE3D_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  DOMAIN
    !!@CRS=EPSG:2056
    Coord3D = COORD 2000000.000 .. 3000000.000, 1000000.000 .. 1400000.000, -1000.000 .. 9000.000;
    SolidSurface = SURFACE WITH (STRAIGHTS) VERTEX Coord3D WITHOUT OVERLAPS > 0.001;
  TOPIC T =
    STRUCTURE Triangle3D =
      Geometry : MANDATORY SolidSurface;
    END Triangle3D;
    STRUCTURE Tin3D =
      Simplified : BAG {1..*} OF Triangle3D;
    END Tin3D;
    CLASS AMesh =
      Surface : MANDATORY Tin3D;
    END AMesh;
  END T;
END Foo.
"""

_COMPOSITE_SURFACE3D_NO_CRS_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  DOMAIN
    Coord3D = COORD 2000000.000 .. 3000000.000, 1000000.000 .. 1400000.000, -1000.000 .. 9000.000;
    SolidSurface = SURFACE WITH (STRAIGHTS) VERTEX Coord3D WITHOUT OVERLAPS > 0.001;
  TOPIC T =
    STRUCTURE Triangle3D =
      Geometry : MANDATORY SolidSurface;
    END Triangle3D;
    STRUCTURE Tin3D =
      Simplified : BAG {1..*} OF Triangle3D;
    END Tin3D;
    CLASS AMesh =
      Surface : MANDATORY Tin3D;
    END AMesh;
  END T;
END Foo.
"""


def _mesh_triangles_wire() -> tuple[RawNode, RawNode]:
    triangle_1 = _triangle_wire(
        _coord3("2600000.0", "1200000.0", "400.0"),
        _coord3("2600010.0", "1200000.0", "402.0"),
        _coord3("2600005.0", "1200008.0", "398.0"),
        _coord3("2600000.0", "1200000.0", "400.0"),
    )
    triangle_2 = _triangle_wire(
        _coord3("2600010.0", "1200000.0", "402.0"),
        _coord3("2600015.0", "1200008.0", "399.0"),
        _coord3("2600005.0", "1200008.0", "398.0"),
        _coord3("2600010.0", "1200000.0", "402.0"),
    )
    return triangle_1, triangle_2


def test_tin3d_attribute_becomes_place_multipolygon_with_crs():
    builder = _build(_COMPOSITE_SURFACE3D_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "AMesh")
    triangle_1, triangle_2 = _mesh_triangles_wire()
    obj = XtfObject(
        tid="m-1",
        qualified_class="Foo.T.AMesh",
        attributes={"Surface": [_wrap("Surface", _wrap("Tin3D", _wrap("Simplified", triangle_1, triangle_2)))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"]["type"] == "MultiPolygon"
    assert feature["coordRefSys"] == "http://www.opengis.net/def/crs/EPSG/0/2056"
    assert "Surface" not in feature["properties"]
    patches = feature["place"]["coordinates"]
    assert len(patches) == 2  # the 2 Simplified triangles, an open (non-watertight) mesh
    assert CONF_POLYHEDRA not in feature["conformsTo"]


def test_composite_surface3d_without_resolvable_crs_stays_a_nested_structure_property():
    builder = _build(_COMPOSITE_SURFACE3D_NO_CRS_MODEL)
    cls = _resolved_class(builder, "AMesh")
    triangle_1, triangle_2 = _mesh_triangles_wire()
    obj = XtfObject(
        tid="m-2",
        qualified_class="Foo.T.AMesh",
        attributes={"Surface": [_wrap("Surface", _wrap("Tin3D", _wrap("Simplified", triangle_1, triangle_2)))]},
    )
    feature = object_to_feature(obj, cls)
    assert "place" not in feature
    assert "coordRefSys" not in feature
    assert feature["properties"]["Surface"]["Simplified"][0]["Geometry"]["type"] == "Polygon"


# --- GeometryCHLV95_V1/GeometryCHLV03_V1 MultiSurface -> MultiPolygon
# (real corpus evidence: RichtplanungErneuerbareEnergien_V1.Objekte.Flaeche.
# Geometrie) - matched by Name ("MultiSurface") + shape
# (is_multisurface), same approach as _is_composite_surface3d. A
# STRUCTURE-wrapped BAG OF SurfaceStructure, not a native LineType
# Multi=True attribute (_line_geometry already handles that case).

_CHBASE_MULTISURFACE_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  DOMAIN
    !!@CRS=EPSG:2056
    Coord2 = COORD 2460000.000 .. 2870000.000, 1045000.000 .. 1310000.000;
    Surface = SURFACE WITH (STRAIGHTS) VERTEX Coord2 WITHOUT OVERLAPS > 0.001;
  TOPIC T =
    STRUCTURE SurfaceStructure =
      Surface : MANDATORY Surface;
    END SurfaceStructure;
    STRUCTURE MultiSurface =
      Surfaces : BAG {1..*} OF SurfaceStructure;
    END MultiSurface;
    CLASS Flaeche =
      Geometrie : MANDATORY MultiSurface;
    END Flaeche;
  END T;
END Foo.
"""

_CHBASE_MULTISURFACE_NO_CRS_MODEL = _CHBASE_MULTISURFACE_MODEL.replace("!!@CRS=EPSG:2056\n    ", "")


def _surface_structure_wire(*points: RawNode) -> RawNode:
    return _wrap("SurfaceStructure", _wrap("Surface", _wrap("SURFACE", _wrap("BOUNDARY", _wrap("POLYLINE", *points)))))


def test_chbase_multisurface_attribute_becomes_place_multipolygon_with_crs():
    builder = _build(_CHBASE_MULTISURFACE_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "Flaeche")
    surface_1 = _surface_structure_wire(
        _coord("2600000.0", "1200000.0"),
        _coord("2600010.0", "1200000.0"),
        _coord("2600010.0", "1200010.0"),
        _coord("2600000.0", "1200000.0"),
    )
    surface_2 = _surface_structure_wire(
        _coord("2600100.0", "1200100.0"),
        _coord("2600110.0", "1200100.0"),
        _coord("2600110.0", "1200110.0"),
        _coord("2600100.0", "1200100.0"),
    )
    obj = XtfObject(
        tid="f-1",
        qualified_class="Foo.T.Flaeche",
        attributes={"Geometrie": [_wrap("Geometrie", _wrap("MultiSurface", _wrap("Surfaces", surface_1, surface_2)))]},
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"]["type"] == "MultiPolygon"
    assert feature["coordRefSys"] == "http://www.opengis.net/def/crs/EPSG/0/2056"
    assert "Geometrie" not in feature["properties"]
    assert len(feature["place"]["coordinates"]) == 2
    assert CONF_CIRCULAR_ARCS not in feature["conformsTo"]


def test_chbase_multisurface_without_resolvable_crs_stays_a_nested_structure_property():
    builder = _build(_CHBASE_MULTISURFACE_NO_CRS_MODEL)
    cls = _resolved_class(builder, "Flaeche")
    surface_1 = _surface_structure_wire(
        _coord("2600000.0", "1200000.0"),
        _coord("2600010.0", "1200000.0"),
        _coord("2600010.0", "1200010.0"),
        _coord("2600000.0", "1200000.0"),
    )
    obj = XtfObject(
        tid="f-2",
        qualified_class="Foo.T.Flaeche",
        attributes={"Geometrie": [_wrap("Geometrie", _wrap("MultiSurface", _wrap("Surfaces", surface_1)))]},
    )
    feature = object_to_feature(obj, cls)
    assert "place" not in feature
    assert "coordRefSys" not in feature
    assert feature["properties"]["Geometrie"]["Surfaces"][0]["Surface"]["type"] == "Polygon"


# --- PointCloud3D -> MultiPoint (RULE #7 exception, synthetic - see
# docs/dev-notes/pointcloud3d-mapping.md) -----------------------------------
#
# Matched by Name ("PointCloud3D") + shape (_is_pointcloud3d), same
# approach as _is_solid3d. Occurrence wire shape (each `Points` element
# wrapped in a `Coord3D` tag around `COORD`) is a REASONABLE, UNVERIFIED
# extrapolation - see the dev-note's "Wire shape" section for why no real
# corpus evidence could settle this either way.

_POINTCLOUD3D_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  DOMAIN
    !!@CRS=EPSG:2056
    Coord3D = COORD 2000000.000 .. 3000000.000, 1000000.000 .. 1400000.000, -1000.000 .. 9000.000;
  TOPIC T =
    STRUCTURE PointCloud3D =
      Points : BAG {1..*} OF Coord3D;
    END PointCloud3D;
    CLASS ACloud =
      Cloud : MANDATORY PointCloud3D;
    END ACloud;
  END T;
END Foo.
"""

_POINTCLOUD3D_NO_CRS_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  DOMAIN
    Coord3D = COORD 2000000.000 .. 3000000.000, 1000000.000 .. 1400000.000, -1000.000 .. 9000.000;
  TOPIC T =
    STRUCTURE PointCloud3D =
      Points : BAG {1..*} OF Coord3D;
    END PointCloud3D;
    CLASS ACloud =
      Cloud : MANDATORY PointCloud3D;
    END ACloud;
  END T;
END Foo.
"""


def _pointcloud3d_wire(*points: RawNode) -> RawNode:
    return _wrap("Cloud", _wrap("PointCloud3D", _wrap("Points", *(_wrap("Coord3D", p) for p in points))))


def test_pointcloud3d_attribute_becomes_place_multipoint_with_crs():
    builder = _build(_POINTCLOUD3D_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ACloud")
    obj = XtfObject(
        tid="c-1",
        qualified_class="Foo.T.ACloud",
        attributes={
            "Cloud": [
                _pointcloud3d_wire(
                    _coord3("2600000.0", "1200000.0", "500.0"),
                    _coord3("2600001.5", "1200002.0", "500.4"),
                )
            ]
        },
    )
    feature = object_to_feature(obj, cls)
    assert feature["place"] == {
        "type": "MultiPoint",
        "coordinates": [[2600000.0, 1200000.0, 500.0], [2600001.5, 1200002.0, 500.4]],
    }
    assert feature["coordRefSys"] == "http://www.opengis.net/def/crs/EPSG/0/2056"
    assert "Cloud" not in feature["properties"]
    assert CONF_POLYHEDRA not in feature["conformsTo"]


def test_pointcloud3d_without_resolvable_crs_stays_a_nested_structure_property():
    builder = _build(_POINTCLOUD3D_NO_CRS_MODEL)
    cls = _resolved_class(builder, "ACloud")
    obj = XtfObject(
        tid="c-2",
        qualified_class="Foo.T.ACloud",
        attributes={"Cloud": [_pointcloud3d_wire(_coord3("2600000.0", "1200000.0", "500.0"))]},
    )
    feature = object_to_feature(obj, cls)
    assert "place" not in feature
    assert "coordRefSys" not in feature
    assert feature["properties"]["Cloud"]["Points"][0]["type"] == "Point"


_SURFACES3D_MODEL = """INTERLIS 2.4;
MODEL Foo AT "http://x" VERSION "1" =
  DOMAIN
    !!@CRS=EPSG:2056
    Coord3D = COORD 2000000.000 .. 3000000.000, 1000000.000 .. 1400000.000, -1000.000 .. 9000.000;
    PlanarRing = SURFACE WITH (STRAIGHTS) VERTEX Coord3D WITHOUT OVERLAPS > 0.001;
  TOPIC T =
    STRUCTURE PlanarSurface3D =
      Geometry : MANDATORY PlanarRing;
    END PlanarSurface3D;
    STRUCTURE Polygon EXTENDS PlanarSurface3D =
    END Polygon;
    STRUCTURE MultiSurface =
      Surfaces : BAG {1..*} OF Polygon;
    END MultiSurface;
    CLASS ASpace =
      Shell : MultiSurface;
    END ASpace;
  END T;
END Foo.
"""


def test_multisurface_of_planar_3d_surfaces_becomes_place_multipolygon():
    builder = _build(_SURFACES3D_MODEL, capture_meta=True)
    cls = _resolved_class(builder, "ASpace")
    ring = _wrap(
        "Geometry",
        _wrap(
            "SURFACE",
            _wrap(
                "BOUNDARY",
                _wrap(
                    "POLYLINE",
                    _coord3("2600000.0", "1200000.0", "500.0"),
                    _coord3("2600010.0", "1200000.0", "500.0"),
                    _coord3("2600005.0", "1200008.0", "505.0"),
                    _coord3("2600000.0", "1200000.0", "500.0"),
                ),
            ),
        ),
    )
    shell = _wrap("Shell", _wrap("MultiSurface", _wrap("Surfaces", _wrap("Polygon", ring))))
    feature = object_to_feature(
        XtfObject(tid="a-1", qualified_class="Foo.T.ASpace", attributes={"Shell": [shell]}), cls
    )
    assert feature["place"]["type"] == "MultiPolygon"
    assert feature["place"]["coordinates"][0][0][2] == [2600005.0, 1200008.0, 505.0]
    assert feature["coordRefSys"] == "http://www.opengis.net/def/crs/EPSG/0/2056"
    assert "Shell" not in feature["properties"]
    shell_type = resolve_attribute(attributes_of(cls)["Shell"]).type_instance
    assert geometry_format("Structure", shell_type, feature_level=True) == "geometry-multipolygon"
