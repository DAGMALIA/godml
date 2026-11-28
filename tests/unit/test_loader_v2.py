# test_loader_v2.py
"""F2-03: single loader; spec v2 inherits godml.defaults.yaml -> team -> model."""

from pathlib import Path

import pytest
import yaml

from godml.core.loader import (
    deep_merge,
    find_repo_root,
    load_pipeline,
    load_spec,
    read_yaml,
)
from godml.core.logger import ConfigurationError, SecurityError

MODEL = {
    "apiVersion": "godml.io/v2",
    "kind": "ModelPipeline",
    "metadata": {"name": "churn", "version": "1.0.0", "tags": {"team": "revenue"}},
    "spec": {
        "data": {"uri": "./data/churn.csv", "target": "churned"},
        "train": {"estimator": "xgboost"},
        "govern": {"metrics": {"auc": ">= 0.80"}},
    },
}
REPO_DEFAULTS = {
    "metadata": {
        "owner": "ml-platform@company.com",
        "tags": {"env": "${GODML_ENV:dev}"},
    },
    "spec": {
        "govern": {
            "policies": ["pci-dss"],
            "gates": ["pre-train"],
            "metrics": {"log_loss": "<= 0.45"},
        },
        "observe": {"drift": {"threshold": 0.2}},
    },
}
TEAM_DEFAULTS = {
    "metadata": {"owner": "revenue-ds@company.com"},
    "spec": {"govern": {"gates": ["pre-train", "post-train"]}},
}


def write(path: Path, content: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(content), encoding="utf-8")
    return path


@pytest.fixture
def models_repo(tmp_path):
    root = tmp_path / "models-repo"
    (root / ".git").mkdir(parents=True)
    write(root / "godml.defaults.yaml", REPO_DEFAULTS)
    write(root / "teams" / "revenue.defaults.yaml", TEAM_DEFAULTS)
    write(root / "models" / "churn" / "godml.yaml", MODEL)
    return root


def test_model_inherits_repo_then_team_defaults(models_repo, monkeypatch):
    monkeypatch.delenv("GODML_ENV", raising=False)
    spec = load_spec(models_repo / "models" / "churn" / "godml.yaml")
    assert spec.metadata.owner == "revenue-ds@company.com"  # team beats repo
    assert spec.metadata.tags == {"team": "revenue", "env": "dev"}
    assert spec.spec.govern.policies == ["pci-dss"]  # from the repo defaults
    assert spec.spec.govern.gates == ["pre-train", "post-train"]  # list replaced
    assert spec.spec.govern.metrics == {"log_loss": "<= 0.45", "auc": ">= 0.80"}
    assert spec.spec.observe.drift.threshold == 0.2


def test_model_directory_is_accepted(models_repo):
    assert load_spec(models_repo / "models" / "churn").metadata.name == "churn"


def test_godml_yml_name_is_accepted_too(tmp_path):
    write(tmp_path / "m" / "godml.yml", MODEL)
    assert load_spec(tmp_path / "m").metadata.name == "churn"


def test_variables_resolve_after_merging(models_repo, monkeypatch):
    monkeypatch.setenv("GODML_ENV", "prod")
    spec = load_spec(models_repo / "models" / "churn")
    assert spec.metadata.tags["env"] == "prod"


def test_model_overrides_defaults(models_repo):
    model = dict(MODEL, metadata=dict(MODEL["metadata"], owner="me@company.com"))
    write(models_repo / "models" / "churn" / "godml.yaml", model)
    assert (
        load_spec(models_repo / "models" / "churn").metadata.owner == "me@company.com"
    )


def test_without_a_models_repo_the_file_stands_alone(tmp_path):
    spec = load_spec(write(tmp_path / "godml.yaml", MODEL))
    assert spec.metadata.owner is None
    assert spec.spec.govern.policies == []


def test_defaults_beyond_the_git_checkout_are_ignored(tmp_path):
    write(tmp_path / "godml.defaults.yaml", REPO_DEFAULTS)
    repo = tmp_path / "unrelated-repo"
    (repo / ".git").mkdir(parents=True)
    model = write(repo / "models" / "churn" / "godml.yaml", MODEL)
    assert find_repo_root(model) is None
    assert load_spec(model).metadata.owner is None


def test_missing_team_file_is_not_an_error(models_repo):
    (models_repo / "teams" / "revenue.defaults.yaml").unlink()
    spec = load_spec(models_repo / "models" / "churn")
    assert spec.metadata.owner == "ml-platform@company.com"


@pytest.mark.parametrize("team", ["../secrets", "a/b", "", ".hidden"])
def test_team_name_cannot_escape_the_teams_directory(models_repo, team):
    model = dict(MODEL, metadata=dict(MODEL["metadata"], tags={"team": team}))
    write(models_repo / "models" / "churn" / "godml.yaml", model)
    with pytest.raises((ConfigurationError, SecurityError)):
        load_spec(models_repo / "models" / "churn")


def test_unknown_key_in_defaults_names_every_source(models_repo):
    write(models_repo / "godml.defaults.yaml", dict(REPO_DEFAULTS, typo={"x": 1}))
    with pytest.raises(ConfigurationError) as excinfo:
        load_spec(models_repo / "models" / "churn")
    message = str(excinfo.value)
    assert "godml.defaults.yaml" in message
    assert "revenue.defaults.yaml" in message
    assert "Extra inputs are not permitted" in message


def test_spec_v1_file_is_not_spec_v2(tmp_path):
    v1 = write(
        tmp_path / "godml.yml", {"name": "x", "version": "1", "provider": "mlflow"}
    )
    with pytest.raises(ConfigurationError, match="no es spec v2"):
        load_spec(v1)


def test_load_pipeline_rejects_spec_v2(tmp_path):
    with pytest.raises(ConfigurationError, match="spec v2"):
        load_pipeline(write(tmp_path / "godml.yaml", MODEL))


def test_directory_without_a_model_file(tmp_path):
    with pytest.raises(ConfigurationError, match="no contiene"):
        load_spec(tmp_path)


@pytest.mark.parametrize("content", ["- a\n- b\n", "just text\n"])
def test_yaml_must_be_a_mapping(tmp_path, content):
    f = tmp_path / "godml.yaml"
    f.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigurationError, match="mapeo"):
        read_yaml(f)


def test_deep_merge_merges_mappings_and_replaces_the_rest():
    base = {"a": {"x": 1, "y": [1, 2]}, "b": 1}
    override = {"a": {"y": [3], "z": 2}, "b": {"c": 1}}
    assert deep_merge(base, override) == {
        "a": {"x": 1, "y": [3], "z": 2},
        "b": {"c": 1},
    }
    assert base == {"a": {"x": 1, "y": [1, 2]}, "b": 1}  # inputs untouched
