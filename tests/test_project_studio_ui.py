from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest

from biosignal_lab.studio import Node, Workflow
from biosignal_lab.studio.experiments import pack_experiment, load_into_session
from biosignal_lab.workspace import Workspace

ROOT = Path(__file__).resolve().parents[1]


def widget(items, label):
    return next(item for item in items if item.label == label)


def test_projects_saves_current_studio_without_pasting_json_and_reopens_old_revision(tmp_path):
    store = Workspace(tmp_path)
    project = store.create_project("Synthetic teaching")
    workflow = Workflow((Node("demo", "simulate", {"seed": 42}),), name="First experiment")
    app = AppTest.from_file(str(ROOT / "workspace_app.py"), default_timeout=30)
    app.session_state["studio_workflow"] = workflow.to_dict()
    app.session_state["studio_positions"] = {"demo": {"x": 25, "y": 30}}
    app.session_state["studio_groups"] = []
    app.session_state["biosignal_workspace_root"] = str(tmp_path)
    app.run()
    assert not app.exception
    widget(app.button, "Save current Studio experiment").click().run()
    assert any("revision 1" in notice.value for notice in app.success)
    first = store.load(project, "studio-experiment", 1)
    app.session_state["studio_workflow"] = Workflow((Node("demo", "simulate", {"seed": 9}),), name="Second experiment").to_dict()
    app.run()
    widget(app.button, "Save current Studio experiment").click().run()
    assert store.revisions(project, "studio-experiment") == [1, 2]
    widget(app.selectbox, "Experiment revision").set_value(1).run()
    app.session_state["studio_result"] = "old output"
    app.session_state["studio_last_run"] = {"status": "completed"}
    widget(app.button, "Load experiment into this session").click().run()
    assert not app.exception
    assert app.session_state["studio_workflow"] == first["workflow"]
    assert app.session_state["studio_positions"] == first["view"]["positions"]
    assert "studio_result" not in app.session_state
    assert "studio_last_run" not in app.session_state
    assert store.load(project, "studio-experiment", 1) == first


def test_guided_save_cannot_overwrite_project_metadata(tmp_path):
    store = Workspace(tmp_path)
    project = store.create_project("Preserved title")
    app = AppTest.from_file(str(ROOT / "workspace_app.py"), default_timeout=30)
    app.session_state["studio_workflow"] = Workflow((Node("demo", "simulate"),)).to_dict()
    app.session_state["biosignal_workspace_root"] = str(tmp_path)
    app.run()
    widget(app.text_input, "Experiment name").set_value("project")
    widget(app.button, "Save current Studio experiment").click().run()
    assert not app.exception
    assert any("reserved" in item.value for item in app.error)
    assert store.load(project, "project")["title"] == "Preserved title"


def test_restored_studio_starts_as_draft_with_no_old_output_or_automatic_execution():
    workflow = Workflow((Node("restored", "simulate", {"seed": 7}),), name="Restored synthetic")
    session = {}
    load_into_session(session, pack_experiment(workflow), {"project_title": "Teaching", "revision": 2})
    app = AppTest.from_file(str(ROOT / "studio_app.py"), default_timeout=30)
    for key, value in session.items():
        app.session_state[key] = value
    app.run()
    assert not app.exception
    assert "studio_result" not in app.session_state
    assert not any(item.value == "Execution results" for item in app.subheader)
    assert any("Saved configuration" in item.value for item in app.caption)
    assert not widget(app.button, "Run workflow").disabled
    widget(app.button, "Run workflow").click().run()
    assert not app.exception
    assert any(item.value == "Execution results" for item in app.subheader)
