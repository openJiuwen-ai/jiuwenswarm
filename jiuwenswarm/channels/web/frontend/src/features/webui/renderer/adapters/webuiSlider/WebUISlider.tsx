import type { SliderSemanticType } from 'antd/es/slider';
import { clsx } from 'clsx';
import { useEffect, useState } from 'react';
import { Slider, theme, type SliderSingleProps } from 'antd';
import { fieldAttributes, type WebUIAdapterProps } from '../../types.ts';

export function WebUISlider({ node, context, emit, hostStyle, fieldControl }: WebUIAdapterProps) {
  const p = node.props as Pick<
    SliderSingleProps,
    | 'min'
    | 'max'
    | 'step'
    | 'value'
    | 'defaultValue'
    | 'marks'
    | 'dots'
    | 'included'
    | 'reverse'
    | 'orientation'
    | 'className'
    | 'style'
  > &
    SliderSemanticType & { disabled?: boolean; ariaLabel?: string };
  const [value, setValue] = useState(p.value ?? p.defaultValue ?? 0);
  useEffect(() => {
    if (p.value !== undefined) setValue(p.value);
  }, [node, p.value]);
  useEffect(() => {
    if (p.value === undefined) setValue(p.defaultValue ?? 0);
  }, [p.value, p.defaultValue]);
  const { token } = theme.useToken();
  const disabled = context.connected ? p.disabled : true;
  return (
    <Slider
      {...fieldAttributes(fieldControl)}
      data-testid="webui-slider"
      ariaLabelForHandle={p.ariaLabel}
      range={false}
      className={clsx(p.className, hostStyle?.className)}
      style={{ ...p.style, ...hostStyle?.style }}
      classNames={p.classNames}
      styles={
        p.orientation === 'vertical'
          ? { ...p.styles, root: { minHeight: token.controlHeightLG * 4, ...p.styles?.root } }
          : p.styles
      }
      tooltip={context.styleScope ? { rootClassName: context.styleScope } : undefined}
      min={p.min}
      max={p.max}
      step={p.step}
      value={fieldControl?.onChange ? (fieldControl.value as number) : value}
      marks={p.marks}
      dots={p.dots}
      included={p.included}
      reverse={p.reverse}
      orientation={p.orientation}
      disabled={disabled}
      onChange={(next) => {
        if (disabled) return;
        if (fieldControl?.onChange) fieldControl.onChange(next);
        else setValue(next);
        if (node.events['ui.change']) void emit('ui.change', { value: next });
      }}
    />
  );
}
