import { createElement } from 'react';

// Isolated host tests omit App. Report its first configured page through the production hook.
export function withReadyWorkspace({ WebUIExtensionRoot, useWebUIPagePublication }) {
  function Workspace({ children }) {
    useWebUIPagePublication('chat', true);
    return children;
  }
  return function ReadyRoot({ children, ...props }) {
    return createElement(WebUIExtensionRoot, props, createElement(Workspace, null, children));
  };
}
