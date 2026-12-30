import { downloadGatewayResource, needsGatewayResource } from '../../features/webui/client/GatewayResources';
import { executeDesktopSave, type DesktopSaveApiResult } from '../../utils/desktopSave';
import { isEnterprise } from '../../edition';
import { prepareFileDownload } from '../../services/fileDownload';
import { isManagerLoginRedirectPending } from '../../auth/manager/authSession';
import { artifactDownloadUrl } from './filePreviewModel';

type DownloadCapableWindow = Window & {
  pywebview?: {
    api?: {
      download_file?: (url: string, filename: string) => DesktopSaveApiResult;
    };
  };
};

export interface DownloadableArtifact {
  name: string;
  downloadUrl?: string;
  path?: string;
}

export async function downloadArtifact(
  artifact: DownloadableArtifact,
  onFailed?: (name: string) => void,
): Promise<void> {
  const downloadUrl = artifactDownloadUrl(artifact);
  if (!downloadUrl) return;
  if (needsGatewayResource(downloadUrl)) {
    try {
      await downloadGatewayResource(downloadUrl, artifact.name || 'download');
    } catch {
      onFailed?.(artifact.name);
    }
    return;
  }

  if (isEnterprise() && !(await prepareFileDownload(downloadUrl))) {
    // 会话失效已跳转登录页并带过期提示，这里不再弹检查网络的误导文案。
    if (!isManagerLoginRedirectPending()) {
      onFailed?.(artifact.name);
    }
    return;
  }

  const pywebviewApi = (window as DownloadCapableWindow).pywebview?.api;
  if (pywebviewApi?.download_file) {
    const outcome = await executeDesktopSave(() =>
      pywebviewApi.download_file!(downloadUrl, artifact.name || 'download'),
    );
    if (outcome === 'failed') {
      onFailed?.(artifact.name);
    }
    return;
  }

  const link = document.createElement('a');
  link.href = downloadUrl;
  link.download = artifact.name || '';
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
}
