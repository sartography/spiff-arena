import { fireEvent, within } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { beforeAll, afterEach, describe, expect, it } from 'vitest';
// @ts-expect-error The bundled modeler ships without type declarations.
import DmnModeler from 'dmn-js/dist/dmn-modeler.production.min';
import {
  languageBar,
  tableLanguages,
} from '../../packages/bpmn-js-spiffworkflow-react/src/components/dmnLanguages';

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
  let modeler: InstanceType<typeof DmnModeler>;
  const model = () => within(container).getByLabelText('Model language');
  const change = (element: HTMLElement, value: string) =>
    fireEvent.change(element, { target: { value } });
  const save = async (): Promise<string> => (await modeler.saveXML()).xml;
  const open = async (xml: string) => {
    modeler?.destroy();
    container.replaceChildren();
    document.body.append(container);
    modeler = new DmnModeler({ container, decisionTable: tableLanguages() });
    container.prepend(languageBar(modeler));
    await modeler.importXML(xml);
  };
  const menu = (id: string) => {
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

  afterEach(() => {
    modeler?.destroy();
    modeler = null;
    container.remove();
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
    expect(model()).toHaveDisplayValue('Python (legacy)');
    expect(await save()).not.toContain('expressionLanguage=');
    change(model(), 'Python');
    await open(await save());
    expect(model()).toHaveValue('Python');
    expect(menu('answer')).toBeDisabled();
  });

  it('preserves versioned FEEL declarations when editing a cell', async () => {
    const uri = 'https://www.omg.org/spec/DMN/20230324/FEEL/';
    await open(
      legacy.replace(
        '<definitions ',
        `<definitions expressionLanguage="${uri}" `,
      ),
    );
    expect(model()).toHaveValue('FEEL');
    change(menu('test'), 'B-FEEL');
    const saved = await save();
    expect(saved).toContain(`expressionLanguage="${uri}"`);
    expect(saved).toContain(`expressionLanguage="${business}"`);
  });

  it('distinguishes an invalid bare B-FEEL declaration from the supported URI', async () => {
    await open(
      legacy.replace(
        '<definitions ',
        '<definitions expressionLanguage="B-FEEL" ',
      ),
    );
    expect(model()).toHaveDisplayValue(/Unsupported.*B-FEEL/);
    expect(await save()).toContain('expressionLanguage="B-FEEL"');
    change(model(), 'B-FEEL');
    expect(await save()).toContain(`expressionLanguage="${business}"`);
  });

  it('keeps the rewrite hint when saving re-imports the same file', async () => {
    const hint = () => within(container).getByRole('status');
    await open(legacy);
    change(model(), 'FEEL');
    const rewrite = 'Rewrite Python expressions in FEEL before running.';
    expect(hint()).toHaveTextContent(rewrite);
    await modeler.importXML(await save());
    expect(hint()).toHaveTextContent(rewrite);
  });

  it.each([
    ['FEEL', 'B-FEEL', business],
    ['B-FEEL', 'FEEL', 'FEEL'],
  ])(
    'reopens overrides and restores the %s default',
    async (base, local, declaration) => {
      await open(legacy);
      change(model(), base);
      const ids = ['input', 'test', 'answer'];
      for (const id of ids) {
        const picker = menu(id);
        expect(picker).toHaveDisplayValue(`Model default (${base})`);
        expect(picker).not.toHaveTextContent('Python');
        change(picker, local);
      }
      const saved = await save();
      expect(saved.split(`expressionLanguage="${declaration}"`)).toHaveLength(
        4,
      );
      await open(saved);
      expect(model()).toHaveValue(base);
      for (const id of ids) {
        const picker = menu(id);
        expect(picker).toHaveValue(local);
        change(picker, '');
      }
      const cleared = await save();
      expect(cleared.match(/expressionLanguage=/g)).toHaveLength(1);
      await open(cleared);
      expect(menu('input')).toHaveDisplayValue(`Model default (${base})`);
    },
  );
});
