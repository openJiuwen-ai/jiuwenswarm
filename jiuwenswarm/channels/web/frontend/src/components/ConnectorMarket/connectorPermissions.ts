/**
 * 企业版「配置连接器」入口门禁：只有当前 Agent 配置模板显式开启
 * ``allow_custom_connector`` 时才允许。与技能侧 ``canUploadLocalSkill`` 同级。
 * 个人版无 Agent 模板开关，保持原有可配置行为。
 */
export function canRegisterCustomConnector(
  enterpriseEdition: boolean,
  allowCustomConnector: boolean | undefined,
): boolean {
  if (!enterpriseEdition) return true;
  return allowCustomConnector === true;
}
