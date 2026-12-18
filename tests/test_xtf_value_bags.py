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
    # 2: warnings only (the pointcloud3d fixture keeps the INTERLIS 2.3 Units and CoordSys).
    assert main(["convert-jsonfg", str(xtf), "--repo", str(repo), "-o", str(out)]) in (0, 2)
    return json.loads(out.read_text())["features"][0]


def test_repeated_elements_are_read_as_the_values_of_the_list(tmp_path):
    assert main(["validate-xtf", str(FIXTURE / "pc24.xtf"), "--repo", str(FIXTURE)]) == 0
    feature = _feature(tmp_path, FIXTURE / "pc24.xtf", FIXTURE)
    assert feature["properties"]["Tags"] == ["a", "b"]
    assert [p["coordinates"][2] for p in feature["properties"]["Pts"]] == [500.0, 501.0]


def test_conversion_to_24_writes_one_element_per_point(tmp_path):
    converted = tmp_path / "lidar24.xtf"
    source = CLOUD / "lidarscan.xtf"
    assert main(["convert-xtf", str(source), "--to", "2.4", "--repo", str(CLOUD), "-o", str(converted)]) in (0, 2)
    text = converted.read_text()
    assert text.count("<Geometry3D_V2:Points>") == text.count("<geom:coord>") == 3
    assert main(["validate-xtf", str(converted), "--repo", str(CLOUD)]) in (0, 2)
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
