"""Trusted local Python extensions. No module names are accepted from requests."""

import importlib
import os
from functools import lru_cache


class Registry:
    def __init__(self):
        self.entries = {}

    def register(self, kind, name, version, handler):
        if (
            kind not in ("loader", "quality", "step")
            or not callable(handler)
            or not version
            or (kind, name) in self.entries
        ):
            raise ValueError("Invalid or duplicate plugin")
        self.entries[kind, name] = (version, handler)

    def get(self, kind, name):
        return self.entries[kind, name][1]

    def describe(self):
        return [
            {"capability": kind, "name": name, "version": version}
            for (kind, name), (version, _) in self.entries.items()
        ]


@lru_cache
def registry():
    from veritasgraph.hybrid import rebuild

    reg = Registry()
    reg.register(
        "loader",
        ".txt",
        "1",
        lambda raw: [(raw.decode("utf-8-sig"), {"method": "text"})],
    )
    reg.register("quality", "review", "1", lambda report: bool(report["findings"]))
    reg.register("step", "reindex", "1", rebuild)
    for name in filter(None, os.getenv("VG_PLUGINS", "").split(",")):
        plugin = importlib.import_module(name.strip())
        if plugin.API_VERSION != 1:
            raise ValueError("Unsupported plugin API")
        plugin.register(reg)
    return reg
