#
# Copyright The NOMAD Authors.
#
# This file is part of NOMAD. See https://nomad-lab.eu for further info.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
"""Igor pro reader implementation for the DataConverter."""

import logging
from collections import Counter
from pathlib import Path
from typing import Any, ClassVar

from pynxtools.dataconverter.readers.multi.reader import MultiFormatReader
from pynxtools.dataconverter.readers.parsers.file_parser import FileParser
from pynxtools.dataconverter.readers.parsers.parsed_data import ParsedData
from pynxtools.dataconverter.readers.parsers.probe import FileProbe

from pynxtools_igor.parsers import (
    EntryFileParser,
    IbwParser,
    PxpParser,
    check_entry_dicts,
    parse_note,  # noqa: F401 (so that old imports from the reader still work)
)

logger = logging.getLogger("pynxtools")


class IgorReader(MultiFormatReader):
    """Reader for FHI specific igor binarywave files"""

    supported_nxdls = ["*"]

    # pynxtools finds the parser for each data file and entry file.
    file_parsers: ClassVar[list[type[FileParser]]] = [
        IbwParser,
        PxpParser,
        EntryFileParser,
    ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The entry dicts given as an object, by entry name.
        self.entries: dict[str, dict[str, Any]] = {}

        self.extensions = {
            ".yml": self.handle_eln_file,
            ".yaml": self.handle_eln_file,
            ".json": self.set_config_file,
        }

    def handle_objects(self, objects: tuple[Any]) -> dict[str, Any]:
        if not isinstance(objects, tuple) or not len(objects) == 1:
            raise ValueError(
                f"Expect tuple of length 1 as objects, got {type(objects)}",
            )
        if not isinstance(objects[0], dict):
            # We expect a dict of entry name dicts with data entries with wave paths as entries
            raise ValueError(f"Expected dict as first object, got {type(objects[0])}!")
        self.entries.update(check_entry_dicts(objects[0]))
        return {}

    def get_data(self, key: str, path: str) -> Any:
        """``@data:dims`` gives the axis names of the data, e.g. for ``@axes``."""
        if path == "dims":
            return self.get_data_dims(key, path)
        return super().get_data(key, path)

    def get_data_dims(self, key: str, path: str) -> list[str]:
        """The axis names of the data: they replace ``*`` in the config file."""
        parsed_entry = self.current_parsed_entry()
        return parsed_entry.get_dims("data") if parsed_entry is not None else []

    def combine_entries(self, name: str, entries: list[ParsedData]) -> ParsedData:
        """Keep ibw files with the same name apart.

        ``post_process`` gives each of these files its own entry name, so it
        does not matter which one is returned here.
        """
        return entries[0]

    def post_process(self) -> None:
        """Make the entries from the ibw or pxp files and the entry dicts."""
        # The entry dicts: first the object, then the entry files in order.
        for parser, _ in self.parsed_files:
            if isinstance(parser, EntryFileParser):
                self.entries.update(parser.entry_dicts)
        ibw_files = [
            (parser, probe)
            for parser, probe in self.parsed_files
            if isinstance(parser, IbwParser)
        ]
        pxp_parsers = [
            parser for parser, _ in self.parsed_files if isinstance(parser, PxpParser)
        ]
        if ibw_files and pxp_parsers or len(pxp_parsers) > 1:
            # we only support either (multiple) ibw files, or one pxp experiment
            raise ValueError(
                "This reader supports either (multiple) ibw files, or one pxp file! "
                f"Got {len(ibw_files)} iwb file(s), and {len(pxp_parsers)} pxp file(s).",
            )
        if ibw_files:
            self.parsed = self.ibw_entries(ibw_files)
        elif pxp_parsers:
            self.parsed = pxp_parsers[0].make_entries(self.entries)

    def ibw_entries(
        self, ibw_files: list[tuple[IbwParser, FileProbe]]
    ) -> dict[str, ParsedData]:
        """
        One entry for every ibw file.

        A file that an entry file assigns (via its "data" key) gets that entry.
        "data" can be the file name (scan.ibw) or a path ending in it
        (x/scan.ibw); if it matches more than one file, an error asks for a
        longer path. Every other file is named after its file name without the
        extension. If several files share that name, parent folder names are
        prepended with "__", one level at a time, until the names are unique
        (x/scan.ibw and y/scan.ibw become x__scan and y__scan; a/data/scan.ibw
        and b/data/scan.ibw become a__data__scan and b__data__scan). The same
        file given twice is only read once.
        """
        # resolve every path once; drop exact duplicates
        resolved: dict[Path, tuple[IbwParser, str]] = {}
        for parser, probe in ibw_files:
            path = probe.path.resolve()
            if path in resolved:
                logger.warning(
                    f"{probe.path} was given more than once; reading it once."
                )
            else:
                resolved[path] = (parser, str(probe.path))

        # files assigned in an entry file: "data" must match exactly one file
        names: dict[str, str] = {}
        for entry, entry_dict in self.entries.items():
            data_parts = Path(entry_dict.get("data", "")).parts
            if not data_parts:
                continue
            matches = [
                file
                for path, (_, file) in resolved.items()
                if path.parts[-len(data_parts) :] == data_parts
            ]
            if len(matches) > 1:
                raise ValueError(
                    f"Entry '{entry}' refers to '{entry_dict['data']}', which "
                    f"matches several files: {', '.join(matches)}. Use a path "
                    "that includes the folder name (e.g. x/scan.ibw) in the "
                    "entry file."
                )
            for file in matches:
                names[file] = entry

        # all other files: name from the file name, plus folders if needed
        taken = set(self.entries)
        folders = {
            file: path.parent.parts[1:]
            for path, (_, file) in resolved.items()
            if file not in names
        }
        derived = {file: Path(file).stem for file in folders}
        depth = dict.fromkeys(folders, 0)

        while True:
            counts = Counter(derived.values())
            clashing = [f for f, n in derived.items() if counts[n] > 1 or n in taken]
            if not clashing:
                break
            for file in clashing:
                if depth[file] == len(folders[file]):
                    raise ValueError(
                        "Could not derive unique entry names for "
                        f"{', '.join(clashing)}. Assign them to entries in an "
                        "entry file."
                    )
                depth[file] += 1
                derived[file] = f"{folders[file][-depth[file]]}__{derived[file]}"

        # the entry of each file, changed by its entry dict if it has one
        names |= derived
        return {
            names[file]: parser.make_entry(self.entries.get(names[file], {}))
            for parser, file in resolved.values()
        }


READER = IgorReader
