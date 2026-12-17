import { describe, expect, it } from 'vitest';
// @ts-expect-error bpmn-moddle does not publish TypeScript declarations.
import { BpmnModdle } from 'bpmn-moddle';
import {
  checkDecisionResults,
  DecisionResultError,
  spiffModdleExtension,
} from '../../packages/bpmn-js-spiffworkflow-react/src/utils/decisionResults';

const source = (decision: string, result: string) =>
  `<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"
    xmlns:s="http://spiffworkflow.org/bpmn/schema/1.0/core" targetNamespace="urn:exchange">
    <process id="P"><subProcess id="Sub">
      <businessRuleTask id="Choose"><extensionElements>
        <s:calledDecisionId>${decision}</s:calledDecisionId>${result}
      </extensionElements></businessRuleTask>
      <serviceTask id="Call"><extensionElements>
        <s:serviceTaskOperator id="service" resultVariable="other"/>
      </extensionElements></serviceTask>
    </subProcess></process>
  </definitions>`;

describe('Business Rule Task results', () => {
  it.each([
    ['scoring', 'score'],
    ['invoice', 'disposition'],
  ])(
    'preserves the %s destination after an edit and reopen',
    async (decision, field) => {
      const xml = source(
        decision,
        `<s:resultVariable>${field}</s:resultVariable>`,
      );
      const moddle = new BpmnModdle({ spiffworkflow: spiffModdleExtension });
      const { rootElement, elementsById, warnings } = await moddle.fromXML(xml);
      expect(warnings).toEqual([]);
      elementsById.Choose.name = 'Edited decision';
      const saved = await moddle.toXML(rootElement, { format: true });
      checkDecisionResults(xml, saved.xml);
      const reopened = await moddle.fromXML(saved.xml);
      expect(reopened.warnings).toEqual([]);
      expect(reopened.elementsById.Choose.name).toBe('Edited decision');
      expect(
        reopened.elementsById.Choose.extensionElements.values,
      ).toMatchObject([
        { $type: 'spiffworkflow:CalledDecisionId', value: decision },
        { $type: 'spiffworkflow:ResultVariable', value: field },
      ]);
      expect(
        reopened.elementsById.Call.extensionElements.values[0].resultVariable,
      ).toBe('other');
    },
  );

  const blank = '<s:resultVariable/>';
  const score = '<s:resultVariable>score</s:resultVariable>';
  const other = '<s:resultVariable>other</s:resultVariable>';

  it.each([
    ['empty', blank, ['']],
    ['whitespace', '<s:resultVariable>  </s:resultVariable>', ['']],
    [
      'CDATA',
      '<s:resultVariable><![CDATA[score]]></s:resultVariable>',
      ['score'],
    ],
    [
      'CDATA with a local namespace',
      '<s:resultVariable xmlns:s="http://spiffworkflow.org/bpmn/schema/1.0/core"><![CDATA[score]]></s:resultVariable>',
      ['score'],
    ],
    [
      'CDATA with an attribute',
      '<s:resultVariable extra="keep"><![CDATA[score]]></s:resultVariable>',
      ['score'],
    ],
    ['repeated', score + other, ['score', 'other']],
    ['identical', score + score, ['score', 'score']],
  ] as const)(
    'preserves result fields after a label edit (%s)',
    async (_, fields, expected) => {
      const xml = source('scoring', fields);
      const moddle = new BpmnModdle({ spiffworkflow: spiffModdleExtension });
      const { rootElement, elementsById } = await moddle.fromXML(xml);
      elementsById.Choose.name = 'New label';
      const saved = await moddle.toXML(rootElement, { format: true });
      checkDecisionResults(xml, saved.xml);
      const reopened = await moddle.fromXML(saved.xml);
      const task = reopened.elementsById.Choose;
      expect(task.name).toBe('New label');
      expect(
        task.extensionElements.values
          .slice(1)
          .map((field: { value?: string }) => field.value ?? ''),
      ).toEqual(expected);
    },
  );

  it.each([
    [score + other, score],
    [score + other, other + score],
    [score + other, score + score],
    [score + score, score],
    ['<s:resultVariable><s:extra/></s:resultVariable>', blank],
    ['<s:resultVariable>sc<!-- split -->ore</s:resultVariable>', score],
    ['<s:resultVariable extra="keep">score</s:resultVariable>', score],
    [score, '<s:resultVariable extra="new">score</s:resultVariable>'],
    [
      '<s:resultVariable extra="keep"><![CDATA[score]]></s:resultVariable>',
      '<s:resultVariable extra="changed">score</s:resultVariable>',
    ],
  ])('blocks a change from %s to %s', (before, after) => {
    expect(() =>
      checkDecisionResults(source('scoring', before), source('scoring', after)),
    ).toThrow(DecisionResultError);
  });

  it('blocks a misspelled field that the save would correct', () => {
    // Leave out the service task, whose attribute also names resultVariable.
    const only = (field: string) =>
      source('scoring', field).replace(
        /<serviceTask[\s\S]*<\/serviceTask>/,
        '',
      );
    expect(() =>
      checkDecisionResults(
        only('<s:ResultVariable>score</s:ResultVariable>'),
        only(score),
      ),
    ).toThrow(DecisionResultError);
  });

  it('allows the changes the Result Variable field makes', () => {
    for (const [before, after] of [
      [score, ''],
      [score, other],
      [blank, score],
      [blank, ''],
      ['<s:resultVariable><![CDATA[score]]></s:resultVariable>', other],
    ]) {
      expect(() =>
        checkDecisionResults(
          source('scoring', before),
          source('scoring', after),
        ),
      ).not.toThrow();
    }
  });

  it('blocks duplication of a field on a retained task', () => {
    const xml = source('scoring', score);
    expect(() =>
      checkDecisionResults(xml, source('scoring', score + score)),
    ).toThrow(/Choose.*resultVariable/);
    expect(() => checkDecisionResults(xml, '<definitions/>')).not.toThrow();
  });
});
