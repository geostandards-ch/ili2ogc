"""Streaming parser for INTERLIS transfer files (.xtf), structure only.

Each attribute is kept as a raw XML subtree (`RawNode`); its meaning depends on the declared type, known elsewhere.
Parsing is incremental so large files fit in memory. XTF 2.3 and 2.4 envelopes are both accepted.
"""

import contextlib
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET


def _own_namespace(tag: str) -> str:
    """The namespace of a `{uri}name` tag; "" for none and for the XTF 2.3 transfer namespace (no model's)."""
    uri = tag[1:].split("}", 1)[0] if tag.startswith("{") else ""
    return "" if _ENCODING_BY_NAMESPACE.get(uri) == "2.3" else uri


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if tag.startswith("{") else tag


_DELETE_OBJECT_TAG = "{http://www.interlis.ch/xtf/2.4/INTERLIS}delete"
# Namespace of the root `transfer` element -> transfer encoding (= INTERLIS language) version.
_ENCODING_BY_NAMESPACE = {"http://www.interlis.ch/INTERLIS2.3": "2.3", "http://www.interlis.ch/xtf/2.4/INTERLIS": "2.4"}


# A model's `XMLNS` namespace -> its name; only the `.ili` files know it, the transfer header names models only.
_NAMESPACE_MODEL: ContextVar[Callable[[str], str | None] | None] = ContextVar("_NAMESPACE_MODEL", default=None)


@contextlib.contextmanager
def model_namespaces(lookup: Callable[[str], str | None]) -> Iterator[None]:
    """Within the block, a tag in a namespace `lookup` knows (a model's `XMLNS`) belongs to that model."""
    token = _NAMESPACE_MODEL.set(lookup)
    try:
        yield
    finally:
        _NAMESPACE_MODEL.reset(token)


# `(model, bare class name)` -> the `Topic` defining it; without it a bare XTF 2.4 name is read in its basket's topic.
_CLASS_TOPIC: ContextVar[Callable[[str, str], str | None] | None] = ContextVar("_CLASS_TOPIC", default=None)


@contextlib.contextmanager
def class_topics(lookup: Callable[[str, str], str | None]) -> Iterator[None]:
    """Within the block, a bare XTF 2.4 class name is placed in the topic `lookup` gives for it.

    A basket of a topic that extends another may hold the classes of the topic it extends (RM24 4.3.7).
    """
    token = _CLASS_TOPIC.set(lookup)
    try:
        yield
    finally:
        _CLASS_TOPIC.reset(token)


def _default_namespace_model(uri: str) -> str | None:
    prefix = "http://www.interlis.ch/xtf/2.4/"
    name = uri[len(prefix) :] if uri.startswith(prefix) else ""
    return name if name and name != "INTERLIS" else None


def _model_name_from_tag(tag: str) -> str | None:
    """Return the MODEL name a namespaced XTF 2.4 tag belongs to, or `None` for a bare XTF 2.3 tag.

    RM24 4.3.3: the namespace is the model's `XMLNS`, else `http://www.interlis.ch/xtf/2.4/<ModelName>`.
    """
    if not tag.startswith("{"):
        return None
    uri = tag[1:].split("}", 1)[0]
    lookup = _NAMESPACE_MODEL.get()
    return (lookup(uri) if lookup is not None else None) or _default_namespace_model(uri)


def parse_domain_assignments(value: str | None) -> dict[str, str]:
    """`ili:domains="M.Generic=M.Concrete ..."` (space-separated assignments) as a dict."""
    pairs = (item.partition("=") for item in (value or "").split())
    return {generic: concrete for generic, sep, concrete in pairs if sep and generic and concrete}


def _get_attr_ci(elem: ET.Element, name: str) -> str | None:
    """Look up an attribute ignoring case and namespace; `name` is UPPERCASE.

    XTF 2.3 attributes are bare UPPERCASE and XTF 2.4 ones are namespaced lowercase.
    """
    if name in elem.attrib:
        return elem.attrib[name]
    for key, value in elem.attrib.items():
        if _strip_ns(key).upper() == name:
            return value
    return None


@dataclass
class RawNode:
    """Raw XML subtree for one attribute (or one of its descendants).

    The namespace is stripped from the tag (kept in `ns`) and the text is trimmed (`None` if empty).
    """

    tag: str
    text: str | None
    attrib: dict[str, str]
    children: list["RawNode"] = field(default_factory=list)
    blank: str = ""
    ns: str = ""
    extract: bool = False
    """A `MULTI*` element of an `INCOMPLETE` basket, where it may stand for a single line or surface."""


@dataclass
class XtfObject:
    """An instance: a class or a non-embedded relation, both encoded the same way.

    `qualified_class` is the tag as written, not yet resolved; empty for a `DeleteObject`.
    """

    tid: str | None
    qualified_class: str
    attributes: dict[str, list[RawNode]]  # attribute name -> occurrences (several for LIST/BAG)
    operation: str | None = None
    """The upper-cased `OPERATION` (`INSERT`/`UPDATE`/`DELETE`) of an incremental transfer, `None` when absent
    (an `INSERT`)."""
    basket: str | None = None
    """The BID of the basket the object was read from."""
    domains: dict[str, str] | None = None
    """The basket's `ili:domains` (generic -> concrete domain qualified names), shared by its objects."""


@dataclass
class XtfBasket:
    bid: str
    qualified_topic: str
    kind: str | None
    endstate: str | None
    objects: list[XtfObject] = field(default_factory=list)
    domains: dict[str, str] = field(default_factory=dict)
    """`ili:domains` (RM24 4.3.6): each generic domain's qualified name -> the concrete domain's, for this basket."""
    consistency: str | None = None
    """`CONSISTENCY` / `ili:consistency`: `INCOMPLETE` marks a data extract (RM23 3.3.6, RM24 4.3.6)."""


@dataclass
class XtfModelRef:
    name: str
    version: str | None
    uri: str | None


@dataclass
class XtfTransfer:
    sender: str | None
    ili_version: str | None
    models: list[XtfModelRef]
    baskets: list[XtfBasket]


def _to_raw_node(elem: ET.Element) -> RawNode:
    text = elem.text.strip() if elem.text and elem.text.strip() else None
    if text is None and len(elem) == 0 and elem.get("OID"):
        text = elem.get("OID")
    return RawNode(
        ns=_own_namespace(elem.tag),
        tag=_strip_ns(elem.tag),
        text=text,
        attrib=dict(elem.attrib),
        children=[_to_raw_node(c) for c in elem],
        blank=elem.text if elem.text and not elem.text.strip() and len(elem) == 0 else "",
    )


def _mark_extract(node: RawNode) -> RawNode:
    node.extract = node.tag.upper().startswith("MULTI")
    for child in node.children:
        _mark_extract(child)
    return node


def _walk(path: Path) -> Iterator[tuple[str, Any]]:
    """Walk an .xtf once, yielding the header, each basket as it opens, and each object as it closes.

    Nothing is retained, so memory stays flat whatever the file size.
    """
    sender: str | None = None
    ili_version: str | None = None
    models: list[XtfModelRef] = []

    # Stack of (role, tag_without_namespace); the role comes from structural position,
    # since tags are named after the model.
    stack: list[tuple[str, str]] = []
    current_basket: XtfBasket | None = None
    current_object: XtfObject | None = None

    for event, elem in ET.iterparse(str(path), events=("start", "end")):
        tag = _strip_ns(elem.tag)
        if event == "start":
            parent_role = stack[-1][0] if stack else None
            # Section keywords are compared case-insensitively (XTF 2.3 UPPERCASE, XTF 2.4 lowercase).
            upper_tag = tag.upper()
            if parent_role is None:
                role = "transfer"
                ili_version = _ENCODING_BY_NAMESPACE.get(elem.tag[1:].split("}", 1)[0]) if elem.tag[:1] == "{" else None
            elif parent_role == "transfer":
                role = (
                    "headersection"
                    if upper_tag == "HEADERSECTION"
                    else ("datasection" if upper_tag == "DATASECTION" else "other")
                )
            elif parent_role == "headersection":
                # SENDER is a child element only in XTF 2.4 (an attribute of HEADERSECTION in XTF 2.3,
                # handled at its end event).
                if upper_tag == "MODELS":
                    role = "models"
                elif upper_tag == "SENDER":
                    role = "sender"
                else:
                    role = "other"
            elif parent_role == "models":
                role = "model"
            elif parent_role == "datasection":
                role = "basket"
                model_name = _model_name_from_tag(elem.tag)
                qualified_topic = f"{model_name}.{tag}" if model_name else tag
                current_basket = XtfBasket(
                    bid=_get_attr_ci(elem, "BID") or "",
                    qualified_topic=qualified_topic,
                    kind=_get_attr_ci(elem, "KIND"),
                    endstate=_get_attr_ci(elem, "ENDSTATE"),
                    domains=parse_domain_assignments(_get_attr_ci(elem, "DOMAINS")),
                    consistency=_get_attr_ci(elem, "CONSISTENCY"),
                )
                yield ("basket", current_basket)
            elif parent_role == "basket":
                role = "object"
                # XTF 2.4: the namespace names the object's model and the tag is the bare class name, so rebuild
                # `Model.Topic.Class` from the basket TOPIC. XTF 2.3: the tag is already complete.
                model_name = _model_name_from_tag(elem.tag)
                basket_topic = current_basket.qualified_topic.rsplit(".", 1)[-1]
                # A class name two topics share is `Topic.Class` in XTF 2.4 (RM24 4.3.7).
                if not model_name:
                    qualified_class = tag
                elif "." in tag:
                    qualified_class = f"{model_name}.{tag}"
                else:
                    lookup = _CLASS_TOPIC.get()
                    topic = (lookup(model_name, tag) if lookup is not None else None) or basket_topic
                    qualified_class = f"{model_name}.{topic}.{tag}"
                operation = (_get_attr_ci(elem, "OPERATION") or "").upper() or None
                if elem.tag == _DELETE_OBJECT_TAG:  # `DeleteObject`: names a TID only, never its class
                    qualified_class, operation = "", "DELETE"
                current_object = XtfObject(
                    tid=_get_attr_ci(elem, "TID"),
                    qualified_class=qualified_class,
                    attributes={},
                    operation=operation,
                    basket=current_basket.bid,
                    domains=current_basket.domains or None,
                )
            elif parent_role == "object":
                role = "attribute"
            else:
                role = "raw"  # descendant of an attribute already being captured
            stack.append((role, tag))
            continue

        # event == "end"
        role, _tag = stack.pop()
        if role == "attribute":
            node = _to_raw_node(elem)
            if current_basket.consistency == "INCOMPLETE":
                _mark_extract(node)
            current_object.attributes.setdefault(tag, []).append(node)
            elem.clear()
        elif role == "object":
            yield ("object", (current_basket, current_object))
            current_object = None
            elem.clear()
        elif role == "basket":
            current_basket = None
            elem.clear()
        elif role == "model":
            # XTF 2.3: NAME is an attribute (VERSION/URI alongside).
            # XTF 2.4: the model name is the element's text, with no version/uri.
            name = _get_attr_ci(elem, "NAME")
            if name is None:
                name = elem.text.strip() if elem.text else ""
            models.append(XtfModelRef(name=name, version=_get_attr_ci(elem, "VERSION"), uri=_get_attr_ci(elem, "URI")))
            elem.clear()
        elif role == "sender":
            sender = elem.text.strip() if elem.text else None
        elif role == "headersection":
            if sender is None:  # not already set via the XTF 2.4 "sender" child role above
                sender = _get_attr_ci(elem, "SENDER")
            # XTF 2.3 states it as HEADERSECTION VERSION; XTF 2.4 only through the namespace.
            ili_version = _get_attr_ci(elem, "VERSION") or ili_version
            yield ("header", (sender, ili_version, models))


def parse_xtf(path: Path) -> XtfTransfer:
    """Parse an .xtf into `(sender, version, models, baskets)`, holding every object in memory.

    Structure only: no reference is resolved. Use `iter_objects` to stream instead.
    """
    transfer = XtfTransfer(sender=None, ili_version=None, models=[], baskets=[])
    for kind, payload in _walk(path):
        if kind == "header":
            transfer.sender, transfer.ili_version, transfer.models = payload
        elif kind == "basket":
            transfer.baskets.append(payload)
        else:
            payload[0].objects.append(payload[1])
    return transfer


def read_skeleton(path: Path) -> XtfTransfer:
    """The header and the baskets (topic, BID, kind) of an .xtf, with no object kept - flat memory."""
    transfer = XtfTransfer(sender=None, ili_version=None, models=[], baskets=[])
    for kind, payload in _walk(path):
        if kind == "header":
            transfer.sender, transfer.ili_version, transfer.models = payload
        elif kind == "basket":
            transfer.baskets.append(payload)
    return transfer


def iter_objects(path: Path) -> Iterator[tuple[XtfBasket, XtfObject]]:
    """Yield every object of an .xtf with its basket, one at a time.

    The basket's `objects` stays empty, so checks needing all objects (references, VIEWs) need `parse_xtf`.
    """
    for kind, payload in _walk(path):
        if kind == "object":
            yield payload


def iter_events(path: Path) -> Iterator[tuple[str, Any]]:
    """Yield each basket as it opens, then each of its objects; empty baskets are still reported."""
    for kind, payload in _walk(path):
        if kind != "header":
            yield kind, payload


def _is_incremental_basket(basket: XtfBasket) -> bool:
    return (basket.kind or "").upper() in ("UPDATE", "INCREMENTAL")


def is_incremental(source: XtfTransfer | Path) -> bool:
    """Whether a transfer is incremental: a basket of KIND UPDATE/INCREMENTAL or an UPDATE/DELETE operation."""
    if isinstance(source, XtfTransfer):
        return any(
            _is_incremental_basket(b) or any(o.operation in ("UPDATE", "DELETE") for o in b.objects)
            for b in source.baskets
        )
    for kind, payload in _walk(source):
        if kind == "basket" and _is_incremental_basket(payload):
            return True
        if kind == "object" and payload[1].operation in ("UPDATE", "DELETE"):
            return True
    return False
