"""Encode parsed XTF values in the XTF 2.3 or the XTF 2.4 wire format (RM23 3.3, RM24 4.3).

A parsed `RawNode` tree keeps the tags of the file it came from. A value is read in either style (the node tells it:
a namespace, a `Model.Topic.Struct` tag, an upper-case geometry tag) and written in the target one. What the target
cannot say raises `NotRepresentable`: nothing is dropped silently.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal

from interlis.builder.forward_refs import SymbolTable
from interlis.builder.repository import ModelRepository
from interlis.convert.ili_version import (
    MULTI_SHAPES,
    MultiShape,
    edge_structure_name,
    edges_attribute_name,
    multi_structure_name,
)
from interlis.metamodel.instance import MetaInstance
from interlis.xtf.parse import RawNode, XtfBasket, XtfObject
from interlis.xtf.schema import ResolvedAttribute, bag_occurrences, inheritance_chain, resolve_attribute

ILI_NS = "http://www.interlis.ch/xtf/2.4/INTERLIS"
GEOMETRY_NS = "http://www.interlis.ch/geometry/1.0"
_MODEL_NS = "http://www.interlis.ch/xtf/2.4/"

# Geometry elements by upper-cased name -> (XTF 2.3 tag, XTF 2.4 `geom:` name); RM23 3.3.11, RM24 4.3.11.
_GEOMETRY = {
    "COORD": ("COORD", "coord"),
    "C1": ("C1", "c1"),
    "C2": ("C2", "c2"),
    "C3": ("C3", "c3"),
    "ARC": ("ARC", "arc"),
    "A1": ("A1", "a1"),
    "A2": ("A2", "a2"),
    "R": ("R", "r"),
    "POLYLINE": ("POLYLINE", "polyline"),
    "SURFACE": ("SURFACE", "surface"),
    "AREA": ("SURFACE", "surface"),  # SURFACE and AREA are coded alike
}
_ONLY_24 = frozenset({"MULTICOORD", "EXTENSIONS", "CUSTOMLINESEGMENT"})
_MULTI = {"MULTIPOLYLINE": "POLYLINE", "MULTISURFACE": "SURFACE"}
_ONLY_23 = frozenset({"LINEATTR"})
_BOUNDARIES = frozenset({"BOUNDARY", "EXTERIOR", "INTERIOR"})


class NotRepresentable(ValueError):
    """The value has no form in the requested XTF encoding."""


@dataclass
class ModelNames:
    """How models name their elements in XTF 2.4, and which namespace they live in.

    A class, structure or association name that two topics of a model share is written `Topic.Name`; any other is
    the bare name (as in the XML schema ili2c derives). `tables` holds the symbol tables of models already built,
    `repository` gives any other one.
    """

    tables: dict[str, SymbolTable] = field(default_factory=dict)
    repository: ModelRepository | None = None
    declared_namespaces: dict[str, str] = field(default_factory=dict)
    bindings: dict[str, list[str]] = field(default_factory=dict)
    """For a model of generic domains, the models giving them their concrete form (see `convert-ili --bind`)."""
    _definitions: dict[str, dict[str, list[str]]] = field(default_factory=dict, init=False, repr=False)

    def namespace(self, model: str) -> str:
        """The XML namespace of `model`: its `XMLNS` clause, else `http://www.interlis.ch/xtf/2.4/<Model>`."""
        return self.declared_namespaces.get(model) or _MODEL_NS + model

    def model_of_namespace(self, namespace: str) -> str:
        for model, declared in self.declared_namespaces.items():
            if declared == namespace:
                return model
        if namespace.startswith(_MODEL_NS) and namespace != ILI_NS:
            return namespace[len(_MODEL_NS) :]
        raise NotRepresentable(f"namespace {namespace} belongs to no known model")

    def table(self, model: str) -> SymbolTable | None:
        if model not in self.tables and self.repository is not None:
            found = self.repository.symbol_table_for(model)
            if found is not None:
                self.tables[model] = found
        return self.tables.get(model)

    def _definitions_of(self, model: str) -> dict[str, list[str]]:
        if model not in self._definitions:
            table = self.table(model)
            if table is None:
                raise NotRepresentable(f"model {model} is not available: pass its directory with --repo")
            found: dict[str, list[str]] = {}
            for instance in table.all_registered():
                kind = getattr(instance, "_qualified_class", "").rsplit(".", 1)[-1]
                qualified = table.qualified_name_of(instance)
                if kind in ("Class", "View") and qualified and qualified.split(".", 1)[0] == model:
                    found.setdefault(qualified.rsplit(".", 1)[-1], []).append(qualified)
            self._definitions[model] = found
        return self._definitions[model]

    def local_name(self, qualified: str) -> str:
        """The XTF 2.4 element name of the class, structure or association `Model[.Topic].Name`."""
        model, *path = qualified.split(".")
        if len(path) == 2 and len(self._definitions_of(model).get(path[1], ())) > 1:
            return ".".join(path)
        return path[-1]

    def qualified_name(self, model: str, local: str) -> str:
        """The `Model[.Topic].Name` the XTF 2.4 element name `local` stands for."""
        if "." in local:
            return f"{model}.{local}"
        candidates = self._definitions_of(model).get(local, [])
        if len(candidates) != 1:
            state = "ambiguous" if candidates else "not defined"
            raise NotRepresentable(f"element {local} of model {model} is {state}: its XTF 2.3 name cannot be told")
        return candidates[0]

    def attribute_namespace(self, qualified_class: str, attribute: str) -> str:
        """The namespace of an attribute element: that of the model first declaring it (maybe on a base class)."""
        model = qualified_class.split(".", 1)[0]
        table = self.table(model)
        found = table.resolve(qualified_class) if table is not None else None
        declaring = model
        # Walk to the base-most declaration: an EXTENDED attribute keeps the namespace of the model that introduced it.
        for level in inheritance_chain(found) if isinstance(found, MetaInstance) else []:
            if any(getattr(a, "Name", None) == attribute for a in getattr(level, "ClassAttribute", None) or []):
                declaring = self._model_of(level) or declaring
        return self.namespace(declaring)

    def _declared(self, qualified_class: str, attribute: str) -> ResolvedAttribute | None:
        """The attribute as declared on the class or its nearest base class that has it."""
        table = self.table(qualified_class.split(".", 1)[0])
        found = table.resolve(qualified_class) if table is not None else None
        for level in inheritance_chain(found) if isinstance(found, MetaInstance) else []:
            for declared in getattr(level, "ClassAttribute", None) or []:
                if getattr(declared, "Name", None) == attribute:
                    return resolve_attribute(declared)
        return None

    def is_oid_attribute(self, qualified_class: str, attribute: str) -> bool:
        """Whether the attribute is declared with an OID type (RM24 4.3.11.18)."""
        kind = self._declared(qualified_class, attribute)
        return kind is not None and (
            bool(getattr(kind.type_instance, "_oid_type", False)) or kind.type_kind == "AnyOIDType"
        )

    def members(self, qualified_class: str, node: RawNode, target: str) -> list[RawNode]:
        """`node`, or one attribute element per value when it holds a `BAG`/`LIST OF` values (RM24 4.3.11.1)."""
        kind = self._declared(qualified_class, node.tag)
        base = getattr(kind.type_instance, "BaseType", None) if kind and kind.type_kind == "MultiValue" else None
        if not isinstance(base, MetaInstance) or base._qualified_class.rsplit(".", 1)[-1] == "Class":
            return [node]
        if target == "2.3":
            raise NotRepresentable(f"{node.tag}: INTERLIS 2.3 has no BAG or LIST of values")
        return [
            value if value is node else replace(value, tag=node.tag, ns="", attrib={})
            for value in bag_occurrences(base, [node])
        ]

    def is_multi_geometry(self, qualified_class: str, attribute: str) -> bool:
        """Whether the attribute is declared MULTIPOLYLINE, MULTISURFACE or MULTIAREA (RM24 3.8)."""
        kind = self._declared(qualified_class, attribute)
        return kind is not None and kind.type_kind == "LineType" and bool(getattr(kind.type_instance, "Multi", False))

    def multi_structures(self, qualified_class: str, attribute: str) -> tuple[MultiShape, str, str] | None:
        """The 2.3 structures (shape, wrapper, part; qualified) standing for an attribute declared MULTI... in 2.4.

        An attribute typed with a MULTI... domain uses the structures made of the domain (named after it), an attribute
        with the type written inline those made of the attribute.
        """
        declared = self._declared(qualified_class, attribute)
        if declared is None or not getattr(declared.type_instance, "Multi", False):
            return None
        if declared.type_kind == "CoordType":
            shape = MULTI_SHAPES["MULTICOORD"]
        else:
            key = {"Surface": "MULTISURFACE", "Area": "MULTIAREA", "Polyline": "MULTIPOLYLINE"}.get(
                str(declared.type_instance.Kind), "DIRECTED MULTIPOLYLINE"
            )
            shape = MULTI_SHAPES[key]
        # A MANDATORY use of a domain is a copy of its type that points to it (`Super`), any other is the type itself.
        found = (
            self._qualified_of(t)
            for t in (declared.type_instance, getattr(declared.type_instance, "Super", None))
            if t is not None
        )
        domain = next((q for q in found if q), None)
        if domain:
            parent, _, name = domain.rpartition(".")
            return shape, domain, f"{parent}.{name}_{shape.part}"
        topic, cls = qualified_class.rsplit(".", 1)
        return (
            shape,
            f"{topic}.{multi_structure_name(cls, attribute, shape.wrapper)}",
            f"{topic}.{multi_structure_name(cls, attribute, shape.part)}",
        )

    def bound_models(self, qualified_class: str) -> list[str]:
        """The bound generic models whose domains the class's attributes use, directly or through a base class."""
        table = self.table(qualified_class.split(".", 1)[0])
        found = table.resolve(qualified_class) if table is not None else None
        models: list[str] = []
        for level in inheritance_chain(found) if isinstance(found, MetaInstance) else []:
            for declared in getattr(level, "ClassAttribute", None) or []:
                resolved = resolve_attribute(declared)
                for candidate in (resolved.type_instance, getattr(resolved.type_instance, "Super", None)):
                    qualified = self._qualified_of(candidate) if candidate is not None else None
                    model = qualified.split(".", 1)[0] if qualified else None
                    if model in self.bindings and model not in models:
                        models.append(model)
        return models

    def concrete_domains(self, generic_model: str, concrete_model: str) -> dict[str, str]:
        """Each generic domain of `generic_model` -> the domain of `concrete_model` that extends it."""
        generic, concrete = self.table(generic_model), self.table(concrete_model)
        if generic is None or concrete is None:
            return {}
        generics = {
            id(i): generic.qualified_name_of(i) for i in generic.all_registered() if getattr(i, "Generic", False)
        }
        return {
            generics[id(base)]: concrete.qualified_name_of(i)
            for i in concrete.all_registered()
            if (base := getattr(i, "Super", None)) is not None and id(base) in generics
        }

    def _model_of(self, instance: MetaInstance) -> str | None:
        qualified = self._qualified_of(instance)
        return qualified.split(".", 1)[0] if qualified else None

    def _qualified_of(self, instance: MetaInstance) -> str | None:
        loaded = self.repository.loaded_models().values() if self.repository is not None else ()
        for table in (*self.tables.values(), *loaded):
            qualified = table.qualified_name_of(instance)
            if qualified:
                return qualified
        return None


def _chosen_model(basket: XtfBasket, generic: str, names: ModelNames, what: str) -> str:
    """The concrete model `basket`'s `ili:domains` selects for the generic model `generic`."""
    chosen = next(
        (v.split(".", 1)[0] for k, v in (basket.domains or {}).items() if k.split(".", 1)[0] == generic), None
    )
    if chosen is None and len(names.bindings[generic]) == 1:  # one concrete model: nothing to choose (RM24 3.8.8)
        chosen = names.bindings[generic][0]
    if chosen is None or chosen not in names.bindings[generic]:
        raise NotRepresentable(
            f"basket {basket.bid}: {what} uses the generic domains of {generic}, and its ili:domains chooses none "
            f"of {', '.join(names.bindings[generic]) or 'any known concrete model (--repo or --bind names them)'}"
        )
    return chosen


def _rename_nodes(nodes: list[RawNode], rename) -> list[RawNode]:
    """`nodes` with `rename(tag) -> tag` applied to every qualified element name below them."""
    return [
        replace(n, tag=rename(n.tag) if "." in n.tag else n.tag, children=_rename_nodes(n.children, rename))
        for n in nodes
    ]


def bound_class_23(obj: XtfObject, basket: XtfBasket, names: ModelNames) -> XtfObject:
    """The object, and the structure values in it, under the extensions its basket's concrete domain selects.

    2.4 names the concrete coordinate domain in the basket's `ili:domains`; the 2.3 model made from it (`convert-ili`
    with bindings) carries it as a specialization of the class (`<Class>_<ConcreteModel>`) instead.
    """
    if not names.bindings or not obj.qualified_class:
        return obj

    def rename(tag: str) -> str:
        bound = names.bound_models(tag)
        return f"{tag}_{_chosen_model(basket, bound[0], names, tag)}" if bound else tag

    attributes = {k: _rename_nodes(v, rename) for k, v in obj.attributes.items()}
    return replace(obj, qualified_class=rename(obj.qualified_class), attributes=attributes)


def unbound_classes_24(basket: XtfBasket, names: ModelNames) -> XtfBasket:
    """The basket with each `<Class>_<ConcreteModel>` back under `<Class>`, its `ili:domains` set to match."""
    if not names.bindings:
        return basket
    domains = dict(basket.domains or {})

    def rename(tag: str) -> str:
        for generic, concretes in names.bindings.items():
            for concrete in concretes:
                base = tag[: -len(concrete) - 1]
                if tag.endswith(f"_{concrete}") and base and generic in names.bound_models(base):
                    chosen = names.concrete_domains(generic, concrete)
                    if any(domains.get(k, v) != v for k, v in chosen.items()):
                        raise NotRepresentable(f"basket {basket.bid}: its objects use two concrete models of {generic}")
                    domains.update(chosen)
                    return base
        return tag

    objects = [
        replace(
            obj,
            qualified_class=rename(obj.qualified_class) if obj.qualified_class else obj.qualified_class,
            attributes={k: _rename_nodes(v, rename) for k, v in obj.attributes.items()},
        )
        for obj in basket.objects
    ]
    return replace(basket, objects=objects, domains=domains or None)


def recode_attributes(
    attributes: dict[str, list[RawNode]], target: str, names: ModelNames, owner: str
) -> dict[str, list[RawNode]]:
    """The attributes of an object of class `owner`, re-coded as `target`; line attributes change shape.

    XTF 2.3 gives each polyline of a boundary its `LINEATTR` structure. XTF 2.4 has none, so the surface keeps its
    whole boundary and the pieces follow in the list attribute `<Attribute>_Lines` (the structure
    `<Class>_<Attribute>_SurfaceEdge` of the converted model, a proposal after RM23's `SurfaceEdge`); back to 2.3 the
    list gives the polylines their `LINEATTR` again.
    """
    attributes = {
        name: [v for n in nodes for v in names.members(owner, replace(n, tag=name), target)]
        for name, nodes in attributes.items()
    }
    if target == "2.3":
        return _with_line_attributes_23(attributes, names, owner)
    out: dict[str, list[RawNode]] = {}
    for name, nodes in attributes.items():
        edges: list[RawNode] = []
        recoded = []
        for node in nodes:
            unwrapped = _multi_from_structures(node, names, owner, name)
            if unwrapped is not None:
                recoded.append(unwrapped)
                continue
            plain, pieces = _without_line_attributes(replace(node, tag=name))
            recoded.append(recode_attribute(plain, "2.4", names, owner))
            edges.extend(_edge_24(piece, names, owner, name) for piece in pieces)
        out[name] = recoded
        if edges:
            model = owner.split(".", 1)[0]
            out[edges_attribute_name(name)] = [
                RawNode(edges_attribute_name(name), None, {}, edges, ns=names.namespace(model))
            ]
    return out


def _without_line_attributes(node: RawNode) -> tuple[RawNode, list[tuple[RawNode, RawNode]]]:
    """The attribute without the `LINEATTR` of its polylines, and each (structure value, polyline) it had."""
    pieces: list[tuple[RawNode, RawNode]] = []

    def strip(polyline: RawNode) -> RawNode:
        first = polyline.children[0] if polyline.children else None
        if first is None or first.tag.upper() != "LINEATTR":
            return polyline
        if not first.children:
            raise NotRepresentable("a LINEATTR without a structure value")
        plain = replace(polyline, children=polyline.children[1:])
        pieces.append((first.children[0], plain))
        return plain

    def walk(item: RawNode) -> RawNode:
        if item.tag.upper() == "POLYLINE" and not item.ns:
            return strip(item)
        return replace(item, children=[walk(c) for c in item.children])

    return walk(node), pieces


def _edge_24(piece: tuple[RawNode, RawNode], names: ModelNames, owner: str, attribute: str) -> RawNode:
    """One `<Class>_<Attribute>_SurfaceEdge`: the line (`Geometry`) and the structure of its line attributes."""
    structure, polyline = piece
    model, topic, cls = owner.split(".")[0], ".".join(owner.split(".")[:-1]), owner.rsplit(".", 1)[-1]
    namespace = names.namespace(model)
    line = RawNode("Geometry", None, {}, [_recode_geometry(polyline, "2.4")], ns=namespace)
    attributes = RawNode("LineAttrs", None, {}, [_recode_child(structure, "2.4", names)], ns=namespace)
    tag = names.local_name(f"{topic}.{edge_structure_name(cls, attribute)}")
    return RawNode(tag, None, {}, [line, attributes], ns=namespace)


def _with_line_attributes_23(
    attributes: dict[str, list[RawNode]], names: ModelNames, owner: str
) -> dict[str, list[RawNode]]:
    cls = owner.rsplit(".", 1)[-1]
    lists = {
        edges_attribute_name(name): name
        for name in attributes
        if (found := attributes.get(edges_attribute_name(name)))
        and all(c.tag.rsplit(".", 1)[-1] == edge_structure_name(cls, name) for n in found for c in n.children)
    }
    out: dict[str, list[RawNode]] = {}
    for name, nodes in attributes.items():
        if name in lists:
            continue
        structures = names.multi_structures(owner, name)
        if structures is not None:
            out[name] = [_multi_structure_23(n, *structures) for n in nodes]
            continue
        recoded = [recode_attribute(n, "2.3", names, owner) if is_24(n) else n for n in nodes]
        edges = attributes.get(edges_attribute_name(name)) if edges_attribute_name(name) in lists else None
        if edges and recoded:
            recoded[0] = _give_line_attributes(recoded[0], edges[0], names)
        out[name] = recoded
    return out


def _multi_structure_23(node: RawNode, shape: MultiShape, wrapper: str, part: str) -> RawNode:
    """A MULTI... value (2.4) as the generated structures: wrapper, list, one structure per part."""
    multi = node.children[0] if node.children else None
    parts = [] if multi is None else multi.children if multi.tag.lower().startswith("multi") else [multi]
    structures = [
        RawNode(part, None, {}, [RawNode(shape.member, None, {}, [_recode_geometry(item, "2.3")])]) for item in parts
    ]
    return replace(
        node,
        ns="",
        attrib={},
        text=None,
        children=[RawNode(wrapper, None, {}, [RawNode(shape.items, None, {}, structures)])],
    )


_MULTI_ELEMENT = {
    "MultiSurface": "multisurface",
    "MultiArea": "multisurface",
    "MultiLine": "multipolyline",
    "MultiDirectedLine": "multipolyline",
    "MultiPoint": "multicoord",
}


def _wrapper_shape(wrapper: RawNode, cls: str, name: str) -> MultiShape | None:
    """The shape a generated wrapper structure has, told by its name and its parts' (`None`: not a generated one)."""
    local = wrapper.tag.rsplit(".", 1)[-1]
    for shape in MULTI_SHAPES.values():
        items = next((c for c in wrapper.children if c.tag == shape.items), None)
        if items is None or len(wrapper.children) != 1:
            continue
        parts = {p.tag.rsplit(".", 1)[-1] for p in items.children}
        inline = local == multi_structure_name(cls, name, shape.wrapper) and parts <= {
            multi_structure_name(cls, name, shape.part)
        }
        of_domain = bool(parts) and parts == {f"{local}_{shape.part}"}
        if inline or of_domain:
            return shape
    return None


def _multi_from_structures(node: RawNode, names: ModelNames, owner: str, name: str) -> RawNode | None:
    """The inverse of `_multi_structure_23`, found by the generated structures' names; `None` if it is not one."""
    wrapper = node.children[0] if len(node.children) == 1 and not node.ns else None
    shape = _wrapper_shape(wrapper, owner.rsplit(".", 1)[-1], name) if wrapper is not None else None
    if wrapper is None or shape is None:
        return None
    items = next((c for c in wrapper.children if c.tag == shape.items), None)
    geometries = []
    for part in items.children if items is not None else []:
        member = next((c for c in part.children if c.tag == shape.member and c.children), None)
        if member is None:
            raise NotRepresentable(f"a part of {name} has no {shape.member}")
        geometries.append(_recode_geometry(member.children[0], "2.4"))
    multi = RawNode(_MULTI_ELEMENT[shape.wrapper], None, {}, geometries, ns=GEOMETRY_NS)
    return RawNode(name, None, {}, [multi], ns=names.attribute_namespace(owner, name))


def is_24(node: RawNode) -> bool:
    """Whether the value was read from an XTF 2.4 file (an element in a namespace)."""
    return bool(node.ns) or any(is_24(child) for child in node.children)


def _give_line_attributes(attribute: RawNode, edges: RawNode, names: ModelNames) -> RawNode:
    """The surface attribute (2.3 form) with the `LINEATTR` of each piece, the pieces being the boundary."""
    surface = next((c for c in attribute.children if c.tag.upper() == "SURFACE"), None)
    if surface is None:
        raise NotRepresentable(f"{attribute.tag} has line attributes but is not a surface")
    polylines = [_polyline_of_edge(edge, names) for edge in edges.children]
    boundaries: list[list[RawNode]] = []
    for polyline in polylines:
        if not boundaries or _is_closed(boundaries[-1]):
            boundaries.append([])
        if boundaries[-1] and _start_point(polyline) != _end_point(boundaries[-1][-1].children[-1]):
            raise NotRepresentable("the pieces of a boundary do not join end to start")
        boundaries[-1].append(polyline)
    if not all(_is_closed(b) for b in boundaries):
        raise NotRepresentable("the pieces of a boundary do not close")
    rings = [_signature(_join([_without_lineattr(p) for p in b])) for b in boundaries]
    if rings != [_signature(_join(list(b.children))) for b in surface.children]:
        raise NotRepresentable(f"the pieces in {edges.tag} are not the boundary of {attribute.tag}")
    rebuilt = [replace(old, children=group) for old, group in zip(surface.children, boundaries)]
    return replace(attribute, children=[replace(surface, children=rebuilt)])


def _polyline_of_edge(edge: RawNode, names: ModelNames) -> RawNode:
    line = next((c for c in edge.children if c.tag == "Geometry"), None)
    attributes = next((c for c in edge.children if c.tag == "LineAttrs"), None)
    if line is None or not line.children or attributes is None or not attributes.children:
        raise NotRepresentable(f"{edge.tag} has no Geometry and LineAttrs")
    polyline = _recode_geometry(line.children[0], "2.3")
    value = _recode_child(attributes.children[0], "2.3", names)
    return replace(polyline, children=[RawNode("LINEATTR", None, {}, [value]), *polyline.children])


def _without_lineattr(polyline: RawNode) -> RawNode:
    return replace(polyline, children=[c for c in polyline.children if c.tag.upper() != "LINEATTR"])


def _start_point(polyline: RawNode) -> tuple[Decimal, ...]:
    first = next(c for c in polyline.children if c.tag.upper() != "LINEATTR")
    return _end_point(first)


def _is_closed(boundary: list[RawNode]) -> bool:
    return _start_point(boundary[0]) == _end_point(boundary[-1].children[-1])


def _signature(node: RawNode) -> tuple:
    return (node.tag.lower(), node.text, tuple(_signature(c) for c in node.children))


def recode_attribute(node: RawNode, target: str, names: ModelNames, owner: str) -> RawNode:
    """An attribute of an object of class `owner` (`Model.Topic.Class`) and its value, as `target` ("2.3"/"2.4")."""
    namespace = names.attribute_namespace(owner, node.tag) if target == "2.4" else ""
    return _recode_value(node, target, names, namespace, owner)


def _recode_value(node: RawNode, target: str, names: ModelNames, namespace: str, owner: str = "") -> RawNode:
    attrib, text = _attributes(node, target), node.text
    if target == "2.4" and "OID" in node.attrib and not node.children:
        text = attrib.pop("OID")  # RM23 3.3.11.16 `<A OID="x"/>` is RM24 4.3.11.18 `<A>x</A>`
    elif target == "2.3" and owner and text and not node.children and names.is_oid_attribute(owner, node.tag):
        attrib["OID"], text = text, None
    out = replace(node, ns=namespace, attrib=attrib, text=text, children=[])
    multi = target == "2.3" and bool(owner) and names.is_multi_geometry(owner, node.tag)
    out.children = [_recode_child(child, target, names, multi) for child in node.children]
    return out


_XML_ATTRIBUTES = {
    "REF": ("REF", "ref"),
    "BID": ("BID", "bid"),
    "ORDER_POS": ("ORDER_POS", "order_pos"),
    "OID": ("OID", "OID"),
}


def _attributes(node: RawNode, target: str) -> dict[str, str]:
    """XML attributes: `REF`/`BID`/`ORDER_POS` of XTF 2.3 are `ili:ref`/`ili:bid`/`ili:order_pos` of XTF 2.4.

    An `OID` is passed on as is: `_recode_value` turns it into text content.
    """
    out: dict[str, str] = {}
    for key, value in node.attrib.items():
        local = key.rsplit("}", 1)[-1]
        names_23_24 = _XML_ATTRIBUTES.get(local.upper())
        if names_23_24 is None:
            raise NotRepresentable(f"attribute {key} of element {node.tag} has no encoding rule")
        if local.upper() == "OID":
            out["OID"] = value
        else:
            out[f"{{{ILI_NS}}}{names_23_24[1]}" if target == "2.4" else names_23_24[0]] = value
    return out


def _recode_child(node: RawNode, target: str, names: ModelNames, multi: bool = False) -> RawNode:
    """An element below an attribute element: a geometry or a structure."""
    if node.ns == GEOMETRY_NS or (not node.ns and "." not in node.tag and node.tag.upper() in _GEOMETRY):
        return _recode_geometry(node, target, multi)
    qualified = names.qualified_name(names.model_of_namespace(node.ns), node.tag) if node.ns else node.tag
    model = qualified.split(".", 1)[0]
    out = replace(
        node,
        tag=names.local_name(qualified) if target == "2.4" else qualified,
        ns=names.namespace(model) if target == "2.4" else "",
        attrib=_attributes(node, target),
        children=[],
    )
    for member in (value for child in node.children for value in names.members(qualified, child, target)):
        member_ns = names.attribute_namespace(qualified, member.tag) if target == "2.4" else ""
        out.children.append(_recode_value(member, target, names, member_ns, qualified))
    return out


def _recode_geometry(node: RawNode, target: str, multi: bool = False) -> RawNode:
    """A geometry value in the target encoding; `multi` tells that the attribute is declared MULTI* (2.4 only)."""
    key = node.tag.upper()
    if key in _ONLY_24 and target == "2.3":
        raise NotRepresentable(f"{node.tag} exists only in XTF 2.4")
    if key in _MULTI and target == "2.3":
        if multi:
            raise NotRepresentable(f"{node.tag} of a MULTI* attribute has no XTF 2.3 form")
        return _clipped_23(node)
    if key in ("POLYLINE", "SURFACE", "AREA") and target == "2.4" and _is_clipped(node):
        return _multi_24(node)
    if key in _ONLY_23 and target == "2.4":
        raise NotRepresentable(f"{node.tag} (line attributes) exists only in XTF 2.3: not dropped")
    if key in ("SURFACE", "AREA"):
        return _recode_surface(node, target)
    if key in _ONLY_24 or key in _ONLY_23 or key in _MULTI:
        tag, namespace = (key.lower() if target == "2.4" else key), GEOMETRY_NS if target == "2.4" else ""
    elif key in _GEOMETRY:
        tag, namespace = _GEOMETRY[key][1 if target == "2.4" else 0], GEOMETRY_NS if target == "2.4" else ""
    else:
        raise NotRepresentable(f"geometry element {node.tag} is not known")
    return replace(
        node, tag=tag, ns=namespace, attrib={}, children=[_recode_geometry(c, target) for c in node.children]
    )


def _is_clipped(node: RawNode) -> bool:
    """Whether the 2.3 `POLYLINE`/`SURFACE` holds `CLIPPED` pieces of a data extract (RM23 3.3.11.12-13)."""
    pieces = [c.tag.upper() == "CLIPPED" for c in node.children]
    if any(pieces) and not all(pieces):
        raise NotRepresentable(f"{node.tag} mixes CLIPPED pieces with other content")
    return any(pieces)


def _multi_24(node: RawNode) -> RawNode:
    """RM24 4.3.6: a data extract carries `multipolyline`/`multisurface` where the model says POLYLINE/SURFACE."""
    single = node.tag.upper() != "POLYLINE"
    parts = [
        (
            _recode_surface(replace(piece, tag="SURFACE"), "2.4")
            if single
            else replace(
                piece,
                tag="polyline",
                ns=GEOMETRY_NS,
                attrib={},
                children=[_recode_geometry(c, "2.4") for c in piece.children],
            )
        )
        for piece in node.children
    ]
    return replace(node, tag="multisurface" if single else "multipolyline", ns=GEOMETRY_NS, attrib={}, children=parts)


def _clipped_23(node: RawNode) -> RawNode:
    """The inverse of `_multi_24`: each part of the extract becomes one `CLIPPED` piece."""
    single = node.tag.upper() == "MULTISURFACE"
    pieces = []
    for part in node.children:
        recoded = _recode_geometry(part, "2.3")
        pieces.append(replace(recoded, tag="CLIPPED", ns="", attrib={}))
    return replace(node, tag="SURFACE" if single else "POLYLINE", ns="", attrib={}, children=pieces)


def _recode_surface(node: RawNode, target: str) -> RawNode:
    """`SURFACE`/`BOUNDARY` (2.3) <-> `surface`/`exterior`/`interior` (2.4); the outer boundary comes first in both.

    A boundary is a run of polylines in 2.3 and one polyline in 2.4 (RM23 3.3.11.13, RM24 4.3.11.15): the run is
    joined, which only drops the points where it had been divided.
    """
    boundaries = [c for c in node.children if c.tag.upper() in _BOUNDARIES]
    if len(boundaries) != len(node.children):
        raise NotRepresentable(f"{node.tag} holds an element that is not a boundary")
    namespace = GEOMETRY_NS if target == "2.4" else ""
    children = []
    for index, boundary in enumerate(boundaries):
        polylines = [_recode_geometry(c, target) for c in boundary.children]
        if target == "2.4":
            tag, polylines = ("exterior" if index == 0 else "interior"), [_join(polylines)]
        else:
            tag = "BOUNDARY"
        children.append(replace(boundary, tag=tag, ns=namespace, attrib={}, children=polylines))
    return replace(node, tag="surface" if target == "2.4" else "SURFACE", ns=namespace, attrib={}, children=children)


def _join(polylines: list[RawNode]) -> RawNode:
    """One polyline from consecutive ones: each starts where the previous one ended."""
    segments = list(polylines[0].children)
    for polyline in polylines[1:]:
        start, *rest = polyline.children
        if _end_point(start) != _end_point(segments[-1]):
            raise NotRepresentable("the polylines of a boundary do not join end to start")
        segments.extend(rest)
    return replace(polylines[0], children=segments)


def _end_point(segment: RawNode) -> tuple[Decimal, ...]:
    """The point a segment ends at: a `coord`'s, or an `arc`'s `c1`..`c3`."""
    axes = ("c1", "c2", "c3")
    parts = [c for c in segment.children if c.tag.lower() in axes] if segment.tag.lower() == "arc" else segment.children
    return tuple(Decimal(p.text or "0") for p in parts)
