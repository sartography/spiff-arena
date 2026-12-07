# DMN decisions in the workflow runner

An application can select the standards profile for a Business Rule Task. Load
the approval records from reviewer-managed settings. Each record contains the
BPMN `process` and `task` IDs, the called `decision`, an `output_path` list, the
reviewed DMN `xml` text, and the `sha256` of its exact UTF-8 bytes.

The optional `result_format` is `"json"` by default. Set it to `"typed"` to
keep exact decimal digits and FEEL types in the result. A saved workflow keeps
the format that its reviewer selected at launch.

```python
from spiff_arena_common.dmn import DmnApprovals
from spiff_arena_common.runner import advance_workflow, specs_from_xml

approvals = DmnApprovals(records)
specs, error = specs_from_xml(files, dmn_approvals=approvals)
if error:
    raise ValueError(error)
step = advance_workflow(specs, {}, None, "greedy", start, dmn_approvals=approvals)
```

Check current reviewer settings when starting a workflow, including a start with cached
specifications. To resume a saved DMN workflow, pass its full state to `advance_workflow`.
A workflow saved with DMN XML keeps its original process definition, model, profile
and write path. Older workflows store the decision as an unversioned `decision_table`.
Runner 0.1.60 resumes those workflows directly from the stored table.
Project edits and later approval changes apply to new runs. A new standards run
requires its own matching approval.

FEEL is the default language for an approved standards decision. To use B-FEEL,
set `expressionLanguage="https://www.omg.org/spec/DMN/20240513/B-FEEL/"` on
the DMN definitions or a supported expression. For example, `not(null)` returns
`null` in FEEL and `false` in B-FEEL.

For a named decision service, use the service ID as the task's decision reference.
Add a reviewer-managed `catalog` map to the approval when the model imports other
definitions. Each namespace maps to `file` (the logical filename in `files`),
`version` (the reviewed revision label), and `approvedSha256` (the digest of its
exact UTF-8 XML). Supply the root and all transitive model files to `specs_from_xml`.
A fresh start checks these revisions. A saved service restores the import graph
from the state and writes only its declared public outputs.

Supply each subprocess that contains a Business Rule Task when the workflow starts.
This applies to both DMN profiles. The runner can load other subprocesses on demand.
If a required DMN subprocess was absent at launch, the runner identifies it in an
error. Start a new run with that subprocess included.
