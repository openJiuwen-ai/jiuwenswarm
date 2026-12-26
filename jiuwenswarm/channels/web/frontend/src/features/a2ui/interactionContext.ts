// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { createContext, useContext } from 'react';

/**
 * Lightweight interaction Context for A2UI surfaces. It carries the
 * disableInteraction flag down to individual components (e.g. Chart) so they
 * can switch off animation, tooltip and series interaction without relying
 * on CSS pointer-events alone. Defaults to interactive.
 */
const A2UIInteractionContext = createContext<boolean>(false);

export const A2UIInteractionProvider = A2UIInteractionContext.Provider;

export function useA2UIInteractionDisabled(): boolean {
  return useContext(A2UIInteractionContext);
}
