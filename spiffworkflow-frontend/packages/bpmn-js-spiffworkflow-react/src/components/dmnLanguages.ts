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
interface Definitions extends Expression {
  drgElement?: { id: string }[];
}
interface Editor {
  getDefinitions(): Expression;
  getActiveView(): {
    type: string;
    element: { decisionLogic: Expression };
  } | null;
  getActiveViewer(): Viewer;
  on(
    name: string,
    callback: (event: {
      viewer: Viewer;
      error?: Error;
      definitions?: Definitions;
    }) => void,
  ): void;
}
interface Viewer {
  get(name: 'canvas'): { getRootElement(): object };
  get(name: 'modeling'): {
    updateModdleProperties(
      root: object,
      target: Expression,
      props: object,
    ): void;
    editExpressionLanguage(value?: string): void;
  };
  get(name: 'commandStack'): {
    execute(command: string, context: object): void;
  };
  get(name: 'eventBus'): { on(name: string, callback: () => void): void };
}
interface MenuContext {
  contextMenuType: string;
  input: { inputExpression?: Expression };
  id: string;
}
type Choice = [string, string];

const BFEEL = 'https://www.omg.org/spec/DMN/20240513/B-FEEL/';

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
      const label =
        languageName(parent.getDefinitions()?.expressionLanguage) ?? 'Python';
      return { label, value: label === 'B-FEEL' ? BFEEL : label.toLowerCase() };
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
      const base = languages.getDefault().label;
      const local = languageName(expression.expressionLanguage);
      const choices: Choice[] = [['', 'Model default (' + base + ')']];
      if (base === 'FEEL' || base === 'B-FEEL') {
        choices.push(['FEEL', 'FEEL'], ['B-FEEL', 'B-FEEL']);
      }
      const supported = choices.length;
      if (local && !choices.some(([key]) => key === local)) {
        choices.push([local, local]);
      }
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
            const value = (event.target as HTMLSelectElement).value;
            modeling.editExpressionLanguage(
              expression,
              value === 'B-FEEL' ? BFEEL : value || undefined,
            );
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

// Use the active view's command stack so undo, saving and source
// protection work the same way as for an ordinary expression edit.
export function languageBar(editor: Editor) {
  const bar = document.createElement('div');
  bar.className = 'dmn-language-bar';
  const field = (text: string) => {
    const label = document.createElement('label');
    const select = document.createElement('select');
    select.setAttribute('aria-label', text);
    label.append(text, select);
    bar.append(label);
    return select;
  };
  const model = field('Model language');
  const literal = field('Expression language');
  const hint = document.createElement('span');
  hint.setAttribute('role', 'status');
  bar.append(hint);

  function fill(select: HTMLSelectElement, options: Choice[], value: string) {
    const supported = options.some(([key]) => key === value);
    select.replaceChildren(
      ...options.map(([key, label]) => new Option(label, key)),
    );
    if (!supported) {
      const current = new Option(value, value);
      current.disabled = true;
      select.add(current);
    }
    select.value = value;
    select.disabled = select.length === 1;
  }

  const dialects: Choice[] = [
    ['FEEL', 'FEEL'],
    ['B-FEEL', 'B-FEEL'],
  ];
  // The model language when the file was opened. Saving re-imports the same
  // file, so keep it until another file is opened.
  let initial: string;
  let opened: string | undefined;
  function sync() {
    const active = editor.getActiveView();
    const definitions = editor.getDefinitions();
    if (!active || !definitions || active.type === 'boxedExpression') {
      bar.hidden = true;
      return;
    }
    bar.hidden = false;
    const declared = languageName(definitions.expressionLanguage);
    const base = declared ?? 'Python';
    const options: Choice[] = [...dialects, ['Python', 'Python']];
    if (declared == null) options.unshift(['', 'Python (legacy)']);
    fill(model, options, declared ?? '');
    literal.parentElement!.hidden = active.type !== 'literalExpression';
    if (!literal.parentElement!.hidden) {
      const local = languageName(
        active.element.decisionLogic.expressionLanguage,
      );
      const choices: Choice[] = [['', 'Model default (' + base + ')']];
      if (base === 'FEEL' || base === 'B-FEEL') choices.push(...dialects);
      fill(literal, choices, local ?? '');
    }
    hint.textContent =
      base === 'Python'
        ? 'Python applies to the whole model.'
        : initial === 'Python'
          ? 'Rewrite Python expressions in ' + base + ' before running.'
          : '';
  }

  model.onchange = () => {
    const viewer = editor.getActiveViewer();
    const definitions = editor.getDefinitions();
    const props = {
      expressionLanguage: model.value === 'B-FEEL' ? BFEEL : model.value,
    };
    if (editor.getActiveView()?.type === 'drd') {
      viewer
        .get('modeling')
        .updateModdleProperties(
          viewer.get('canvas').getRootElement(),
          definitions,
          props,
        );
    } else {
      viewer.get('commandStack').execute('element.updateProperties', {
        element: definitions,
        properties: props,
      });
    }
  };
  literal.onchange = () => {
    editor
      .getActiveViewer()
      .get('modeling')
      .editExpressionLanguage(
        literal.value === 'B-FEEL' ? BFEEL : literal.value || undefined,
      );
  };
  bar.hidden = true;
  editor.on('import.parse.complete', ({ definitions }) => {
    const decisions = definitions?.drgElement?.map(({ id }) => id).join(' ');
    if (decisions !== opened) {
      opened = decisions;
      initial = languageName(definitions?.expressionLanguage) ?? 'Python';
    }
  });
  editor.on('import.done', ({ error }) => {
    if (error) {
      bar.hidden = true;
      return;
    }
    sync();
  });
  editor.on('views.changed', sync);
  editor.on('viewer.created', ({ viewer }) =>
    viewer.get('eventBus').on('commandStack.changed', sync),
  );
  return bar;
}
