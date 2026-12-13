/** Preset names that still need their default-on switch. Names already decided stay as left. */
export function presetMcpNamesToEnable(
  presetNames: readonly string[],
  appliedPresetMcps: readonly string[] | undefined,
): string[] {
  const applied = new Set(appliedPresetMcps ?? []);
  const pending: string[] = [];
  for (const raw of presetNames) {
    const name = raw.trim();
    if (!name || applied.has(name) || pending.includes(name)) continue;
    pending.push(name);
  }
  return pending;
}
