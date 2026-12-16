import { describe, expect, it } from 'vitest';
// @ts-expect-error bpmn-moddle does not publish TypeScript declarations.
import { BpmnModdle } from 'bpmn-moddle';
import {
  checkDecisionResults,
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

  it('blocks loss, replacement or duplication of a field on a retained task', () => {
    const field = '<s:resultVariable>score</s:resultVariable>';
    const xml = source('scoring', field);
    for (const change of ['', field.replace('score', 'other'), field + field]) {
      expect(() =>
        checkDecisionResults(xml, source('scoring', change)),
      ).toThrow(/Choose.*resultVariable/);
    }
    expect(() => checkDecisionResults(xml, '<definitions/>')).not.toThrow();
  });
});
