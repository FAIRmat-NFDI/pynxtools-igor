# SPDX-FileCopyrightText: The pynxtools-igor Authors
#
# This file is part of pynxtools-igor.
#
# SPDX-License-Identifier: Apache-2.0
"""File parsers for Igor Pro files and for entry files."""

import re
import struct
from collections.abc import Callable
from typing import Any, ClassVar, Literal

import numpy as np
import yaml
from igor2 import binarywave, packed
from pynxtools.dataconverter.readers.parsers.file_parser import FileParser
from pynxtools.dataconverter.readers.parsers.parsed_data import ParsedData
from pynxtools.dataconverter.readers.parsers.probe import FileProbe


def parse_note(bnote: bytes) -> dict[str, Any]:
    """
    Parsers the note field of the igor binarywave file.
    It assumes that the note field contains key-value pairs of the
    form 'key=value' separated by newlines, semicolons, or
    whitespace before the next 'key='. Values may contain spaces
    and further '=' characters.

    Args:
        bnote (bytes): The bytes of the binarywave note field.

    Returns:
        Dict[str, Any]: The dictionary of the parsed note field.
    """
    note = bnote.decode("utf-8").replace("\r", "\n")
    notes = {}
    for line in re.split(r"[;\n]+|\s+(?=[^\s;=]+=)", note):
        key, sep, val = line.partition("=")
        if sep and key.strip():
            notes[key.strip()] = val.strip()

    return notes


def axis_from(ibw_data: dict[str, Any], dim: int) -> np.ndarray:
    """
    Returns the axis values for a given dimension from the wave header.

    Args:
        ibw_data (Dict[str, Any]): The ibw data containing the wave_header.
        dim (int): The dimension to return the axis for.

    Returns:
        np.ndarray: The axis values.
    """
    wave_header = ibw_data["wave"]["wave_header"]
    return (
        wave_header["sfA"][dim] * np.arange(wave_header["nDim"][dim])
        + wave_header["sfB"][dim]
    )


def axis_units_from(ibw_data: dict[str, Any], dim: int) -> str:
    """
    Returns the unit for a given dimension from the wave header.

    Args:
        ibw_data (Dict[str, Any]): The ibw data containing the wave_header.
        dim (int): The dimension to return the unit for.

    Returns:
        str: The axis units
    """
    unit_arr = ibw_data["wave"]["wave_header"]["dimUnits"][dim]

    unit = ""
    for elem in unit_arr:
        unit += elem.decode("utf-8")

    return unit


def iterate_dictionary(dic, key_string):
    """Recursively iterate in dictionary and give back its values"""
    keys = key_string.split("/", 1)
    if keys[0] not in dic and bytes(keys[0], "utf8") in dic:
        keys[0] = bytes(keys[0], "utf8")
    if keys[0] in dic:
        if len(keys) == 1:
            return dic[keys[0]]
        if not len(keys) == 1:
            return iterate_dictionary(dic[keys[0]], keys[1])
    else:
        return None


def wave_entry(
    wave: dict[str, Any],
    entry_dict: dict[str, Any],
    find_wave: Callable[[str], dict[str, Any]] | None = None,
) -> ParsedData:
    """
    Make one entry from a wave, as the config file reads it.

    The entry has the data and its units, and for each axis of the wave
    its values (``<axis>.data``), units (``<axis>.units``) and number
    (``<axis>.index``). The wave notes become metadata under ``note/``.

    The entry dict of an entry file can change this:
    - ``axisN_name``, ``axisN_units`` and ``data_units`` replace the axis
      name ``axisN`` and the units from the wave.
    - ``axisN`` and ``data_errors`` name other waves for the axis values and
      the errors. They need ``find_wave``, so only pxp files have them.
    - ``metadata`` adds more metadata.

    Args:
        wave: The wave, as igor2 reads it (with the key "wave").
        entry_dict: The entry dict, or ``{}`` if there is none.
        find_wave: Finds another wave by its path in the pxp file.

    Returns:
        The entry. Its ``dims["data"]`` are the axis names.
    """
    header = wave["wave"]["wave_header"]
    data: dict[str, Any] = {}
    axis_names = []
    for dim in range(header["nDim"].size):
        # Only dimensions with values are axes.
        if header["nDim"][dim] == 0:
            continue
        axis_name = entry_dict.get(f"axis{dim}_name", f"axis{dim}")
        # The axis values come from another wave, or from the wave header.
        if find_wave is not None and f"axis{dim}" in entry_dict:
            axis_wave = find_wave(f"axis{dim}")
            data[f"{axis_name}.data"] = axis_wave["wave"]["wData"]
            data[f"{axis_name}.units"] = axis_wave["wave"]["data_units"]
        else:
            data[f"{axis_name}.data"] = axis_from(wave, dim)
            data[f"{axis_name}.units"] = axis_units_from(wave, dim)
        if f"axis{dim}_units" in entry_dict:
            data[f"{axis_name}.units"] = entry_dict[f"axis{dim}_units"]
        data[f"{axis_name}.index"] = dim
        axis_names.append(axis_name)

    if find_wave is not None and "data_errors" in entry_dict:
        data["data.errors"] = find_wave("data_errors")["wave"]["wData"]
    data["data"] = wave["wave"]["wData"]
    data["data.units"] = entry_dict.get("data_units", wave["wave"]["data_units"])

    metadata = {
        f"note/{key}": val for key, val in parse_note(wave["wave"]["note"]).items()
    }
    metadata.update(entry_dict.get("metadata", {}))
    return ParsedData(data=data, metadata=metadata, dims={"data": axis_names})


class IbwParser(FileParser):
    """
    A parser for Igor binary wave files (``.ibw``).

    Each file is one wave and gives one entry, named after the file. The
    reader can still rename the entry and change it with an entry file (see
    ``make_entry``).
    """

    supported_file_extensions: ClassVar[tuple[str, ...]] = (".ibw",)
    supported_vendor: ClassVar[str | None] = "Wavemetrics"

    @classmethod
    def matches_file(cls, probe: FileProbe) -> bool:
        """The file starts with the version of the ibw format: 1, 2, 3 or 5."""
        if len(probe.head) < 2:
            return False
        # The byte order depends on the computer that wrote the file.
        return any(
            struct.unpack(f"{order}h", probe.head[:2])[0] in (1, 2, 3, 5)
            for order in "<>"
        )

    def _parse(self, probe: FileProbe, **options: Any) -> dict[str, ParsedData]:
        """Read the wave. Its entry is named after the file, without ``.ibw``."""
        self.wave = binarywave.load(probe.path)
        return {probe.path.stem: self.make_entry({})}

    def make_entry(self, entry_dict: dict[str, Any]) -> ParsedData:
        """Make the entry of the wave, changed by the entry dict of an entry file."""
        return wave_entry(self.wave, entry_dict)


class PxpParser(FileParser):
    """
    A parser for Igor packed experiment files (``.pxp``).

    A pxp file holds many waves. Which waves go into which entry is only
    known from the entry dicts, so this parser makes no entries itself. The
    reader calls ``make_entries`` once it has read the entry files.
    """

    supported_file_extensions: ClassVar[tuple[str, ...]] = (".pxp",)
    supported_vendor: ClassVar[str | None] = "Wavemetrics"

    @classmethod
    def matches_file(cls, probe: FileProbe) -> bool:
        """
        The file starts with the header of a record, as igor2 checks it.

        The header has the record type (a small number) and the size of the
        record, which must fit into the file.
        """
        if len(probe.head) < 8:
            return False
        # The byte order depends on the computer that wrote the file.
        for order in "<>":
            record_type, _, size = struct.unpack(f"{order}HhI", probe.head[:8])
            # The highest bit of the record type is a flag, so it is left out.
            if (record_type & 0x7FFF) < 0x100 and size <= probe.size:
                return True
        return False

    def _parse(self, probe: FileProbe, **options: Any) -> dict[str, ParsedData]:
        """Read all waves of the file. They go into entries in ``make_entries``."""
        _, self.waves = packed.load(probe.path)
        self.file = probe.path
        return {}

    def make_entries(
        self, entry_dicts: dict[str, dict[str, Any]]
    ) -> dict[str, ParsedData]:
        """
        Make one entry for each entry dict.

        Raises:
            ValueError: An entry dict has no ``data``, or names a wave that
                is not in the file.
        """
        entries = {}
        for entry, entry_dict in entry_dicts.items():
            if "data" not in entry_dict:
                raise ValueError(f"'data' not found for entry {entry}.")

            def find_wave(key: str, entry_dict: dict[str, Any] = entry_dict) -> Any:
                """Find the wave of ``key`` in the entry dict, e.g. "axis0"."""
                wave = iterate_dictionary(self.waves, entry_dict[key])
                if not wave:
                    raise ValueError(
                        f"'{key}' wave {entry_dict[key]} not found in file {self.file}.",
                    )
                return wave.wave

            entries[entry] = wave_entry(find_wave("data"), entry_dict, find_wave)
        return entries


class EntryFileParser(FileParser):
    """
    A parser for entry files (``.entry``).

    An entry file is a yaml file with one entry dict per entry, e.g.
    ``Scan57: {data: Norm_0057.ibw, axis0_name: theta}``. It says which wave
    goes into which entry, and how to name and describe it.

    It is a metadata file for the ibw and pxp files. The reader uses its
    entry dicts in ``post_process``, after all files are read.
    """

    supported_file_extensions: ClassVar[tuple[str, ...]] = (".entry",)
    role: ClassVar[Literal["primary", "metadata"]] = "metadata"
    compatible_primary: ClassVar[tuple[type[FileParser], ...]] = (IbwParser, PxpParser)

    @classmethod
    def matches_file(cls, probe: FileProbe) -> bool:
        """The file is text, not binary."""
        return probe.text_head is not None

    def _parse(self, probe: FileProbe, **options: Any) -> dict[str, ParsedData]:
        """
        Read the entry dicts.

        Raises:
            ValueError: The file has an entry that is not a dict.
        """
        with open(probe.path, encoding="utf-8") as file:
            self.entry_dicts = check_entry_dicts(yaml.safe_load(file))
        return {}

    def add_metadata_to(self, entries: dict[str, ParsedData]) -> None:
        """
        Add nothing here: the reader uses ``entry_dicts`` itself.

        The entry dicts are not metadata of one entry. They say which
        entries to make, so they are needed before the entries exist.
        """


def check_entry_dicts(entry_dicts: Any) -> dict[str, dict[str, Any]]:
    """
    Check that ``entry_dicts`` has one dict for each entry, and return it.

    Raises:
        ValueError: ``entry_dicts`` or one of its entries is not a dict.
    """
    if not isinstance(entry_dicts, dict):
        raise ValueError(
            f"Expected a dict with one entry dict per entry, got {type(entry_dicts)}!"
        )
    for name, entry in entry_dicts.items():
        if not isinstance(entry, dict):
            raise ValueError(
                f"Entry dict need to contain only dicts, got {type(entry)} for key {name}!",
            )
    return entry_dicts
