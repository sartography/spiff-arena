import { fireEvent, within } from '@testing-library/react';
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
  fileLanguages,
  flushDmnInput,
  openDmnFile,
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
type Handler = {
  execute(context: object): void;
  revert(context: object): void;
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
  new (editor: object) => object,
];
const [, ClearLanguages] = DmnLanguagePropertiesModule.dmnClearLanguages as [
  string,
  new (commandStack: object) => object,
];
const provider = new Provider({ registerProvider() {} });
const handlers: Record<string, Handler> = {};
// Registers the clear command's handler, as dmn-js does with its injector.
Reflect.construct(ClearLanguages, [
  {
    registerHandler(name: string, Type: new () => Handler) {
      handlers[name] = new Type();
    },
  },
]);
const done: [string, object][] = [];
services.commandStack = {
  execute(name: string, context: object) {
    handlers[name].execute(context);
    done.push([name, context]);
  },
  undo() {
    const [name, context] = done.pop()!;
    handlers[name].revert(context);
  },
};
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
  // The properties panel listens for input events.
  const change = (element: HTMLElement, value: string) =>
    fireEvent.input(element, { target: { value } });
  // As BpmnEditor does when it saves.
  const save = async (): Promise<string> => {
    flushDmnInput(modeler);
    return (await modeler.saveXML()).xml;
  };
  const open = async (xml: string) => {
    modeler?.destroy();
    container.replaceChildren();
    document.body.append(container, panel);
    modeler = new DmnModeler({
      container,
      decisionTable: fileLanguages(),
      literalExpression: fileLanguages(),
    });
    services.dmnOpenedLanguage = new Opened(modeler);
    await modeler.importXML(xml);
  };
  // As BpmnEditor does when it shows a file.
  const show = async (file: string | undefined, xml: string) => {
    openDmnFile(modeler, file);
    await modeler.importXML(xml);
  };
  // Render what the DRD properties panel shows for the definitions.
  const model = () => {
    const element = { businessObject: modeler.getDefinitions() };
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
  const languageAttributes = (xml: string) =>
    xml.match(/expressionLanguage=/g)?.length ?? 0;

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

  it('leaves an undeclared file alone until a language is chosen', async () => {
    await open(legacy);
    expect(model()).toHaveDisplayValue('Python (legacy)');
    expect(panel).toHaveTextContent('Python applies to the whole model.');
    expect(await save()).not.toContain('expressionLanguage=');
    change(model(), 'Python');
    expect(await save()).toContain('expressionLanguage="Python"');
  });

  it('offers no language menu for a column or cell', async () => {
    // dmn-js offers its own menu for an expression that declares a language.
    await open(
      declare(legacy, 'FEEL')
        .replace(
          '<inputEntry id="test">',
          `<inputEntry id="test" expressionLanguage="${business}">`,
        )
        .replace(
          '<inputExpression id="expr">',
          '<inputExpression id="expr" expressionLanguage="FEEL">',
        ),
    );
    fireEvent.contextMenu(
      container.querySelector('td[data-element-id="test"]')!,
    );
    fireEvent.doubleClick(container.querySelector('th.input-cell')!);
    expect(container).not.toHaveTextContent(/expression language/i);
  });

  it('keeps a versioned FEEL declaration', async () => {
    const uri = 'https://www.omg.org/spec/DMN/20230324/FEEL/';
    await open(declare(legacy, uri));
    expect(model()).toHaveValue('FEEL');
    expect(await save()).toContain(`expressionLanguage="${uri}"`);
  });

  it('distinguishes an invalid bare B-FEEL declaration from the supported URI', async () => {
    await open(declare(legacy, 'B-FEEL'));
    expect(model()).toHaveDisplayValue(/Unsupported.*B-FEEL/);
    expect(await save()).toContain('expressionLanguage="B-FEEL"');
    change(model(), 'B-FEEL');
    expect(await save()).toContain(`expressionLanguage="${business}"`);
  });

  it.each([
    ['FEEL', true],
    [business, true],
    ['Python', false],
  ])(
    'edits cells of a %s model with the FEEL editor: %s',
    async (language, feel) => {
      await open(declare(legacy, language));
      const cell = container.querySelector('td[data-element-id="test"]')!;
      expect(cell.querySelector('.feel-editor') !== null).toBe(feel);
    },
  );

  describe.each([
    [
      'Literal expression editor',
      literal.replace(' expressionLanguage="FEEL"', ''),
      '"updated"',
      '<text>"updated"</text>',
    ],
    ['Decision name', legacy, 'Updated score', 'name="Updated score"'],
    ['Annotation', legacy, 'Checked', '<description>Checked</description>'],
  ])('%s', (label, source, value, expected) => {
    const edit = async () => {
      await open(source);
      const input = within(container).getByLabelText(label);
      input.scroll = vi.fn(); // The decision name scrolls on blur.
      input.textContent = value;
      fireEvent.input(input);
      fireEvent.blur(input);
    };

    it('includes the last edit in an immediate save', async () => {
      await edit();
      const xml = await save();
      expect(xml).toContain(expected);
      expect(xml).not.toContain('expressionLanguage=');
    });

    it('keeps the last edit when switching to View DRD before saving', async () => {
      await edit();
      // Detach the editor without drawing the DRD in jsdom.
      const leaveEditor = modeler.open.bind(modeler, null);
      vi.spyOn(modeler, 'open').mockImplementation(leaveEditor);
      fireEvent.click(
        within(container).getByRole('button', { name: 'View DRD' }),
      );
      expect(modeler.getActiveViewer()).toBeNull();
      const xml = await save();
      expect(xml).toContain(expected);
      expect(xml).not.toContain('expressionLanguage=');
    });
  });

  it('takes back typed text in one undo step', async () => {
    await open(legacy);
    const input = within(container).getByLabelText('Decision name');
    ['Up', 'Updated score'].forEach((value) => {
      input.textContent = value;
      fireEvent.input(input);
    });
    expect(await save()).toContain('name="Updated score"');
    modeler.getActiveViewer().get('commandStack').undo();
    expect(await save()).toContain('name="Score"');
  });

  it('shows no language row for a literal expression', async () => {
    await open(literal);
    expect(container.querySelector('.literal-expression')).not.toBeNull();
    expect(container.querySelector('.expression-language-select')).toBeNull();
  });

  it.each([
    ['Python', 'bio-properties-panel-error'],
    ['FEEL', 'bio-properties-panel-description'],
  ])(
    'lists and clears expressions that declare their own language in a %s model',
    async (language, style) => {
      const xml = declare(legacy, language)
        .replace(
          '<inputEntry id="test">',
          `<inputEntry id="test" expressionLanguage="${business}">`,
        )
        .replace(
          '<inputExpression id="expr">',
          '<inputExpression id="expr" expressionLanguage="FEEL">',
        );
      await open(xml);
      model();
      const listed = within(panel).getByText(/declare/);
      expect(listed).toHaveClass(style);
      expect(listed).toHaveTextContent(
        'Score, not(flag); Score, rule 1, not(flag).',
      );
      fireEvent.click(
        within(panel).getByRole('button', {
          name: 'Use the model language everywhere',
        }),
      );
      expect(languageAttributes(await save())).toBe(1);
      model();
      expect(within(panel).queryByText(/declare/)).toBeNull();
      (services.commandStack as { undo(): void }).undo();
      expect(languageAttributes(await save())).toBe(3);
    },
  );

  it('keeps the rewrite hint when saving re-imports the same file', async () => {
    const rewrite = 'Rewrite Python expressions in FEEL before running.';
    await open(legacy);
    await show('policy.dmn', legacy);
    change(model(), 'FEEL');
    model();
    expect(panel).toHaveTextContent(rewrite);
    // A decision added before saving does not make it another file.
    const added = (await save()).replace(
      '</definitions>',
      '<decision id="added" name="Added"/></definitions>',
    );
    await show('policy.dmn', added);
    model();
    expect(panel).toHaveTextContent(rewrite);
    await show('other.dmn', declare(legacy, 'FEEL'));
    model();
    expect(panel).not.toHaveTextContent(rewrite);
  });

  it('treats a file with other decisions as another file when no name is given', async () => {
    const rewrite = 'Rewrite Python expressions in FEEL before running.';
    await open(legacy);
    await show(undefined, legacy);
    change(model(), 'FEEL');
    model();
    expect(panel).toHaveTextContent(rewrite);
    await show(undefined, await save());
    model();
    expect(panel).toHaveTextContent(rewrite);
    await show(
      undefined,
      declare(legacy, 'FEEL').replace('id="score"', 'id="other"'),
    );
    model();
    expect(panel).not.toHaveTextContent(rewrite);
  });
});
