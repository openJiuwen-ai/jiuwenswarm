import type { FetchRunProgress } from '../../services/personalContextApi';

export function visionRunResultMessages(run: Pick<FetchRunProgress, 'run_state' | 'vision_processing'>) {
  const stats = run.vision_processing;
  const messages: { key: string; count?: number }[] = [];
  if (!stats || !['succeeded', 'partial_succeeded', 'failed', 'cancelled'].includes(run.run_state)) return messages;
  const textPublished = ['succeeded', 'partial_succeeded'].includes(run.run_state)
    && (stats.text_succeeded_image_failed_items ?? 0) > 0;
  if (stats.images_succeeded > 0) messages.push({ key: 'personalContext.vision.imagesSucceeded', count: stats.images_succeeded });
  if (textPublished) messages.push({ key: 'personalContext.vision.textSucceededImageFailed' });
  else if (stats.images_failed > 0) messages.push({ key: 'personalContext.vision.imagesFailed', count: stats.images_failed });
  return messages;
}
