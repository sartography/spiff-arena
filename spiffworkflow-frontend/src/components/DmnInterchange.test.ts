import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
// @ts-expect-error The bundled modeler ships without type declarations.
import DmnModeler from 'dmn-js/dist/dmn-modeler.production.min';
import {
  allowGenericExtensions,
  dmnFormat,
  dmnRoundTrips,
  KeepVendorContentModule,
} from '../../packages/bpmn-js-spiffworkflow-react/src/components/dmnInterchange';

const fixture = (name: string) =>
  readFileSync(`test/dmn-interchange/${name}.dmn`, 'utf8');

// A rule-level vendor extension, which dmn-js keeps as a generic element.
const quality = () =>
  fixture('quality').replace(
    '<rule id="checked">',
    '<rule id="checked"><extensionElements><v:tag xmlns:v="urn:meta">old</v:tag></extensionElements>',
  );

const fixtures: Record<string, () => string> = {
  'constrained-type': () => fixture('constrained-type'), // 1.6
  'mixed-context': () => fixture('mixed-context'), // 1.3
  quality, // 1.5
  rebate: () => fixture('rebate'), // 1.6
  routing: () => fixture('routing'), // 1.6
  shipping: () => fixture('shipping'), // 1.4
};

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

// Content the editor does not show: if dmn-js lost any of it during an edit,
// Arena would need to check every save, not just the first export.
const HIDDEN = [
  'itemDefinition',
  'extensionElements',
  'annotation',
  'annotationEntry',
  'context',
  'DMNDiagram',
];

function hidden(xml: string, removedRule?: string) {
  const doc = new DOMParser().parseFromString(xml, 'application/xml');
  return Array.from(doc.getElementsByTagName('*'))
    .filter((node) => HIDDEN.includes(node.localName))
    .filter(
      (node) =>
        !removedRule ||
        node.closest('rule')?.getAttribute('id') !== removedRule,
    )
    .map((node) => [node.parentElement?.getAttribute('id'), tree(node)]);
}

async function open(xml: string) {
  const format = dmnFormat(xml);
  expect(format).not.toBeNull();
  const modeler = new DmnModeler({
    moddleExtensions: format,
    decisionTable: { additionalModules: [KeepVendorContentModule] },
  });
  const { warnings } = await modeler.importXML(xml, { open: false });
  expect(warnings).toEqual([]);
  // As BpmnEditor does after every DMN import.
  allowGenericExtensions(modeler.getDefinitions());
  const save = async () =>
    (await modeler.saveXML({ format: true })).xml as string;
  return { modeler, save };
}

async function openTable(xml: string, decision: string) {
  const session = await open(xml);
  const view = session.modeler
    .getViews()
    .find(
      (v: { type: string; element: { id: string } }) =>
        v.type === 'decisionTable' && v.element.id === decision,
    );
  await session.modeler.open(view);
  const viewer = session.modeler.getActiveViewer();
  return {
    ...session,
    modeling: viewer.get('modeling'),
    sheet: viewer.get('sheet'),
    clipboard: viewer.get('copyCutPaste'),
    undo: () => viewer.get('commandStack').undo(),
  };
}

describe('DMN versions', () => {
  it.each(Object.keys(fixtures))(
    'opens %s in its own version and writes it back unchanged',
    async (name) => {
      const xml = fixtures[name]();
      const { modeler, save } = await open(xml);
      try {
        const exported = await save();
        expect(dmnFormat(exported)).toBe(dmnFormat(xml));
        expect(dmnRoundTrips(xml, exported)).toBe(true);
        expect(
          tree(
            new DOMParser().parseFromString(exported, 'application/xml')
              .documentElement,
          ),
        ).toEqual(
          tree(
            new DOMParser().parseFromString(xml, 'application/xml')
              .documentElement,
          ),
        );
      } finally {
        modeler.destroy();
      }
    },
  );

  it('reads the current DMN 1.3 template', async () => {
    const xml = readFileSync('public/new_dmn_diagram.dmn', 'utf8').replaceAll(
      '{{DECISION_ID}}',
      'decision_1',
    );
    const { modeler, save } = await open(xml);
    try {
      expect(dmnRoundTrips(xml, await save())).toBe(true);
    } finally {
      modeler.destroy();
    }
  });

  it('has no format for DMN 1.1 and 1.2 files, which dmn-js cannot open', async () => {
    for (const ns of [
      // eslint-disable-next-line sonarjs/no-clear-text-protocols -- XML namespace for DMN 1.1
      'http://www.omg.org/spec/DMN/20151101/dmn.xsd',
      // eslint-disable-next-line sonarjs/no-clear-text-protocols -- XML namespace for DMN 1.2
      'http://www.omg.org/spec/DMN/20180521/MODEL/',
    ]) {
      expect(
        dmnFormat(
          fixture('shipping').replace(/xmlns="[^"]*"/, `xmlns="${ns}"`),
        ),
      ).toBeNull();
    }
    expect(dmnFormat('<definitions')).toBeNull();
    // BpmnEditor shows these files read-only.
    const modeler = new DmnModeler({});
    await expect(
      modeler.importXML(
        fixture('mixed-context').replace(
          'https://www.omg.org/spec/DMN/20191111/MODEL/',
          // eslint-disable-next-line sonarjs/no-clear-text-protocols -- XML namespace for DMN 1.2
          'http://www.omg.org/spec/DMN/20180521/MODEL/',
        ),
      ),
    ).rejects.toThrow(/only DMN 1.3 files can be opened/);
    modeler.destroy();
  });
});

describe('edits keep content the editor does not show', () => {
  const tables: [string, string][] = [
    ['mixed-context', 'Approval'],
    ['quality', 'quality'],
    ['rebate', 'rebate'],
    ['routing', 'Route'],
    ['shipping', 'shipping'],
  ];

  type Table = Awaited<ReturnType<typeof openTable>>;
  const edits: [string, (t: Table) => string | void][] = [
    [
      'edit an output cell',
      ({ modeling, sheet }) => {
        const [row] = sheet.getRoot().rows;
        modeling.updateProperties(row.businessObject.outputEntry[0], {
          text: '"changed"',
        });
      },
    ],
    [
      'add a rule',
      ({ modeling }) => {
        modeling.addRow({ type: 'dmn:DecisionRule' });
      },
    ],
    [
      'delete a rule',
      ({ modeling, sheet }) => {
        const [row] = sheet.getRoot().rows;
        modeling.removeRow(row);
        return row.businessObject.id;
      },
    ],
    [
      'add an input column',
      ({ modeling }) => {
        modeling.addCol({ type: 'dmn:InputClause' });
      },
    ],
    [
      'change the hit policy',
      ({ modeling }) => {
        modeling.editHitPolicy('FIRST', undefined);
      },
    ],
    [
      'rename an output',
      ({ modeling, sheet }) => {
        const output = sheet
          .getRoot()
          .cols.find(
            (c: any) => c.businessObject?.$type === 'dmn:OutputClause',
          );
        modeling.updateProperties(output, { name: 'renamed' });
      },
    ],
  ];

  describe.each(tables)('%s', (name, decision) => {
    it.each(edits)('%s', async (_, edit) => {
      const xml = fixtures[name]();
      const table = await openTable(xml, decision);
      try {
        const before = await table.save();
        if (name !== 'shipping') {
          expect(hidden(xml)).not.toEqual([]);
        }
        const removedRule = edit(table) ?? undefined;
        const after = await table.save();
        expect(after).not.toBe(before);
        expect(dmnFormat(after)).toBe(dmnFormat(xml));
        expect(hidden(after)).toEqual(hidden(xml, removedRule));
        table.undo();
        expect(await table.save()).toBe(before);
      } finally {
        table.modeler.destroy();
      }
    });
  });

  // Everything else in the file, including IDs, rule order, output value
  // order (ranks) and layout, stays exactly as it was.
  it.each([
    ['mixed-context', 'Approval', 'ob', '"review"', '"allow"'],
    ['quality', 'quality', 'scoreValue', '62', '70'],
    ['rebate', 'rebate', 'rebateValue', '10', '15'],
    ['routing', 'Route', 'RouteA', '"review"', '"allow"'],
    ['shipping', 'shipping', 'groundFee', '4', '7'],
  ])(
    'changes only the edited cell in %s',
    async (name, decision, id, from, to) => {
      const xml = fixtures[name]();
      const table = await openTable(xml, decision);
      try {
        const cell = table.sheet
          .getRoot()
          .rows.flatMap((r: any) => r.businessObject.outputEntry)
          .find((e: { id: string }) => e.id === id);
        expect(cell.text).toBe(from);
        table.modeling.updateProperties(cell, { text: to });
        const parse = (text: string) =>
          new DOMParser().parseFromString(text, 'application/xml')
            .documentElement;
        const expected = xml.replace(
          `id="${id}"><text>${from}`,
          `id="${id}"><text>${to}`,
        );
        expect(expected).not.toBe(xml);
        expect(tree(parse(await table.save()))).toEqual(tree(parse(expected)));
      } finally {
        table.modeler.destroy();
      }
    },
  );

  it.each([
    [
      'an extension',
      '<rule id="checked"><extensionElements><v:tag xmlns:v="urn:meta">old</v:tag></extensionElements>',
    ],
    [
      'a vendor attribute',
      '<rule id="checked" xmlns:v="urn:meta" v:stage="pilot">',
    ],
  ])(
    'does not cut or copy a rule that holds %s, which paste would lose',
    async (_, rule) => {
      const xml = fixture('quality').replace('<rule id="checked">', rule);
      const table = await openTable(xml, 'quality');
      try {
        const before = await table.save();
        const [row] = table.sheet.getRoot().rows;
        table.clipboard.cut(row);
        table.clipboard.copy(row);
        expect(table.clipboard.pasteAfter(row)).toBeUndefined();
        expect(await table.save()).toBe(before);
      } finally {
        table.modeler.destroy();
      }
    },
  );

  it('still copies and pastes a rule without vendor content', async () => {
    const table = await openTable(fixtures.quality(), 'quality');
    try {
      table.modeling.addRow({ type: 'dmn:DecisionRule' });
      const plain = table.sheet.getRoot().rows[1];
      table.clipboard.copy(plain);
      expect(table.clipboard.pasteAfter(plain)).toBe(true);
      expect(table.sheet.getRoot().rows).toHaveLength(3);
    } finally {
      table.modeler.destroy();
    }
  });

  it('edits a literal expression', async () => {
    const xml = fixtures['constrained-type']();
    const { modeler, save } = await open(xml);
    try {
      const view = modeler
        .getViews()
        .find((v: { type: string }) => v.type === 'literalExpression');
      await modeler.open(view);
      const viewer = modeler.getActiveViewer();
      viewer.get('modeling').editLiteralExpressionText('75');
      const after = await save();
      expect(after).toContain('<text>75</text>');
      expect(hidden(after)).toEqual(hidden(xml));
    } finally {
      modeler.destroy();
    }
  });
});

describe('content dmn-js cannot keep', () => {
  it('fails the round trip when the export drops a comment', async () => {
    const xml = fixture('shipping').replace(
      '<output id="fee"',
      '<!-- fee in USD --><output id="fee"',
    );
    const { modeler, save } = await open(xml);
    try {
      expect(dmnRoundTrips(xml, await save())).toBe(false);
    } finally {
      modeler.destroy();
    }
  });

  it('warns on a DMN 1.4 boxed expression', async () => {
    const xml = fixture('shipping').replace(
      '<decision id="shipping" name="Shipping fees">',
      `<decision id="pick" name="Pick"><conditional id="c"><if><literalExpression><text>true</text></literalExpression></if>
        <then><literalExpression><text>1</text></literalExpression></then>
        <else><literalExpression><text>2</text></literalExpression></else></conditional></decision>
      <decision id="shipping" name="Shipping fees">`,
    );
    const modeler = new DmnModeler({ moddleExtensions: dmnFormat(xml) });
    try {
      const { warnings } = await modeler.importXML(xml, { open: false });
      expect(warnings.length).toBeGreaterThan(0);
      const { xml: exported } = await modeler.saveXML({ format: true });
      expect(dmnRoundTrips(xml, exported)).toBe(false);
    } finally {
      modeler.destroy();
    }
  });

  it('fails the round trip when the export drops a comment outside the root', async () => {
    const xml = fixture('shipping').replace(
      '<definitions',
      '<!-- reviewed by finance -->\n<definitions',
    );
    const { modeler, save } = await open(xml);
    try {
      expect(dmnRoundTrips(xml, await save())).toBe(false);
    } finally {
      modeler.destroy();
    }
  });

  it('fails the round trip when the export loses a type constraint', () => {
    const xml = fixture('constrained-type');
    const lost = xml.replace(/<typeConstraint.*<\/typeConstraint>/, '');
    expect(dmnRoundTrips(xml, lost)).toBe(false);
  });

  it('accepts the default hit policy and trailing zeroes written differently', () => {
    const xml = fixture('mixed-context')
      .replace('PRIORITY', 'UNIQUE')
      .replace('x="157"', 'x="157.00"');
    const exported = xml
      .replace(' hitPolicy="UNIQUE"', '')
      .replace('157.00', '157');
    expect(dmnRoundTrips(xml, exported)).toBe(true);
    expect(dmnRoundTrips(xml, exported.replace('x="157"', 'x="160"'))).toBe(
      false,
    );
    expect(dmnRoundTrips(xml, xml.replace('UNIQUE', 'FIRST'))).toBe(false);
  });

  it('compares the namespace a prefixed value refers to', () => {
    const xml = fixture('routing').replace(
      'typeRef="boolean"',
      'typeRef="types:Flag" xmlns:types="urn:types"',
    );
    expect(dmnRoundTrips(xml, xml.replace('urn:types', 'urn:other'))).toBe(
      false,
    );
  });
});
