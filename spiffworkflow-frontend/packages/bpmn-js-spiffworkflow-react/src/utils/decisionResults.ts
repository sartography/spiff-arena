import spiff from 'bpmn-js-spiffworkflow/app/spiffworkflow/moddle/spiffworkflow.json';

// bpmn-js-spiffworkflow defines ResultVariable from #163 on. Add it for older
// versions, which only have the service task operator attribute.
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

// eslint-disable-next-line sonarjs/no-clear-text-protocols -- XML namespace for BPMN 2.0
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
          // Moddle saves a misspelled field with the correct name.
          child.localName.toLowerCase() === 'resultvariable'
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
  if (before.localName !== after.localName) {
    return false;
  }
  // Compare plain keys as the engine reads them. Flattening nested content
  // (including comments between text nodes) can hide a change to the field.
  const plainText = (field: Element) =>
    Array.from(field.childNodes).every(
      (node) =>
        node.nodeType === Node.TEXT_NODE ||
        node.nodeType === Node.CDATA_SECTION_NODE,
    );
  if (!plainText(before) || !plainText(after)) {
    return before.isEqualNode(after);
  }
  // The writer can turn CDATA into text even on a field with attributes.
  return (
    before.attributes.length === after.attributes.length &&
    Array.from(before.attributes).every(
      ({ namespaceURI, localName, value }) =>
        after.getAttributeNS(namespaceURI, localName) === value,
    ) &&
    before.textContent?.trim() === after.textContent?.trim()
  );
}

// The Result Variable field in the properties panel shows one plain field
// and saves one or none. Changes between such fields are the user's own.
function editableResult(fields: Element[]) {
  return (
    fields.length <= 1 &&
    fields.every(
      (field) =>
        field.localName === 'resultVariable' &&
        field.attributes.length === 0 &&
        Array.from(field.childNodes).every(
          (node) =>
            node.nodeType === Node.TEXT_NODE ||
            node.nodeType === Node.CDATA_SECTION_NODE,
        ),
    )
  );
}

export function checkDecisionResults(source: string, saved: string) {
  if (!/resultvariable/i.test(source)) {
    return;
  }
  // Check the source XML because moddle can discard an extension during import.
  const current = decisionResults(saved);
  for (const [id, fields] of decisionResults(source)) {
    const after = current.get(id);
    if (!fields.length || !after) {
      continue;
    }
    if (editableResult(fields) && editableResult(after)) {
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
