// @ts-expect-error TS(7016) FIXME: Could not find a declaration file
import { SelectEntry } from '@bpmn-io/properties-panel';
// @ts-expect-error TS(7016) FIXME: Could not find a declaration file
import { useService } from 'dmn-js-properties-panel';
import {
  createVNode,
  getFlagsForElementVnode,
  type InfernoChildren,
} from './dmnRenderer';

// dmn-js exposes untyped viewer services. Keep the bindings here so the
// modeler, file template and parser use the same language declarations.
type Expression = {
  expressionLanguage?: string;
  $instanceOf(type: string): boolean;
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
  $parent?: Definitions;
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
interface Modeling {
  updateModdleProperties(
    element: object,
    target: Expression,
    props: object,
  ): void;
}
interface MenuContext {
  contextMenuType: string;
  input: { inputExpression?: Expression };
  id: string;
}
type Choice = [string, string];

const BFEEL = 'https://www.omg.org/spec/DMN/20240513/B-FEEL/';
const DIALECTS = ['FEEL', 'B-FEEL'];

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

function stored(choice: string) {
  if (choice === 'B-FEEL') return BFEEL;
  return choice || undefined;
}

// An expression can follow the model or use the other FEEL dialect. The
// model's own language is not offered: declaring it again changes nothing,
// and dmn-js would then edit the expression as an unknown language.
function overrideChoices(base: string, local?: string) {
  const choices: Choice[] = [['', `Model default (${base})`]];
  if (DIALECTS.includes(base)) {
    DIALECTS.filter((name) => name !== base).forEach((name) =>
      choices.push([name, name]),
    );
  }
  const supported = choices.length;
  if (local && !choices.some(([key]) => key === local)) {
    choices.push([local, local]);
  }
  return { choices, supported };
}

// Where a Python model still declares another language. The backend refuses
// these when a process starts, so list them while the model is edited.
export function nonPythonExpressions(definitions?: Definitions): string[] {
  const found: string[] = [];
  const check = (expression: Expression | undefined, where: string) => {
    const name = languageName(expression?.expressionLanguage);
    if (name != null && name !== 'Python') found.push(where);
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

export function tableLanguages() {
  function node(
    tag: string,
    className: string | null,
    children: InfernoChildren,
    props?: object,
  ) {
    return createVNode(
      getFlagsForElementVnode(tag),
      tag,
      className,
      children,
      0,
      props,
    );
  }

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
    return { getDefault, getLabel: languageName };
  }

  function menus(
    components: {
      onGetComponent(
        name: string,
        render: (context: MenuContext) => unknown,
      ): void;
    },
    registry: { get(id: string): { businessObject: Expression } | undefined },
    modeling: {
      editExpressionLanguage(target: Expression, value?: string): void;
    },
    contextMenu: { close(): void },
    languages: { getDefault(): { label: string } },
  ) {
    function picker(expression: Expression, className: string) {
      const local = languageName(expression.expressionLanguage);
      const { choices, supported } = overrideChoices(
        languages.getDefault().label,
        local,
      );
      const select = node(
        'select',
        'dms-input',
        choices.map(([value, label], index) =>
          node('option', null, label, {
            value,
            disabled: index >= supported,
          }),
        ),
        {
          'aria-label': 'Expression language',
          disabled: choices.length === 1,
          value: local ?? '',
          onChange(event: Event) {
            const { value } = event.target as HTMLSelectElement;
            modeling.editExpressionLanguage(expression, stored(value));
            contextMenu.close();
          },
        },
      );
      return node('label', className, [
        node('span', 'dms-label', 'Expression language'),
        select,
      ]);
    }

    components.onGetComponent('context-menu', ({ contextMenuType, input }) => {
      const expression = input?.inputExpression;
      if (contextMenuType === 'input-edit' && expression) {
        return () => picker(expression, 'context-menu-container ref-language');
      }
    });
    components.onGetComponent('context-menu-cell-additional', ({ id }) => {
      const cell = registry.get(id)?.businessObject;
      if (
        cell?.$instanceOf('dmn:LiteralExpression') ||
        cell?.$instanceOf('dmn:UnaryTests')
      ) {
        return picker(cell, 'context-menu-group-entry expression-language');
      }
    });
  }

  return {
    additionalModules: [
      {
        expressionLanguages: ['factory', ['_parent', languages]],
        expressionLanguage: [
          'type',
          [
            'components',
            'elementRegistry',
            'modeling',
            'contextMenu',
            'expressionLanguages',
            menus,
          ],
        ],
      },
    ],
  };
}

// The model language when the file was opened. Saving re-imports the same
// file, so keep it until a file with other decisions is opened.
class OpenedLanguage {
  private decisions?: string;

  private language = 'Python';

  get(definitions: Definitions) {
    const decisions = (definitions.drgElement ?? [])
      .map(({ id }) => id)
      .join(' ');
    if (decisions !== this.decisions) {
      this.decisions = decisions;
      this.language = modelLanguage(definitions);
    }
    return this.language;
  }
}

function options(choices: Choice[], supported: number) {
  return choices.map(([value, label], index) => ({
    value,
    label,
    disabled: index >= supported,
  }));
}

function ModelLanguage({
  element,
  id,
}: {
  element: Element<Definitions>;
  id: string;
}) {
  const modeling: Modeling = useService('modeling');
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
  const validate = (value: string) => {
    if (value !== '' && value !== 'Python') return null;
    const found = nonPythonExpressions(definitions);
    if (!found.length) return null;
    const shown = found.slice(0, 3).join('; ');
    const more = found.length > 3 ? ` and ${found.length - 3} more` : '';
    return `A Python model cannot run expressions that declare another language. Set these to the model default: ${shown}${more}.`;
  };
  return SelectEntry({
    element,
    id,
    label: 'Expression language',
    description,
    getValue: () => declared ?? '',
    setValue: (value: string) =>
      modeling.updateModdleProperties(element, definitions, {
        expressionLanguage: stored(value),
      }),
    getOptions: () => options(choices, supported),
    validate,
  });
}

function LiteralLanguage({
  element,
  id,
}: {
  element: Element<Decision>;
  id: string;
}) {
  const modeling: Modeling = useService('modeling');
  const logic = element.businessObject.decisionLogic!;
  const local = languageName(logic.expressionLanguage);
  const { choices, supported } = overrideChoices(
    modelLanguage(element.businessObject.$parent),
    local,
  );
  return SelectEntry({
    element,
    id,
    label: 'Expression language',
    getValue: () => local ?? '',
    setValue: (value: string) =>
      modeling.updateModdleProperties(element, logic, {
        expressionLanguage: stored(value),
      }),
    getOptions: () => options(choices, supported),
    disabled: choices.length === 1,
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
  getGroups(element: Element<Expression & { decisionLogic?: Expression }>) {
    return (groups: { id: string; entries: object[] }[]) => {
      const general = groups.find((group) => group.id === 'general');
      const bo = element.businessObject;
      if (!general) return groups;
      if (bo.$instanceOf('dmn:Definitions')) {
        general.entries.push({
          id: 'expressionLanguage',
          component: ModelLanguage,
        });
      } else if (
        bo.$instanceOf('dmn:Decision') &&
        bo.decisionLogic?.$instanceOf('dmn:LiteralExpression')
      ) {
        general.entries.push({
          id: 'literalExpressionLanguage',
          component: LiteralLanguage,
        });
      }
      return groups;
    };
  }
}

// For the DRD properties panel: the model language on the definitions, and
// the language of a decision whose logic is a literal expression.
export const DmnLanguagePropertiesModule = {
  __init__: ['dmnLanguagePropertiesProvider'],
  dmnLanguagePropertiesProvider: ['type', LanguagePropertiesProvider],
  dmnOpenedLanguage: ['type', OpenedLanguage],
};
