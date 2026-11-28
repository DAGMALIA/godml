# Copyright (c) 2024 Arturo Gutierrez Rubio Rojas
# SPDX-License-Identifier: MIT
"""Single loader for GoDML pipeline files (F2-03).

- `load_spec` loads a spec v2 file with inheritance from a central models
  repo: `godml.defaults.yaml` -> `teams/<team>.defaults.yaml` -> the model's
  `godml.yaml`. The team comes from `metadata.tags.team`.
- `load_pipeline` loads a 1.x `godml.yml` into `PipelineDefinition`, as in
  1.x (it replaces `config_service.loader.load_config` and
  `core_service.parser.load_pipeline`, which now delegate here).

Both read YAML the same way: validated path, size limit, `yaml.safe_load`,
and `${VAR}` / `${VAR:default}` resolved after merging.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from godml.core.config.resolver import resolve_env_variables
from godml.core.config.schema import PipelineDefinition
from godml.core.logger import ConfigurationError, SecurityError, godml_logger
from godml.core.path_utils import normalize_path
from godml.core.spec.v2 import API_VERSION, PipelineSpecV2

MAX_YAML_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB
YAML_SUFFIXES = (".yml", ".yaml")
MODEL_FILENAMES = ("godml.yaml", "godml.yml")
REPO_DEFAULTS = "godml.defaults.yaml"
TEAMS_DIR = "teams"
TEAM_DEFAULTS_SUFFIX = ".defaults.yaml"

_TEAM_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_REMOTE_URI = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


# ── Reading ───────────────────────────────────────────────────────────────


def validate_yaml_path(yaml_path: str | Path) -> Path:
    """Resolve `yaml_path` and check it is an existing .yml/.yaml file."""
    try:
        path = Path(yaml_path).resolve()
        if not path.exists():
            raise FileNotFoundError(f"Archivo YAML no encontrado: {yaml_path}")
        if not path.is_file():
            raise ValueError(f"Path no es un archivo: {yaml_path}")
        if path.suffix.lower() not in YAML_SUFFIXES:
            raise ValueError(f"Archivo debe ser .yml o .yaml: {yaml_path}")
        return path
    except Exception as e:  # noqa: BLE001
        raise SecurityError(f"Error validando path YAML: {e}")


def read_yaml(yaml_path: str | Path) -> dict[str, Any]:
    """Read a pipeline YAML file into a mapping (no variable resolution)."""
    path = validate_yaml_path(yaml_path)
    size = path.stat().st_size
    if size > MAX_YAML_SIZE_BYTES:
        raise ConfigurationError(
            f"Archivo YAML demasiado grande ({size / 1_048_576:.1f} MB). "
            f"Maximo permitido: {MAX_YAML_SIZE_BYTES // 1_048_576} MB. "
            "Si es un archivo de datos, usa dataset.uri en lugar de embeber "
            "datos en el YAML."
        )
    try:
        with open(path, encoding="utf-8") as f:
            content = yaml.safe_load(f)
    except yaml.YAMLError as e:
        raise ConfigurationError(f"Error parseando YAML {path}: {e}")
    except OSError as e:
        raise ConfigurationError(f"Error leyendo archivo {path}: {e}")
    if content is None:
        raise ConfigurationError(f"Archivo YAML está vacío: {path}")
    if not isinstance(content, dict):
        raise ConfigurationError(f"{path} debe contener un mapeo YAML (clave: valor)")
    return content


def _resolve_variables(content: dict[str, Any]) -> dict[str, Any]:
    try:
        resolved: dict[str, Any] = resolve_env_variables(content)
    except ConfigurationError:
        raise
    except Exception as e:  # noqa: BLE001
        raise ConfigurationError(f"Error resolviendo variables de entorno: {e}")
    return resolved


# ── Spec v2 with inheritance ──────────────────────────────────────────────


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Merge `override` onto `base`: mappings merge key by key; anything
    else (lists included) is replaced by the more specific layer."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def model_file(path: str | Path) -> Path:
    """The pipeline file for `path`: the file itself, or godml.yaml/.yml
    inside a model directory."""
    candidate = Path(path)
    if candidate.is_dir():
        for name in MODEL_FILENAMES:
            if (candidate / name).is_file():
                return candidate / name
        raise ConfigurationError(
            f"{candidate} no contiene {' ni '.join(MODEL_FILENAMES)}"
        )
    return candidate


def find_repo_root(model_path: Path) -> Path | None:
    """Closest directory above the model holding godml.defaults.yaml.

    The search stops at the first directory that is a git checkout, so a
    defaults file outside the models repository is never picked up.
    """
    start = model_path.resolve().parent
    for directory in (start, *start.parents):
        if (directory / REPO_DEFAULTS).is_file():
            return directory
        if (directory / ".git").exists():
            return None
    return None


def _team_defaults(repo_root: Path, team: Any) -> Path | None:
    if team is None:
        return None
    if not isinstance(team, str) or not _TEAM_NAME.match(team):
        raise ConfigurationError(
            f"metadata.tags.team inválido: {team!r} (letras, números, '-' y '_')"
        )
    teams_dir = (repo_root / TEAMS_DIR).resolve()
    path = (teams_dir / f"{team}{TEAM_DEFAULTS_SUFFIX}").resolve()
    if not path.is_relative_to(teams_dir):
        raise SecurityError(f"Ruta de defaults de equipo fuera de {teams_dir}")
    return path if path.is_file() else None


def spec_layers(path: str | Path) -> list[tuple[Path, dict[str, Any]]]:
    """The files a spec v2 is built from, least specific first."""
    model_path = validate_yaml_path(model_file(path))
    model = read_yaml(model_path)
    if model.get("apiVersion") != API_VERSION:
        raise ConfigurationError(
            f"{model_path} no es spec v2 (apiVersion: {API_VERSION}); "
            "los godml.yml de 1.x se cargan con load_pipeline"
        )
    layers: list[tuple[Path, dict[str, Any]]] = []
    repo_root = find_repo_root(model_path)
    if repo_root is not None:
        repo_file = repo_root / REPO_DEFAULTS
        layers.append((repo_file, read_yaml(repo_file)))
        so_far = deep_merge(layers[0][1], model)
        team = so_far.get("metadata", {}).get("tags", {}).get("team")
        team_file = _team_defaults(repo_root, team)
        if team_file is not None:
            layers.append((team_file, read_yaml(team_file)))
    layers.append((model_path, model))
    return layers


def load_spec(path: str | Path) -> PipelineSpecV2:
    """Load a spec v2 pipeline (a godml.yaml file or its model directory)."""
    layers = spec_layers(path)
    merged: dict[str, Any] = {}
    for _, content in layers:
        merged = deep_merge(merged, content)
    resolved = _resolve_variables(merged)
    sources = " -> ".join(str(p) for p, _ in layers)
    try:
        spec = PipelineSpecV2.model_validate(resolved)
    except ValidationError as e:
        raise ConfigurationError(f"Spec v2 inválida ({sources}):\n{e}") from e
    godml_logger.info(f"Spec v2 cargada desde {sources}")
    return spec


# ── 1.x godml.yml ─────────────────────────────────────────────────────────


def _normalize_local_paths(content: dict[str, Any]) -> None:
    # Remote URIs (s3://, gs://, http(s)://...) stay as they are:
    # normalize_path would treat them as Windows paths.
    for section, key in (("dataset", "uri"), ("deploy", "batch_output")):
        value = (content.get(section) or {}).get(key)
        if isinstance(value, str) and not _REMOTE_URI.match(value):
            content[section][key] = normalize_path(value)


def load_pipeline(
    yaml_path: str | Path, *, normalize_paths: bool = True
) -> PipelineDefinition:
    """Load a 1.x godml.yml into `PipelineDefinition`.

    `normalize_paths` turns local `dataset.uri` / `deploy.batch_output` into
    absolute paths, as 1.x `load_pipeline` did (1.x `load_config` did not).
    """
    content = read_yaml(yaml_path)
    if "apiVersion" in content:
        raise ConfigurationError(
            f"{yaml_path} usa spec v2 (apiVersion: {content['apiVersion']}); "
            "esta versión todavía no ejecuta pipelines en spec v2"
        )
    content = _resolve_variables(content)
    if normalize_paths:
        try:
            _normalize_local_paths(content)
        except Exception as e:  # noqa: BLE001
            raise ConfigurationError(f"Error normalizando rutas: {e}")
    try:
        pipeline = PipelineDefinition(**content)
    except Exception as e:  # noqa: BLE001
        raise ConfigurationError(f"Error creando definición de pipeline: {e}")
    godml_logger.info(f"Pipeline cargado desde {yaml_path}")
    return pipeline
