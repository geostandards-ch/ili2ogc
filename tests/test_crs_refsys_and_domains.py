"""REFSYS on a coordinate domain (RM24 3.8.8) and a basket's `ili:domains` (RM24 4.3.6) give the CRS."""

import json
import shutil
from pathlib import Path

import pytest
from conftest import build_from_text

from interlis.cli import main
from interlis.runtime.parse import meta_attribute_comments
from interlis.xtf.crs import assigned_domains, resolve_crs
from interlis.xtf.parse import parse_domain_assignments, parse_xtf
from interlis.xtf.schema import attributes_of, resolve_attribute

FIXTURE = Path(__file__).parent / "fixtures" / "generic_domains"


def _resolution(domain: str):
    src = (
        'INTERLIS 2.4;\nMODEL M AT "http://x" VERSION "1" =\n'
        f"  DOMAIN D = {domain};\n  TOPIC T = CLASS A = G : D; END A; END T;\nEND M.\n"
    )
    builder = build_from_text(src, meta_attributes=meta_attribute_comments(src))
    cls = next(
        c for c in builder.symbol_table.all_registered() if c._qualified_class.endswith(".Class") and c.Name == "A"
    )
    coord_type = resolve_attribute(attributes_of(cls)["G"]).type_instance
    return resolve_crs(coord_type, symbol_table=builder.symbol_table, repository=None)


_LV95 = "COORD 2460000.000 .. 2870000.000, 1045000.000 .. 1310000.000"


def test_refsys_gives_the_epsg_code():
    found = _resolution(f'{_LV95} REFSYS "EPSG:2056"')
    assert (found.epsg, found.provenance, found.warnings) == (2056, "refsys", ())


def test_refsys_wins_over_a_conflicting_annotation():
    found = _resolution(f'\n  !!@CRS=EPSG:21781\n  {_LV95} REFSYS "EPSG:2056"')
    assert found.epsg == 2056
    assert [rule for rule, _ in found.warnings] == ["CRS-REFSYS-ANNOTATION-CONFLICT"]


def test_refsys_outside_the_epsg_pattern_assumes_no_crs():
    found = _resolution(f'{_LV95} REFSYS "CHLV95"')
    assert (found.epsg, found.reason) == (None, "invalid-annotation")


def test_domain_assignments_are_parsed_space_separated():
    assert parse_domain_assignments("M.T.A=M.B  M.C=N.D bad") == {"M.T.A": "M.B", "M.C": "N.D"}
    assert parse_domain_assignments(None) == {}


def test_each_object_carries_its_basket_assignments():
    transfer = parse_xtf(FIXTURE / "data.xtf")
    assert [b.domains for b in transfer.baskets] == [{"G.Coord2": "G.LV95"}, {"G.Coord2": "G.LV03"}]
    assert transfer.baskets[1].objects[0].domains == {"G.Coord2": "G.LV03"}


def test_without_assignment_a_context_with_two_domains_stays_ambiguous():
    src = (FIXTURE / "G.ili").read_text()
    builder = build_from_text(src)
    cls = next(
        c for c in builder.symbol_table.all_registered() if c._qualified_class.endswith(".Class") and c.Name == "P"
    )
    coord_type = resolve_attribute(attributes_of(cls)["Pos"]).type_instance
    resolve = lambda: resolve_crs(coord_type, symbol_table=builder.symbol_table, repository=None)  # noqa: E731
    assert resolve().reason == "ambiguous-context"
    with assigned_domains({"G.Coord2": "G.LV03"}):
        assert (resolve().epsg, resolve().provenance) == (21781, "basket")
    with assigned_domains({"G.Coord2": "G.Missing"}):
        assert resolve().reason == "generic-unbound"


def test_convert_jsonfg_takes_each_baskets_crs(tmp_path):
    out = tmp_path / "out.json"
    assert main(["convert-jsonfg", str(FIXTURE / "data.xtf"), "--model", str(FIXTURE / "G.ili"), "-o", str(out)]) == 0
    features = json.loads(out.read_text())["features"]
    assert [(f["id"], f["coordRefSys"]) for f in features] == [
        ("p1", "http://www.opengis.net/def/crs/EPSG/0/2056"),
        ("p2", "http://www.opengis.net/def/crs/EPSG/0/21781"),
    ]


@pytest.mark.parametrize(("x", "errors"), [("600000.000", 0), ("2600000.000", 1)])
def test_validate_xtf_checks_the_assigned_domains_range(tmp_path, capsys, x, errors):
    shutil.copy(FIXTURE / "G.ili", tmp_path)
    transfer = tmp_path / "data.xtf"
    transfer.write_text((FIXTURE / "data.xtf").read_text().replace("<geom:c1>600000.000", f"<geom:c1>{x}"))
    main(["validate-xtf", str(transfer), "--model", str(tmp_path / "G.ili")])
    assert f"{errors} error(s)" in capsys.readouterr().out
