"""A name two topics of a model share resolves to the one of the topic that uses it."""

from conftest import build_from_text

from interlis.xtf.schema import attributes_of, reference_target_class, resolve_attribute

_MODEL = """INTERLIS 2.3;
MODEL Scope (en) AT "http://x" VERSION "1" =
  TOPIC T1 =
    CLASS P = A: TEXT*5; END P;
    CLASS O = B: TEXT*5; END O;
    CLASS Q = R: REFERENCE TO P; END Q;
    ASSOCIATION Link = Of -- {0..*} P; By -- {0..1} O; END Link;
  END T1;
  TOPIC T2 =
    CLASS P = C: TEXT*5; END P;
    CLASS Q = R: REFERENCE TO P; END Q;
  END T2;
END Scope.
"""


def test_a_reference_resolves_to_the_class_of_its_own_topic():
    table = build_from_text(_MODEL).symbol_table
    for topic in ("T1", "T2"):
        attribute = resolve_attribute(attributes_of(table.resolve(f"Scope.{topic}.Q"))["R"])
        assert table.qualified_name_of(reference_target_class(attribute)) == f"Scope.{topic}.P"


def test_an_association_of_a_topic_builds_although_another_topic_has_a_class_of_the_same_name():
    table = build_from_text(_MODEL).symbol_table
    assert table.resolve("Scope.T1.Link.Of") is not None
