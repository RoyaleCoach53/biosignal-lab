# Saved Studio experiments

Start `python -m streamlit run platform_app.py`, then open Studio. Build or edit
the workflow, and choose **Save or open experiments in Projects**. In Projects,
select a local workspace, create or select a project, name the experiment, and
choose **Save current Studio experiment**. No JSON editing is required.

Each save creates a new immutable revision. Select a saved experiment and its
revision, then choose **Open experiment in Studio**. The application restores
the graph, node parameters, positions, and visual groups. Opening clears prior
execution results and caches; it never executes nodes. Run the restored workflow
explicitly to generate a new execution manifest. The same saved files can be
opened from a fresh browser session using the selected workspace directory.

Studio displays saved configuration status separately from an execution's
workflow hash. Editing the workflow or canvas creates unsaved changes. Saving a
configuration does not save scientific results or imply that its nodes have
executed successfully. Existing generic JSON documents remain available under
**Advanced JSON documents and recovery**.

## Data contract and limits

The `biosignal_lab.studio.experiments` module packs and validates a version 1
`biosignal_studio_experiment` JSON envelope. Its workflow remains the existing
strict scientific Workflow schema; positions and groups live under a separate
`view` field. The envelope includes the workflow configuration SHA-256. A separate
normalized experiment hash covers both workflow and view state so moving a node
can be marked unsaved without changing the scientific workflow hash.

Loading verifies the schema, size limit, finite JSON, and workflow hash before
changing the current session. It invalidates previous execution output, cache,
undo/redo history, and editor messages, and changes the component generation so
old iframe messages cannot overwrite the restored experiment. Malformed loads
leave the current editor intact. Invalid or unknown node IDs in view metadata
are filtered by the same bounded validator used by the graph editor.

The project store writes new revisions exclusively and preserves prior files.
The guided save reserves the `project` document name for project metadata.
Project discovery does not follow document symlinks. This local single-user store
is not a multi-user server authorization boundary.

Recording files, runtime caches, and execution outputs are not copied into an
experiment. Parameters and source references are saved, so review those fields
and project names before sharing. Restoring a file-source node does not read the
recording; execution still requires an explicitly configured source root. No
plugin code is discovered or executed during project opening.

## Executed verification

The focused Python run passed 47 tests, including the previous workspace,
Studio, and platform regressions and nine new helper/UI checks:

```sh
PYTHONPATH=src python -m pytest tests/studio/test_experiments.py \
  tests/test_project_studio_ui.py tests/test_workspace.py \
  tests/test_workspace_ui.py tests/studio/test_workflows.py \
  tests/test_platform_integration.py -ra
```

One actual Chromium browser test passed in 18.5 seconds against the development
unified app on port 8506:

```sh
cd website
SITE_PLATFORM_URL=http://127.0.0.1:8506 \
  SITE_CHROME_EXECUTABLE=/usr/bin/chromium npm run test:projects
```

That test executed a real synthetic Studio workflow, saved two project revisions,
checked that only JSON documents were written, verified the first revision was
unchanged, reopened the older graph and its visual group without execution, and
opened the newer revision with layout/group recovery in a fresh browser session.
The test also checks that workspace and experiment selection survive page
navigation and that saved/unsaved configuration status follows graph changes.

The initial browser attempt timed out at the revision picker because it acted
before the selector finished refreshing after the second save. The final test
waits for revision 2 and uses its keyboard interaction to select revision 1;
scientific-output and revision-preservation assertions were retained. Logs remain
outside the checkout at `/tmp/biosignal-project-handoff-combined-tests.log` and
`/tmp/biosignal-project-handoff-browser-tests-resume.log`; the earlier attempt is
preserved at `/tmp/biosignal-project-handoff-browser-tests.log`.

Critical Python lint passed for the changed application and helper files. The
test covers local disk/session recovery, not distributed collaboration, remote
storage, physical hardware, manual screen-reader evaluation, or independent
scientific review.
