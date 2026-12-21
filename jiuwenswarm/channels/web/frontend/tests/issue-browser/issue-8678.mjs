import { createRequire } from 'node:module';
const JSZip = createRequire(process.cwd() + '/jiuwenswarm/channels/web/frontend/package.json')('jszip');
export const surface = 'application', backend = 'agent';
export const model = { marker: 'UploadTest', steps: [{ text: 'ReadyForUpload' }] };
export default async function ({ page, check }) {
  // Distinguish an unavailable OS picker from a native dialog outside Chromium.
  let pickerId, pickerReply;
  page.on('websocket', socket => {
    socket.on('framesent', ({ payload }) => {
      if (typeof payload !== 'string' || !payload.includes('path.select_files')) return;
      const request = JSON.parse(payload);
      if (request.method === 'path.select_files') pickerId = request.id;
    });
    socket.on('framereceived', ({ payload }) => {
      if (!pickerId || typeof payload !== 'string' || !payload.includes(pickerId)) return;
      const reply = JSON.parse(payload);
      if (reply.id === pickerId) pickerReply = reply;
    });
  });
  await page.goto('/');
  await page.getByText('跳过', { exact: true }).first().click();
  await page.getByTestId('chat-panel-input').fill(model.marker);
  await page.getByTestId('chat-panel-input-send').click();
  await page.getByText('ReadyForUpload').first().waitFor();
  for (const text of ['扩展', '我的扩展']) await page.getByText(text, { exact: true }).first().click();
  await page.getByTestId('connector-market-create-menu').click();
  await page.getByText('上传文件创建', { exact: true }).click();
  const modal = page.getByTestId('connector-market-upload-modal');
  const confirm = modal.getByTestId('connector-market-upload-confirm');
  console.log(await modal.innerText());
  check(await confirm.isEnabled(), false, '选包前确定不可用');
  const opening = page.waitForEvent('filechooser', { timeout: 3000 }).catch(() => null);
  await modal.getByText('点击上传文件').click();
  const chooser = await opening;
  if (!chooser) {
    console.log('path.select_files', pickerReply?.ok, pickerReply?.code, pickerReply?.error);
    check(pickerReply?.code, 'UNSUPPORTED', '系统选择器不可用');
    check(await confirm.isEnabled(), false, '路径选择失败后仍未选中任何文件');
  }
  check(Boolean(chooser), true, '点击上传区打开本机文件选择框');
  const zip = new JSZip();
  const id = 'upload-demo';
  zip.file('manifest.json', JSON.stringify({ package_type: 'plugin', id, name: 'Upload Demo', version: '1.0.0', description: 'Example' }));
  zip.file('README.md', '# Upload Demo');
  const buffer = await zip.generateAsync({ type: 'nodebuffer' });
  await chooser.setFiles({ name: 'demo.zip', mimeType: 'application/zip', buffer });
  await modal.getByText('demo.zip').waitFor();
  check(await confirm.isEnabled(), true, '选包后允许确认');
  const uploaded = page.waitForResponse('**/file-api/assets/upload-temp');
  await confirm.click();
  const response = await uploaded;
  check(response.ok() && (await response.json()).path?.endsWith('demo.zip'), true, '成功上传选中的 ZIP');
  const plugin = page.getByText(id, { exact: true }).first();
  await plugin.waitFor();
  check(await plugin.isVisible(), true, '导入后在我的扩展中显示新插件');
  // A valid ZIP with an incomplete plugin must not count as an import.
  await page.getByTestId('connector-market-create-menu').click();
  await page.getByText('上传文件创建', { exact: true }).click();
  const failedId = 'incomplete-demo';
  zip.remove('README.md');
  zip.file('manifest.json', JSON.stringify({ package_type: 'plugin', id: failedId, name: 'Incomplete', version: '1.0.0' }));
  const next = page.waitForEvent('filechooser');
  await modal.getByText('点击上传文件').click();
  await (await next).setFiles({ name: 'incomplete.zip', mimeType: 'application/zip', buffer: await zip.generateAsync({ type: 'nodebuffer' }) });
  const staged = page.waitForResponse('**/file-api/assets/upload-temp');
  await confirm.click();
  check((await staged).ok(), true, '缺少说明文件的压缩包仍可暂存');
  const alert = modal.getByRole('alert');
  await alert.waitFor();
  check((await alert.innerText()).includes('README'), true, '导入失败提示缺少说明文件');
  check(await page.getByText(failedId, { exact: true }).count(), 0, '失败插件未加入列表');
  check(await confirm.isEnabled(), true, '导入失败可重试');
  await modal.getByTestId('connector-market-upload-remove-file').click();
  await modal.getByText('点击上传文件').waitFor();
  check(await confirm.isEnabled(), false, '移除后可重新选择文件');
}
