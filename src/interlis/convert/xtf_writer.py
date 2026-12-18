"""Write an `XtfTransfer` as XTF 2.3 text, the reverse of `xtf/parse.py`.

`render_xtf` serializes a transfer as is; `write_view_basket` evaluates a VIEW TOPIC's views into one new basket.
"""

import io
from collections.abc import Sequence
from dataclasses import replace
from xml.etree import ElementTree as ET
from xml.sax.saxutils import XMLGenerator
from xml.sax.xmlreader import AttributesNSImpl

from interlis.builder.forward_refs import SymbolTable
from interlis.builder.repository import ModelRepository
from interlis.convert.ili_version import edges_attribute_name
from interlis.convert.jsonfg import UnmappedValue, evaluate_view_objects
from interlis.convert.xtf_encoding import (
    GEOMETRY_NS,
    ILI_NS,
    ModelNames,
    NotRepresentable,
    bound_class_23,
    recode_attributes,
    unbound_classes_24,
)
from interlis.metamodel.instance import MetaInstance
from interlis.xtf.parse import RawNode, XtfBasket, XtfModelRef, XtfObject, XtfTransfer

_XTF23_NAMESPACE = "http://www.interlis.ch/INTERLIS2.3"


def _raw_node_to_element(node: RawNode, *, tag: str) -> ET.Element:
    """`RawNode` -> its element, with `tag` overriding `node.tag` at THIS level only.

    Needed for VIEW-renamed attributes: the re-keyed `RawNode` still carries the source attribute's tag.
    Nested children keep their own tags.
    """
    elem = ET.Element(tag, dict(node.attrib))
    if node.text is not None:
        elem.text = node.text
    for child in node.children:
        elem.append(_raw_node_to_element(child, tag=child.tag))
    return elem


def _object_element(obj: XtfObject, attr_order: list[str] | None) -> ET.Element:
    """One `XtfObject` -> its `<Model.Topic.Class TID="...">` element.

    `attr_order` overrides the dict order (the XSD sequence for VIEW classes); attributes with no value are skipped.
    """
    attrib = {"TID": obj.tid} if obj.tid is not None else {}
    elem = ET.Element(obj.qualified_class, attrib)
    for name in attr_order if attr_order is not None else list(obj.attributes):
        for node in obj.attributes.get(name, []):
            elem.append(_raw_node_to_element(node, tag=name))
    return elem


def _basket_element(basket: XtfBasket, attr_order_by_class: dict[str, list[str]] | None) -> ET.Element:
    attrib = {"BID": basket.bid}
    if basket.kind is not None:
        attrib["KIND"] = basket.kind
    if basket.endstate is not None:
        attrib["ENDSTATE"] = basket.endstate
    if basket.consistency is not None:
        attrib["CONSISTENCY"] = basket.consistency
    elem = ET.Element(basket.qualified_topic, attrib)
    for obj in basket.objects:
        order = (attr_order_by_class or {}).get(obj.qualified_class)
        elem.append(_object_element(obj, order))
    return elem


def render_xtf(
    transfer: XtfTransfer,
    *,
    attr_order_by_class: dict[str, list[str]] | None = None,
    encoding: str = "2.3",
    names: ModelNames | None = None,
) -> str:
    """Serialize `transfer` as XTF `encoding` ("2.3" or "2.4") wire text.

    `attr_order_by_class` (keyed by `XtfObject.qualified_class`) overrides attribute order for VIEW-derived classes.
    XTF 2.4 names elements by model, so it needs `names`; a value read from an XTF 2.4 file needs them in 2.3 too.
    Raises `NotRepresentable` for a value the encoding cannot carry.
    """
    if encoding == "2.4":
        if names is None:
            raise NotRepresentable("XTF 2.4 names its elements by model: the models are needed")
        return _render_xtf24(transfer, attr_order_by_class or {}, names)
    if names is not None:
        transfer = _in_23(transfer, names)
    root = ET.Element("TRANSFER", {"xmlns": _XTF23_NAMESPACE})
    header = ET.SubElement(root, "HEADERSECTION", {"VERSION": "2.3"})
    if transfer.sender is not None:
        header.set("SENDER", transfer.sender)
    models_elem = ET.SubElement(header, "MODELS")
    for model in transfer.models:
        model_attrib = {"NAME": model.name}
        if model.version is not None:
            model_attrib["VERSION"] = model.version
        if model.uri is not None:
            model_attrib["URI"] = model.uri
        ET.SubElement(models_elem, "MODEL", model_attrib)
    data = ET.SubElement(root, "DATASECTION")
    for basket in transfer.baskets:
        data.append(_basket_element(basket, attr_order_by_class))
    return '<?xml version="1.0" encoding="UTF-8"?>' + ET.tostring(root, encoding="unicode")


def _in_23(transfer: XtfTransfer, names: ModelNames) -> XtfTransfer:
    """`transfer` with the values read from an XTF 2.4 file re-coded as XTF 2.3."""
    baskets = []
    for basket in transfer.baskets:
        objects = [
            (
                bound_class_23(
                    replace(obj, attributes=recode_attributes(obj.attributes, "2.3", names, obj.qualified_class)),
                    basket,
                    names,
                )
                if obj.qualified_class
                else obj
            )
            for obj in basket.objects
        ]
        baskets.append(replace(basket, objects=objects))
    return replace(transfer, baskets=baskets)


class _Xtf24Writer:
    """Streams XTF 2.4 text: one prefix per namespace, declared on the root or on the first element using it."""

    def __init__(self, names: ModelNames):
        self.names = names
        self.out = io.StringIO()
        self.gen = XMLGenerator(self.out, encoding="UTF-8", short_empty_elements=True)
        self.prefixes = {ILI_NS: "ili", GEOMETRY_NS: "geom"}

    def prefix(self, namespace: str) -> tuple[str, bool]:
        """The prefix of `namespace` and whether it is new (to be declared on the element being started)."""
        if namespace in self.prefixes:
            return self.prefixes[namespace], False
        model = self.names.model_of_namespace(namespace)
        self.prefixes[namespace] = model
        return model, True

    def start(self, namespace: str, local: str, attributes: dict[str, str] | None = None) -> list[str]:
        declared = []
        prefix, new = self.prefix(namespace)
        if new:
            self.gen.startPrefixMapping(prefix, namespace)
            declared.append(prefix)
        values, qnames = {}, {}
        for key, value in (attributes or {}).items():
            attr_ns, _, attr_local = key[1:].partition("}") if key.startswith("{") else ("", "", key)
            attr_prefix = ""
            if attr_ns:
                attr_prefix, attr_new = self.prefix(attr_ns)
                if attr_new:
                    self.gen.startPrefixMapping(attr_prefix, attr_ns)
                    declared.append(attr_prefix)
            values[(attr_ns or None, attr_local)] = value
            qnames[(attr_ns or None, attr_local)] = f"{attr_prefix}:{attr_local}" if attr_prefix else attr_local
        self.gen.startElementNS((namespace, local), f"{prefix}:{local}", AttributesNSImpl(values, qnames))
        return declared

    def end(self, namespace: str, local: str, declared: list[str]) -> None:
        self.gen.endElementNS((namespace, local), f"{self.prefixes[namespace]}:{local}")
        for prefix in declared:
            self.gen.endPrefixMapping(prefix)
        # A declaration ends with its element: a following sibling declares the namespace again.
        self.prefixes = {uri: prefix for uri, prefix in self.prefixes.items() if prefix not in declared}

    def newline(self, depth: int) -> None:
        self.gen.ignorableWhitespace("\n" + "\t" * depth)

    def node(self, node: RawNode, depth: int) -> None:
        attributes = dict(node.attrib)
        declared = self.start(node.ns, node.tag, attributes)
        if node.children:
            for child in node.children:
                self.newline(depth + 1)
                self.node(child, depth + 1)
            self.newline(depth)
        elif node.text is not None:
            self.gen.characters(node.text)
        self.end(node.ns, node.tag, declared)


def _split_class(qualified: str) -> tuple[str, str]:
    model, _, rest = qualified.partition(".")
    return model, rest


def _render_xtf24(transfer: XtfTransfer, attr_order_by_class: dict[str, list[str]], names: ModelNames) -> str:
    transfer = replace(transfer, baskets=[unbound_classes_24(b, names) for b in transfer.baskets])
    writer = _Xtf24Writer(names)
    gen = writer.gen
    gen.startDocument()
    models = [m.name for m in transfer.models]
    for basket in transfer.baskets:
        model = basket.qualified_topic.split(".", 1)[0]
        if model not in models:
            models.append(model)
    root_declared = [writer.prefixes[ILI_NS], writer.prefixes[GEOMETRY_NS]]
    gen.startPrefixMapping("ili", ILI_NS)
    gen.startPrefixMapping("geom", GEOMETRY_NS)
    for model in models:
        namespace = names.namespace(model)
        writer.prefixes[namespace] = model
        gen.startPrefixMapping(model, namespace)
        root_declared.append(model)
    writer.start(ILI_NS, "transfer")
    writer.newline(1)
    writer.start(ILI_NS, "headersection")
    writer.newline(2)
    writer.start(ILI_NS, "models")
    for model in models:
        writer.newline(3)
        writer.start(ILI_NS, "model")
        gen.characters(model)
        writer.end(ILI_NS, "model", [])
    writer.newline(2)
    writer.end(ILI_NS, "models", [])
    if transfer.sender is not None:
        writer.newline(2)
        writer.start(ILI_NS, "sender")
        gen.characters(transfer.sender)
        writer.end(ILI_NS, "sender", [])
    writer.newline(1)
    writer.end(ILI_NS, "headersection", [])
    writer.newline(1)
    writer.start(ILI_NS, "datasection")
    for basket in transfer.baskets:
        writer.newline(2)
        _basket24(writer, basket, attr_order_by_class)
    writer.newline(1)
    writer.end(ILI_NS, "datasection", [])
    writer.newline(0)
    writer.end(ILI_NS, "transfer", [])
    for prefix in reversed(root_declared):
        gen.endPrefixMapping(prefix)
    gen.endDocument()
    return writer.out.getvalue().rstrip("\n")


def _basket24(writer: _Xtf24Writer, basket: XtfBasket, attr_order_by_class: dict[str, list[str]]) -> None:
    model, topic = _split_class(basket.qualified_topic)
    namespace = writer.names.namespace(model)
    attributes = {f"{{{ILI_NS}}}bid": basket.bid}
    if basket.kind is not None:
        attributes[f"{{{ILI_NS}}}kind"] = basket.kind
    if basket.endstate is not None:
        attributes[f"{{{ILI_NS}}}endstate"] = basket.endstate
    if basket.consistency is not None:
        attributes[f"{{{ILI_NS}}}consistency"] = basket.consistency
    if basket.domains:
        attributes[f"{{{ILI_NS}}}domains"] = " ".join(f"{g}={c}" for g, c in basket.domains.items())
    declared = writer.start(namespace, topic, attributes)
    for obj in basket.objects:
        writer.newline(3)
        _object24(writer, obj, attr_order_by_class.get(obj.qualified_class))
    if basket.objects:
        writer.newline(2)
    writer.end(namespace, topic, declared)


def _object24(writer: _Xtf24Writer, obj: XtfObject, attr_order: list[str] | None) -> None:
    attributes = {f"{{{ILI_NS}}}tid": obj.tid} if obj.tid is not None else {}
    if obj.operation is not None:
        attributes[f"{{{ILI_NS}}}operation"] = obj.operation
    if not obj.qualified_class:  # a DeleteObject names a TID only
        declared = writer.start(ILI_NS, "delete", attributes)
        writer.end(ILI_NS, "delete", declared)
        return
    model = obj.qualified_class.split(".", 1)[0]
    namespace, local = writer.names.namespace(model), writer.names.local_name(obj.qualified_class)
    declared = writer.start(namespace, local, attributes)
    written = False
    recoded = recode_attributes(obj.attributes, "2.4", writer.names, obj.qualified_class)
    ordered = list(attr_order) if attr_order is not None else list(obj.attributes)
    sequence = []
    for name in ordered:
        sequence.append(name)
        listed = edges_attribute_name(name)  # the pieces of a boundary follow their surface (line attributes)
        if listed in recoded and listed not in ordered:
            sequence.append(listed)
    for name in sequence:
        for node in recoded.get(name, []):
            writer.newline(4)
            writer.node(node, 4)
            written = True
    if written:
        writer.newline(3)
    writer.end(namespace, local, declared)


def _view_attr_order(view: MetaInstance) -> list[str]:
    """The VIEW's own `ClassAttribute` declaration order - refman SS4.3.7's XSD-sequence order."""
    return [name for attr in getattr(view, "ClassAttribute", None) or [] if (name := getattr(attr, "Name", None))]


def write_view_basket(
    view: MetaInstance,
    transfer: XtfTransfer,
    *,
    bid: str,
    symbol_table: SymbolTable,
    repository: ModelRepository | None = None,
    kind: str | None = None,
    catalogs: Sequence[XtfTransfer] = (),
    unmapped: list[UnmappedValue] | None = None,
) -> XtfBasket:
    """Evaluate `view` against `transfer` and assemble its VIEW TOPIC `XtfBasket`.

    `kind=None` omits `KIND` (FULL is assumed; an ili2c-compiled XSD may not declare it at all). `bid` is the caller's
    choice. Objects are retagged with the VIEW's qualified `Model.Topic.ViewName`, as the wire format requires.
    """
    objects = evaluate_view_objects(
        view, transfer, symbol_table=symbol_table, repository=repository, catalogs=catalogs, unmapped=unmapped
    )
    qualified_view = symbol_table.qualified_name_of(view)
    if qualified_view is None or "." not in qualified_view:
        view_name = getattr(view, "Name", None)
        raise ValueError(f"write_view_basket: {view_name!r} isn't registered under a Model.Topic.Name path")
    qualified_topic = qualified_view.rsplit(".", 1)[0]
    objects = [XtfObject(tid=obj.tid, qualified_class=qualified_view, attributes=obj.attributes) for obj in objects]
    return XtfBasket(bid=bid, qualified_topic=qualified_topic, kind=kind, endstate=None, objects=objects)


def _unquote(value: str | None) -> str | None:
    """Strip one matching pair of surrounding `"` - `Model.Version`/`Model.At` keep their source quoting."""
    if value is not None and len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1]
    return value


def _model_ref_for(qualified_name: str, symbol_table: SymbolTable) -> XtfModelRef:
    """`XtfModelRef` for the MODEL owning `qualified_name`; `version`/`uri` stay `None` when unresolvable or absent."""
    model_name = qualified_name.split(".", 1)[0]
    model_instance = symbol_table.resolve(model_name)
    version = _unquote(getattr(model_instance, "Version", None)) if model_instance is not None else None
    uri = _unquote(getattr(model_instance, "At", None)) if model_instance is not None else None
    return XtfModelRef(name=model_name, version=version, uri=uri)


def write_xtf(
    view: MetaInstance,
    transfer: XtfTransfer,
    *,
    bid: str,
    symbol_table: SymbolTable,
    repository: ModelRepository | None = None,
    sender: str | None = None,
    merge_with_source: bool = False,
    catalogs: Sequence[XtfTransfer] = (),
    unmapped: list[UnmappedValue] | None = None,
    encoding: str = "2.3",
    names: ModelNames | None = None,
) -> str:
    """Compose one VIEW TOPIC's materialized data into a complete .xtf document, as XTF `encoding`.

    By default a standalone transfer holds only the VIEW basket and its own model; `merge_with_source=True` appends
    it to a copy of the source transfer's baskets/models instead.
    """
    basket = write_view_basket(
        view,
        transfer,
        bid=bid,
        symbol_table=symbol_table,
        repository=repository,
        catalogs=catalogs,
        unmapped=unmapped,
    )
    qualified_view = symbol_table.qualified_name_of(view)
    assert qualified_view is not None  # write_view_basket already raised ValueError otherwise
    view_model = _model_ref_for(qualified_view, symbol_table)
    models = list(transfer.models) if merge_with_source else []
    if not any(m.name == view_model.name for m in models):
        models.append(view_model)
    baskets = [*transfer.baskets, basket] if merge_with_source else [basket]
    out = XtfTransfer(sender=sender, ili_version=transfer.ili_version, models=models, baskets=baskets)
    order = {qualified_view: _view_attr_order(view)}
    return render_xtf(out, attr_order_by_class=order, encoding=encoding, names=names)


__all__ = [
    "XtfBasket",
    "XtfModelRef",
    "XtfTransfer",
    "render_xtf",
    "write_view_basket",
    "write_xtf",
]
