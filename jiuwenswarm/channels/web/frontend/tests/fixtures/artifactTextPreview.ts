export { FilePreview } from '../../src/components/ArtifactsPanel/FilePreview';

export async function getSessionFileTransport() {
  return (await import('../../src/services/webClient')).nativeConnections;
}
