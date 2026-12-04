"""Arithmetic in expressions (refman 3.13 Term0/Term1): built in operator order, evaluated, compiled to CQL2."""

import pytest
from conftest import build_from_text

from interlis.builder.errors import BuildError
from interlis.convert.constraint_eval import check_feature_constraints, describe_expression, evaluate_expression
from interlis.convert.cql2 import constraint_to_cql2


def _model(constraint_src: str) -> str:
    return f"""INTERLIS 2.4;
MODEL Test (en) AT "http://x" VERSION "1" =
  TOPIC T =
    CLASS A =
      a: 0 .. 100;
      b: 1 .. 100;
      c: 1 .. 100;
      {constraint_src}
    END A;
  END T;
END Test.
"""


def _class(constraint_src: str):
    return build_from_text(_model(constraint_src)).symbol_table.resolve("Test.T.A")


def _expression(constraint_src: str):
    (constraint,) = [c for c in _class(constraint_src).Constraint if c._qualified_class.endswith("SimpleConstraint")]
    return constraint.LogicalExpression


def _shape(expr) -> object:
    """`(Operation, [operand shapes])` for a `CompoundExpr`, the attribute name or constant value otherwise."""
    if expr._qualified_class.endswith("CompoundExpr"):
        return (expr.Operation, [_shape(sub) for sub in expr.SubExpressions])
    if expr._qualified_class.endswith("PathOrInspFactor"):
        return expr.PathEls[-1].Ref
    return expr.Value


@pytest.mark.parametrize(
    ("source", "shape"),
    [
        ("(a + 1) > b", ("Greater", [("Add", ["a", "1"]), "b"])),
        ("(a - b) > 0", ("Greater", [("Sub", ["a", "b"]), "0"])),
        ("(a + b - c) > 0", ("Greater", [("Sub", [("Add", ["a", "b"]), "c"]), "0"])),
        ("(a * b / c) > 1", ("Greater", [("Div", [("Mult", ["a", "b"]), "c"]), "1"])),
        ("(a + b + c) > 1", ("Greater", [("Add", ["a", "b", "c"]), "1"])),
        ("(a * 2 + b) > 1", ("Greater", [("Add", [("Mult", ["a", "2"]), "b"]), "1"])),
        (
            "a > 1 AND b > 1 AND c > 1",
            ("And", [("Greater", ["a", "1"]), ("Greater", ["b", "1"]), ("Greater", ["c", "1"])]),
        ),
    ],
)
def test_operators_build_in_order(source, shape):
    assert _shape(_expression(f"MANDATORY CONSTRAINT {source};")) == shape


@pytest.mark.parametrize(
    ("source", "properties", "value"),
    [
        ("(a + 1) > b", {"a": "5", "b": "5"}, True),
        ("(a - b) > 0", {"a": "5", "b": "5"}, False),
        ("(a + b - c) > 0", {"a": "1", "b": "2", "c": "4"}, False),
        ("(a * b / c) > 1", {"a": "3", "b": "2", "c": "4"}, True),
    ],
)
def test_arithmetic_is_evaluated(source, properties, value):
    assert evaluate_expression(_expression(f"MANDATORY CONSTRAINT {source};"), properties) is value


def test_a_violated_arithmetic_constraint_is_reported():
    (message,) = check_feature_constraints({"a": "1", "b": "9"}, _class("MANDATORY CONSTRAINT (a + 1) > b;"))
    assert "(a + 1) > b" in message


def test_division_by_zero_leaves_the_constraint_unchecked():
    assert check_feature_constraints({"a": "1", "b": "0", "c": "1"}, _class("MANDATORY CONSTRAINT (a / b) > 0;")) == []


def test_describe_keeps_the_grouping():
    assert describe_expression(_expression("MANDATORY CONSTRAINT (a * b / c) > 1;")) == "((a * b) / c) > 1"


def test_arithmetic_compiles_to_binary_cql2_operators():
    constraint = _class("MANDATORY CONSTRAINT (a + b + c) > 1;").Constraint[0]
    filt = constraint_to_cql2(constraint)
    a, b, c = ({"property": name} for name in "abc")
    assert filt == {"op": ">", "args": [{"op": "+", "args": [{"op": "+", "args": [a, b]}, c]}, 1]}


def test_power_is_refused():
    with pytest.raises(BuildError, match=r"'\*\*' is not an INTERLIS expression operator"):
        _class("MANDATORY CONSTRAINT (a ** 2) > 1;")
