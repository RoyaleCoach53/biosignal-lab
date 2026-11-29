"""Versioned project handoffs; scientific workflows and canvas state stay separate."""
from __future__ import annotations

import hashlib
import json
from collections.abc import MutableMapping

from .editor import clean_view_state
from .model import Workflow

EXPERIMENT_KIND = "biosignal_studio_experiment"
MAX_EXPERIMENT_BYTES = 2_000_000


def _encoded(value: dict) -> str:
    try:
        text = json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError) as error:
        raise ValueError("Experiment must contain finite JSON data only") from error
    if len(text.encode("utf-8")) > MAX_EXPERIMENT_BYTES:
        raise ValueError("Experiment exceeds the two-megabyte size limit")
    return text


def pack_experiment(workflow: Workflow | dict, positions=None, groups=None) -> dict:
    """Capture configuration/view metadata; never copy signals, caches or results."""
    if isinstance(workflow, Workflow):
        workflow = workflow.to_dict()
    model = Workflow.from_json(_encoded(workflow))
    positions, groups = clean_view_state(model, positions, groups)
    document = {"schema_version": 1, "kind": EXPERIMENT_KIND,
                "workflow": model.to_dict(), "workflow_sha256": model.digest,
                "view": {"positions": positions, "groups": groups}}
    _encoded(document)
    return document


def unpack_experiment(document: dict) -> tuple[Workflow, dict, list]:
    """Validate an explicit experiment envelope without executing its graph."""
    if (not isinstance(document, dict)
            or set(document) != {"schema_version", "kind", "workflow", "workflow_sha256", "view"}
            or type(document["schema_version"]) is not int or document["schema_version"] != 1
            or document["kind"] != EXPERIMENT_KIND):
        raise ValueError("Expected a version 1 BioSignal Studio experiment")
    _encoded(document)
    view = document["view"]
    if not isinstance(view, dict) or set(view) != {"positions", "groups"}:
        raise ValueError("Experiment view must contain separate positions and groups")
    workflow = Workflow.from_json(_encoded(document["workflow"]))
    if document["workflow_sha256"] != workflow.digest:
        raise ValueError("Saved workflow hash does not match its configuration")
    positions, groups = clean_view_state(workflow, view["positions"], view["groups"])
    return workflow, positions, groups


def experiment_digest(document: dict) -> str:
    """Hash normalized configuration and view metadata, not execution evidence."""
    workflow, positions, groups = unpack_experiment(document)
    normalized = pack_experiment(workflow, positions, groups)
    return hashlib.sha256(_encoded(normalized).encode("utf-8")).hexdigest()


def load_into_session(session: MutableMapping, document: dict, context: dict | None = None):
    """Restore a draft once, invalidating all previous execution and editor state."""
    workflow, positions, groups = unpack_experiment(document)
    if context is not None and not isinstance(context, dict):
        raise ValueError("Project context must be a JSON object")
    _encoded(context or {})
    # Validate everything before touching the user's current editor state.
    restored = pack_experiment(workflow, positions, groups)
    session["studio_workflow"] = workflow.to_dict()
    session["studio_positions"] = positions
    session["studio_groups"] = groups
    session["studio_undo"] = []
    session["studio_redo"] = []
    session["studio_load_generation"] = session.get("studio_load_generation", 0) + 1
    for key in ("studio_result", "studio_last_run", "studio_cache", "studio_editor_event",
                "studio_editor_error"):
        session.pop(key, None)
    session["studio_project_context"] = dict(context or {}) | {
        "experiment_sha256": experiment_digest(restored), "workflow_sha256": workflow.digest}
    return workflow
