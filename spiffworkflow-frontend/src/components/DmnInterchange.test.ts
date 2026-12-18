import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
// @ts-expect-error The bundled modeler ships without type declarations.
import DmnModeler from 'dmn-js/dist/dmn-modeler.production.min';
import {
  checkDmnRoundTrip,
  readDmn,
} from '../../packages/bpmn-js-spiffworkflow-react/src/components/dmnInterchange';

const fixture = (name: string) =>
  readFileSync(`test/dmn-interchange/${name}.dmn`, 'utf8');

function source(xml: string) {
  const input = readDmn(xml);
  if (!input) {
    throw new Error('Expected a supported DMN model');
  }
  return input;
}

// Assert every element, attribute, text value and sibling position independently
// of the reader. Only formatting and prefix choices may differ in these models.
function tree(element: Element): unknown {
  return [
    element.namespaceURI,
    element.localName,
    Array.from(element.attributes)
      .filter((attr) => attr.namespaceURI !== 'http://www.w3.org/2000/xmlns/')
      .map((attr) => [attr.namespaceURI, attr.localName, attr.value])
      .sort(),
    element.children.length
      ? Array.from(element.children, tree)
      : element.textContent,
  ];
}

describe('original-format DMN editing', () => {
  it.each([
    ['mixed-context', 'Approval', 'ob', '"review"', '"allow"'],
    ['shipping', 'shipping', 'groundFee', '4', '7'],
    ['quality', 'quality', 'scoreValue', '62', '70'],
    ['rebate', 'rebate', 'rebateValue', '10', '15'],
    ['routing', 'Route', 'RouteA', '"review"', '"allow"'],
  ])(
    'round-trips %s with only the selected cell changed',
    async (file, decision, id, from, to) => {
      const xml = fixture(file);
      const input = source(xml);
      const modeler = new DmnModeler({ moddleExtensions: input.format });
      try {
        // Use the real dmn-js reader and writer without drawing SVG in jsdom.
        const { warnings } = await modeler.importXML(xml, { open: false });
        expect(warnings).toEqual([]);
        const save = async () => (await modeler.saveXML({ format: true })).xml;
        const check = checkDmnRoundTrip(input, await save());
        const table = modeler
          .getDefinitions()
          .drgElement.find(
            (d: { id: string }) => d.id === decision,
          ).decisionLogic;
        const cell = table.rule
          .flatMap((r: { outputEntry: unknown[] }) => r.outputEntry)
          .find((e: { id: string }) => e.id === id);
        expect(cell.text).toEqual(from);
        cell.set('text', to);
        const result = source(check(await save()));
        const expected = source(
          xml.replace(`id="${id}"><text>${from}`, `id="${id}"><text>${to}`),
        );
        expect(tree(result.doc.documentElement)).toEqual(
          tree(expected.doc.documentElement),
        );
      } finally {
        modeler.destroy();
      }
    },
  );

  it('allows a deleted rule and still protects surviving rules and undo', async () => {
    const xml = fixture('quality')
      .replace(
        '<rule id="checked">',
        `<rule id="checked">
        <extensionElements><v:tag xmlns:v="urn:meta">old</v:tag></extensionElements>`,
      )
      .replace(
        '<outputEntry id="scoreValue">',
        '<outputEntry id="scoreValue"><extensionElements><v:source xmlns:v="urn:meta">catalog</v:source></extensionElements>',
      )
      .replace(
        '</decisionTable>',
        `<rule id="other">
        <inputEntry id="more"><text>-</text></inputEntry>
        <outputEntry id="second"><text>25</text></outputEntry>
        <annotationEntry><text>Keep me</text></annotationEntry>
      </rule></decisionTable>`,
      );
    const input = source(xml);
    const modeler = new DmnModeler({ moddleExtensions: input.format });
    try {
      await modeler.importXML(xml);
      const save = async () => (await modeler.saveXML({ format: true })).xml;
      const check = checkDmnRoundTrip(
        input,
        await save(),
        modeler.getDefinitions(),
      );
      const viewer = modeler.getActiveViewer();
      const [first, second] = viewer.get('sheet').getRoot().rows;
      const modeling = viewer.get('modeling');
      modeling.updateProperties(second.businessObject.outputEntry[0], {
        text: '28',
      });
      const before = await save();
      modeling.removeRow(first);
      const after = await save();
      expect(after).not.toContain('Reviewed sample');
      expect(after).not.toContain('v:tag');
      expect(after).not.toContain('catalog');
      expect(check(after)).toContain('<text>28</text>');
      expect(() => check(after.replace('Keep me', 'lost'))).toThrow(/preserve/);
      viewer.get('commandStack').undo();
      expect(check(await save())).toBe(before);
      // A serializer dropping an entire rule is not a user deletion.
      expect(() => check(after)).toThrow(/preserve/);
      expect(() => check(before.replace('old', 'gone'))).toThrow(/preserve/);
    } finally {
      modeler.destroy();
    }
  });

  it('preserves explicit defaults and decimal geometry without reverting a move', () => {
    const xml = fixture('mixed-context')
      .replace('PRIORITY', 'UNIQUE')
      .replace('x="157"', 'x="157.00"');
    const exported = xml
      .replace(' hitPolicy="UNIQUE"', '')
      .replace('157.00', '157');
    const check = checkDmnRoundTrip(source(xml), exported);
    const saved = check(exported);
    expect(saved).toContain('hitPolicy="UNIQUE"');
    expect(saved).toContain('x="157.00"');
    expect(check(exported.replace('x="157"', 'x="160"'))).toContain('x="160"');
    expect(check(xml.replace('UNIQUE', 'FIRST'))).toContain(
      'hitPolicy="FIRST"',
    );
  });

  it('refuses a lost constraint even if the result is still valid DMN', () => {
    const xml = fixture('constrained-type');
    const lost = xml.replace(/<typeConstraint.*<\/typeConstraint>/, '');
    expect(() => checkDmnRoundTrip(source(xml), lost)).toThrow(/preserve/);
    const check = checkDmnRoundTrip(source(xml), xml);
    expect(() => check(lost)).toThrow(/preserve/);
    expect(() => check(xml.replace('20240513', '20230324'))).toThrow(/version/);
  });

  it.each([
    ['quality', 'Reviewed sample', 'other'],
    ['rebate', 'Sales', 'Support'],
    ['mixed-context', '<text>42</text>', '<text>0</text>'],
    ['routing', 'DetailFlag', 'Changed'],
  ])('checks protected content in %s again on export', (file, from, to) => {
    const xml = fixture(file);
    const check = checkDmnRoundTrip(source(xml), xml);
    expect(() => check(xml.replace(from, to))).toThrow(/preserve/);
  });

  it('checks comments, namespace references and the second diagram page', () => {
    const xml = fixture('routing')
      .replace(
        'typeRef="boolean"',
        'typeRef="types:Flag" xmlns:types="urn:types"',
      )
      .replace('Default route', 'Default route<!--note-->');
    for (const exported of [
      xml.replace('<!--note-->', ''),
      xml.replace('urn:types', 'urn:other'),
      xml.replace('DetailFlag', 'Replaced'),
    ]) {
      expect(() => checkDmnRoundTrip(source(xml), exported)).toThrow(
        /preserve/,
      );
    }
  });
  it('does not guess a version for malformed or unfamiliar XML', () => {
    for (const xml of [
      '<definitions>',
      '<definitions xmlns="urn:other"/>',
      fixture('shipping').replace('20211108', '20180521'),
    ]) {
      expect(readDmn(xml)).toBeNull();
    }
  });
});
