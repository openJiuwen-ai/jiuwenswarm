/**
 * Schema 组件：Button。
 * 只服务插件渲染层：直接透传 antd Button 属性与事件，接收宿主注入的外观，
 * 不考虑作为通用 UI 组件复用。
 */

import type { ButtonSemanticType } from 'antd/es/button/Button';
import { clsx } from 'clsx';
import { useRef, useLayoutEffect } from 'react';
import { useContentActivity } from '../../ContentActivity.tsx';
import { Button as AntButton, type ButtonProps } from 'antd';
import type { WebUIAdapterProps } from '../../types.ts';
import { buttonIcon } from './buttonIcon.tsx';
import { useWebUIForms } from '../webuiForm/WebUIForm.tsx';
import type { LocalizedText } from '../../../catalog/components/localizedText.ts';
import { useLocalizedText } from '../../useLocalizedText.ts';

const SIZE_MAP: Readonly<Record<string, ButtonProps['size']>> = {
  sm: 'small',
  md: 'medium',
  lg: 'large',
  small: 'small',
  medium: 'medium',
  large: 'large',
};

const TYPE_VARIANT: Readonly<Record<NonNullable<ButtonProps['type']>, NonNullable<ButtonProps['variant']>>> = {
  primary: 'solid', default: 'outlined', dashed: 'dashed', link: 'link', text: 'text',
};

export function WebUIButton({ node, context, emit, hostStyle }: WebUIAdapterProps) {
  const p = node.props as Pick<
    ButtonProps,
    | 'htmlType'
    | 'type'
    | 'color'
    | 'variant'
    | 'shape'
    | 'size'
    | 'danger'
    | 'ghost'
    | 'disabled'
    | 'block'
    | 'loading'
    | 'href'
    | 'target'
    | 'iconPlacement'
    | 'className'
    | 'style'
  > &
    ButtonSemanticType & {
      value?: LocalizedText;
      form?: string;
      icon?: string;
      'aria-label'?: LocalizedText;
    };
  const forms = useWebUIForms();
  const label = useLocalizedText(p.value) ?? '';
  // antd Button 没有 ariaLabel 属性；纯图标按钮的可访问名来自 HTML aria-label。
  const ariaLabel = useLocalizedText(p['aria-label'])?.trim() || undefined;
  const size = p.size && SIZE_MAP[p.size];
  const active = useContentActivity();
  const formAction = node.formKey !== undefined && p.htmlType !== 'button';
  const disabled = !context.connected || (formAction && !active) ? true : p.disabled;
  const ref = useRef<HTMLButtonElement | HTMLAnchorElement>(null);
  const formId = node.formKey ? forms?.domId(node.formKey) : undefined;
  const submit = async (data: Record<string, unknown>) => {
    if (!node.events['ui.click']) return;
    const result = await emit('ui.click', data);
    if (result.status === 'sent' && result.receipt?.accepted === true && typeof node.props.openPanel === 'string') {
      context.openPanel?.(node.props.openPanel);
    }
  };
  useLayoutEffect(() => {
    const button = ref.current;
    if (!forms || !button || disabled || p.loading || p.htmlType !== 'submit') return;
    forms.submitters.set(button, submit);
    return () => {
      forms.submitters.delete(button);
    };
  });
  const onClick =
    node.events['ui.click'] && !p.loading && p.htmlType !== 'submit'
      ? () => {
          if (node.formKey && p.htmlType === undefined) {
            forms?.legacy.get(node.formKey)?.(submit);
          } else {
            void submit({});
          }
        }
      : undefined;
  const classes = hostStyle?.unstyled ? p.classNames : undefined;
  const styles = hostStyle?.unstyled ? p.styles : undefined;
  const className = clsx(p.className, hostStyle?.className, context.selected && hostStyle?.activeClassName);
  const style = { ...p.style, ...hostStyle?.style };
  // A plugin-supplied icon is part of the component contract. The host artwork is
  // only a fallback for legacy menu entries that do not declare one.
  const artwork = buttonIcon(p.icon) ?? hostStyle?.icon;
  const icon = artwork && (
    <span className={clsx(classes?.icon, hostStyle?.iconClassName)} style={styles?.icon} aria-hidden="true">
      {artwork}
    </span>
  );
  const hideLabel = hostStyle?.hideLabel ?? label.length === 0;
  const accessibleLabel = ariaLabel ?? (hideLabel && label ? label : undefined);
  const content = (
    <>
      {icon}
      {!hideLabel && (
        <span
          className={clsx(classes?.content, hostStyle?.labelClassName)}
          style={styles?.content}
          data-testid="webui-button-label"
        >
          {label}
        </span>
      )}
    </>
  );
  if (hostStyle?.unstyled) {
    return (
      <button
        ref={ref as React.Ref<HTMLButtonElement>}
        form={formId}
        type={p.htmlType ?? 'button'}
        className={clsx(className, classes?.root)}
        style={{ ...styles?.root, ...style }}
        disabled={disabled}
        title={accessibleLabel ?? (label || undefined)}
        aria-label={accessibleLabel ?? (label || undefined)}
        aria-pressed={hostStyle.activeClassName ? !!context.selected : undefined}
        onClick={onClick}
        data-testid="webui-button"
      >
        {content}
      </button>
    );
  }
  return (
    <AntButton
      ref={ref}
      form={formId}
      htmlType={p.htmlType}
      type={p.type}
      color={p.color ?? (p.variant && p.variant !== 'solid' ? 'default' : undefined)}
      variant={p.variant ?? (p.color ? TYPE_VARIANT[p.type ?? 'default'] : undefined)}
      shape={p.shape}
      size={size}
      danger={p.danger}
      ghost={p.ghost}
      block={p.block}
      loading={p.loading}
      href={p.href}
      target={p.href ? p.target : undefined}
      iconPlacement={p.iconPlacement}
      disabled={disabled}
      className={className}
      style={style}
      classNames={p.classNames}
      styles={p.styles}
      icon={icon}
      title={accessibleLabel ?? (hostStyle && label ? label : undefined)}
      aria-label={accessibleLabel}
      aria-pressed={hostStyle?.activeClassName ? !!context.selected : undefined}
      onClick={onClick}
      // schema 文本来自插件数据，必须逐字渲染；关闭 antd 对两个中文字的自动空格。
      autoInsertSpace={false}
      data-testid="webui-button"
    >
      {hideLabel ? null : hostStyle?.labelClassName
        ? <span className={hostStyle.labelClassName} data-testid="webui-button-label">{label}</span> : label}
    </AntButton>
  );
}
