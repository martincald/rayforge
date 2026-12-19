"""A damaged config.yaml must not stop the app from starting."""

import pytest

import swiftcut.config
from swiftcut.app import _read_language_from_config


@pytest.mark.parametrize(
    "content, expected",
    [
        (b"language: de\n", "de"),
        (b"", None),
        (b"\x00\xff{{{ not: [yaml\n\t\tbad\x80", None),
        (b"- 1\n- 2\n", None),
        (b"42\n", None),
        (b"language: [1, 2]\n", None),
        (b"language: ''\n", None),
        (b"theme: \xe4\xf6\xfc\n", None),
    ],
)
def test_reading_the_language_survives_a_damaged_config(
    tmp_path, monkeypatch, content, expected
):
    path = tmp_path / "config.yaml"
    path.write_bytes(content)
    monkeypatch.setattr(swiftcut.config, "CONFIG_FILE", path)

    assert _read_language_from_config() == expected


def test_a_missing_or_unreadable_config_is_no_language(tmp_path, monkeypatch):
    monkeypatch.setattr(
        swiftcut.config, "CONFIG_FILE", tmp_path / "nothing.yaml"
    )
    assert _read_language_from_config() is None

    monkeypatch.setattr(swiftcut.config, "CONFIG_FILE", tmp_path)  # a folder
    assert _read_language_from_config() is None
