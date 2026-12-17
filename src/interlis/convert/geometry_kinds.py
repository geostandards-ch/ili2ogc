"""Which INTERLIS attributes `convert-jsonfg` writes as a feature geometry, and their OGC API Schemas `format`."""

from interlis.metamodel.instance import MetaInstance
from interlis.xtf.schema import ResolvedAttribute, attributes_of, line_allows_arcs, resolve_attribute

GEOMETRY_KINDS = {"CoordType", "LineType"}


def _primary_geometry_values(attributes: dict) -> dict[str, str]:
    """`attribute name -> lower-cased value` of every `!!@primaryGeometry` meta-attribute among `attributes`."""
    values: dict[str, str] = {}
    for name, attr in attributes.items():
        for mark in getattr(attr, "MetaAttribute", None) or []:
            if mark.Name == "primaryGeometry":
                values[name] = str(mark.Value).strip().lower()
    return values


def designated_primary_geometry(attributes: dict) -> str | None:
    """The attribute marked `!!@primaryGeometry=true` (OGC 24-017r1 SS7.3.8), `None` unless exactly one is."""
    marked = [name for name, value in _primary_geometry_values(attributes).items() if value == "true"]
    return marked[0] if len(marked) == 1 else None


def primary_geometry_problems(attributes: dict, geometry_names: set[str]) -> list[tuple[str, str]]:
    """`(attribute, why)` for each ignored `!!@primaryGeometry`: several `true`, not true/false, not a geometry."""
    values = _primary_geometry_values(attributes)
    problems = []
    marked = [name for name, value in values.items() if value == "true"]
    if len(marked) > 1:
        problems.append(
            (marked[0], f"{', '.join(marked)} are all marked !!@primaryGeometry=true (only one allowed): ignored")
        )
    for name, value in values.items():
        if value not in ("true", "false"):
            problems.append((name, f"!!@primaryGeometry={value} is neither true nor false: ignored"))
        elif value == "true" and name not in geometry_names:
            problems.append((name, "!!@primaryGeometry=true on an attribute that is not a geometry: ignored"))
    return problems


def is_solid3d(type_instance: MetaInstance | None) -> bool:
    """Whether `type_instance` is (an occurrence of) `Geometry3D_V2.Solid3D`.

    The 3D structures are matched by Name and shape, not by qualified model path: a type of an imported
    model is not registered in the symbol table of the model being built.
    """
    return (
        isinstance(type_instance, MetaInstance)
        and getattr(type_instance, "Kind", None) == "Structure"
        and getattr(type_instance, "Name", None) == "Solid3D"
        and "OuterShell" in attributes_of(type_instance)
    )


def is_curve3d(type_instance: MetaInstance | None) -> bool:
    """Whether `type_instance` is `Geometry3D_V2.PolylineStraight3D` or `.CompositeCurve3D`.

    `Pipe3D` (`EXTENDS CompositeCurve3D`) has no JSON-FG target and is excluded by its own `Name`.
    """
    if not isinstance(type_instance, MetaInstance) or getattr(type_instance, "Kind", None) != "Structure":
        return False
    name = getattr(type_instance, "Name", None)
    attrs = attributes_of(type_instance)
    if name == "PolylineStraight3D":
        return "Geometry" in attrs
    if name == "CompositeCurve3D":
        return "Simplified" in attrs
    return False


def is_composite_surface3d(type_instance: MetaInstance | None) -> bool:
    """Whether `type_instance` is `Geometry3D_V2.Tin3D`/`.SurfaceShell3D`/`.CompositeSurface3D`, standing alone.

    A `SurfaceShell3D` nested inside `Solid3D.OuterShell`/`.InnerShells` is part of the solid, not a geometry.
    """
    return (
        isinstance(type_instance, MetaInstance)
        and getattr(type_instance, "Kind", None) == "Structure"
        and getattr(type_instance, "Name", None) in {"Tin3D", "SurfaceShell3D", "CompositeSurface3D"}
        and "Simplified" in attributes_of(type_instance)
    )


def is_multisurface(type_instance: MetaInstance | None) -> bool:
    """Whether `type_instance` is a `MultiSurface`: a STRUCTURE wrapping a `Surfaces` collection of surfaces.

    This is the CHBase convention for a multi-part surface, also followed by 3D city models.
    """
    return (
        isinstance(type_instance, MetaInstance)
        and getattr(type_instance, "Kind", None) == "Structure"
        and getattr(type_instance, "Name", None) == "MultiSurface"
        and "Surfaces" in attributes_of(type_instance)
    )


def multisurface_member(type_instance: MetaInstance) -> tuple[str, ResolvedAttribute] | None:
    """The line attribute of a `MultiSurface` element and its name, or `None`.

    CHBase names it `Surface`; an extension of `Geometry3D_V2.PlanarSurface3D` inherits it as `Geometry`.
    """
    surfaces = attributes_of(type_instance).get("Surfaces")
    collection = resolve_attribute(surfaces).type_instance if surfaces is not None else None
    element = getattr(collection, "BaseType", None)
    if not isinstance(element, MetaInstance):
        return None
    for name in ("Surface", "Geometry"):
        attr = attributes_of(element).get(name)
        resolved = resolve_attribute(attr) if attr is not None else None
        if resolved is not None and resolved.type_kind == "LineType":
            return name, resolved
    return None


def is_pointcloud3d(type_instance: MetaInstance | None) -> bool:
    """Whether `type_instance` is (an occurrence of) `Geometry3D_V2.PointCloud3D`."""
    return (
        isinstance(type_instance, MetaInstance)
        and getattr(type_instance, "Kind", None) == "Structure"
        and getattr(type_instance, "Name", None) == "PointCloud3D"
        and "Points" in attributes_of(type_instance)
    )


_FORMAT_OF_TYPE = {
    "Point": "geometry-point",
    "MultiPoint": "geometry-multipoint",
    "LineString": "geometry-linestring",
    "MultiLineString": "geometry-multilinestring",
    "Polygon": "geometry-polygon",
    "MultiPolygon": "geometry-multipolygon",
}
_CURVED_TYPES = {
    (False, False): ("CircularString", "CompoundCurve"),
    (False, True): ("CurvePolygon",),
    (True, False): ("MultiCurve",),
    (True, True): ("MultiSurface",),
}


def geometry_types(kind: str | None, instance: MetaInstance | None, *, feature_level: bool) -> frozenset[str]:
    """The JSON-FG geometry types `convert-jsonfg` can write for an attribute; empty for a non-geometry one.

    COORD and line types are geometries at any depth; the 3D structures only as feature attributes (`feature_level`).
    A line type admitting ARCS may also yield a curve type.
    """
    multi = bool(getattr(instance, "Multi", False))
    if kind == "CoordType":
        return frozenset({"MultiPoint" if multi else "Point"})
    if kind == "LineType":
        surface = getattr(instance, "Kind", None) in ("Surface", "Area")
        straight = (
            ("MultiPolygon" if multi else "Polygon") if surface else ("MultiLineString" if multi else "LineString")
        )
        curved = _CURVED_TYPES[(multi, surface)] if line_allows_arcs(instance) else ()
        return frozenset({straight, *curved})
    if not feature_level:
        return frozenset()
    if is_curve3d(instance):
        return frozenset({"LineString"})
    if is_composite_surface3d(instance):
        return frozenset({"MultiPolygon"})
    if is_pointcloud3d(instance):
        return frozenset({"MultiPoint"})
    if is_solid3d(instance):
        return frozenset({"Polyhedron"})
    if is_multisurface(instance):
        member = multisurface_member(instance)
        if member is not None and not line_allows_arcs(member[1].type_instance):
            return frozenset({"MultiPolygon"})
        return frozenset({"MultiPolygon", "MultiSurface"})
    return frozenset()


def geometry_format(kind: str | None, instance: MetaInstance | None, *, feature_level: bool) -> str | None:
    """The OGC API Schemas `format` of a geometry attribute, or `None` for any other attribute.

    The OGC list only names the plain GeoJSON types, so any other (or mixed) set of types is `geometry-any`.
    """
    types = geometry_types(kind, instance, feature_level=feature_level)
    if not types:
        return None
    return (
        _FORMAT_OF_TYPE[next(iter(types))]
        if len(types) == 1 and next(iter(types)) in _FORMAT_OF_TYPE
        else "geometry-any"
    )
