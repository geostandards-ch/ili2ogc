"""`BAG`/`LIST OF` values: XTF 2.4 repeats the attribute element for each value (RM24 4.3.11.1)."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from interlis.cli import main

FIXTURE = Path(__file__).parent / "fixtures" / "value_bags"
CLOUD = Path(__file__).parent / "fixtures" / "pointcloud3d"
ILIVALIDATOR = Path(os.environ.get("ILIVALIDATOR_JAR", "/tmp/claude-1000/iv115/ilivalidator-1.15.1.jar"))


def _feature(tmp_path: Path, xtf: Path, repo: Path) -> dict:
    out = tmp_path / "out.json"
    assert main(["convert-jsonfg", str(xtf), "--repo", str(repo), "-o", str(out)]) == 0
    return json.loads(out.read_text())["features"][0]


def test_repeated_elements_are_read_as_the_values_of_the_list(tmp_path):
    assert main(["validate-xtf", str(FIXTURE / "pc24.xtf"), "--repo", str(FIXTURE)]) == 0
    feature = _feature(tmp_path, FIXTURE / "pc24.xtf", FIXTURE)
    assert feature["properties"]["Tags"] == ["a", "b"]
    assert [p["coordinates"][2] for p in feature["properties"]["Pts"]] == [500.0, 501.0]


WRAPPED_23 = """<?xml version="1.0" encoding="UTF-8"?><TRANSFER xmlns="http://www.interlis.ch/INTERLIS2.3">
<HEADERSECTION SENDER="test" VERSION="2.3"><MODELS><MODEL NAME="LidarScan_V1" VERSION="2026-09-04" URI="https://example.org/models/">
</MODEL></MODELS></HEADERSECTION>
<DATASECTION><LidarScan_V1.Scans BID="b"><LidarScan_V1.Scans.LidarScan TID="o"><Name>Scan</Name><Cloud>
<Geometry3D_V2.PointCloud3D><Points>
<Geometry_V2.Coord3><COORD><C1>2600000.000</C1><C2>1200000.000</C2><C3>500.000</C3></COORD></Geometry_V2.Coord3>
<Geometry_V2.Coord3><COORD><C1>2600001.500</C1><C2>1200002.000</C2><C3>500.400</C3></COORD></Geometry_V2.Coord3>
<Geometry_V2.Coord3><COORD><C1>2600003.000</C1><C2>1200001.000</C2><C3>500.200</C3></COORD></Geometry_V2.Coord3>
</Points></Geometry3D_V2.PointCloud3D></Cloud></LidarScan_V1.Scans.LidarScan></LidarScan_V1.Scans></DATASECTION></TRANSFER>
"""


def test_conversion_to_24_writes_one_element_per_point(tmp_path):
    source, converted = tmp_path / "lidar23.xtf", tmp_path / "lidar24.xtf"
    source.write_text(WRAPPED_23)
    assert main(["convert-xtf", str(source), "--to", "2.4", "--repo", str(CLOUD), "-o", str(converted)]) == 0
    text = converted.read_text()
    assert text.count("<Geometry3D_V2:Points>") == text.count("<geom:coord>") == 3
    assert main(["validate-xtf", str(converted), "--repo", str(CLOUD)]) == 0
    assert _feature(tmp_path, converted, CLOUD)["place"] == _feature(tmp_path, source, CLOUD)["place"]


def test_a_list_of_values_has_no_xtf_23_encoding(tmp_path, capsys):
    out = tmp_path / "pc23.xtf"
    assert main(["convert-xtf", str(FIXTURE / "pc24.xtf"), "--to", "2.3", "--repo", str(FIXTURE), "-o", str(out)]) != 0
    assert "no BAG or LIST of values" in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.skipif(not (ILIVALIDATOR.exists() and shutil.which("java")), reason="ilivalidator or java not available")
def test_ilivalidator_accepts_the_repeated_elements(tmp_path):
    java = ["java", f"-Djava.io.tmpdir={tmp_path}", "-jar", str(ILIVALIDATOR)]
    run = subprocess.run(
        [*java, "--modeldir", str(FIXTURE), str(FIXTURE / "pc24.xtf")],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr
