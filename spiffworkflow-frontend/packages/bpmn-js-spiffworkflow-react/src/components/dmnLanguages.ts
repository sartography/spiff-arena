// @ts-expect-error TS(7016) FIXME: Could not find a declaration file
import { SelectEntry } from '@bpmn-io/properties-panel';
import { jsx, jsxs } from '@bpmn-io/properties-panel/preact/jsx-runtime';
// @ts-expect-error TS(7016) FIXME: Could not find a declaration file
import { useService } from 'dmn-js-properties-panel';
import type EventBus from 'diagram-js/lib/core/EventBus';

// dmn-js exposes untyped viewer services. Keep the bindings here so the
// modeler, file template and parser use the same language declarations.
type Expression = {
  expressionLanguage?: string;
  $instanceOf(type: string): boolean;
  set(name: string, value: unknown): void;
};
interface Clause {
  label?: string;
  name?: string;
  inputExpression?: Expression & { text?: string };
  inputValues?: Expression;
  outputValues?: Expression;
  defaultOutputEntry?: Expression;
}
interface Logic extends Expression {
  input?: Clause[];
  output?: Clause[];
  rule?: { inputEntry?: Expression[]; outputEntry?: Expression[] }[];
}
interface Decision extends Expression {
  id: string;
  name?: string;
  decisionLogic?: Logic;
}
interface Definitions extends Expression {
  drgElement?: Decision[];
}
interface Editor {
  getDefinitions(): Expression;
}
interface Element<T> {
  businessObject: T;
}
interface Declared {
  expression: Expression;
  where: string;
}
type Choice = [string, string];

const BFEEL = 'https://www.omg.org/spec/DMN/20240513/B-FEEL/';
const DIALECTS = ['FEEL', 'B-FEEL'];
const CLEAR = 'dmn.clearExpressionLanguages';

function languageName(value?: string) {
  if (value === BFEEL) return 'B-FEEL';
  if (
    value === 'FEEL' ||
    value === 'feel' ||
    /^https:\/\/www\.omg\.org\/spec\/DMN\/(20191111|20211108|20230324|20240513)\/FEEL\/$/.test(
      value ?? '',
    )
  )
    return 'FEEL';
  if (value?.toLowerCase() === 'python') return 'Python';
  // A bare B-FEEL string is invalid. Keep it distinct from the URI so
  // selecting B-FEEL can repair the declaration without changing it on open.
  return value == null ? value : `Unsupported language “${value}”`;
}

function modelLanguage(definitions?: Expression) {
  return languageName(definitions?.expressionLanguage) ?? 'Python';
}

// The language is set for the whole file. These are the expressions in it
// that still declare their own, from files written before that rule.
export function declaredLanguages(definitions?: Definitions): Declared[] {
  const found: Declared[] = [];
  const check = (expression: Expression | undefined, where: string) => {
    if (expression?.expressionLanguage != null) {
      found.push({ expression, where });
    }
  };
  (definitions?.drgElement ?? []).forEach((decision) => {
    if (!decision.$instanceOf('dmn:Decision')) return;
    const title = decision.name || decision.id;
    const logic = decision.decisionLogic;
    if (logic?.$instanceOf('dmn:LiteralExpression')) {
      check(logic, title);
      return;
    }
    if (!logic?.$instanceOf('dmn:DecisionTable')) return;
    const inputs = logic.input ?? [];
    const outputs = logic.output ?? [];
    const column = (clause: Clause | undefined, index: number, kind: string) =>
      clause?.label ||
      clause?.name ||
      clause?.inputExpression?.text?.trim() ||
      `${kind} ${index + 1}`;
    inputs.forEach((input, index) => {
      const name = column(input, index, 'input');
      check(input.inputExpression, `${title}, ${name}`);
      check(input.inputValues, `${title}, ${name} values`);
    });
    outputs.forEach((output, index) => {
      const name = column(output, index, 'output');
      check(output.outputValues, `${title}, ${name} values`);
      check(output.defaultOutputEntry, `${title}, ${name} default`);
    });
    (logic.rule ?? []).forEach((rule, row) => {
      rule.inputEntry?.forEach((cell, index) =>
        check(
          cell,
          `${title}, rule ${row + 1}, ${column(inputs[index], index, 'input')}`,
        ),
      );
      rule.outputEntry?.forEach((cell, index) =>
        check(
          cell,
          `${title}, rule ${row + 1}, ${column(outputs[index], index, 'output')}`,
        ),
      );
    });
  });
  return found;
}

// dmn-js commits typed input after a pause, so Undo takes back a whole edit
// and not one key. Commit pending input before saving or leaving the editor.
function flushableDebounceInput(eventBus: EventBus) {
  const pending = new Set<() => void>();
  function debounceInput(fn: (...args: unknown[]) => void) {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let self: unknown;
    let args: unknown[] = [];
    const commit = () => {
      clearTimeout(timer);
      pending.delete(commit);
      fn.apply(self, args);
    };
    return function debounced(this: unknown, ...latest: unknown[]) {
      self = this;
      args = latest;
      clearTimeout(timer);
      pending.add(commit);
      timer = setTimeout(commit, 300);
    };
  }
  debounceInput.flush = () => pending.forEach((commit) => commit());
  // Run before dmn-js clears the table or literal editor to open the DRD.
  eventBus.on('showDrd', 1500, debounceInput.flush);
  return debounceInput;
}

// Call before saveXML: it commits the input dmn-js still holds back, even
// after blur.
export function flushDmnInput(modeler: {
  getActiveViewer(): { get(name: string, strict: boolean): unknown } | null;
}) {
  const debounceInput = modeler.getActiveViewer()?.get('debounceInput', false);
  (debounceInput as { flush?: () => void } | null)?.flush?.();
}

// For the decision table and literal expression editors. They follow the
// file's language and offer no menu to change it per column or cell.
export function fileLanguages(...additionalModules: object[]) {
  // Resolve the live definitions on every read. The same viewer can open
  // another decision, and undo can change the model language.
  function languages(parent: Editor) {
    const getDefault = () => {
      const label = modelLanguage(parent.getDefinitions());
      // dmn-js gives FEEL editing only to the value 'feel'. B-FEEL has the
      // same syntax; the file keeps its declared URI.
      const value = DIALECTS.includes(label) ? 'feel' : label.toLowerCase();
      return { label, value };
    };
    // No choices: the literal expression editor then shows no language row.
    return { getDefault, getLabel: languageName, getAll: () => [] };
  }

  return {
    additionalModules: [
      {
        expressionLanguages: ['factory', ['_parent', languages]],
        // Replaces dmn-js's per-column and per-cell language menus.
        expressionLanguage: ['value', null],
        debounceInput: ['factory', ['eventBus', flushableDebounceInput]],
      },
      ...additionalModules,
    ],
  };
}

// The model language when each modeler's current file was opened.
const opened = new WeakMap<
  object,
  { file?: string; decisions?: string; language?: string }
>();

// Call before importing a file. Saving re-imports the same file, and keeps
// the language it was opened with even after decisions are added or renamed.
export function openDmnFile(editor: object, file?: string) {
  if (opened.get(editor)?.file !== file) {
    opened.set(editor, { file });
  }
}

class OpenedLanguage {
  static $inject = ['_parent'];

  constructor(private editor: object) {}

  get(definitions: Definitions) {
    let state = opened.get(this.editor);
    if (!state) {
      state = {};
      opened.set(this.editor, state);
    }
    // Without a file name, a file with other decisions counts as another file.
    if (state.file === undefined) {
      const decisions = (definitions.drgElement ?? [])
        .map(({ id }) => id)
        .join(' ');
      if (decisions !== state.decisions) {
        state.decisions = decisions;
        state.language = undefined;
      }
    }
    state.language ??= modelLanguage(definitions);
    return state.language;
  }
}

// Clear every local declaration in one undoable step.
class ClearLanguagesHandler {
  // eslint-disable-next-line class-methods-use-this
  execute(context: {
    element: object;
    declared: Declared[];
    old?: (string | undefined)[];
  }) {
    context.old = context.declared.map(
      ({ expression }) => expression.expressionLanguage,
    );
    context.declared.forEach(({ expression }) =>
      expression.set('expressionLanguage', undefined),
    );
    return [context.element];
  }

  // eslint-disable-next-line class-methods-use-this
  revert(context: {
    element: object;
    declared: Declared[];
    old?: (string | undefined)[];
  }) {
    context.declared.forEach(({ expression }, index) =>
      expression.set('expressionLanguage', context.old?.[index]),
    );
    return [context.element];
  }
}

class ClearLanguages {
  static $inject = ['commandStack'];

  constructor(commandStack: {
    registerHandler(name: string, handler: unknown): void;
  }) {
    commandStack.registerHandler(CLEAR, ClearLanguagesHandler);
  }
}

function ModelLanguage({
  element,
  id,
}: {
  element: Element<Definitions>;
  id: string;
}) {
  const modeling = useService('modeling');
  const opened: OpenedLanguage = useService('dmnOpenedLanguage');
  const definitions = element.businessObject;
  const declared = languageName(definitions.expressionLanguage);
  const base = declared ?? 'Python';
  const loaded = opened.get(definitions);
  const choices: Choice[] = [...DIALECTS, 'Python'].map((name) => [name, name]);
  if (declared == null) choices.unshift(['', 'Python (legacy)']);
  const supported = choices.length;
  if (declared && !choices.some(([key]) => key === declared)) {
    choices.push([declared, declared]);
  }
  let description = '';
  if (base === 'Python') description = 'Python applies to the whole model.';
  else if (loaded === 'Python')
    description = `Rewrite Python expressions in ${base} before running.`;
  return SelectEntry({
    element,
    id,
    label: 'Expression language',
    description,
    getValue: () => declared ?? '',
    setValue: (value: string) =>
      modeling.updateModdleProperties(element, definitions, {
        expressionLanguage: value === 'B-FEEL' ? BFEEL : value || undefined,
      }),
    getOptions: () =>
      choices.map(([value, label], index) => ({
        value,
        label,
        disabled: index >= supported,
      })),
  });
}

function DeclaredLanguages({
  element,
  id,
}: {
  element: Element<Definitions>;
  id: string;
}) {
  const commandStack = useService('commandStack');
  const definitions = element.businessObject;
  const declared = declaredLanguages(definitions);
  if (!declared.length) return null;
  const python = modelLanguage(definitions) === 'Python';
  const shown = declared
    .slice(0, 3)
    .map(({ where }) => where)
    .join('; ');
  const more = declared.length > 3 ? ` and ${declared.length - 3} more` : '';
  const message = python
    ? 'A Python model cannot run expressions that declare another language'
    : 'These expressions declare their own language';
  return jsxs('div', {
    class: 'bio-properties-panel-entry',
    'data-entry-id': id,
    children: [
      jsx('div', {
        class: python
          ? 'bio-properties-panel-error'
          : 'bio-properties-panel-description',
        children: `${message}: ${shown}${more}.`,
      }),
      jsx('button', {
        type: 'button',
        class: 'dmn-clear-languages',
        onClick: () => commandStack.execute(CLEAR, { element, declared }),
        children: 'Use the model language everywhere',
      }),
    ],
  });
}

class LanguagePropertiesProvider {
  static $inject = ['propertiesPanel'];

  constructor(propertiesPanel: {
    registerProvider(priority: number, provider: object): void;
  }) {
    // After the stock provider, which builds the General group.
    propertiesPanel.registerProvider(500, this);
  }

  // eslint-disable-next-line class-methods-use-this
  getGroups(element: Element<Expression>) {
    return (groups: { id: string; entries: object[] }[]) => {
      const general = groups.find((group) => group.id === 'general');
      if (general && element.businessObject.$instanceOf('dmn:Definitions')) {
        general.entries.push(
          { id: 'expressionLanguage', component: ModelLanguage },
          { id: 'declaredExpressionLanguages', component: DeclaredLanguages },
        );
      }
      return groups;
    };
  }
}

// For the DRD properties panel: the model language, set on the definitions.
export const DmnLanguagePropertiesModule = {
  __init__: ['dmnLanguagePropertiesProvider', 'dmnClearLanguages'],
  dmnLanguagePropertiesProvider: ['type', LanguagePropertiesProvider],
  dmnOpenedLanguage: ['type', OpenedLanguage],
  dmnClearLanguages: ['type', ClearLanguages],
};
