/** 用户面「我的申请」标题：扩容/技能上传按当前语言重拼，其余沿用落库标题。 */

export const WORKSPACE_QUOTA_EXPAND = 'workspace_quota_expand';
export const SKILL_UPLOAD = 'skill_upload';

type Translate = (key: string, options?: Record<string, unknown>) => string;

export function approvalDisplayTitle(
  t: Translate,
  item: {
    business_type: string;
    title?: string;
    apply_data?: Record<string, unknown>;
  },
): string {
  if (item.business_type === WORKSPACE_QUOTA_EXPAND) {
    return t('approvals.workspaceExpandTitle');
  }
  if (item.business_type === SKILL_UPLOAD) {
    const skillName = String(item.apply_data?.skill_name || '').trim();
    if (skillName) {
      return t('approvals.skillUploadTitle', { name: skillName });
    }
  }
  return String(item.title || '').trim();
}
