import { Children, createContext, useContext, useId, useLayoutEffect, useMemo, useRef, type ReactNode } from 'react';
import { clsx } from 'clsx';
import { Form, type FormItemProps, type FormProps } from 'antd';
import type { Rule } from 'antd/es/form';
import { useTranslation } from 'react-i18next';
import type { WebUIAdapterProps } from '../../types.ts';
import { useContentActivity } from '../../ContentActivity.tsx';
import { resolveLocalizedText } from '../../useLocalizedText.ts';
import type { LocalizedText } from '../../../catalog/components/localizedText.ts';
import { fieldBinding } from '../../../catalog/components/form.ts';

type Values = Record<string, unknown>;
type Submit = (values: Values) => void;
interface FormScope {
  domId: (key: string) => string;
  submitters: WeakMap<HTMLElement, Submit>;
  legacy: Map<string, (submit: Submit) => void>;
}
const Forms = createContext<FormScope | null>(null);
const InitialValues = createContext<Values | undefined>(undefined);

export function WebUIFormsProvider({ children }: { children: ReactNode }) {
  const prefix = useId();
  const scope = useMemo<FormScope>(
    () => ({ domId: (key) => `${prefix}-form-${key}`, submitters: new WeakMap(), legacy: new Map() }),
    [prefix],
  );
  return <Forms.Provider value={scope}>{children}</Forms.Provider>;
}
export function useWebUIForms() {
  return useContext(Forms);
}

export function WebUIForm(props: WebUIAdapterProps) {
  const FrameForm = useMemo(
    () =>
      function FrameForm(frameProps: WebUIAdapterProps) {
        return <FormBody {...frameProps} />;
      },
    [props.node],
  );
  return <FrameForm {...props} />;
}

function FormBody({ node, context, children, emit, hostStyle }: WebUIAdapterProps) {
  const forms = useWebUIForms();
  const [form] = Form.useForm<Values>();
  const active = useContentActivity();
  // AntD reports only the latest validation in onFinish. Capture its button before native submit.
  const pending = useRef<Submit | undefined>(undefined);
  const props = node.props as FormProps<Values>;
  const unavailable = !context.connected || !active;
  const disabled = unavailable || props.disabled;
  const id = forms?.domId(node.key);
  useLayoutEffect(() => {
    if (!forms) throw new Error('Form requires an instance form scope');
    if (disabled) return;
    forms.legacy.set(node.key, (submit) => {
      pending.current = submit;
      form.submit();
    });
    return () => {
      forms.legacy.delete(node.key);
      pending.current = undefined;
    };
  }, [forms, node, form, disabled]);
  useLayoutEffect(() => {
    if (!context.connected) form.resetFields();
  }, [context.connected, form]);
  return (
    <Form<Values>
      {...props}
      form={form}
      name={id}
      id={id}
      className={clsx(props.className, hostStyle?.className)}
      style={{ ...props.style, ...hostStyle?.style }}
      disabled={disabled}
      onSubmitCapture={(event) => {
        const button = (event.nativeEvent as SubmitEvent).submitter;
        // An implicit submit without a button still runs AntD validation, but has no click action.
        const submit = button ? forms?.submitters.get(button) : undefined;
        if (disabled || (button && !submit)) {
          event.preventDefault();
          event.stopPropagation();
          return;
        }
        pending.current = submit;
      }}
      onFinish={(values) => {
        const submit = pending.current;
        pending.current = undefined;
        submit?.(values);
      }}
      onFinishFailed={({ outOfDate }) => {
        if (!outOfDate) pending.current = undefined;
      }}
      onResetCapture={(event) => {
        if (unavailable) {
          event.preventDefault();
          event.stopPropagation();
        }
      }}
      onReset={() => {
        pending.current = undefined;
      }}
      onValuesChange={
        node.events['ui.values_change']
          ? (changedValues, allValues) => {
              void emit('ui.values_change', { changedValues, allValues });
            }
          : undefined
      }
      data-testid="webui-form"
      data-variant={props.id ?? props.name}
    >
      <InitialValues.Provider value={props.initialValues}>{children}</InitialValues.Provider>
    </Form>
  );
}

export function WebUIFormItem({ node, children, hostStyle, context }: WebUIAdapterProps) {
  const { i18n } = useTranslation();
  const initialValues = useContext(InitialValues);
  const localize = (text: unknown) =>
    resolveLocalizedText(text as LocalizedText | undefined, i18n.resolvedLanguage ?? i18n.language ?? 'zh');
  const { name, label, tooltip, extra, help, rules, initialValue: _initialValue, ...layout } = node.props;
  const props: FormItemProps = {
    ...layout,
    label: localize(label),
    tooltip:
      tooltip && context.styleScope
        ? { title: localize(tooltip), rootClassName: context.styleScope }
        : localize(tooltip),
    extra: localize(extra),
    help: localize(help),
    className: clsx(layout.className as string | undefined, hostStyle?.className),
    style: { ...(layout.style as FormItemProps['style']), ...hostStyle?.style },
  };
  if (typeof name !== 'string')
    return (
      <Form.Item {...props} data-testid="webui-form-item">
        {children}
      </Form.Item>
    );

  const control = node.children[0];
  const { valuePropName } = fieldBinding(control.component)!;
  const fieldRules = (rules as Values[] | undefined)?.map(({ pattern, message, ...rule }) => ({
    ...rule,
    ...(typeof pattern === 'string' ? { pattern: new RegExp(pattern) } : {}),
    ...(message !== undefined ? { message: localize(message) } : {}),
  })) as Rule[] | undefined;
  return (
    <Form.Item
      {...props}
      name={[name]}
      valuePropName={valuePropName}
      initialValue={initialValues && Object.hasOwn(initialValues, name) ? undefined : control.props[valuePropName]}
      rules={fieldRules}
      data-testid="webui-form-item"
      data-variant={name}
    >
      {Children.toArray(children)[0]}
    </Form.Item>
  );
}
