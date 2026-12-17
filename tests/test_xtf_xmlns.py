"""A model's `XMLNS` (RM24 3.5.1) names the namespace of its XTF 2.4 elements instead of the fixed rule (RM24 4.3.3)."""

from pathlib import Path

from interlis.builder.repository import namespace_models
from interlis.cli import main
from interlis.xtf.parse import model_namespaces, parse_xtf

FIXTURE = Path(__file__).parent / "fixtures" / "xmlns"


def test_the_scan_maps_each_xmlns_to_its_model(tmp_path):
    (tmp_path / "C.ili").write_text(
        'INTERLIS 2.4;\nMODEL C AT "http://x" VERSION "1" =\n  CHARSET "UTF-8";\n  XMLNS "urn:c";\nEND C.\n'
        '!! XMLNS "urn:comment"\nMODEL D AT "http://x" VERSION "1" =\nEND D.\n'
    )
    assert namespace_models([tmp_path, FIXTURE / "N.ili"]) == {"urn:c": "C", "http://example.org/xtf/n": "N"}


def test_the_parser_qualifies_tags_through_the_xmlns():
    assert parse_xtf(FIXTURE / "data.xtf").baskets[0].objects[0].qualified_class == "C"
    with model_namespaces(namespace_models([FIXTURE]).get):
        assert parse_xtf(FIXTURE / "data.xtf").baskets[0].objects[0].qualified_class == "N.T.C"


def test_validate_xtf_resolves_the_classes_of_an_xmlns_model(capsys):
    for option in ("--model", "--repo"):
        source = FIXTURE / "N.ili" if option == "--model" else FIXTURE
        main(["validate-xtf", str(FIXTURE / "data.xtf"), option, str(source)])
        out = capsys.readouterr().out
        assert "MANDATORY attribute 'Name' absent" in out
        assert "1 error(s)" in out
