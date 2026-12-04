"""Drawing rules filtered on the scale run-time parameter (`WHERE PARAMETER ScaleDenominator < n`) -> SLD scale range.

`tests/fixtures/cartosym/scale_example.ili` declares the run-time parameters `ScaleDenominator` and `Massstab` in its
`PARAMETER` section (eCH-0031 3.11) and compares them in `GRAPHIC` rules (3.16); the sign library is synthetic.
"""

from pathlib import Path

import pytest
from conftest import build_from_file
from lxml import etree
from pycartosym.codecs import get_codec

from interlis.builder.repository import ModelRepository
from interlis.cli import main
from interlis.cli_style import ExitCode
from interlis.convert.cartosym import SignLibrary, graphic_attribute_problems, graphic_to_style, write_sld
from interlis.convert.cql2 import UnsupportedExpressionError, to_cql2
from interlis.metamodel.instance import MetaInstance
from interlis.xtf.parse import parse_xtf

_FIXTURES = Path(__file__).parent / "fixtures" / "cartosym"
_MODEL = _FIXTURES / "scale_example.ili"
_SIGN_XTF = _FIXTURES / "scale_example.xtf"
_REPO_DIR = _FIXTURES / "scale_repo"
_SE = {"se": "http://www.opengis.net/se"}
_SD = {"sysId": "viz.sd"}
_FEATURE = {"op": "=", "args": [{"sysId": "dataLayer.id"}, "Road"]}


@pytest.fixture(scope="module")
def graphics():
    builder = build_from_file(_MODEL, repository=ModelRepository([_REPO_DIR]))
    return {
        i.Name: i
        for i in builder.symbol_table.all_registered()
        if isinstance(i, MetaInstance) and i._qualified_class.rsplit(".", 1)[-1] == "Graphic"
    }


@pytest.fixture(scope="module")
def library() -> SignLibrary:
    return SignLibrary(parse_xtf(_SIGN_XTF).baskets[0])


def _where(graphic: MetaInstance) -> MetaInstance:
    rule = graphic.DrawingRule[0] if isinstance(graphic.DrawingRule, list) else graphic.DrawingRule
    condition = rule.Rule[0] if isinstance(rule.Rule, list) else rule.Rule
    return condition.Where


def _sld(graphics, library, name: str) -> etree._Element:
    return etree.fromstring(write_sld(graphic_to_style(graphics[name], library)).encode("utf-8"))


def _bounds(root: etree._Element) -> list[tuple[str | None, str | None]]:
    """(min, max) text of every `se:Rule`, in document order."""
    return [
        (
            rule.findtext("se:MinScaleDenominator", namespaces=_SE),
            rule.findtext("se:MaxScaleDenominator", namespaces=_SE),
        )
        for rule in root.iterfind(".//se:Rule", _SE)
    ]


def test_the_parameter_factor_builds_a_runtime_param_ref(graphics):
    where = _where(graphics["Road_MaxOnly"])
    assert where.Operation == "Less"
    param, constant = where.SubExpressions
    assert param._qualified_class == "IlisMeta16.ModelData.RuntimeParamRef"
    assert param.RuntimeParam == "ScaleDenominator"
    assert constant.Value == "100000"


def test_a_runtime_parameter_compiles_only_when_mapped(graphics):
    where = _where(graphics["Road_MaxOnly"])
    assert to_cql2(where, {"ScaleDenominator": _SD}) == {"op": "<", "args": [_SD, 100000]}
    with pytest.raises(UnsupportedExpressionError, match="ScaleDenominator"):
        to_cql2(where)


def test_min_only_sets_a_lower_bound(graphics, library):
    (rule,) = graphic_to_style(graphics["Road_MinOnly"], library).styling_rules
    assert rule.selector == {"op": "and", "args": [_FEATURE, {"op": ">=", "args": [_SD, 25000]}]}
    assert _bounds(_sld(graphics, library, "Road_MinOnly")) == [("25000", None)]


def test_max_only_sets_an_upper_bound(graphics, library):
    assert _bounds(_sld(graphics, library, "Road_MaxOnly")) == [(None, "100000")]


def test_both_bounds_follow_the_schema_element_order(graphics, library):
    root = _sld(graphics, library, "Road_Both")
    assert _bounds(root) == [("1000", "100000")]
    rule = root.find(".//se:Rule", _SE)
    names = [etree.QName(child).localname for child in rule]
    assert names.index("MinScaleDenominator") < names.index("MaxScaleDenominator") < names.index("LineSymbolizer")
    assert rule.find("{http://www.opengis.net/ogc}Filter") is None


def test_bounds_combine_with_an_attribute_condition(graphics, library):
    root = _sld(graphics, library, "Road_Where")
    assert _bounds(root) == [("5000", "200000")]
    rule = root.find(".//se:Rule", _SE)
    assert rule.find("{http://www.opengis.net/ogc}Filter") is not None
    assert len(list(root.iterfind(".//se:Rule", _SE))) == 1


def test_bounds_stay_on_their_own_rule_across_drawing_passes(graphics, library):
    root = _sld(graphics, library, "Road_Passes")
    styles = root.findall(".//se:FeatureTypeStyle", _SE)
    assert len(styles) == 2
    per_pass = [
        (
            rule.findtext("se:MinScaleDenominator", namespaces=_SE),
            rule.findtext("se:MaxScaleDenominator", namespaces=_SE),
        )
        for style in styles
        for rule in style.iterfind("se:Rule", _SE)
    ]
    assert per_pass == [(None, "50000"), ("10000", None)]


def test_no_scale_condition_leaves_the_rule_unrestricted(graphics, library):
    assert _bounds(_sld(graphics, library, "Road_NoScale")) == [(None, None)]


def test_bounds_survive_a_round_trip_through_the_sld_reader(graphics, library):
    style = get_codec("sld").read(write_sld(graphic_to_style(graphics["Road_Both"], library)))
    selector = style.styling_rules[0].selector
    conjuncts = selector["args"] if selector["op"] == "and" else [selector]
    flat = [c for part in conjuncts for c in (part["args"] if part.get("op") == "and" else [part])]
    assert {"op": ">=", "args": [_SD, 1000]} in flat
    assert {"op": "<", "args": [_SD, 100000]} in flat


def test_another_name_can_be_the_scale_parameter(graphics, library):
    with pytest.raises(UnsupportedExpressionError, match="Massstab"):
        graphic_to_style(graphics["Road_Massstab"], library)
    style = graphic_to_style(graphics["Road_Massstab"], library, scale_parameter="Massstab")
    assert style.styling_rules[0].selector["args"][1] == {"op": "<", "args": [_SD, 25000]}


def test_cli_skips_a_graphic_on_another_runtime_parameter(tmp_path, capsys):
    out_dir = tmp_path / "sld"
    args = ["convert-sld", str(_MODEL), "--repo", str(_REPO_DIR), "--sign-xtf", str(_SIGN_XTF), "-o", str(out_dir)]
    assert main(args) == ExitCode.OK
    written = {p.stem for p in out_dir.glob("*.sld")}
    assert "Road_Both" in written and "Road_Massstab" not in written
    assert "Massstab" in capsys.readouterr().err


def test_cli_scale_parameter_option(tmp_path):
    out = tmp_path / "massstab.sld"
    args = [
        "convert-sld",
        str(_MODEL),
        "--repo",
        str(_REPO_DIR),
        "--sign-xtf",
        str(_SIGN_XTF),
        "--graphic",
        "Road_Massstab",
        "--scale-parameter",
        "Massstab",
        "-o",
        str(out),
    ]
    assert main(args) == ExitCode.OK
    assert _bounds(etree.parse(str(out)).getroot()) == [(None, "25000")]


def test_a_runtime_parameter_without_the_keyword_is_named_in_the_error(tmp_path):
    model = tmp_path / "Missing.ili"
    model.write_text(
        _MODEL.read_text()
        .replace("MODEL ScaleExample", "MODEL Missing")
        .replace("END ScaleExample.", "END Missing.")
        .replace("WHERE PARAMETER ScaleDenominator < 100000", "WHERE ScaleDenominator < 100000")
    )
    builder = build_from_file(model, repository=ModelRepository([_REPO_DIR]))
    (graphic,) = [
        g
        for g in builder.symbol_table.all_registered()
        if isinstance(g, MetaInstance) and g._qualified_class.endswith(".Graphic") and g.Name == "Road_MaxOnly"
    ]
    (problem,) = graphic_attribute_problems(graphic, builder.symbol_table)
    assert "is a run-time parameter: write PARAMETER ScaleDenominator" in problem
