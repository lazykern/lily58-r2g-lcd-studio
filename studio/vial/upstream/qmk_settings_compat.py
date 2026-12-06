"""QMK Settings schema access without Qt.

Vial's `editor/qmk_settings.py` is a QTabWidget that also happens to own three class
methods the protocol layer calls (`is_qsid_supported`, `qsid_serialize`,
`qsid_deserialize`). `protocol/keyboard_comm.py` imports the whole editor module at call
time, which drags in PyQt5 — so we keep the three methods and the schema, and drop the
widgets. Same names and same behaviour as upstream; the schema ships next to this file.

SPDX-License-Identifier: GPL-2.0-or-later
"""
import json
from collections import defaultdict
from pathlib import Path


class QmkSettings:
    settings_defs = None
    qsid_fields = None

    @classmethod
    def initialize(cls, path=None) -> None:
        cls.qsid_fields = defaultdict(list)
        with open(path or Path(__file__).with_name("qmk_settings.json"), "r") as inf:
            cls.settings_defs = json.load(inf)
        for tab in cls.settings_defs["tabs"]:
            for field in tab["fields"]:
                cls.qsid_fields[field["qsid"]].append(field)

    @classmethod
    def _fields(cls, qsid):
        if cls.qsid_fields is None:
            cls.initialize()
        return cls.qsid_fields[qsid]

    @classmethod
    def is_qsid_supported(cls, qsid):
        """Return whether this qsid appears in the schema.

        Must not go through `_fields`: `qsid_fields` is a defaultdict, and looking a key up
        would insert it, making every qsid look supported.
        """
        if cls.qsid_fields is None:
            cls.initialize()
        return qsid in cls.qsid_fields

    @classmethod
    def qsid_serialize(cls, qsid, data):
        """Internal representation -> the bytes the firmware expects (little endian)."""
        fields = cls._fields(qsid)
        if fields[0]["type"] == "boolean":
            return data.to_bytes(fields[0].get("width", 1), byteorder="little")
        if fields[0]["type"] == "integer":
            return data.to_bytes(fields[0]["width"], byteorder="little")
        raise RuntimeError("unsupported field")

    @classmethod
    def qsid_deserialize(cls, qsid, data):
        """The bytes the firmware sent -> internal representation."""
        fields = cls._fields(qsid)
        if fields[0]["type"] == "boolean":
            return int.from_bytes(data[0:fields[0].get("width", 1)], byteorder="little")
        if fields[0]["type"] == "integer":
            return int.from_bytes(data[0:fields[0]["width"]], byteorder="little")
        raise RuntimeError("unsupported field")
