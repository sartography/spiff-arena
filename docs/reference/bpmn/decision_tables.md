# Decision Tables

A BPMN Business Rule Task calls a decision in a Decision Model and Notation (DMN) file.
The workflow examples were tested on [Arena build 027944c5](https://github.com/sartography/spiff-arena/commit/027944c58c5998b5667a4ba44d180294abaacf0f)
with spiff-arena-common 0.1.38 and SpiffWorkflow 3.2.0 from [bb2a35f0](https://github.com/sartography/SpiffWorkflow/commit/bb2a35f01dd6ef22de423c4acc8e6373dd7778be).

## DMN Components

Each row in a decision table is a rule. A rule matches when all its input tests pass. A dash (`-`) matches any input.
The output columns give the result. The hit policy determines what happens when several rules match.

## Route an Invoice

Download the [example ZIP](https://spiff.works/docs/spiffworkflow/bpmn/dmn-examples.zip)
from the [SpiffWorkflow guide](https://spiff.works/docs/spiffworkflow/bpmn/dmn) and extract it.
Use a new test process model. You need permission to edit and download files, start instances and inspect task data.

1. Under **Files**, select **Add File** → **Upload File**. Upload `data/policy_pilots/queue.dmn`.
   Open the file. Select **View DRD** (decision requirements diagram), click the empty canvas and expand **General**.
   Change **Expression language** from **Python (legacy)** to **FEEL** and save.
   The example uses FEEL tests but has no model language declaration.
2. Upload `data/business_rule_task.bpmn` to the same model. Make it the primary file.
   Select **Set BR Variable**, open **Script** and replace the Python code with these lines.

   ```python
   amount = 7500
   missingPO = True
   lowConfidence = True
   route = "pending"
   ```

3. Select **Business Rules**. Under **Business Rule Properties**, set **Select Decision Table** to
   **Document review queue** (decision ID `queue`) and **Result Variable** to `route`.
   Save the BPMN file and select **Start** on the process model.
   Open the completed instance. On the diagram, select **Business Rules** and check **Task data**.
   For this $7,500 invoice, the low confidence rule sets `route` to `"Data quality"`.
4. Reopen `queue.dmn`. On the diagram, select **Open decision table** on **Document review queue**.
   In the first row under **Invoice amount**, change `> 10000` to `> 5000`.
   Select **Save** and wait for confirmation before leaving the file. Start a new instance.
   Both rules now match. FIRST selects the missing purchase order rule, so `route` is `"AP review"`.
   At exactly $5,000 the first test is false and the result stays `"Data quality"`.
5. Use **Download** in each file menu to get both saved files. Open them in the same Ed process.
   Check that `queue.dmn` still uses DMN 1.6, **Model language** shows **FEEL** and the threshold is `> 5000`.
   Ask your Ed administrator to approve the exact saved XML for process `Process_bd2e724`,
   task `Activity_0diq2z1`, decision `queue` and output path `["route"]`.
   Use the [Ed walkthrough](https://spiff.works/docs/ed/dmn_walkthrough) to run the workflow.
   Arena and Ed build `1bcc8135` agreed on all six routing cases in `data/policy_pilots/cases.json` before and after the edit.

### Check a Rejected Upload

In a copy named `rejected.dmn`, insert this element just inside `definitions`, before the first `inputData`.

```xml
<import namespace="urn:other" importType="https://www.omg.org/spec/DMN/20240513/MODEL/" name="other"/>
```

Upload the copy. Arena reports `DMN must not request an external resource`.
Check that `rejected.dmn` is absent and `queue.dmn` still has your saved threshold.
If Arena rejects a DMN edit on save, keep the file open. Correct the edit or use **Download** before leaving.
Arena checks the schema for the declared DMN version on save, upload and import.
It rejects DTDs, external resources and DMN `import` elements.
If a DMN file fails validation during package import, Arena writes none of the files.
Arena skips these checks when it syncs files through git.

## Hit Policy

The table shows the results for `data/policy_pilots/fees.dmn` with FEEL and `units = 3`.
All three rules match. Their outputs in row order are `20`, `10` and `20`. The declared ranking is `30, 20, 10`.

| Hit policy | How Arena uses the matches | Result |
| --- | --- | --- |
| UNIQUE | At most one rule can match. | Error |
| FIRST | Take the first matching row. | `20` |
| ANY | All matches must give the same output. | Error |
| PRIORITY | Take the highest ranked output. | `20` |
| RULE ORDER | Keep every match in row order. | `[20, 10, 20]` |
| OUTPUT ORDER | Sort matches by output rank. | `[20, 20, 10]` |
| COLLECT | Keep duplicates or apply one aggregate. | `[20, 10, 20]` in any order. SUM `50`, COUNT `3`, MIN `10`, MAX `20`. |

With `units = 0`, no row matches. This table has no default, so each policy returns `null`.
The routing table has a default and returns `"Default"` if neither rule matches.

Legacy Python supports FIRST, UNIQUE and COLLECT without an aggregate.
Python UNIQUE takes the first match even if other rows match. Check for overlaps before switching to FEEL.
Arena rejects other Python hit policies and aggregates.

## DMN Versions

Arena edits DMN 1.3, 1.4, 1.5 and 1.6 files and saves each in its own version.
If the editor cannot keep everything in a file, such as a comment or a newer boxed expression, Arena shows the file read-only.
It also shows DMN 1.1 and 1.2 files read-only.
Cut and copy do nothing for a rule or column that has vendor extensions or attributes, because paste would lose them.

Use Ed for ordinary edits and workflow runs.
Use DMN Studio for version conversion, advanced model authoring, revision comparison and decision tests.

## Choose the Model Language

If the file opens as a table, select **View DRD**. Click an empty part of the diagram.
Under **General**, select **Expression language** for the whole model.
New models use FEEL. An undeclared file shows **Python (legacy)**.
Arena runs approved FEEL decisions with a bounded evaluator. Choose **B-FEEL** explicitly to use its rules for missing values.
A failed FEEL or B-FEEL evaluation stops the task. Arena never retries it as Python.

Arena lists existing expression declarations and preserves them on save. It has no column or cell language selector.
A Python model cannot run expressions with individual language declarations.
**Use the model language everywhere** removes all expression declarations.
For example, suppose a FEEL model has a B-FEEL input `not(flag)` and `flag` is `null`.
The input returns `false` and matches a `false` row. After removal it returns `null` and matches a `null` row instead.
To undo the removal before saving, click the empty diagram canvas and press **Ctrl+Z** (**Command+Z** on macOS).
Check that the declarations reappear. After saving, restore the previous file revision if necessary.

To switch just one task to FEEL, copy the DMN file, choose **FEEL** in the copy, give the decision a new ID and point the task to it.
When changing languages, rewrite the expressions yourself. For example,
change `1 if flag else 0` to `if flag then 1 else 0` when switching from Python
to FEEL or B-FEEL. An invalid expression stops the run. Check the result field
on the calling task because the two engines write results differently.

In XML, the file's `definitions` element declares the model language.
For example, this declaration selects FEEL.

```xml
<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/" id="policy" name="Policy" namespace="urn:policy"
             expressionLanguage="https://www.omg.org/spec/DMN/20191111/FEEL/">
```

Arena also accepts FEEL URIs with `20211108`, `20230324` or `20240513`, and the names `FEEL` and `feel`.
For B-FEEL, use `https://www.omg.org/spec/DMN/20240513/B-FEEL/`. A bare `B-FEEL` is an error.
Omit the declaration or use `python` in any combination of uppercase and lowercase letters for legacy Python.
Any other value is a validation error, so a mistyped FEEL URI never runs as Python.

## Set the Result Variable

A FEEL or B-FEEL decision writes its whole result to one task data key. Arena uses the decision ID when the Business Rule Task omits the result field. To exchange a decision with Ed, declare the language in the DMN file and name the result field in the BPMN file. For example, this task replaces `score` without creating a `scoring` key.

```xml
<bpmn:extensionElements xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
                        xmlns:spiff="http://spiffworkflow.org/bpmn/schema/1.0/core">
  <spiff:calledDecisionId>scoring</spiff:calledDecisionId>
  <spiff:resultVariable>score</spiff:resultVariable>
</bpmn:extensionElements>
```

Use one nonempty `resultVariable` element. A key starts with a letter, has only letters, digits and underscores, is at most 64 characters, and is not `true`, `false` or `null`. A Python decision still writes each output column to the key named after it.

Set the result field with **Result Variable** under **Business Rule Properties** in the BPMN editor. Leave it empty to use the decision ID.
FEEL and B-FEEL reject a blank `resultVariable` element. If the task already has one,
**Result Variable** shows an empty box. Type a name and clear it again to remove the element, or delete it in **View XML**.

The BPMN editor preserves existing result fields when you edit other parts of the diagram, even if a field is blank or repeated. **Result Variable** can change or clear a single field. Correct repeated fields, or fields with attributes or nested content, in **View XML** before starting a new FEEL or B-FEEL run.

### Protect a Result Field in the BPMN Editor

1. If you edited the diagram, select **Save** and wait for **Changes to the file were saved.** Switching to **View XML** opens the stored file and discards unsaved canvas edits.
2. If **Save** or **Download** would remove or change a result field that **Result Variable** cannot edit, the editor blocks the action and identifies the task. Select **Download recovery copy** in the error message before leaving or reloading the diagram. This option requires download permission. Keep the diagram open until you have saved your edits or downloaded the copy.
3. Open **View XML** and correct the result field. If you downloaded a recovery copy, compare it with the stored file and reapply your edits before saving.

The `.recovery.xml` file contains your current canvas edits, including changes made since the error. It does not update the stored model. Check the copy carefully because result fields may be missing or changed.

## Check a Saved Instance After an Edit

1. In the same test model, upload `data/policy_pilots/fees.dmn`. Select **FEEL** and save.
   Open the table, change **First** to **Rule order** and save again.
2. In the BPMN file, replace the script with the three lines below. Select **Fees** (ID `fees`)
   and set **Result Variable** to `result`. Save and run once. The list `[20, 10, 20]` replaces `[6]` and `keep` stays true.

   ```python
   units = 3
   result = [6]
   keep = True
   ```

3. Insert a Manual Task between the script and the Business Rule Task. Save and start another instance.
   Leave it at the Manual Task. Change the second fee from `10` to `30` and save the DMN file.
4. Reopen the waiting instance and complete the Manual Task. It still returns `[20, 10, 20]`.
   Start a new instance and complete the same task. It returns `[20, 30, 20]`.
   The waiting instance uses its saved XML, execution profile and result key, even for a decision in a called process.
5. Change the hit policy to **Unique** and save. Start a new instance and complete the Manual Task.
   The rules overlap, so the Business Rule Task fails. Its stored task data still contains `result = [6]` and `keep = True`.

### Check Typed Results in an Integration

Arena loads ordinary BPMN files with JSON results. **Result Variable** selects the key only.
The editor has no format selector. In the integration check, the host loaded the original **Rule order** file
and supplied the decision returned by `parser.bind_dmn("fees", ("result",), result_format="typed")` to the task.
With `units = 3` the installed backend stored this value under `result` on a fresh run and after restore.

```json
{"type": "list", "value": [
  {"type": "number", "value": "20"},
  {"type": "number", "value": "10"},
  {"type": "number", "value": "20"}
]}
```

Typed results preserve exact decimals as strings with the `number` tag.
For ordinary JSON results, Arena rejects a write that would lose precision and keeps the previous value.

## Check the Readers Before Rollback

On `027944c5`, SpiffWorkflow `bb2a35f0` resumed the saved XML definitions and the unversioned table from
`data/legacy_spiff_table.json`. The legacy example returned `answer = "Y"` for `question = "X"`.
A table with `format_version = 1` is a retired format. The reader rejects it.

Use an isolated copy of the deployment to rehearse a rollback.

1. Record the backend image digest, spiff-arena-common version and SpiffWorkflow version and Git revision
   on the API, scheduler and worker. Check `/app/version_info.json` for the image revision and the installed
   SpiffWorkflow distribution’s `direct_url.json` for the Git commit. Different commits can have the same version number.
2. Pause a test instance before the rule task for each active format, profile and expression.
   Record the instance ID, saved definition, result key and expected output.
3. Test the earlier image against copies of those saved instances. Check the original results after a model edit.
   Test syntax such as `@"2026-12-13"` and `**` even if the reader recognizes the FEEL profile.
   If a check fails, stop the rollback. Finish affected instances on a compatible reader before retiring it.
4. Switch all three services to the verified image. Recheck their versions, resume by instance ID and compare
   task data with the recorded results. Start a fresh instance to check the current model.

In a separate rehearsal, the team switched from `96c48f57` back to `e25610fa`.
Both images used spiff-arena-common 0.1.38 and SpiffWorkflow 3.2.0 from `f2ea6590`.
Both read the unversioned table and saved XML. All seven waiting instances resumed with the expected results.

## Python Expressions in SpiffWorkflow DMN Tables

These examples apply to DMN models that use Python. New Arena models use FEEL.

This section provides a comprehensive guide on how to write and structure valid Python expressions for decision logic.

### Basic Python Expression Patterns

#### 1. **Comparison Operators**

| Operation    | Syntax Example     | Description                     |
| ------------ | ------------------ | ------------------------------- |
| Equals       | `value == "open"`  | Check for equality              |
| Not equals   | `status != "done"` | Opposite of equality            |
| Greater than | `price > 100`      | Numeric comparison              |
| Less than    | `count < 5`        | Numeric comparison              |
| Range check  | `10 < age <= 18`   | Compound expression (inclusive) |

#### 2. **Logical Operators**

Use `and`, `or`, and `not` for combining multiple conditions:

```python
status == "active" and verified == True
```

```python
not has_subscription or trial_expired
```

```python
score > 70 or level == "admin"
```

#### 3. **Membership: `in` Operator**

To check if a value is part of a list:

```python
 in ["pending", "approved", "processing"]
```

A space is **required** before the `in` keyword for it to parse correctly in SpiffWorkflow.

Correct:

```python
 in ["chicken", "turkey"]
```

Incorrect:

```python
in["chicken", "turkey"] 
```

#### 4. **Boolean Values**

Python boolean literals must be capitalized:

```python
True, False
```

Example:

```python
has_cheese == True
```

#### 5. **String Matching**

```python
category == "electronics"
```

```python
username.startswith("guest")
```

If you need partial matching:

```python
"@gmail.com" in email
```

#### 6. **Arithmetic Operations**

```python
quantity * price
```

```python
discount = 0.10 if is_member else 0
```

```python
total > 100 and total < 500
```

#### 7. **Ternary Conditional Logic**

You can use inline conditions with `if...else`:

```python
5 if priority == "high" else 2
```

Useful in output columns for dynamic return values.

Therefore, **Always test** your decision tables by running the workflow, not just relying on the UI's validation.
Stick to **Python list and logic** patterns and use **short, atomic rules** and prefer clarity over compactness.

Finally, Keep your **expression formatting clean** (indentation, spacing) even within strings.

## Using Numeric Ranges in DMN Tables for BPMN Workflows
In BPMN workflows that utilize DMN tables to make decisions based on numerical data, it is crucial to use the correct syntax for specifying numeric ranges. 

The following examples use Python. Set the file's **Expression language** to **Python** before entering these conditions.

For a Python condition that accepts any number up to 5, use a comparison.
  - Incorrect Format: [0..5]
  - Correct Format: <=5

Expression for Range:
- For values from 7 to 10 inclusive: 7 <= ? <= 10
- For values from 10 to 12 inclusive: 10 <= ? <= 12

These expressions set up the conditions in a way that the DMN engine can clearly understand and process, ensuring that the workflow behaves as expected based on the input values.

## Example: Calculating Sandwich Cost Using a DMN Table

DMN (Decision Model and Notation) tables in SpiffWorkflow are ideal for modeling rule-based decisions like pricing, approvals, and conditional flows. In this example, we’ll walk through creating a **sandwich cost calculator** using a DMN table, where different ingredients contribute to the total cost.

You want to calculate the **total cost** of a sandwich based on:
- Whether it has cheese
- The type of bread
- The selected meat

Each component adds a specific amount to the total cost. The table should allow multiple matches and collect all the applicable values, which a script then adds up.

### Step 1: Create a New DMN File
Navigate to your process model in SpiffWorkflow. Click on **Add File** > **New DMN File**. Open the file and set its **Expression language** to **Python**. This example uses Python expressions and writes the output to the column name.

### Step 2: Define the DMN Table
Set the table name as `Sandwich Cost`. Choose `Collect` to gather every matching row's `cost_components` into a list.
A Python table cannot use `Collect (Sum)`; a FEEL table can (see [Choose the Model Language](#choose-the-model-language)).

### Step 3: Add Decision Logic

Your decision table should have the following input columns:
- **cheese** (`boolean`)
- **bread** (`"white"`, `"wholemeal"`, `"multigrain"`)
- **meat** (`"chicken"`, `"beef"`, `"pork"`, `"turkey"`)

Add a single output column:
- **cost_components** (`number`)

While using the editor, many users may enter **“OR”-style logic** like this:

```
"chicken", "turkey"
```
or
```
"chicken" | "turkey"
```
![](/images/DMN_example.png)

The comma-separated list is valid in FEEL. In this Python table, use a membership test for several alternatives.

For example, this test matches chicken or turkey.

```python
 in ["chicken", "turkey"]
```

```{admonition} Important
:class: info

You must include a **space before the `in` keyword**. If you write `in[...]` without a space, the parser will throw a syntax error.
```

### Step 4: Evaluate the Table

Let’s say the sandwich has:
- Cheese: `True`
- Bread: `"multigrain"`
- Meat: `"turkey"`

The rules that will match are:
- Row 1 (cheese = True): `+1.0`
- Row 2 (meat in chicken or turkey): `+2.0`
- Row 7 (bread = multigrain): `+0.33`

The task data then has `cost_components` set to `[1.0, 2.0, 0.33]`.
A Script Task after the Business Rule Task adds them up with `total_cost = sum(cost_components)`.

**Total cost = 1.0 + 2.0 + 0.33 = 3.33**

The Collect policy, followed by a sum, enables cumulative logic.
