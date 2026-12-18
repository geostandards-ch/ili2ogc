"""The 3D example models compile with ili2c, which accepts only models of one INTERLIS language version."""

import shutil
import subprocess
from pathlib import Path

import pytest

ILI2C = Path("/ili2c/ili2c.jar")
FIXTURES = Path(__file__).parent / "fixtures"

pytestmark = pytest.mark.skipif(not (ILI2C.exists() and shutil.which("java")), reason="ili2c or java not available")


@pytest.mark.parametrize(
    "model",
    [
        "solid3d/Building3D_V1.ili",
        "compositecurve3d/RoadAxis_V1.ili",
        "pointcloud3d/LidarScan_V1.ili",
        "tin3d/GeologicalLayer_V1.ili",
    ],
)
def test_the_model_compiles_with_its_base_models(model, tmp_path):
    path = FIXTURES / model
    run = subprocess.run(
        ["java", f"-Djava.io.tmpdir={tmp_path}", "-jar", str(ILI2C), "--modeldir", str(path.parent), str(path)],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr
