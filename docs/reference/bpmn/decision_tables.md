# Decision Tables

DMN tables are powerful tools for modeling and implementing business rules and decision logic.
They allow you to define rules and their associated conditions and actions in a structured manner.
By evaluating the conditions in each rule, the DMN engine can determine which rules are triggered based on the provided inputs and execute the corresponding actions.
This provides a flexible and configurable approach to decision-making in various scenarios.

A DMN (Decision Model and Notation) table consists of several components that help define the decision logic and structure the decision-making process.
The main components of a DMN table are:

## DMN Components

- ***Input Variables:*** These are the variables that represent the information or data used as input for the decision.
Each input variable is typically represented as a column in the table.
Multiple columns represent multiple input variables.
- ***Conditions:*** Conditions specify the criteria or constraints that need to be evaluated for each input variable.
They define the rules or expressions that determine when a particular decision rule should be triggered.
Conditions are usually represented in the "When" column of the table.
- ***Actions or Expressions:*** Actions or expressions define the operations or calculations that are executed when a specific rule is triggered.
They represent the logic associated with the decision outcome and are represented in the same row as the conditions in the table.
- ***Decision Rules:*** Decision rules are the individual rows in the DMN table.
Each rule represents a specific combination of conditions and actions that define the behavior or logic for a particular scenario.
Decision rules combine the input conditions and output actions in a structured manner.
- ***Hit Policy:*** The hit policy determines how the decision engine selects or combines the applicable decision rules when multiple rules are triggered.
It defines the behavior for resolving conflicts or overlaps between rules.
Common hit policies include "First," "Unique," "Priority," "Any," and "Collect."

## Hit Policy

**Unique:** Only one rule can match the given inputs.
If multiple rules match, it results in an error or an undefined outcome.
This policy ensures that only one result is produced.

**First:** The first rule that matches the inputs is selected, and its corresponding output is returned.
Other matching rules are ignored.
This policy is useful when you want to prioritize the order of rules.

**Collect:** All rules that match the inputs are selected, and the outputs from those rules are collected and returned as a list or a collection.
This policy allows for gathering multiple results.

A table evaluated as Python supports only these three, and Collect without an aggregation such as Sum or Count.
Other hit policies, and Collect aggregations, need FEEL (see below). A Python table that uses one is a validation error.

## Choose the Model Language

Arena saves new models with **FEEL**. The language applies to the whole file.
To check or change it, open the file's diagram (DRD) view, click an empty part of the canvas,
and open **General** in the properties panel. A file without a declaration shows **Python (legacy)**
under **Expression language**. Choose **FEEL**, **B-FEEL** or **Python** and save the model.
A file without diagram layout opens in the decision table; use **View DRD** to reach the panel.
B-FEEL differs from FEEL with missing values: if `flag` is `null`, `not(flag)` returns `false` in B-FEEL and `null` in FEEL.

Columns and cells cannot have their own language. If an older file declares a language on an
expression, the panel lists those expressions. Select **Use the model language everywhere** to
remove the declarations. A Python model cannot run them, so remove them before running it as Python.
In a FEEL or B-FEEL model, removing a declaration can change results: an expression declared as B-FEEL
then runs as FEEL, so with a `null` input `not(flag)` gives `null` instead of `false` and a different
rule can match. Review each listed expression before you remove the declarations.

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

Every decision in the file then runs on SpiffWorkflow's FEEL engine, which supports all DMN hit policies.
You can also use the FEEL URI for another DMN version (`20211108`, `20230324` or `20240513`) or the bare name `FEEL`; they all run the same FEEL.
For B-FEEL, use `https://www.omg.org/spec/DMN/20240513/B-FEEL/`. A bare `B-FEEL` is an error.
A file without this declaration, or with `expressionLanguage="python"`, keeps the Python behavior.
Any other value is a validation error, so a mistyped FEEL URI never runs as Python.

A FEEL decision writes its whole result to one task data key. Arena uses the decision ID when the Business Rule Task omits the result field. To exchange a decision with Ed, declare the language in the DMN file and name the result field in the BPMN file. For example, this task replaces `score` without creating a `scoring` key.

```xml
<bpmn:extensionElements xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"
                        xmlns:spiff="http://spiffworkflow.org/bpmn/schema/1.0/core">
  <spiff:calledDecisionId>scoring</spiff:calledDecisionId>
  <spiff:resultVariable>score</spiff:resultVariable>
</bpmn:extensionElements>
```

Use one nonempty `resultVariable` element. A key starts with a letter, has only letters, digits and underscores, is at most 64 characters, and is not `true`, `false` or `null`. A Python decision still writes each output column to the key named after it.

Set the result field with **Result Variable** under **Business Rule Properties** in the BPMN editor. Leave it empty to use the decision ID.
A blank `resultVariable` element is not the same as no element: a FEEL or B-FEEL run rejects it. If the task already has one,
**Result Variable** shows an empty box. Type a name and clear it again to remove the element, or delete it in **View XML**.

The BPMN editor preserves existing result fields when you edit other parts of the diagram, even if a field is blank or repeated. **Result Variable** can change or clear a single field. Correct repeated fields, or fields with attributes or nested content, in **View XML** before starting a new FEEL or B-FEEL run.

1. If you edited the diagram, select **Save** and wait for **File Saved**. Switching to **View XML** opens the stored file and discards unsaved canvas edits.
2. If **Save** or **Download** would remove or change a result field that **Result Variable** cannot edit, the editor blocks the action and identifies the task. Select **Download recovery copy** in the error message before leaving or reloading the diagram. This option requires download permission. Keep the diagram open until you have saved your edits or downloaded the copy.
3. Open **View XML** and correct the result field. If you downloaded a recovery copy, compare it with the stored file and reapply your edits before saving.

The `.recovery.xml` file contains your current canvas edits, including changes made since the error. It does not update the stored model. Check the copy carefully because result fields may be missing or changed.

Ed requires a separate reviewer approval for the exact caller, decision, DMN revision and output path. In this example, the path is `["score"]`. Ed and Arena both treat an undeclared file as Python. To start a new FEEL run in Ed, declare the language and obtain approval for that exact revision.

### Importing a decision and resuming an instance

Customers control and approve external uploads to their Arena instance.
When you save or import a DMN file, Arena checks its original XML against the local schema for the declared DMN version.
A DTD, a request for an external resource or a DMN `import` element prevents the import.
If an editor adds an attribute the schema does not allow, remove that attribute before uploading the file again.

Before an upgrade, check the DMN files in scheduled models and their called processes.
A new run checks the files on disk, including files saved by older editors.
If a DMN file fails validation, the model stays open for repair and the file has an `ERROR` reference.
When Arena refreshes its cache, it skips the invalid file and keeps valid processes, message usage, timers and other decisions.
The model cannot start until you correct the XML and save the file, even if the process does not use that decision.
The scheduler checks the model again on its next poll.

For backend integrations, pass the original bytes to `MyCustomParser.add_dmn_str` with the file name.
Reserve `add_dmn_xml` for a trusted tree that has already passed these checks.
A parsed tree can lose the original encoding or document type declaration.

On resume, Arena reads the saved model with the XML safety checks.
It skips the new-import schema check so that an older saved decision can still run with its original editor attributes.

An instance keeps its saved DMN definition, execution profile and result key.
If you edit a decision in a called process while an instance waits for input, that instance still uses the original decision.
A new instance uses the edited decision.

Before rolling back Arena, check that the earlier backend image can resume a saved instance for each active decision format, profile and expression.
A reader that accepts the FEEL profile may still reject a date literal such as `@"2026-12-13"` or exponentiation with `**`.
Finish affected instances on a compatible reader before retiring it.
Check the image and installed SpiffWorkflow version on the API, scheduler and worker.

To move one task to FEEL while others keep the Python version, copy the file, declare FEEL in the copy, give the copy's decision a new id such as `score_feel`, and point the task at that id.
A Python Unique table uses the first rule that matches, but a FEEL one fails the task when two rules match, so check the copy for overlapping rules.

(diagnosing-a-failed-decision)=

### Diagnosing a failed decision

Use the model, decision, row and column IDs in the error to locate the problem.
Only the IDs available at the point of failure appear.
Arena omits expressions and input values from the diagnostic.
If FEEL or B-FEEL fails or is cancelled, the previous value of the result key stays in place.
Arena does not retry the decision in Python.

An embedding application can register a callable in `app.extensions["dmn_cancelled"]` on each executing service.
It receives the running task ID as a string and returns true to cancel that task.
Keep the check local and fast. The engine calls it during evaluation and before returning the result, including after restore.

Arena stores no detailed DMN trace by default.
To enable short-lived operator traces, configure a Redis result backend with
`SPIFFWORKFLOW_BACKEND_CELERY_RESULT_BACKEND` and set `SPIFFWORKFLOW_BACKEND_DMN_TRACE_TTL_SECONDS`
to a positive number of seconds on the API, scheduler and workers.
Set `SPIFFWORKFLOW_BACKEND_DMN_TRACE_NAMESPACE` to a unique name for each installation.
Use the same name on its API, scheduler and workers. Choose a new name when you clone an installation.
If the name is missing or blank, Arena does not store or retrieve traces.
A run with `persistence_level="none"` returns the decision error without saving an event or trace.

Grant the operator [DMN trace access](../permission_url.md#dmn-traces) for the required model.
The event error details then include engine function names and line numbers until the trace expires.
The database keeps the ordinary diagnostic. If Redis is unavailable, the ordinary diagnostic remains available.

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
