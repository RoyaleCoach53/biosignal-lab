from copy import deepcopy
import json

import pytest

from biosignal_lab.studio import Node, Workflow
from biosignal_lab.studio.experiments import (
    pack_experiment, unpack_experiment, experiment_digest, load_into_session,
)
from biosignal_lab.workspace import Workspace


def workflow(seed=42):
    return Workflow((Node("demo", "simulate", {"seed": seed}),
                     Node("other", "simulate", {"seed": 3})), name="Synthetic study")


def test_configuration_and_visual_state_round_trip_without_runtime_objects():
    original = workflow()
    positions = {"demo": {"x": 10, "y": 20}, "other": {"x": 400, "y": 20},
                 "missing": {"x": 0, "y": 0}}
    groups = [{"id": "sources", "name": "Synthetic sources", "nodes": ["demo", "other"]}]
    document = pack_experiment(original, positions, groups)
    restored, layout, restored_groups = unpack_experiment(document)
    assert restored.to_dict() == original.to_dict()
    assert document["workflow_sha256"] == original.digest
    assert layout == {"demo": {"x": 10., "y": 20.}, "other": {"x": 400., "y": 20.}}
    assert restored_groups == groups
    assert set(document) == {"schema_version", "kind", "workflow", "workflow_sha256", "view"}
    assert set(restored.to_dict()) == {"schema_version", "name", "nodes"}
    assert "results" not in json.dumps(document)
    document["workflow"]["nodes"][0]["parameters"]["seed"] = 9
    assert original.nodes[0].parameters["seed"] == 42


def test_tampered_configuration_unknown_envelope_and_nonfinite_parameters_are_rejected():
    document = pack_experiment(workflow())
    changed = deepcopy(document)
    changed["workflow"]["nodes"][0]["parameters"]["seed"] = 9
    with pytest.raises(ValueError, match="hash"):
        unpack_experiment(changed)
    for changed in ({**document, "raw_signal": [1, 2, 3]},
                    {**document, "kind": "untrusted_plugin"},
                    {**document, "schema_version": True},
                    {**document, "view": {"positions": {}, "groups": [], "results": {}}}):
        with pytest.raises(ValueError):
            unpack_experiment(changed)
    nonfinite = workflow().to_dict()
    nonfinite["nodes"][0]["parameters"]["seed"] = float("nan")
    with pytest.raises(ValueError, match="finite JSON"):
        pack_experiment(nonfinite)


def test_layout_hash_is_distinct_from_scientific_workflow_hash():
    original = pack_experiment(workflow(), {"demo": {"x": 0, "y": 0}})
    moved = pack_experiment(workflow(), {"demo": {"x": 5, "y": 0}})
    assert original["workflow_sha256"] == moved["workflow_sha256"]
    assert experiment_digest(original) != experiment_digest(moved)


def test_loading_an_experiment_invalidates_prior_execution_and_never_runs_nodes():
    document = pack_experiment(workflow(), {"demo": {"x": 25, "y": 30}},
                               [{"id": "group", "name": "Sources", "nodes": ["demo", "other"]}])
    state = {"studio_result": object(), "studio_cache": object(),
             "studio_last_run": {"status": "completed"}, "studio_editor_event": "old-event",
             "studio_undo": ["old"], "studio_redo": ["old"], "studio_load_generation": 3}
    restored = load_into_session(state, document, {"project_title": "Teaching", "revision": 1})
    assert restored.digest == document["workflow_sha256"]
    assert state["studio_workflow"] == document["workflow"]
    assert state["studio_groups"] == document["view"]["groups"]
    assert state["studio_positions"] == document["view"]["positions"]
    assert state["studio_load_generation"] == 4
    assert state["studio_undo"] == state["studio_redo"] == []
    assert not {"studio_result", "studio_cache", "studio_last_run", "studio_editor_event"} & set(state)
    assert state["studio_project_context"]["experiment_sha256"] == experiment_digest(document)


def test_rejected_load_leaves_current_editor_untouched():
    state = {"studio_workflow": workflow().to_dict(), "studio_last_run": {"status": "completed"}}
    before = deepcopy(state)
    document = pack_experiment(workflow(9))
    document["workflow_sha256"] = "forged"
    with pytest.raises(ValueError):
        load_into_session(state, document)
    assert state == before
    with pytest.raises(ValueError):
        load_into_session(state, pack_experiment(workflow(9)), context="bad")
    assert state == before


def test_workspace_experiment_revisions_remain_recoverable(tmp_path):
    store = Workspace(tmp_path)
    project = store.create_project("Synthetic teaching")
    first = pack_experiment(workflow())
    second = pack_experiment(workflow(9))
    assert store.save(project, "experiment", first) == 1
    assert store.save(project, "experiment", second) == 2
    assert store.documents(project) == ["experiment", "project"]
    assert store.load(project, "experiment", 1) == first
    assert store.load(project, "experiment", 2) == second
    (store.root / project / "unrelated.txt").write_text("keep")
    (store.root / project / "invalid.name.00000001.json").write_text("{}")
    assert store.documents(project) == ["experiment", "project"]
