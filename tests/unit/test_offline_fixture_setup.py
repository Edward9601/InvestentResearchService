from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture
def sec_fixture_directory() -> Path:
    """Return the synthetic SEC fixture directory."""
    return Path(__file__).resolve().parents[1] / "fixtures" / "sec"


def test_offline_sec_fixture_directory_has_four_json_documents(
    sec_fixture_directory: Path,
) -> None:
    """The setup provides both datasets for AMD and RDDT without network access."""
    fixture_names = {
        "amd-companyfacts.json",
        "amd-submissions.json",
        "rddt-companyfacts.json",
        "rddt-submissions.json",
    }
    fixtures = {path.name for path in sec_fixture_directory.glob("*.json") if path.is_file()}

    assert fixtures == fixture_names
    for fixture_name in fixture_names:
        with (sec_fixture_directory / fixture_name).open(encoding="utf-8") as fixture:
            json.load(fixture)
