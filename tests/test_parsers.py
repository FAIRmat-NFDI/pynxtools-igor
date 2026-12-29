# SPDX-FileCopyrightText: The pynxtools-igor Authors
#
# This file is part of pynxtools-igor.
#
# SPDX-License-Identifier: Apache-2.0
"""Tests for the file parsers of the igor reader."""

import shutil
from pathlib import Path

import pytest
from pynxtools.dataconverter.readers.parsers.probe import FileProbe
from pynxtools.dataconverter.readers.parsers.registry import UnsupportedFileError
from pynxtools.dataconverter.template import Template

from pynxtools_igor.parsers import EntryFileParser, IbwParser, PxpParser
from pynxtools_igor.reader import IgorReader

DATA = Path(__file__).parent / "data"


def read(*files: Path, objects: tuple | None = None) -> IgorReader:
    """Read the files with the igor reader and return the reader."""
    reader = IgorReader()
    reader.read(
        template=Template(),
        file_paths=tuple(str(file) for file in files),
        objects=objects,
    )
    return reader


# --- Which parser reads which file -------------------------------------------


@pytest.mark.parametrize(
    "file, parser",
    [
        pytest.param("Norm_0057.ibw", IbwParser, id="ibw"),
        pytest.param("Fig2a.pxp", PxpParser, id="pxp"),
        pytest.param("Scan57_59.yaml.entry", EntryFileParser, id="entry"),
    ],
)
def test_parser_accepts_its_file(file, parser):
    """Each parser accepts its example file."""
    assert parser.match(FileProbe.from_path(DATA / file))


@pytest.mark.parametrize(
    "name, parser",
    [
        pytest.param("text.ibw", IbwParser, id="ibw"),
        pytest.param("text.pxp", PxpParser, id="pxp"),
    ],
)
def test_parser_rejects_a_text_file(tmp_path, name, parser):
    """A text file with the extension of an Igor file is not read as one."""
    file = tmp_path / name
    file.write_text("This is not an Igor file.\n", encoding="utf-8")
    result = parser.match(FileProbe.from_path(file))
    assert not result
    assert "does not match the expected format" in result.reason


def test_entry_parser_rejects_a_binary_file(tmp_path):
    """A binary file is not an entry file, even with the extension .entry."""
    file = tmp_path / "scan.entry"
    shutil.copy(DATA / "Norm_0057.ibw", file)
    assert not EntryFileParser.match(FileProbe.from_path(file))


# --- What the parsers read ----------------------------------------------------


def test_ibw_entry_has_data_axes_and_notes():
    """An ibw file without entry file gives one entry with axis0 and the notes."""
    entry = read(DATA / "Norm_0057.ibw").parsed["Norm_0057"]
    assert entry.get_dims("data") == ["axis0"]
    assert entry.get_data("axis0.index") == 0
    assert entry.get_data("data").shape == entry.get_data("axis0.data").shape
    assert entry.get_metadata("note/SCAN_N") == "57"


def test_entry_file_renames_ibw_entry_and_axis():
    """The entry file gives the entry and the axis their names and units."""
    reader = read(DATA / "Norm_0057.ibw", DATA / "Norm57.yaml.entry")
    entry = reader.parsed["Scan57"]
    assert entry.get_dims("data") == ["theta"]
    assert entry.get_data("theta.units") == "degree"
    assert entry.get_data("data.units") == "counts/monitor"


def test_entry_dict_as_object():
    """The entry dicts can also be given as an object instead of a file."""
    objects = ({"Scan57": {"data": "Norm_0057.ibw", "axis0_name": "theta"}},)
    reader = read(DATA / "Norm_0057.ibw", objects=objects)
    assert reader.parsed["Scan57"].get_dims("data") == ["theta"]


def test_pxp_entries_from_entry_file():
    """A pxp file gives one entry for each entry dict, with the axis wave."""
    reader = read(DATA / "Fig2a.pxp", DATA / "Scan57_59.yaml.entry")
    assert set(reader.parsed) == {"Scan57", "Scan59"}
    entry = reader.parsed["Scan57"]
    assert entry.get_dims("data") == ["l"]
    assert entry.get_data("l.units") == "r.l.u."
    assert entry.get_metadata("entry_title") == "Scan at 16 K"


def test_pxp_missing_wave_raises(tmp_path):
    """An entry dict that names a wave that is not in the file gives an error."""
    entry_file = tmp_path / "scans.entry"
    entry_file.write_text("scan:\n  data: root/no_such_wave\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not found in file"):
        read(DATA / "Fig2a.pxp", entry_file)


# --- Errors for files that do not fit together --------------------------------


def test_ibw_and_pxp_together_raise():
    """ibw and pxp files cannot be converted together."""
    with pytest.raises(ValueError, match="either"):
        read(DATA / "Norm_0057.ibw", DATA / "Fig2a.pxp")


def test_entry_file_with_a_list_raises(tmp_path):
    """Each entry in an entry file must be a dict."""
    entry_file = tmp_path / "scans.entry"
    entry_file.write_text("scan:\n  - Norm_0057.ibw\n", encoding="utf-8")
    with pytest.raises(ValueError, match="only dicts"):
        read(DATA / "Norm_0057.ibw", entry_file)


def test_entry_file_without_data_file_raises():
    """An entry file alone has no waves to put into entries."""
    with pytest.raises(UnsupportedFileError):
        read(DATA / "Norm57.yaml.entry")


def test_unsupported_file_raises(tmp_path):
    """A file that no parser reads gives an error with the reason of each parser."""
    file = tmp_path / "notes.txt"
    file.write_text("some notes\n", encoding="utf-8")
    with pytest.raises(UnsupportedFileError, match="IbwParser"):
        read(DATA / "Norm_0057.ibw", file)
