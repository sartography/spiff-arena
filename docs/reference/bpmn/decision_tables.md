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

The execution profile of the BPMN Business Rule Task determines which hit policies and expression languages it can use.

| Task profile | Expressions | Hit policies |
| --- | --- | --- |
| Legacy (the default) | Python | UNIQUE takes the first matching row. COLLECT gathers matches without aggregation. |
| Standards (requires an approved binding) | A bounded subset of FEEL and explicitly declared B-FEEL | FIRST, UNIQUE, PRIORITY, ANY, RULE ORDER, OUTPUT ORDER and COLLECT. A single-output COLLECT table can use SUM, COUNT, MIN or MAX. |

In the standards profile, FIRST returns the first matching row in table order. UNIQUE reports an error if several rows match and preserves the previous workflow output.

### Choose the expression language

Existing Arena tasks use the legacy profile. To run a standards decision, the host must supply a reviewer-approved binding. Each binding records the BPMN process and task IDs, the DMN decision ID, the workflow output path, the reviewed DMN XML and its SHA-256 digest. A new run checks the binding. A resumed workflow uses its saved definition and profile.

In an application that uses the shared runner, load the records from reviewer-managed settings. Create `DmnApprovals(records)` and pass it as `dmn_approvals` to both `specs_from_xml` and the first `advance_workflow` call. The [runner README](https://github.com/sartography/spiff-arena/blob/main/spiff-arena-common/README.md) shows the Python calls. On Arena builds that expose `SPIFFWORKFLOW_BACKEND_DMN_APPROVALS_PATH`, the operator sets it to a JSON file outside the process model directory. Each process model ID in the file maps to its list of approved bindings.

FEEL (Friendly Enough Expression Language) is the default for standards decisions. A model can declare B-FEEL with `expressionLanguage="https://www.omg.org/spec/DMN/20240513/B-FEEL/"`. A supported expression, including a table output entry, can override the model’s dialect. For example, `not(null)` returns `null` in FEEL and `false` in B-FEEL. Python expressions belong in legacy tables.

For timestamps, use a local clock value, UTC, or a numeric UTC offset. SpiffWorkflow `3.2.1a1797006319` returns `null` for a FEEL timestamp with a regional zone name. The equality test below returns `"other"`.

```text
if @"2024-06-01T12:00:00@Europe/Paris" = @"2024-06-01T10:00:00Z" then "same" else "other"
```

Replacing the first literal with `@"2024-06-01T12:00:00+02:00"` makes the instants equal and returns `"same"`. Check the expected branch before approving a rule that uses timestamps.

## Python Expressions in SpiffWorkflow DMN Tables

This section describes the Python syntax used by legacy tables.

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

To include both endpoints of a range from 7 through 10, use `7 <= ? <= 10` in a legacy input cell or `[7..10]` in a standards input cell.

## Example: Calculating Sandwich Cost Using a DMN Table

This example uses an approved standards decision. Each matching ingredient contributes an amount to the sandwich price. A single numeric output lets COLLECT SUM add the matching amounts.

### Step 1: Create a New DMN File
Navigate to your process model in SpiffWorkflow. Click on **Add File** > **New DMN File**. Open the file to begin editing the decision table.

### Step 2: Define the DMN Table
Set the table name as `Sandwich Cost`. Choose `Collect (Sum)` to sum all matching rows' `cost_components`.

### Step 3: Add Decision Logic

Your decision table should have the following input columns:
- **cheese** (`boolean`)
- **bread** (`"white"`, `"wholemeal"`, `"multigrain"`)
- **meat** (`"chicken"`, `"beef"`, `"pork"`, `"turkey"`)

Add a single output column:
- **cost_components** (`number`)

In the standards table, enter `true` for the cheese rule and `"chicken", "turkey"` for the meat rule. The comma separates two FEEL alternatives in one input cell. Enter `-` in cells where any value may match. Save the DMN file and give the reviewer its exact XML, the sandwich task and decision IDs, and the output path. Have the operator load the approved binding as described in [Choose the expression language](#choose-the-expression-language), then start a new workflow.

### Step 4: Evaluate the Table

Let’s say the sandwich has:
- Cheese: `true`
- Bread: `"multigrain"`
- Meat: `"turkey"`

The rules that will match are:
- Row 1 (cheese = true): `+1.0`
- Row 2 (meat in chicken or turkey): `+2.0`
- Row 7 (bread = multigrain): `+0.33`

**Total cost = 1.0 + 2.0 + 0.33 = 3.33**

The Collect (Sum) policy enables cumulative logic.
