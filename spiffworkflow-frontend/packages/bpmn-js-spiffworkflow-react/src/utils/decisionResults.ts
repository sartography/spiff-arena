import spiff from 'bpmn-js-spiffworkflow/app/spiffworkflow/moddle/spiffworkflow.json';

// The published descriptor only has the service task operator attribute.
// Business Rule Tasks use a separate element with a text body.
export const spiffModdleExtension = spiff.types.some(
  (type) => type.name === 'ResultVariable',
)
  ? spiff
  : {
      ...spiff,
      types: [
        ...spiff.types,
        {
          name: 'ResultVariable',
          superClass: ['Element'],
          properties: [{ name: 'value', isBody: true, type: 'String' }],
        },
      ],
    };

const bpmn = 'http://www.omg.org/spec/BPMN/20100524/MODEL';

export class DecisionResultError extends Error {}

function decisionResults(xml: string) {
  const doc = new DOMParser().parseFromString(xml, 'application/xml');
  if (doc.querySelector('parsererror')) {
    throw new DecisionResultError(
      'Cannot check decision results. Check the XML source.',
    );
  }
  const fields = new Map<string, Element[]>();
  for (const task of Array.from(
    doc.getElementsByTagNameNS(bpmn, 'businessRuleTask'),
  )) {
    const results: Element[] = [];
    for (const extension of Array.from(task.children)) {
      if (
        extension.namespaceURI !== bpmn ||
        extension.localName !== 'extensionElements'
      ) {
        continue;
      }
      for (const child of Array.from(extension.children)) {
        if (
          child.namespaceURI === spiff.uri &&
          child.localName === 'resultVariable'
        ) {
          results.push(child);
        }
      }
    }
    fields.set(task.id, results);
  }
  return fields;
}

function sameResultField(before: Element, after: Element) {
  // Compare plain keys as the engine reads them. Flattening nested content
  // (including comments between text nodes) can hide a change to the field.
  const plainText = (field: Element) =>
    !field.hasAttributes() &&
    Array.from(field.childNodes).every(
      (node) =>
        node.nodeType === Node.TEXT_NODE ||
        node.nodeType === Node.CDATA_SECTION_NODE,
    );
  return plainText(before) && plainText(after)
    ? before.textContent?.trim() === after.textContent?.trim()
    : before.isEqualNode(after);
}

export function checkDecisionResults(source: string, saved: string) {
  if (!source.includes('resultVariable')) {
    return;
  }
  // Check the source XML because moddle can discard an extension during import.
  const current = decisionResults(saved);
  for (const [id, fields] of decisionResults(source)) {
    const after = current.get(id);
    if (!fields.length || !after) {
      continue;
    }
    // The compiler validates FEEL. Here even blank or repeated fields must
    // survive an unrelated edit in their original order.
    if (
      fields.length !== after.length ||
      fields.some((field, index) => !sameResultField(field, after[index]))
    ) {
      throw new DecisionResultError(
        `Cannot save Business Rule Task ${id} without changing resultVariable. Check the BPMN source.`,
      );
    }
  }
}
