"""`interlis --explain ID` describes a diagnostic id and exits."""

import pytest

from interlis.cli import main
from interlis.diagnostic_ids import REGISTRY
from interlis.diagnostics import EXTRA_RULES


def _run(capsys, *args):
    with pytest.raises(SystemExit) as stop:
        main(list(args))
    captured = capsys.readouterr()
    return stop.value.code, captured.out, captured.err


def test_explain_gives_class_summary_and_advice(capsys):
    code, out, _ = _run(capsys, "--explain", "JSONFG-GEOM-NO-CRS")
    assert code == 0
    assert out.startswith("JSONFG-GEOM-NO-CRS  (class C: missing or unusable input)")
    assert REGISTRY["JSONFG-GEOM-NO-CRS"][1] in out
    assert "--repo" in out and "Reported as a warning" in out


def test_explain_ignores_case(capsys):
    assert _run(capsys, "--explain", "jsonfg-geom-no-crs")[1].startswith("JSONFG-GEOM-NO-CRS")


@pytest.mark.parametrize("rule", sorted([*REGISTRY, *EXTRA_RULES]))
def test_every_registered_id_can_be_explained(capsys, rule):
    code, out, _ = _run(capsys, "--explain", rule)
    assert code == 0 and out.startswith(rule)


def test_class_a_and_b_are_reported_as_notes(capsys):
    klass_a = next(r for r, (k, _) in REGISTRY.items() if k == "A")
    klass_b = next(r for r, (k, _) in REGISTRY.items() if k == "B")
    assert "Reported as a note" in _run(capsys, "--explain", klass_a)[1]
    assert "cannot be expressed" in _run(capsys, "--explain", klass_b)[1]


def test_unknown_id_suggests_the_closest(capsys):
    code, out, err = _run(capsys, "--explain", "JSONFG-GEOM-NO-CSR")
    assert code == 4 and out == ""
    assert "unknown diagnostic id" in err and "JSONFG-GEOM-NO-CRS" in err
