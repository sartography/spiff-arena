import { fireEvent, waitFor, within } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { beforeAll, afterEach, describe, expect, it, vi } from 'vitest';
// @ts-expect-error The bundled modeler ships without type declarations.
import DmnModeler from 'dmn-js/dist/dmn-modeler.production.min';
import {
  h,
  render,
  type FunctionComponent,
} from '@bpmn-io/properties-panel/preact';
import {
  DmnLanguagePropertiesModule,
  tableLanguages,
} from '../../packages/bpmn-js-spiffworkflow-react/src/components/dmnLanguages';

// jsdom cannot draw the DRD, so render the panel entries on their own with
// the services they use.
const services = vi.hoisted(() => ({}) as Record<string, unknown>);
vi.mock('dmn-js-properties-panel', () => ({
  useService: (name: string) => services[name],
}));
type Moddle = {
  id: string;
  set(name: string, value: unknown): void;
  drgElement: Moddle[];
};
type Entry = {
  id: string;
  component: FunctionComponent<{ id: string; element: object }>;
};
const [, Provider] =
  DmnLanguagePropertiesModule.dmnLanguagePropertiesProvider as [
    string,
    new (panel: object) => {
      getGroups(element: object): (groups: object[]) => { entries: Entry[] }[];
    },
  ];
const [, Opened] = DmnLanguagePropertiesModule.dmnOpenedLanguage as [
  string,
  new () => object,
];
const provider = new Provider({ registerProvider() {} });
services.modeling = {
  updateModdleProperties(_: object, target: Moddle, props: object) {
    Object.entries(props).forEach(([name, value]) => target.set(name, value));
  },
};

const business = 'https://www.omg.org/spec/DMN/20240513/B-FEEL/';
const legacy = `<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/"
  id="model" name="Policy" namespace="urn:policy">
  <decision id="score" name="Score">
    <decisionTable id="table">
      <input id="input"><inputExpression id="expr"><text>not(flag)</text></inputExpression></input>
      <output id="output" name="score" typeRef="number"/>
      <rule id="rule">
        <inputEntry id="test"><text>false</text></inputEntry>
        <outputEntry id="answer"><text>1</text></outputEntry>
      </rule>
    </decisionTable>
  </decision>
</definitions>`;
const declare = (xml: string, language: string) =>
  xml.replace(
    '<definitions ',
    `<definitions expressionLanguage="${language}" `,
  );
const literal = declare(
  `<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/"
  id="model" name="Policy" namespace="urn:policy">
  <decision id="greeting" name="Greeting">
    <variable id="greetingVariable" name="greeting" typeRef="string"/>
    <literalExpression id="text"><text>"hello"</text></literalExpression>
  </decision>
</definitions>`,
  'FEEL',
);

describe('DMN language selection', () => {
  // jsdom lacks the innerText used by the modeler's contenteditable fields.
  beforeAll(() => {
    if (Object.hasOwn(HTMLElement.prototype, 'innerText')) {
      return;
    }
    Object.defineProperty(HTMLElement.prototype, 'innerText', {
      configurable: true,
      get() {
        return this.textContent;
      },
    });
    return () => {
      Reflect.deleteProperty(HTMLElement.prototype, 'innerText');
    };
  });
  const container = document.createElement('div');
  const panel = document.createElement('div');
  let modeler: InstanceType<typeof DmnModeler>;
  // The table menus listen for change events, the properties panel for input.
  const change = (element: HTMLElement, value: string) => {
    fireEvent.change(element, { target: { value } });
    fireEvent.input(element, { target: { value } });
  };
  const save = async (): Promise<string> => (await modeler.saveXML()).xml;
  const open = async (xml: string) => {
    modeler?.destroy();
    container.replaceChildren();
    document.body.append(container, panel);
    services.dmnOpenedLanguage = new Opened();
    modeler = new DmnModeler({ container, decisionTable: tableLanguages() });
    await modeler.importXML(xml);
  };
  // Render what the DRD properties panel shows for a model element.
  const properties = (businessObject: Moddle) => {
    const element = { businessObject };
    const [group] = provider.getGroups(element)([
      { id: 'general', entries: [] },
    ]);
    render(null, panel);
    render(
      group.entries.map(({ id, component }) => h(component, { id, element })),
      panel,
    );
    return within(panel).getByLabelText('Expression language');
  };
  const model = async () => properties(modeler.getDefinitions());
  const menu = async (id: string) => {
    if (id === 'input') {
      fireEvent.doubleClick(container.querySelector('th.input-cell')!);
    } else {
      fireEvent.contextMenu(
        container.querySelector(`td[data-element-id="${id}"]`)!,
      );
    }
    return within(container).getByLabelText('Expression language', {
      selector: '.context-menu select',
    });
  };
  const optionLabels = (select: HTMLElement) =>
    Array.from((select as HTMLSelectElement).options, (option) => option.text);

  afterEach(() => {
    modeler?.destroy();
    modeler = null;
    render(null, panel);
    container.remove();
    panel.remove();
  });

  it('declares FEEL on the new-file template', () => {
    const template = readFileSync('public/new_dmn_diagram.dmn', 'utf8');
    const root = new DOMParser().parseFromString(
      template,
      'application/xml',
    ).documentElement;
    expect(root.getAttribute('expressionLanguage')).toBe('FEEL');
  });

  it('leaves an undeclared file alone and offers Python only for the whole model', async () => {
    await open(legacy);
    expect(await model()).toHaveDisplayValue('Python (legacy)');
    expect(await save()).not.toContain('expressionLanguage=');
    change(await model(), 'Python');
    expect(await save()).toContain('expressionLanguage="Python"');
    expect(await menu('answer')).toBeDisabled();
  });

  it('preserves versioned FEEL declarations when editing a cell', async () => {
    const uri = 'https://www.omg.org/spec/DMN/20230324/FEEL/';
    await open(declare(legacy, uri));
    expect(await model()).toHaveValue('FEEL');
    change(await menu('test'), 'B-FEEL');
    const saved = await save();
    expect(saved).toContain(`expressionLanguage="${uri}"`);
    expect(saved).toContain(`expressionLanguage="${business}"`);
  });

  it('distinguishes an invalid bare B-FEEL declaration from the supported URI', async () => {
    await open(declare(legacy, 'B-FEEL'));
    expect(await model()).toHaveDisplayValue(/Unsupported.*B-FEEL/);
    expect(await save()).toContain('expressionLanguage="B-FEEL"');
    change(await model(), 'B-FEEL');
    expect(await save()).toContain(`expressionLanguage="${business}"`);
  });

  it.each([
    ['FEEL', 'B-FEEL', business],
    ['B-FEEL', 'FEEL', 'FEEL'],
  ])(
    'offers only the other dialect as an override in a %s model',
    async (base, local, declaration) => {
      await open(legacy);
      change(await model(), base);
      const ids = ['input', 'test', 'answer'];
      for (const id of ids) {
        const picker = await menu(id);
        expect(optionLabels(picker)).toEqual([
          `Model default (${base})`,
          local,
        ]);
        change(picker, local);
      }
      const saved = await save();
      expect(saved.split(`expressionLanguage="${declaration}"`)).toHaveLength(
        4,
      );
      await open(saved);
      expect(await model()).toHaveValue(base);
      for (const id of ids) {
        const picker = await menu(id);
        expect(picker).toHaveValue(local);
        change(picker, '');
      }
      const cleared = await save();
      expect(cleared.match(/expressionLanguage=/g)).toHaveLength(1);
    },
  );

  it.each(['FEEL', business])(
    'edits cells of a %s model with the FEEL editor',
    async (language) => {
      await open(declare(legacy, language));
      const cell = container.querySelector('td[data-element-id="test"]')!;
      expect(cell.querySelector('.feel-editor')).not.toBeNull();
    },
  );

  it('lists expressions a Python model cannot run', async () => {
    await open(
      declare(legacy, 'FEEL').replace(
        '<inputEntry id="test">',
        `<inputEntry id="test" expressionLanguage="${business}">`,
      ),
    );
    change(await model(), 'Python');
    await model();
    const error = await within(panel).findByText(/cannot run/);
    expect(error).toHaveTextContent('Score, rule 1, not(flag)');
    change(await menu('test'), '');
    await model();
    await waitFor(() =>
      expect(within(panel).queryByText(/cannot run/)).toBeNull(),
    );
  });

  it('keeps the rewrite hint when saving re-imports the same file', async () => {
    const rewrite = 'Rewrite Python expressions in FEEL before running.';
    await open(legacy);
    change(await model(), 'FEEL');
    await model();
    expect(panel).toHaveTextContent(rewrite);
    await modeler.importXML(await save());
    await model();
    expect(panel).toHaveTextContent(rewrite);
    await modeler.importXML(
      declare(legacy, 'FEEL').replace('id="score"', 'id="other"'),
    );
    await model();
    expect(panel).not.toHaveTextContent(rewrite);
  });

  it('sets a literal expression language on its decision', async () => {
    await open(literal);
    const [decision] = modeler.getDefinitions().drgElement;
    const picker = properties(decision);
    expect(optionLabels(picker)).toEqual(['Model default (FEEL)', 'B-FEEL']);
    change(picker, 'B-FEEL');
    expect(await save()).toMatch(
      new RegExp(`<literalExpression [^>]*expressionLanguage="${business}"`),
    );
  });
});
