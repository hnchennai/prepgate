# SPDX-License-Identifier: Apache-2.0
"""Config loader. Rules, weights and patterns live in versioned YAML files, not in code."""

import datetime
import hashlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from prepgate_engine.errors import SAFE_TOKEN, EngineError, ErrorCode
from prepgate_engine.logging_setup import LogEvent, log_event

SUFFIXES = (".yaml", ".yml")
MAX_BYTES = 1024 * 1024


@dataclass(frozen=True)
class ConfigFile:
    path: str
    version: str
    sha256: str
    data: Mapping[str, Any]


@dataclass(frozen=True)
class LoadedConfig:
    """Every config file, keyed by its POSIX path relative to the config folder."""

    files: Mapping[str, ConfigFile]

    @property
    def config_hashes(self) -> dict[str, str]:
        return {path: self.files[path].sha256 for path in sorted(self.files)}

    @property
    def config_versions(self) -> dict[str, str]:
        return {path: self.files[path].version for path in sorted(self.files)}


class _StrictLoader(yaml.SafeLoader):
    """Safe loader that refuses a mapping with the same key twice.

    Plain YAML keeps the last one in silence. For a weight or a threshold that is a trap.
    """


def _mapping_without_duplicates(loader: _StrictLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    seen: set[Any] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=True)
        try:
            duplicate = key in seen
            seen.add(key)
        except TypeError:  # unhashable key, construct_mapping below reports it
            continue
        if duplicate:
            raise yaml.YAMLError
    return loader.construct_mapping(node, deep=True)


_StrictLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping_without_duplicates
)


def _parse(raw: bytes) -> object:
    """The parsed file, or None when it is not YAML we accept.

    Anchors and aliases are refused before anything is built. Config needs none, and a
    few hundred bytes of nested aliases stand for billions of items once code walks them.
    """
    try:
        for event in yaml.parse(raw, Loader=yaml.SafeLoader):
            if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
                return None
        return yaml.load(raw, Loader=_StrictLoader)  # _StrictLoader is a SafeLoader
    except yaml.YAMLError:
        return None


def _refuse(code: ErrorCode, relative: str, index: int) -> EngineError:
    """Log which file was refused, then build the error. The error text names no file."""
    if SAFE_TOKEN.fullmatch(relative):
        log_event(
            LogEvent.CONFIG_REFUSED, level=logging.ERROR, code=code.value, config_file=relative
        )
    else:
        log_event(LogEvent.CONFIG_REFUSED, level=logging.ERROR, code=code.value, file_index=index)
    return EngineError(code)


def load_config(config_dir: Path) -> LoadedConfig:
    """Load every YAML file under `config_dir`. Each needs a top-level `version`.

    `.yaml` and `.yml` match in any letter case, so no config file is skipped in silence.
    A symbolic link anywhere in the tree is refused, and so is a file over 1 MB.
    """
    if not config_dir.is_dir():
        raise EngineError(ErrorCode.CONFIG_DIR_MISSING)
    files: dict[str, ConfigFile] = {}
    for index, path in enumerate(sorted(config_dir.rglob("*"))):
        relative = path.relative_to(config_dir).as_posix()
        if path.is_symlink():
            raise _refuse(ErrorCode.CONFIG_SYMLINK, relative, index)
        if not path.is_file() or path.suffix.lower() not in SUFFIXES:
            continue
        if path.stat().st_size > MAX_BYTES:
            raise _refuse(ErrorCode.CONFIG_TOO_LARGE, relative, index)
        raw = path.read_bytes()
        data = _parse(raw)
        if not isinstance(data, dict):
            raise _refuse(ErrorCode.CONFIG_INVALID, relative, index)
        version = data.get("version")
        usable = isinstance(version, str | int | float | datetime.date) and not isinstance(
            version, bool
        )
        if not usable or not str(version).strip():
            raise _refuse(ErrorCode.CONFIG_VERSION_MISSING, relative, index)
        files[relative] = ConfigFile(
            path=relative,
            version=str(version),
            sha256=hashlib.sha256(raw).hexdigest(),
            data=data,
        )
    return LoadedConfig(files)
