"""`convert-xtf --to 2.4` with sibling structures from a model the transfer does not declare on its root."""

import shutil
from pathlib import Path

from interlis.cli import main
from interlis.xtf.parse import parse_xtf

SOLID = Path(__file__).parent / "fixtures" / "solid3d"

MODEL = """INTERLIS 2.4;

MODEL Pair_V1 (en) AT "https://example.org/models/" VERSION "1" =
  IMPORTS Geometry3D_V2;
  TOPIC T =
    CLASS Pair =
      Volumes: BAG {1..*} OF Geometry3D_V2.Solid3D;
    END Pair;
  END T;
END Pair_V1.
"""

TRANSFER = """<?xml version="1.0" encoding="UTF-8"?><TRANSFER xmlns="http://www.interlis.ch/INTERLIS2.3">
<HEADERSECTION SENDER="test" VERSION="2.3"><MODELS><MODEL NAME="Pair_V1" VERSION="1" URI="https://example.org/models/">
</MODEL></MODELS></HEADERSECTION>
<DATASECTION><Pair_V1.T BID="b"><Pair_V1.T.Pair TID="o"><Volumes>
<Geometry3D_V2.Solid3D></Geometry3D_V2.Solid3D><Geometry3D_V2.Solid3D></Geometry3D_V2.Solid3D>
</Volumes></Pair_V1.T.Pair></Pair_V1.T></DATASECTION></TRANSFER>
"""


def test_each_sibling_structure_declares_its_namespace(tmp_path):
    shutil.copytree(SOLID, tmp_path, dirs_exist_ok=True)
    (tmp_path / "Pair_V1.ili").write_text(MODEL)
    source, converted = tmp_path / "pair.xtf", tmp_path / "pair24.xtf"
    source.write_text(TRANSFER)
    # 2: warnings only (the fixture keeps the INTERLIS 2.3 Units and CoordSys).
    assert main(["convert-xtf", str(source), "--to", "2.4", "--repo", str(tmp_path), "-o", str(converted)]) in (0, 2)
    volumes = parse_xtf(converted).baskets[0].objects[0].attributes["Volumes"]
    assert [child.tag for node in volumes for child in node.children] == ["Solid3D", "Solid3D"]
