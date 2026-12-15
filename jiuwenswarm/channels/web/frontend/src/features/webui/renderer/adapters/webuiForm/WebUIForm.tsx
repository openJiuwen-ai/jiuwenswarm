import { Children, createContext, useContext, useId, useLayoutEffect, useMemo, useSyncExternalStore, type ReactNode } from 'react';
import { Form, type FormInstance } from 'antd';
import type { Rule } from 'antd/es/form';
import type { WebUIAdapterProps } from '../../types.ts';
import { useContentActivity } from '../../ContentActivity.tsx';

type RegisteredForm = {
  form: FormInstance;
  canSubmit: boolean;
  htmlId?: string;
};

function createFormRegistry() {
  const forms = new Map<string, RegisteredForm>();
  const listeners = new Set<() => void>();
  const notify = () => listeners.forEach((listener) => listener());

  return {
    get: (name: string) => forms.get(name),
    set(name: string, registered: RegisteredForm) {
      const previous = forms.get(name);
      if (previous?.form === registered.form && previous.canSubmit === registered.canSubmit
        && previous.htmlId === registered.htmlId) return;
      forms.set(name, registered);
      notify();
    },
    remove(name: string, form: FormInstance) {
      if (forms.get(name)?.form !== form) return;
      forms.delete(name);
      notify();
    },
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
  };
}

const Forms = createContext<ReturnType<typeof createFormRegistry> | null>(null);
const emptySubscription = () => () => {};
const getUnregisteredForm = () => undefined;

export function WebUIFormsProvider({ children }: { children: ReactNode }) {
  const forms = useMemo(createFormRegistry, []);
  return <Forms.Provider value={forms}>{children}</Forms.Provider>;
}

export function useWebUIForm(name: string | undefined) {
  const forms = useContext(Forms);
  const getForm = () => name === undefined ? undefined : forms?.get(name);
  const registered = useSyncExternalStore(
    name === undefined ? emptySubscription : forms?.subscribe ?? emptySubscription,
    getForm,
    getUnregisteredForm,
  );
  return { registered, getForm };
}

export function WebUIForm(props: WebUIAdapterProps) {
  return <NamedForm key={JSON.stringify([props.context.renderFrameId, props.node.props.name])} {...props} />;
}

function NamedForm({ node, context, children, appearance, emit }: WebUIAdapterProps) {
  const forms = useContext(Forms);
  const [form] = Form.useForm();
  const active = useContentActivity();
  const name = node.props.name as string;
  const generatedId = useId();
  const htmlId = node.props.submitOnEnter === true ? 'webui-form-' + generatedId : undefined;
  const disabled = !context.connected || !active || node.props.disabled === true;

  useLayoutEffect(() => {
    if (!forms) throw new Error('Form requires an instance form scope');
    return () => forms.remove(name, form);
  }, [forms, name, form]);
  useLayoutEffect(() => {
    if (!context.connected) form.resetFields();
  }, [context.connected, form]);
  useLayoutEffect(() => {
    forms?.set(name, { form, canSubmit: !disabled, htmlId });
  }, [forms, name, form, disabled, htmlId]);

  return <Form className={appearance?.className} form={form} name={`${context.instanceKey}:${name}`} id={htmlId} component={htmlId ? 'form' : 'div'}
    layout={(node.props.layout as 'vertical' | 'horizontal' | 'inline') ?? 'vertical'}
    aria-label={node.props.ariaLabel as string | undefined}
    requiredMark={node.props.requiredMark as boolean | undefined}
    disabled={disabled}
    onValuesChange={node.events['ui.change'] ? (_changed, values) => { void emit('ui.change', { values }); } : undefined}
    validateTrigger="onBlur"
    data-testid="webui-form" data-variant={name}>
    {children}
  </Form>;
}

export function WebUIFormItem({ node, children, appearance }: WebUIAdapterProps) {
  const declarations = (node.props.rules ?? []) as FormRule[];
  const rules = declarations.map(({ pattern, ...item }): Rule => ({
    ...item, type: 'string', pattern: pattern ? new RegExp(pattern) : undefined,
  }));
  const input = node.children[0];
  const field = node.props.name as string;
  return <Form.Item className={appearance?.className} name={[field]} label={node.props.label as string | undefined}
    rules={rules}
    initialValue={input.props.value ?? input.props.defaultValue ?? ''}
    data-testid="webui-form-item" data-variant={node.props.name as string}>
    {Children.toArray(children)[0]}
  </Form.Item>;
}

interface FormRule {
  required?: boolean;
  min?: number;
  max?: number;
  pattern?: string;
  message?: string;
}
