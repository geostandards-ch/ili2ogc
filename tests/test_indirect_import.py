"""A name qualified with a model the referring MODEL imports only indirectly is reported (reference manual 3.5.1)."""

import warnings
from pathlib import Path

import pytest
from conftest import MAPPINGS_DIR, SPEC_DIR

from interlis.builder.model_builder import InterlisModelBuilder
from interlis.builder.repository import ModelRepository
from interlis.runtime.parse import parse_text

_BASE = """INTERLIS 2.4;
MODEL A (en) AT "http://x" VERSION "1" =
  TOPIC T =
    CLASS C = Name: TEXT*10; END C;
  END T;
END A.

MODEL B (en) AT "http://x" VERSION "1" =
  IMPORTS A;
  TOPIC U EXTENDS A.T =
  END U;
END B.
"""


def _model(name: str, imports: str, body: str) -> str:
    return f'MODEL {name} (en) AT "http://x" VERSION "1" =\n  IMPORTS {imports};\n{body}\nEND {name}.\n'


def _warnings(src: str, repository=None) -> list[str]:
    tree, errors = parse_text(src)
    assert not errors
    builder = InterlisModelBuilder(MAPPINGS_DIR, SPEC_DIR, repository=repository)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        builder.build(tree)
    return [str(w.message) for w in caught if "BUILD-IMPORT-INDIRECT" in str(w.message)]


def test_an_indirectly_imported_model_is_reported_once():
    body = "  TOPIC W EXTENDS A.T =\n    CLASS D EXTENDS A.T.C = END D;\n  END W;"
    (message,) = _warnings(_BASE + _model("Indirect", "UNQUALIFIED B", body))
    assert "MODEL Indirect refers to A.T" in message
    assert "does not import MODEL A" in message


def test_a_directly_imported_model_is_accepted():
    assert _warnings(_BASE + _model("Direct", "B, A", "  TOPIC V EXTENDS A.T =\n  END V;")) == []


@pytest.mark.parametrize(
    "body",
    [
        "  TOPIC V =\n    CLASS C = Name: TEXT*10; END C;\n    CLASS D EXTENDS V.C = END D;\n  END V;",
        "  TOPIC V =\n    CLASS D = Day: INTERLIS.XMLDate; END D;\n  END V;",
    ],
    ids=["own-topic", "predefined-INTERLIS"],
)
def test_own_and_predefined_names_need_no_import(body):
    assert _warnings(_BASE + _model("Own", "B", body)) == []


def test_an_indirect_import_through_the_repository_is_reported(tmp_path: Path):
    (tmp_path / "AB.ili").write_text(_BASE)
    src = "INTERLIS 2.4;\n" + _model("Indirect", "B", "  TOPIC W EXTENDS A.T =\n  END W;")
    (message,) = _warnings(src, repository=ModelRepository([tmp_path]))
    assert "does not import MODEL A" in message
