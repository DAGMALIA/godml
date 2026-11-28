# Copyright (c) 2024 Arturo Gutierrez Rubio Rojas
# SPDX-License-Identifier: MIT
"""1.x `load_config`; the implementation lives in `godml.core.loader` (F2-03)."""

from pathlib import Path

from godml.core.config.schema import PipelineDefinition
from godml.core.loader import MAX_YAML_SIZE_BYTES, load_pipeline

__all__ = ["MAX_YAML_SIZE_BYTES", "load_config"]


def load_config(path: str | Path) -> PipelineDefinition:
    """Load a 1.x godml.yml keeping local paths as written (1.x behavior)."""
    if not Path(path).exists():  # 1.x raised FileNotFoundError here
        raise FileNotFoundError(f"Archivo de configuracion no encontrado: {path}")
    return load_pipeline(path, normalize_paths=False)
