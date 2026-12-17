"""INTERLIS 2.3 `LINE ATTRIBUTES` (RM23 2.8.12.2): each boundary POLYLINE carries a LINEATTR value (RM23 3.3.11.12)."""

import json
from pathlib import Path

import pytest

from interlis.cli import main
from interlis.runtime.parse import parse_file

FIXTURE = Path(__file__).parent / "fixtures" / "line_attributes"
_FUZZY = "<LINEATTR><L.T.LAttrs><LArt>fuzzy</LArt></L.T.LAttrs></LINEATTR>"


@pytest.mark.parametrize(
    ("replacement", "expected"),
    [
        (_FUZZY, "0 error(s)"),
        (_FUZZY.replace("fuzzy", "bogus"), "LINEATTR[1].LArt: value 'bogus' not in the enumeration"),
        ("", "POLYLINE 1 without LINEATTR (the SURFACE/AREA declares LINE ATTRIBUTES)"),
    ],
    ids=["valid", "wrong-value", "missing"],
)
def test_validate_xtf_checks_each_lineattr_against_its_structure(tmp_path, capsys, replacement, expected):
    transfer = tmp_path / "data.xtf"
    transfer.write_text((FIXTURE / "data.xtf").read_text().replace(_FUZZY, replacement))
    main(["validate-xtf", str(transfer), "--model", str(FIXTURE / "L.ili")])
    out = capsys.readouterr().out
    assert expected in out
    assert "LINE FORM" not in out


def test_lineattr_without_line_attributes_is_an_error(tmp_path, capsys):
    model = tmp_path / "L.ili"
    model.write_text((FIXTURE / "L.ili").read_text().replace(" LINE ATTRIBUTES LAttrs", ""))
    main(["validate-xtf", str(FIXTURE / "data.xtf"), "--model", str(model)])
    assert "has a LINEATTR, but its line type declares no LINE ATTRIBUTES" in capsys.readouterr().out


def test_convert_jsonfg_reads_the_surface_around_its_line_attributes(tmp_path):
    out = tmp_path / "out.json"
    args = ["convert-jsonfg", str(FIXTURE / "data.xtf"), "--model", str(FIXTURE / "L.ili"), "--crs", "EPSG:2056"]
    main([*args, "-o", str(out)])  # exit 2: the --crs default is reported as a warning
    (feature,) = json.loads(out.read_text())["features"]
    assert feature["place"] == {
        "type": "Polygon",
        "coordinates": [[[10.0, 10.0], [20.0, 10.0], [20.0, 20.0], [10.0, 10.0]]],
    }


def _convert(tmp_path, xtf_text: str) -> dict:
    transfer, out = tmp_path / "data.xtf", tmp_path / "out.json"
    transfer.write_text(xtf_text)
    main(["convert-jsonfg", str(transfer), "--model", str(FIXTURE / "L.ili"), "--crs", "EPSG:2056", "-o", str(out)])
    return json.loads(out.read_text())


def test_line_attributes_follow_rm23_surface_boundary_and_edge(tmp_path):
    (feature,) = _convert(tmp_path, (FIXTURE / "data.xtf").read_text())["features"]
    (boundary,) = feature["properties"]["Geometry.SurfaceBoundary"]
    assert [(line["LineAttrs"], line["Geometry"]["coordinates"]) for line in boundary["Lines"]] == [
        ({"LArt": "welldefined"}, [[10.0, 10.0], [20.0, 10.0], [20.0, 20.0]]),
        ({"LArt": "fuzzy"}, [[20.0, 20.0], [10.0, 10.0]]),
    ]


def test_edges_with_equal_line_attributes_form_one_edge(tmp_path):
    xtf = (FIXTURE / "data.xtf").read_text().replace("<LArt>fuzzy", "<LArt>welldefined")
    (feature,) = _convert(tmp_path, xtf)["features"]
    (line,) = feature["properties"]["Geometry.SurfaceBoundary"][0]["Lines"]
    assert line["Geometry"]["coordinates"] == [[10.0, 10.0], [20.0, 10.0], [20.0, 20.0], [10.0, 10.0]]


def test_validate_jsonfg_checks_the_line_attribute_values(tmp_path, capsys):
    collection = _convert(tmp_path, (FIXTURE / "data.xtf").read_text())
    path = tmp_path / "fg.json"
    for value, errors in (("fuzzy", 0), ("bogus", 1)):
        collection["features"][0]["properties"]["Geometry.SurfaceBoundary"][0]["Lines"][1]["LineAttrs"]["LArt"] = value
        path.write_text(json.dumps(collection))
        capsys.readouterr()
        main(["validate-jsonfg", str(path), "--model", str(FIXTURE / "L.ili")])
        out = capsys.readouterr().out
        assert f"{errors} error(s), 0 warning(s)" in out


def test_line_attributes_are_an_error_in_a_model_that_declares_2_4(tmp_path):
    source = (Path(__file__).parent / "fixtures" / "line_attributes" / "L.ili").read_text()
    path = tmp_path / "L.ili"
    path.write_text(source)
    assert parse_file(path)[1] == []
    path.write_text(source.replace("INTERLIS 2.3;", "INTERLIS 2.4;"))
    errors = parse_file(path)[1]
    assert len(errors) == 1 and "ILI-LINE-ATTRIBUTES-24" in errors[0] and errors[0].startswith("line 10:")
