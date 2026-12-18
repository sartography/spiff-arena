import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DecisionResultError } from '../../packages/bpmn-js-spiffworkflow-react/src';
import ReactDiagramEditor from './ReactDiagramEditor';

const can = vi.fn((_action: string) => true);
vi.mock('../hooks/PermissionService', () => ({
  usePermissionFetcher: () => ({ ability: { can } }),
}));

const getXML = vi.fn<() => Promise<string>>();
const getRecoveryXML = vi.fn<() => Promise<string>>();
const editorProps = vi.hoisted(() => ({ current: null as any }));
vi.mock(
  '../../packages/bpmn-js-spiffworkflow-react/src/components/BpmnEditor',
  async () => {
    const { forwardRef, useImperativeHandle } = await import('react');
    return {
      default: forwardRef(function BpmnEditor(props: any, ref) {
        useImperativeHandle(ref, () => ({ getXML, getRecoveryXML }));
        editorProps.current = props;
        return null;
      }),
    };
  },
);

const saveDiagram = vi.fn();
const props = {
  modifiedProcessModelId: 'model',
  fileName: 'a.bpmn',
  diagramType: 'bpmn',
  saveDiagram,
};
const save = () =>
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));

describe('diagram serialization errors', () => {
  beforeEach(() => {
    getXML.mockReset();
    getRecoveryXML.mockReset();
    saveDiagram.mockReset();
    can.mockReturnValue(true);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it.each([
    { fileName: 'b.bpmn' },
    { modifiedProcessModelId: 'other' },
    { diagramType: 'dmn' },
  ])('clears a save error when switching to %o', async (change) => {
    getXML.mockRejectedValueOnce(new Error('Cannot save A'));
    const { rerender } = render(<ReactDiagramEditor {...props} />, {
      wrapper: MemoryRouter,
    });
    save();
    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot save A');
    expect(
      screen.queryByText('Download recovery copy'),
    ).not.toBeInTheDocument();
    expect(saveDiagram).not.toHaveBeenCalled();

    rerender(<ReactDiagramEditor {...props} {...change} />);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('ignores a late save error after reopening the same file', async () => {
    const pending = Promise.withResolvers<string>();
    getXML.mockReturnValueOnce(pending.promise);
    const { rerender } = render(<ReactDiagramEditor {...props} />, {
      wrapper: MemoryRouter,
    });
    save();
    expect(getXML).toHaveBeenCalledOnce();
    rerender(<ReactDiagramEditor {...props} fileName="b.bpmn" />);
    rerender(<ReactDiagramEditor {...props} />);

    await act(async () => pending.reject(new Error('Cannot save A')));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(saveDiagram).not.toHaveBeenCalled();
  });

  it('offers a separate copy of current edits without saving or clearing the error', async () => {
    const createObjectURL = vi.fn((_file: Blob) => 'blob:test');
    const revokeObjectURL = vi.fn();
    vi.stubGlobal(
      'URL',
      class extends URL {
        static readonly createObjectURL = createObjectURL;
        static readonly revokeObjectURL = revokeObjectURL;
      },
    );
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => {});
    getXML.mockRejectedValueOnce(
      new DecisionResultError('Changed resultVariable'),
    );
    render(<ReactDiagramEditor {...props} />, { wrapper: MemoryRouter });
    save();
    const recovery = await screen.findByRole('button', {
      name: 'Download recovery copy',
    });
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Result fields may be missing or changed',
    );
    expect(getRecoveryXML).not.toHaveBeenCalled();
    expect(click).not.toHaveBeenCalled();

    getRecoveryXML.mockResolvedValueOnce('<latest-edit/>');
    fireEvent.click(recovery);
    await waitFor(() => expect(click).toHaveBeenCalledOnce());
    expect(click.mock.contexts[0]).toHaveProperty('download', 'a.recovery.xml');
    const file = createObjectURL.mock.calls[0][0];
    const reader = new FileReader();
    reader.readAsText(file);
    await waitFor(() => expect(reader.result).toBe('<latest-edit/>'));
    expect(saveDiagram).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Changed resultVariable',
    );
    await waitFor(() =>
      expect(revokeObjectURL).toHaveBeenCalledWith('blob:test'),
    );
  });

  it('requires download permission for a recovery copy', async () => {
    can.mockImplementation((action) => action !== 'GET');
    getXML.mockRejectedValueOnce(
      new DecisionResultError('Changed resultVariable'),
    );
    render(<ReactDiagramEditor {...props} />, { wrapper: MemoryRouter });
    save();
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Changed resultVariable',
    );
    expect(
      screen.queryByText('Download recovery copy'),
    ).not.toBeInTheDocument();
    expect(saveDiagram).not.toHaveBeenCalled();
  });

  it('discards a pending recovery download when the file changes', async () => {
    const pending = Promise.withResolvers<string>();
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => {});
    getRecoveryXML.mockReturnValueOnce(pending.promise);
    getXML.mockRejectedValueOnce(
      new DecisionResultError('Changed resultVariable'),
    );
    const { rerender } = render(<ReactDiagramEditor {...props} />, {
      wrapper: MemoryRouter,
    });
    save();
    fireEvent.click(
      await screen.findByRole('button', { name: 'Download recovery copy' }),
    );
    expect(getRecoveryXML).toHaveBeenCalledOnce();
    rerender(<ReactDiagramEditor {...props} fileName="b.bpmn" />);
    await act(async () => pending.resolve('<old-file/>'));
    expect(click).not.toHaveBeenCalled();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('keeps the current file’s error until the user retries', async () => {
    const pending = Promise.withResolvers<string>();
    getXML.mockReturnValueOnce(pending.promise);
    const { rerender } = render(<ReactDiagramEditor {...props} />, {
      wrapper: MemoryRouter,
    });
    save();
    rerender(<ReactDiagramEditor {...props} fileName="b.bpmn" />);
    getXML.mockRejectedValueOnce(new Error('Cannot save B'));
    save();
    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot save B');
    await act(async () => pending.reject(new Error('Cannot save A')));
    expect(screen.getByRole('alert')).toHaveTextContent('Cannot save B');

    getXML.mockResolvedValueOnce('<xml/>');
    save();
    await waitFor(() => expect(saveDiagram).toHaveBeenCalledWith('<xml/>'));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});

describe('read-only DMN files', () => {
  const dmnProps = {
    ...props,
    fileName: 'a.dmn',
    diagramType: 'dmn',
    diagramXML: '<definitions/>',
    navigationStack: [{ modifiedProcessModelId: 'model', fileName: 'a.dmn' }],
    onNavigate: vi.fn(),
  };

  beforeEach(() => {
    getXML.mockReset();
    saveDiagram.mockReset();
    can.mockReturnValue(true);
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('shows the source, disables Save and downloads the source', async () => {
    const createObjectURL = vi.fn((_file: Blob) => 'blob:test');
    vi.stubGlobal(
      'URL',
      class extends URL {
        static readonly createObjectURL = createObjectURL;
        static readonly revokeObjectURL = vi.fn();
      },
    );
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => {});
    const { rerender } = render(<ReactDiagramEditor {...dmnProps} />, {
      wrapper: MemoryRouter,
    });
    act(() => editorProps.current.onDmnReadOnly('<original/>'));

    expect(screen.getByRole('textbox', { name: 'DMN source' })).toHaveValue(
      '<original/>',
    );
    expect(screen.getByRole('alert')).toHaveTextContent('read-only');
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();

    fireEvent.click(screen.getByTestId('diagram-file-chip'));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Download' }));
    await waitFor(() => expect(click).toHaveBeenCalledOnce());
    const reader = new FileReader();
    reader.readAsText(createObjectURL.mock.calls[0][0]);
    await waitFor(() => expect(reader.result).toBe('<original/>'));
    expect(getXML).not.toHaveBeenCalled();

    rerender(<ReactDiagramEditor {...dmnProps} fileName="b.dmn" />);
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled();
  });
});
