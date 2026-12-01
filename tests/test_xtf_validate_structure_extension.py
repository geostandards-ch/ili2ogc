"""An occurrence of a STRUCTURE extension in a `BAG OF` the base structure, declared in an imported model.

`Geometry3D_V2.CompositeSurface3D.Native` is a `BAG OF Surface3D` (abstract, no `Geometry`); its occurrences are
`PlanarSurface3D` (which adds `Geometry`) and must be validated against that subtype.
"""

from pathlib import Path

from conftest import build_from_file

from interlis.builder.repository import ModelRepository
from interlis.xtf.parse import parse_xtf
from interlis.xtf.validate import validate_transfer

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "solid3d"

_RING = (
    "<POLYLINE><COORD><C1>2600000.000</C1><C2>1200000.000</C2><C3>500.000</C3></COORD>"
    "<COORD><C1>2600010.000</C1><C2>1200000.000</C2><C3>500.000</C3></COORD>"
    "<COORD><C1>2600005.000</C1><C2>1200008.000</C2><C3>500.000</C3></COORD>"
    "<COORD><C1>2600000.000</C1><C2>1200000.000</C2><C3>500.000</C3></COORD></POLYLINE>"
)
_SURFACE = f"<Geometry><SURFACE><BOUNDARY>{_RING}</BOUNDARY></SURFACE></Geometry>"


def _transfer(native_content: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?><TRANSFER xmlns="http://www.interlis.ch/INTERLIS2.3">'
        '<HEADERSECTION SENDER="test" VERSION="2.3"><MODELS><MODEL NAME="Building3D_V1" VERSION="2026-09-03" '
        'URI="https://example.org/models/"/></MODELS></HEADERSECTION><DATASECTION>'
        '<Building3D_V1.Buildings BID="b1"><Building3D_V1.Buildings.Building TID="o1"><Name>A</Name>'
        "<Volume><Geometry3D_V2.Solid3D><OuterShell><Geometry3D_V2.SurfaceShell3D>"
        f"<Simplified><Geometry3D_V2.Triangle3D>{_SURFACE}</Geometry3D_V2.Triangle3D></Simplified>"
        f"<Native><Geometry3D_V2.PlanarSurface3D>{native_content}</Geometry3D_V2.PlanarSurface3D></Native>"
        "</Geometry3D_V2.SurfaceShell3D></OuterShell></Geometry3D_V2.Solid3D></Volume>"
        "</Building3D_V1.Buildings.Building></Building3D_V1.Buildings></DATASECTION></TRANSFER>"
    )


def _validate(tmp_path, native_content):
    path = tmp_path / "t.xtf"
    path.write_text(_transfer(native_content), encoding="utf-8")
    repository = ModelRepository([FIXTURE_DIR])
    builder = build_from_file(FIXTURE_DIR / "Building3D_V1.ili", repository=repository)
    issues = validate_transfer(parse_xtf(path), symbol_table=builder.symbol_table, repository=repository)
    return [i for i in issues if i.severity in ("error", "warning")]


def test_extension_occurrence_is_validated_against_its_own_structure(tmp_path):
    assert _validate(tmp_path, _SURFACE) == []


def test_mandatory_attribute_of_the_extension_is_enforced(tmp_path):
    issues = _validate(tmp_path, "<FillMimeType>image/png</FillMimeType>")
    assert [i.severity for i in issues] == ["error"]
    assert "MANDATORY attribute 'Geometry' absent" in issues[0].message


def test_attribute_unknown_to_the_extension_is_still_reported(tmp_path):
    issues = _validate(tmp_path, _SURFACE + "<Colour>red</Colour>")
    assert [i.severity for i in issues] == ["warning"]
    assert "attribute absent from schema" in issues[0].message
