/**
 * 侧栏 Logo（Gateway S_08 第 3.3 节）：外观标识部件的 Logo，没有提供者或加载失败时为宿主 Logo。
 */

import { DEFAULT_BRAND_LOGO, useBrandIdentity, useBrandImage } from '../../features/webui/react/appearanceBrand';
import { useWebUIExtensionContext } from '../../features/webuiExtensionsV2/WebUIExtensionRoot';

export function SidebarBrandLogo({ defaultLogo = DEFAULT_BRAND_LOGO, alt = 'Logo' }: {
  defaultLogo?: string;
  alt?: string;
}) {
  const identity = useBrandIdentity();
  const deploymentLogo = useWebUIExtensionContext()?.brand?.logo;
  const logo = useBrandImage(identity?.logo ?? deploymentLogo, defaultLogo);
  return (
    <img src={logo.src} onError={logo.onError} alt={alt} width="28" height="28"
      data-testid="session-sidebar-logo-image" data-variant={logo.src === defaultLogo ? 'default' : 'custom'} />
  );
}
