from pathlib import Path

from vis_lang_interface.testing import assert_thin


def test_backend_does_not_import_the_host():
    assert_thin(Path(__file__).resolve().parents[1] / "babashka/backend/src")
