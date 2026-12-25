import type { WebUICatalog } from '../catalog/types.ts';
import { fieldBinding } from '../catalog/components/form.ts';
import { submitsForm } from '../catalog/components/basic.ts';
import { findNormalizedNode, type WebUINormalizedNode as Node } from '../contracts/normalized.ts';
import type { WebUILimits } from './limits.ts';
import { checkPropValue } from './checkPropValue.ts';
import { isRecord } from './utils.ts';

function children(node: Node) {
  return [...node.children, ...Object.values(node.contentGroups ?? {}).flat()];
}

function fieldValueError(control: Node, value: unknown, catalog: WebUICatalog, limits: WebUILimits) {
  const binding = fieldBinding(control.component);
  const rule = catalog.getComponent(control.component);
  if (!binding || !rule) return 'unsupported form field';
  const prop = binding.valuePropName;
  return (
    checkPropValue(rule.props[prop], value, limits) ?? rule.validate?.({ ...control.props, [prop]: value }) ?? null
  );
}

// Start with the same empty values displayed by the control, including untouched fields.
function initialFieldValue(control: Node, item: Node, form: Node) {
  const { valuePropName, defaultValueProp } = fieldBinding(control.component)!;
  const { props } = control;
  const values = form.props.initialValues;
  const name = item.props.name as string;
  if (isRecord(values) && Object.hasOwn(values, name)) return values[name];
  if (item.props.initialValue !== undefined) return item.props.initialValue;
  if (props[valuePropName] !== undefined) return props[valuePropName];
  if (props[defaultValueProp] !== undefined) return props[defaultValueProp];
  if (valuePropName === 'checked') return false;
  if (control.component === 'Select') return props.mode ? [] : null;
  if (control.component === 'TreeSelect') return props.multiple ? [] : null;
  return '';
}

function validateValues(
  fields: Map<string, Node>,
  values: unknown,
  catalog: WebUICatalog,
  limits: WebUILimits,
  source: 'initial' | 'submit' | Record<string, unknown>,
) {
  if (!isRecord(values)) return 'expected form values';
  for (const [name, value] of Object.entries(values)) {
    const control = fields.get(name);
    if (!control) return 'unknown form field';
    const error = fieldValueError(control, value, catalog, limits);
    if (error) return error;
    const edited = typeof source === 'object' && Object.hasOwn(source, name);
    const selection = control.component === 'Select' || control.component === 'TreeSelect';
    if (selection && source !== 'initial' && (value !== null || edited)) {
      const selectionError = catalog
        .getComponent(control.component)
        ?.validateEvent?.('ui.change', { value }, control.props);
      if (selectionError) return selectionError;
    }
  }
  return null;
}

function associate(button: Node, form: Node) {
  button.formKey = form.key;
  if (submitsForm(button.props) && form.props.disabled) button.props = { ...button.props, disabled: true };
}

/** Resolve forward references on the new normalized tree, before it is frozen. */
export function resolveFormStructure(root: Node, catalog: WebUICatalog, limits: WebUILimits): string | null {
  const forms = new Map<string, Node>();
  const references: Node[] = [];
  function walk(node: Node, form?: Node, fields?: Map<string, Node>, trigger = false): string | null {
    if (
      trigger &&
      (!['Box', 'Text', 'Avatar', 'Image', 'Tag'].includes(node.component) ||
        Object.keys(node.events).length > 0 ||
        (node.component === 'Image' && node.props.preview !== false))
    ) {
      return 'Dropdown trigger must contain only display components';
    }
    const { props } = node;
    if (node.component === 'Form') {
      if (form) return 'nested Form';
      form = node;
      fields = new Map();
      const key = props.id ?? props.name;
      if (typeof key === 'string') {
        if (forms.has(key)) return 'duplicate Form';
        forms.set(key, node);
      }
    }
    if (node.component === 'Form.Item' && typeof props.name === 'string') {
      const control = node.children[0];
      const binding = control && fieldBinding(control.component);
      if (!form || !fields || node.children.length !== 1 || !binding || control.props.preference !== undefined) {
        return 'named Form.Item requires one bindable control inside a Form';
      }
      if (fields.has(props.name)) return 'duplicate field name';
      if (fields.size >= limits.maxListItems) return 'too many fields for a form event';
      fields.set(props.name, control);
      if (props.initialValue !== undefined) {
        const error = fieldValueError(control, props.initialValue, catalog, limits);
        if (error) return error;
      }
      // Control event validation and the renderer must agree on retained initial options.
      control.props = { ...control.props, [binding.valuePropName]: initialFieldValue(control, node, form) };
    }
    if (node.component === 'Button') {
      if (typeof props.form === 'string') references.push(node);
      else if (props.htmlType === 'submit' || props.htmlType === 'reset') {
        if (!form) return 'missing Form';
        associate(node, form);
      }
    }
    if (node.component === 'Dropdown' && (props.icon ? node.children.length !== 0 : node.children.length !== 1)) {
      return 'Dropdown requires exactly one trigger source';
    }
    for (const child of children(node)) {
      const error = walk(child, form, fields, trigger || node.component === 'Dropdown');
      if (error) return error;
    }
    if (node === form && fields && props.initialValues !== undefined)
      return validateValues(fields, props.initialValues, catalog, limits, 'initial');
    return null;
  }
  const error = walk(root);
  if (error) return error;
  for (const button of references) {
    const target = forms.get(button.props.form as string);
    if (!target) return 'unknown Form reference';
    associate(button, target);
  }
  return null;
}

export function validFormEvent(
  root: Node,
  node: Node,
  data: Record<string, unknown>,
  catalog: WebUICatalog,
  limits: WebUILimits,
) {
  const change = node.component === 'Form';
  if (!change && (node.component !== 'Button' || !submitsForm(node.props))) return true;
  const form = change ? node : node.formKey && findNormalizedNode(root, node.formKey);
  if (!form || (!change && form.props.disabled)) return false;
  const fields = new Map<string, Node>();
  function collect(parent: Node) {
    if (parent.component === 'Form.Item' && typeof parent.props.name === 'string')
      fields.set(parent.props.name, parent.children[0]);
    for (const child of children(parent)) collect(child);
  }
  collect(form);
  if (!change) return !validateValues(fields, data, catalog, limits, 'submit');
  const { changedValues, allValues } = data;
  if (
    !isRecord(changedValues) ||
    !Object.keys(changedValues).length ||
    !isRecord(allValues) ||
    validateValues(fields, allValues, catalog, limits, changedValues)
  )
    return false;
  return Object.entries(changedValues).every(([name, value]) => {
    const props = fields.get(name)?.props;
    return (
      props &&
      !props.disabled &&
      !props.readOnly &&
      !props.loading &&
      Object.hasOwn(allValues, name) &&
      JSON.stringify(value) === JSON.stringify(allValues[name])
    );
  });
}
