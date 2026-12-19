# Call a Versioned Decision

Use the same test case in an API request and a BPMN workflow. Both should return `Declined`.
Then change the default release and see which calls follow it.

## Before you start

Use a test installation with [extensions enabled](extensions.md#getting-started-with-extensions)
and the optional `decisions` extension. Ask your release team for the following items.

- A signed release of the `approval` service for **Approval Status** in the model below.
  Have the team verify the signature and installed dependencies and give you the release ID
  and model SHA-256.
- The workflow pinned to that release. Its **Evaluate decision** Business Rule Task
  checks the release and writes the result to `approval`.
- Permission to create and start a test workflow and inspect its task data.

The API caller needs `create` on `/extensions/extensions:decisions`. Both the API caller and
workflow initiator need `create` on the following resource. Substitute the signed release ID.

```text
/process-instances/decisions:approval:<release-id>
```

The service runs a decision from a DMN file. The extension and the workflow are separate callers.
You can [run a decision table in an ordinary workflow](../../reference/bpmn/decision_tables.md#route-an-invoice)
without this extension.

## Get the expected result

1. Save the public DMN TCK files [0004-simpletable-U.dmn](https://raw.githubusercontent.com/dmn-tck/tck/ce9dbb4fd378cd5e07f38282dd32ad253b22d940/TestCases/compliance-level-2/0004-simpletable-U/0004-simpletable-U.dmn)
   and [0004-simpletable-U-test-01.xml](https://raw.githubusercontent.com/dmn-tck/tck/ce9dbb4fd378cd5e07f38282dd32ad253b22d940/TestCases/compliance-level-2/0004-simpletable-U/0004-simpletable-U-test-01.xml) with their original names.
2. In DMN Studio, open the DMN file. Expand **Decision tests** and select **Import TCK**.
   Load the XML file, select case `003` and choose **Run case**. Check for **Pass** and the string `Declined`.
3. Select **Export TCK**. In the downloaded XML, check the case ID and the `sha256`
   attribute on `ed:replay`. The digest must match the verified release's model SHA-256 and the value below.
   Stop if they differ.

```text
a7b143b608e857d773f1d5936ba152b6dc921a9eabf03d69ca7a1ebb46de5741
```

Case `002` also returns `Declined`. Check that `003` matches rule `_18058414-a571-4375-991f-77b9ea7fc699`.
The **release ID** selects the signed version. The digest identifies the model file only.

## Call the Extensions API

Use Bash and curl. Set `ARENA_URL` to your API base URL without `/v1.0` or a trailing slash.
Set `ARENA_TOKEN` to your test token without the `Bearer` prefix.
Replace the example release ID with the verified ID for your installation.
Before the call, have an operator count the stored instances of `extensions/decisions`.

```bash
version=0acacec7af5cd4aced97d08f9c74a7c48df508ea9a5be371518fcceb3704f916
call_approval() {
  curl --silent --show-error --write-out '\nHTTP %{http_code}\n' \
    --header "Authorization: Bearer $ARENA_TOKEN" \
    --header 'Content-Type: application/json' \
    --data-binary @- "$ARENA_URL/v1.0/extensions/extensions:decisions" <<JSON
{
  "extension_input": {
    "service": "approval",
    "version": "$1",
    "inputs": {"Age": 18, "RiskCategory": "High", "isAffordable": true}
  }
}
JSON
}

call_approval "$version"
```

The POST returns HTTP 200. Compare `task_data.outputs.approval` with the saved expectation.

```json
{"task_data":{"outputs":{"approval":"Declined"}}}
```

Only the declared output comes back. Check the instance count again. It should be unchanged.
The extension saves no instance by default. An explicit `ui_schema_action.persistence_level` of
`full` can save one, even on error.

To check a denial, repeat the call with a test token that can call the extension but
cannot use this release. Expect HTTP 400 and no decision result. An account without
access to the extension receives HTTP 403. Restore your original token before continuing.

## Run the pinned workflow

1. In a new test process, connect a start event, a Script Task, a Call Activity and an end event in that order.
2. Set the Script Task to the same three inputs. Use a number, a string and a Boolean.

   ```python
   Age = 18
   RiskCategory = "High"
   isAffordable = True
   ```

3. Select the Call Activity. Under **Called Element**, set **Process ID** to
   `PinnedDecision_` followed by the full release ID. This calls the workflow that
   contains **Evaluate decision**. Leave the input and output mappings empty.
4. Save the process and select **Start**. In the completed instance, select the Call Activity
   and open **Task data**. Check that `approval` is the string `Declined`.
   The workflow keeps its inputs and result in its own instance.

## Change the default and roll it back

Record the release ID you just tested as **A**. For **B**, ask the release team to copy the model
and change only the output of the rule matched by case `003` from `"Declined"` to `"Approved"`.
Keep A available. When the team publishes B, grant the test account access to B as well.

At each step below, run these commands in the same shell and start a new instance of the
saved process. Keep `version` set to A.

```bash
call_approval default
call_approval "$version"
```

1. **Start with A as the default.** Both API calls and the workflow return `Declined`.
2. **Publish B as the default.** The first call returns `Approved`. The second call and
   the workflow still return `Declined`.
3. **Restore A.** Have the release team promote the recorded ID for A and deploy the updated
   signed manifest. Both calls and the workflow return `Declined` again.

After rollback, repeat the workflow check with a copy of your process pinned to B.
It should still return `Approved`. To roll back the Arena runtime itself,
[check the readers before rollback](../../reference/bpmn/decision_tables.md#check-the-readers-before-rollback).

These checks used [Arena c9c40e9c](https://github.com/sartography/spiff-arena/commit/c9c40e9c607c86bc0c742d1ee8b26fe5f7e1114f)
with SpiffWorkflow 3.2.0 and a Studio export from engine `3.2.1a1797281299`.
External policy-owner approval and opt-in business measures remain unverified.
