"""Explicit local project persistence and recovery; no automatic data uploads."""
import json
from pathlib import Path

import streamlit as st

from biosignal_lab.workspace import Workspace
from biosignal_lab.studio.experiments import (
    EXPERIMENT_KIND, pack_experiment, unpack_experiment, experiment_digest, load_into_session,
)

st.set_page_config(page_title="BioSignal Projects", layout="wide")
st.title("Projects")
st.caption("Save and reopen Studio experiments with their canvas layout. Every save creates a new revision. Raw recordings stay outside this store.")
default_root = st.session_state.get("workspace_root_preference", str(Path.cwd() / "local-results" / "projects"))
root = st.text_input("Workspace directory", default_root,
                     key="biosignal_workspace_root")
st.session_state.workspace_root_preference = root
try:
    store = Workspace(root)
except (OSError, ValueError) as error:
    st.error(str(error))
    st.stop()

with st.form("new_project"):
    title = st.text_input("New project title", max_chars=200)
    if st.form_submit_button("Create project"):
        try:
            st.session_state["project_id"] = store.create_project(title)
            st.session_state["workspace_selected_project"] = st.session_state["project_id"]
            st.success("Project created")
        except (OSError, ValueError) as error:
            st.error(str(error))

projects = store.projects()
if projects:
    labels = {item["id"]: item["title"] for item in projects}
    if st.session_state.get("workspace_selected_project") not in labels:
        remembered = st.session_state.get("workspace_last_project")
        st.session_state["workspace_selected_project"] = remembered if remembered in labels else list(labels)[0]
    selected = st.selectbox("Project", list(labels), format_func=labels.get,
                            key="workspace_selected_project")
    st.session_state.workspace_last_project = selected
    st.caption(f"Project identifier: {selected}")
    st.subheader("Current Studio experiment")
    if "studio_workflow" in st.session_state:
        try:
            current = pack_experiment(st.session_state.studio_workflow,
                                      st.session_state.get("studio_positions", {}),
                                      st.session_state.get("studio_groups", []))
            model, _, _ = unpack_experiment(current)
            st.write(f"{model.name} · {len(model.nodes)} nodes")
            st.caption(f"Workflow configuration SHA-256: {model.digest}")
            st.caption("Saves node parameters, source references, visual groups and positions. Recording files, cached values and execution outputs are not copied. Review parameter and source names before sharing.")
            context = st.session_state.get("studio_project_context", {})
            default_name = context.get("document", "studio-experiment") if context.get("project") == selected and context.get("root") == str(store.root) else "studio-experiment"
            experiment_name = st.text_input("Experiment name", default_name, max_chars=64,
                                             help="Use letters, digits, hyphens or underscores.")
            if st.button("Save current Studio experiment", type="primary"):
                if experiment_name == "project":
                    raise ValueError("Choose another experiment name; project is reserved for project metadata")
                revision = store.save(selected, experiment_name, current)
                st.session_state.studio_project_context = {
                    "root": str(store.root), "project": selected, "project_title": labels[selected],
                    "document": experiment_name, "revision": revision,
                    "workflow_sha256": model.digest, "experiment_sha256": experiment_digest(current)}
                st.success(f"Saved Studio experiment revision {revision}; earlier revisions are preserved")
        except (OSError, ValueError) as error:
            st.error(str(error))
    else:
        st.info("Build an experiment in Studio, then return here to save it.")
    if st.session_state.get("biosignal_platform_navigation"):
        if st.button("Continue in Studio"):
            st.switch_page("studio_app.py")

    st.subheader("Saved Studio experiments")
    experiments = {}
    for name in store.documents(selected):
        if name == "project":
            continue
        try:
            payload = store.load(selected, name)
            if payload.get("kind") == EXPERIMENT_KIND:
                unpack_experiment(payload)
                experiments[name] = payload
        except (OSError, ValueError):
            # Preserve corrupt or unsupported files for recovery in advanced view.
            continue
    if experiments:
        chosen = st.selectbox("Saved experiment", list(experiments))
        revisions = store.revisions(selected, chosen)
        revision = st.selectbox("Experiment revision", revisions, index=len(revisions) - 1)
        try:
            payload = store.load(selected, chosen, revision)
            model, positions, groups = unpack_experiment(payload)
            st.write(f"{model.name} · {len(model.nodes)} nodes · {len(groups)} visual groups")
            st.caption(f"Saved workflow configuration SHA-256: {model.digest}")
            st.caption("Opening restores a draft and clears previous execution output. Nodes run only when you press Run workflow in Studio.")
            label = "Open experiment in Studio" if st.session_state.get("biosignal_platform_navigation") else "Load experiment into this session"
            if st.button(label):
                load_into_session(st.session_state, payload, {
                    "root": str(store.root), "project": selected, "project_title": labels[selected],
                    "document": chosen, "revision": revision})
                if st.session_state.get("biosignal_platform_navigation"):
                    st.switch_page("studio_app.py")
                else:
                    st.success("Draft loaded into this session. Use the unified platform to switch between Projects and Studio.")
            st.download_button("Export experiment", json.dumps(payload, indent=2, allow_nan=False),
                               file_name=f"{chosen}-{revision}.json", mime="application/json")
        except (OSError, ValueError) as error:
            st.error(str(error))
    else:
        st.info("No Studio experiments saved in this project yet.")

    with st.expander("Advanced JSON documents and recovery"):
        document = st.text_input("Document identifier", "workflow", max_chars=64)
        try:
            revisions = store.revisions(selected, document)
            if revisions:
                revision = st.selectbox("Saved revision", revisions, index=len(revisions) - 1)
                payload = store.load(selected, document, revision)
                st.json(payload)
                st.download_button("Export saved JSON", json.dumps(payload, indent=2, allow_nan=False),
                                   file_name=f"{document}-{revision}.json", mime="application/json")
            source = st.text_area("JSON document to save", '{"schema_version": 1}', height=160)
            if st.button("Save new revision"):
                if len(source.encode("utf-8")) > store.max_document_bytes:
                    raise ValueError("Document exceeds size limit")
                payload = json.loads(source)
                revision = store.save(selected, document, payload)
                st.success(f"Saved revision {revision}; previous revisions are preserved")
        except (OSError, ValueError) as error:
            st.error(str(error))
else:
    st.info("Create a project to save and recover workflow JSON between sessions.")
