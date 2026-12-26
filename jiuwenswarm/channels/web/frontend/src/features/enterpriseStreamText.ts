export function foldEnterpriseStreamText(existing: string, incoming: string, snapshot = false): string {
  return snapshot ? incoming : existing + incoming;
}
