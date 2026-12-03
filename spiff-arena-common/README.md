# DMN decisions in the workflow runner

An application can select the standards profile for a Business Rule Task. Load
the approval records from reviewer-managed settings. Each record contains the
BPMN `process` and `task` IDs, the called `decision`, an `output_path` list, the
reviewed DMN `xml` text, and the `sha256` of its exact UTF-8 bytes.

```python
from spiff_arena_common.dmn import DmnApprovals
from spiff_arena_common.runner import advance_workflow, specs_from_xml

approvals = DmnApprovals(records)
specs, error = specs_from_xml(files, dmn_approvals=approvals)
if error:
    raise ValueError(error)
step = advance_workflow(specs, {}, None, "greedy", start, dmn_approvals=approvals)
```

Reuse the approvals for each call in a session. To resume in a new session,
load the approvals from trusted settings again and pass the saved specs and
state. A change to the saved XML, task binding, or output path requires a new
approval. Calls that omit `dmn_approvals` use the legacy profile.
