// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import type { ComponentProps } from 'react';
import { Button, classMapToString, stylesToObject, useA2UIComponent } from '@a2ui/react';
import { useTranslation } from 'react-i18next';
import { actionKey } from './actionDefaults';
import { hostWeightStyle } from './fieldBinding';
import { useSubmissionPhase } from './submission';

export function SubmissionButton(props: ComponentProps<typeof Button>) {
  const { node, surfaceId } = props;
  const { t } = useTranslation();
  const { theme } = useA2UIComponent(node, surfaceId);
  const phase = useSubmissionPhase(actionKey(surfaceId, node.id, node.properties.action?.name ?? ''));
  if (!phase) return <Button {...props} />;

  return (
    <div className="a2ui-button" style={hostWeightStyle(node.weight)}>
      <button
        type="button"
        className={classMapToString(theme.components.Button)}
        style={stylesToObject(theme.additionalStyles?.Button)}
        disabled
        aria-busy="true"
        data-testid="a2ui-button-pending"
      >
        {phase === 'sending' ? t('a2ui.submitting') : t('a2ui.processing')}
      </button>
    </div>
  );
}
