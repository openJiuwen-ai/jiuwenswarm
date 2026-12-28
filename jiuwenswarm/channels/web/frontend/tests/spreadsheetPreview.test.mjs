import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import ExcelJS from 'exceljs';
import JSZip from 'jszip';
import { JSDOM } from 'jsdom';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { WorkbookChart } from '../node_modules/.cache/spreadsheet-preview/SpreadsheetPreview.js';
import {
  artifactBinaryPreviewUrl,
  artifactDownloadUrl,
  artifactTextPreviewUrl,
  previewKind,
} from '../node_modules/.cache/spreadsheet-preview/filePreviewModel.js';
import {
  MAX_SPREADSHEET_PREVIEW_BYTES,
  axisIndexAtOffset,
  buildAxisMetrics,
  columnLabel,
  parseCellRange,
} from '../node_modules/.cache/spreadsheet-preview/spreadsheetPreviewModel.js';
import {
  categoryCenter,
  categoryPoint,
  clusteredCategoryBand,
  ensureNonZeroAxisSpan,
  linearPosition,
  spanFromBaseline,
} from '../node_modules/.cache/spreadsheet-preview/chartGeometry.js';
import { officeFontStack, parseSpreadsheetWorkbook } from '../node_modules/.cache/spreadsheet-preview/spreadsheetWorkbookParser.js';

test('recognizes OOXML workbooks but leaves legacy XLS files unsupported', () => {
  assert.equal(previewKind({ name: 'report.xlsx' }), 'spreadsheet');
  assert.equal(previewKind({ name: 'REPORT.XLSX', mimeType: 'application/octet-stream' }), 'spreadsheet');
  assert.equal(previewKind({ name: 'automation.xlsm' }), 'spreadsheet');
  assert.equal(previewKind({ name: 'automation.bin', mimeType: 'application/vnd.ms-excel.sheet.macroEnabled.12' }), 'spreadsheet');
  assert.equal(
    previewKind({
      name: 'report.bin',
      mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    }),
    'spreadsheet',
  );
  assert.equal(previewKind({ name: 'legacy.xls' }), 'unsupported');
  assert.equal(previewKind({ name: 'data.csv' }), 'text');
});

test('previews only explicitly supported browser image formats', () => {
  const supportedExtensions = [
    'apng',
    'avif',
    'bmp',
    'cur',
    'gif',
    'ico',
    'jpe',
    'jfif',
    'jpeg',
    'jpg',
    'pjp',
    'pjpeg',
    'png',
    'svg',
    'webp',
  ];
  for (const extension of supportedExtensions) {
    assert.equal(previewKind({ name: `image.${extension}`, mimeType: 'application/octet-stream' }), 'image');
  }

  const supportedMimeTypes = [
    'image/apng',
    'image/avif',
    'image/bmp',
    'image/gif',
    'image/jpeg',
    'image/png',
    'image/svg+xml',
    'image/vnd.microsoft.icon',
    'image/webp',
    'image/x-icon',
  ];
  for (const mimeType of supportedMimeTypes) {
    assert.equal(previewKind({ name: 'image.bin', mimeType }), 'image');
  }

  assert.equal(previewKind({ name: 'image.tif', mimeType: 'image/tiff' }), 'unsupported');
  assert.equal(previewKind({ name: 'image.tiff', mimeType: 'image/tiff' }), 'unsupported');
  assert.equal(previewKind({ name: 'image.bin', mimeType: 'image/heic' }), 'unsupported');
});

test('previews video MIME types supported by chat file cards', () => {
  for (const mimeType of ['video/mp4', 'video/webm', 'video/quicktime']) {
    assert.equal(previewKind({ name: 'sample.bin', mimeType }), 'video');
  }
  assert.equal(previewKind({ name: 'sample.mp4', mimeType: 'application/octet-stream' }), 'unsupported');
});

test('uses signed download URLs without decoding them into local file paths', () => {
  const signedResource = {
    downloadUrl: '/file-api/download?token=signed-token',
    path: '/tmp/report.xlsx',
  };
  assert.equal(artifactDownloadUrl(signedResource), '/file-api/download?token=signed-token');
  assert.equal(artifactBinaryPreviewUrl(signedResource, 'https://example.test'), '/file-api/download?token=signed-token&inline=1');
  assert.equal(artifactTextPreviewUrl(signedResource, 'https://example.test'), '/file-api/download?token=signed-token&inline=1');

  const taskResource = { path: 'agent/workspace/report.xlsx' };
  assert.equal(artifactDownloadUrl(taskResource), '/file-api/raw-file?path=agent%2Fworkspace%2Freport.xlsx');
  assert.equal(artifactBinaryPreviewUrl(taskResource, 'https://example.test'), '/file-api/raw-file?path=agent%2Fworkspace%2Freport.xlsx&inline=1');
  assert.equal(artifactTextPreviewUrl(taskResource, 'https://example.test'), '/file-api/file-content?path=agent%2Fworkspace%2Freport.xlsx&encoding=auto');

  // HTML 产物走 path 分支（企业版 raw-file）也必须显式带 inline=1 以触发内联渲染。
  const htmlResource = { path: 'agent/workspace/report.html' };
  assert.equal(artifactBinaryPreviewUrl(htmlResource, 'https://example.test'), '/file-api/raw-file?path=agent%2Fworkspace%2Freport.html&inline=1');
});

test('builds exact virtual-axis offsets including hidden rows', () => {
  const metrics = buildAxisMetrics(4, 20, [
    { index: 2, size: 36 },
    { index: 3, size: 0 },
  ]);
  assert.deepEqual(Array.from(metrics.offsets), [0, 20, 56, 56, 76]);
  assert.equal(metrics.totalSize, 76);
  assert.equal(axisIndexAtOffset(metrics.offsets, 0), 1);
  assert.equal(axisIndexAtOffset(metrics.offsets, 20), 2);
  assert.equal(axisIndexAtOffset(metrics.offsets, 55), 2);
  assert.equal(axisIndexAtOffset(metrics.offsets, 56), 4);
});

test('converts spreadsheet coordinates without truncating the Excel range', () => {
  assert.equal(columnLabel(1), 'A');
  assert.equal(columnLabel(26), 'Z');
  assert.equal(columnLabel(27), 'AA');
  assert.equal(columnLabel(16384), 'XFD');
  assert.deepEqual(parseCellRange('$B$2:$XFD$1048576'), {
    top: 2,
    left: 2,
    bottom: 1048576,
    right: 16384,
  });
  assert.equal(MAX_SPREADSHEET_PREVIEW_BYTES, 50 * 1024 * 1024);
});

test('accepts single-cell ranges but rejects incomplete or reversed references', () => {
  assert.deepEqual(parseCellRange('$B$2'), { top: 2, left: 2, bottom: 2, right: 2 });
  for (const ref of ['B0', 'B2:', ':B2', 'B2:A2', 'B2:B1']) {
    assert.throws(() => parseCellRange(ref), /Invalid spreadsheet range/);
  }
});

test('maps signed chart values from the zero baseline on either axis', () => {
  const horizontalBaseline = linearPosition(0, -40, 100, 0, 140);
  assert.deepEqual(spanFromBaseline(linearPosition(100, -40, 100, 0, 140), horizontalBaseline), { start: 40, size: 100 });
  assert.deepEqual(spanFromBaseline(linearPosition(10, -40, 100, 0, 140), horizontalBaseline), { start: 40, size: 10 });
  assert.deepEqual(spanFromBaseline(linearPosition(-40, -40, 100, 0, 140), horizontalBaseline), { start: 0, size: 40 });

  const verticalBaseline = linearPosition(0, -40, 100, 280, 0);
  const positiveColumn = spanFromBaseline(linearPosition(100, -40, 100, 280, 0), verticalBaseline);
  const negativeColumn = spanFromBaseline(linearPosition(-40, -40, 100, 280, 0), verticalBaseline);
  assert.deepEqual(positiveColumn, { start: 0, size: 200 });
  assert.deepEqual(negativeColumn, { start: 200, size: 80 });
});

test('centres categories and allocates non-overlapping clustered bands', () => {
  assert.equal(categoryCenter(1, 4, 0, 400), 150);
  assert.equal(categoryPoint(0, 4, 0, 400), 0);
  assert.equal(categoryPoint(3, 4, 0, 400), 400);
  assert.equal(categoryPoint(0, 1, 0, 400), 200);
  assert.deepEqual(clusteredCategoryBand(1, 4, 0, 2, 0, 400), { start: 114, size: 36 });
  assert.deepEqual(clusteredCategoryBand(1, 4, 1, 2, 0, 400), { start: 150, size: 36 });
});

test('keeps zero as the upper boundary for an all-negative chart', () => {
  assert.deepEqual(ensureNonZeroAxisSpan(-40, 0, 10), { minimum: -40, maximum: 0 });
  assert.deepEqual(ensureNonZeroAxisSpan(0, 0, 10), { minimum: 0, maximum: 10 });
});

function renderPiePaths(values) {
  const chart = { type: 'pie', series: [{ categories: ['A', 'B'], values }] };
  const markup = renderToStaticMarkup(createElement(WorkbookChart, { chart, style: {} }));
  return Array.from(JSDOM.fragment(markup).querySelectorAll('svg path'), path => path.getAttribute('d'));
}

async function renderScatterFixture(chartIndex, sheetIndex = 0, date1904 = false) {
  let buffer = await readFile(new URL('./fixtures/scatter-x-values.xlsx', import.meta.url));
  if (date1904) {
    const zip = await JSZip.loadAsync(buffer);
    const xml = await zip.file('xl/workbook.xml').async('string');
    assert.match(xml, /<workbookPr\/>/);
    zip.file('xl/workbook.xml', xml.replace('<workbookPr/>', '<workbookPr date1904="1"/>'));
    buffer = await zip.generateAsync({ type: 'nodebuffer' });
  }
  const workbook = await parseSpreadsheetWorkbook(buffer);
  const chart = workbook.sheets[sheetIndex].charts[chartIndex];
  const markup = renderToStaticMarkup(createElement(WorkbookChart, { chart, style: {} }));
  return JSDOM.fragment(markup).querySelector('svg');
}

test('places marker-only scatter points at their numeric X values', async () => {
  const svg = await renderScatterFixture(0);
  const xs = Array.from(svg.querySelectorAll('circle'), point => Number(point.getAttribute('cx')));
  assert.equal(xs.length, 3);
  assert.ok(Math.abs((xs[2] - xs[1]) / (xs[1] - xs[0]) - 99) < 1e-8);
  assert.equal(svg.querySelector('polyline'), null);
});

test('pairs each scatter series by row on one X axis when reference cells are blank', async () => {
  const svg = await renderScatterFixture(1);
  const lines = [...svg.querySelectorAll('polyline')].map(line =>
    line.getAttribute('points').trim().split(/\s+/).map(point => point.split(',').map(Number)),
  );
  assert.deepEqual(lines.map(points => points.length), [3, 2]);
  const [first, second] = lines;
  assert.equal(second[0][0], first[2][0]); // X = 100 in both series.
  assert.deepEqual(second[1], first[1]); // X = 1, Y = 4 after a blank X cell.
});

for (const [date1904, first, last] of [[false, '2024-01-01', '2024-04-10'], [true, '2028-01-02', '2028-04-11']]) {
  test(`plots date X references using the ${date1904 ? 1904 : 1900} workbook date system`, async () => {
    const svg = await renderScatterFixture(0, 1, date1904);
    assert.ok(svg, 'a date scatter chart should remain visible');
    const xs = Array.from(svg.querySelectorAll('circle'), point => Number(point.getAttribute('cx')));
    assert.equal(xs.length, 3);
    assert.ok(Math.abs((xs[2] - xs[1]) / (xs[1] - xs[0]) - 99) < 1e-8);
    const labels = [...svg.querySelectorAll('text')].map(node => node.textContent);
    assert.ok(labels.includes(first));
    assert.ok(labels.includes(last));
  });
}

test('keeps text-only scatter series visible at their original row positions', async () => {
  const svg = await renderScatterFixture(0, 2);
  assert.ok(svg);
  const xs = Array.from(svg.querySelectorAll('circle'), point => Number(point.getAttribute('cx')));
  assert.equal(xs.length, 3);
  assert.ok(Math.abs((xs[1] - xs[0]) / (xs[2] - xs[1]) - 2) < 1e-8);
});

test('uses the same date ticks and positions for a cached X range and an uncached one', async () => {
  const referenced = await renderScatterFixture(0, 1);
  const cached = await renderScatterFixture(1, 1);
  const positions = svg => [...svg.querySelectorAll('circle')].map(point => point.getAttribute('cx'));
  const labels = svg => [...svg.querySelectorAll('text')].map(label => label.textContent);
  assert.ok(referenced && cached);
  assert.deepEqual(positions(cached), positions(referenced));
  assert.deepEqual(labels(cached), labels(referenced));
});

test('does not invent numeric pairs when every referenced X cell is empty', async () => {
  assert.equal(await renderScatterFixture(0, 3), null);
});

test('renders identical pie slices for proportional fractional and integer values', () => {
  const whole = renderPiePaths([2, 3]);
  assert.equal(whole.length, 2);
  assert.notEqual(whole[0], whole[1]);
  assert.deepEqual(renderPiePaths([0.2, 0.3]), whole);
});

test('draws a full pie without a radial stroke when only one value is positive', () => {
  for (const values of [[0.4, 0], [0, 2], [0.4, -0.1]]) {
    const paths = renderPiePaths(values);
    const positive = values.findIndex(value => value > 0);
    const disk = paths[positive];
    assert.equal(disk.match(/\bA\b/g)?.length, 2);
    assert.doesNotMatch(disk, /\bL\b/);
    assert.doesNotMatch(paths[1 - positive], /\b[AL]\b/);
  }
});

test('keeps zero-total pie slice coordinates finite', () => {
  const paths = renderPiePaths([0, 0]);
  assert.equal(paths.length, 2);
  assert.equal(paths[0], paths[1]);
  assert.doesNotMatch(paths[0], /NaN|Infinity/);
});

test('parses workbook sheets, formatting, merges and cached formula results', async () => {
  const source = new ExcelJS.Workbook();
  source.views = [{ activeTab: 1 }];
  const summary = source.addWorksheet('汇总');
  const details = source.addWorksheet('Details');

  summary.getCell('A1').value = 'Revenue';
  summary.getCell('A1').font = { bold: true, size: 21, color: { argb: 'FFFFFFFF' } };
  summary.getCell('A1').fill = { type: 'pattern', pattern: 'solid', fgColor: { argb: 'FF1F4E78' } };
  summary.getCell('B2').value = 0.125;
  summary.getCell('B2').numFmt = '0.00%';
  summary.getCell('C3').value = new Date('2024-01-01T00:00:00.000Z');
  summary.getCell('C3').numFmt = 'yyyy-mm-dd';
  summary.getCell('D4').value = { formula: 'SUM(1,2)', result: 3 };
  summary.mergeCells('A5:B6');
  summary.getCell('A5').value = 'Merged';
  summary.getCell('A1').note = 'Source-controlled note';
  summary.autoFilter = 'A1:B2';
  summary.getRow(2).height = 30;
  summary.getColumn(2).width = 18;
  details.getCell('A1').value = 'Second sheet';
  details.getCell('A2').value = 'Theme colors';
  details.getCell('A2').font = { color: { theme: 1 } };
  details.getCell('A2').fill = { type: 'pattern', pattern: 'solid', fgColor: { theme: 0 } };

  const buffer = await source.xlsx.writeBuffer();
  const parsed = await parseSpreadsheetWorkbook(buffer);

  assert.deepEqual(
    parsed.sheets.map(sheet => sheet.name),
    ['汇总', 'Details'],
  );
  assert.equal(parsed.activeSheetIndex, 1);
  assert.deepEqual(parsed.sheets[0].merges, [{ top: 5, left: 1, bottom: 6, right: 2 }]);
  assert.equal(parsed.sheets[0].rowCount, 6);
  assert.equal(parsed.sheets[0].columnCount, 4);
  assert.deepEqual(parsed.sheets[0].autoFilter, { top: 1, left: 1, bottom: 2, right: 2 });
  assert.deepEqual(parsed.sheets[0].comments, [{ row: 1, column: 1, comment: { author: 'Author', text: 'Source-controlled note' } }]);
  assert.ok(parsed.sheets[0].rowSizes.some(item => item.index === 2 && item.size === 40));
  assert.ok(parsed.sheets[0].columnSizes.some(item => item.index === 2 && item.size > 100));

  const cells = new Map(parsed.sheets[0].rows.flatMap(row => row.cells.map(cell => [`${cell.row}:${cell.column}`, cell])));
  assert.equal(cells.get('2:2').text, '12.50%');
  assert.equal(cells.get('3:3').text, '2024-01-01');
  assert.equal(cells.get('4:4').text, '3');
  assert.equal(cells.get('4:4').formula, 'SUM(1,2)');
  assert.equal(cells.get('4:4').alignRight, true);

  const titleStyle = parsed.styles[cells.get('1:1').styleId];
  assert.equal(titleStyle.fontWeight, 700);
  assert.equal(titleStyle.lineHeight, 'normal');
  assert.equal(titleStyle.color, '#FFFFFF');
  assert.equal(titleStyle.backgroundColor, '#1F4E78');
  const themeCell = parsed.sheets[1].rows.flatMap(row => row.cells).find(cell => cell.row === 2 && cell.column === 1);
  const themeStyle = parsed.styles[themeCell.styleId];
  assert.equal(themeStyle.color, '#000000');
  assert.equal(themeStyle.backgroundColor, '#FFFFFF');
});

for (const date1904 of [false, true]) {
  test(`preserves workbook date and time in a non-UTC timezone (date1904=${date1904})`, async () => {
    const source = new ExcelJS.Workbook();
    source.properties.date1904 = date1904;
    const sheet = source.addWorksheet('Schedule');
    const date = new Date('2026-12-02T20:30:00.000Z');
    sheet.getCell('A1').value = date;
    sheet.getCell('B1').value = { formula: 'A1', result: date };
    sheet.getCell('A1').numFmt = 'yyyy-mm-dd hh:mm';
    sheet.getCell('B1').numFmt = 'yyyy-mm-dd hh:mm';
    sheet.getCell('C1').value = 13.75 / 24;
    sheet.getCell('C1').numFmt = 'hh:mm';

    // Load SSF in a separate process so its date epoch is initialized in the test timezone.
    const parserUrl = new URL('../node_modules/.cache/spreadsheet-preview/spreadsheetWorkbookParser.js', import.meta.url);
    const script = `
      import { readFileSync } from 'node:fs';
      const { parseSpreadsheetWorkbook } = await import(process.argv[1]);
      const workbook = await parseSpreadsheetWorkbook(readFileSync(0));
      console.log(JSON.stringify(workbook.sheets[0].rows[0].cells.map(cell => cell.text)));
    `;
    const output = execFileSync(process.execPath, ['--input-type=module', '-e', script, parserUrl.href], {
      env: { ...process.env, TZ: 'Asia/Shanghai' },
      input: await source.xlsx.writeBuffer(),
      encoding: 'utf8',
    });
    assert.deepEqual(JSON.parse(output), ['2026-12-02 20:30', '2026-12-02 20:30', '13:45']);
  });
}

test('preserves Excel dates around the 1900 leap-day boundary', async () => {
  const source = new ExcelJS.Workbook();
  source.properties.date1904 = false;
  const sheet = source.addWorksheet('1900 dates');

  // Write the raw serials so the fixture exercises ExcelJS's read conversion.
  for (const [index, serial] of [1, 59, 60, 61].entries()) {
    const row = sheet.addRow([serial, { formula: `A${index + 1}`, result: serial }]);
    row.getCell(1).numFmt = 'yyyy-mm-dd';
    row.getCell(2).numFmt = 'yyyy-mm-dd';
  }

  const parsed = await parseSpreadsheetWorkbook(await source.xlsx.writeBuffer());
  const dates = ['1900-01-01', '1900-02-28', '1900-02-29', '1900-03-01'];
  assert.deepEqual(parsed.sheets[0].rows.map(row => row.cells.map(cell => cell.text)), dates.map(date => [date, date]));
});

test('uses the shared Office font stack for unavailable workbook fonts', async () => {
  assert.equal(
    officeFontStack('Aptos', '宋体'),
    '"Aptos", "Microsoft YaHei", "宋体", "PingFang SC", "HarmonyOS Sans SC", "HarmonyOS Sans", "Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC", "WenQuanYi Micro Hei", sans-serif',
  );
  assert.equal(
    officeFontStack('Aptos', '游ゴシック'),
    '"Aptos", "游ゴシック", "Microsoft YaHei", "PingFang SC", "HarmonyOS Sans SC", "HarmonyOS Sans", "Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC", "WenQuanYi Micro Hei", "SimSun", sans-serif',
  );

  const source = new ExcelJS.Workbook();
  const sheet = source.addWorksheet('Fonts');
  sheet.getCell('A1').value = 'Preview text';
  sheet.getCell('A1').font = { name: 'NotInstalledFontPro-Bold' };

  const parsed = await parseSpreadsheetWorkbook(await source.xlsx.writeBuffer());
  const cell = parsed.sheets[0].rows[0].cells[0];
  assert.equal(
    parsed.styles[cell.styleId].fontFamily,
    '"NotInstalledFontPro-Bold", "Microsoft YaHei", "PingFang SC", "HarmonyOS Sans SC", "HarmonyOS Sans", "Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC", "WenQuanYi Micro Hei", "SimSun", sans-serif',
  );
});

test('keeps a formula visible when the workbook has no cached result', async () => {
  const source = new ExcelJS.Workbook();
  const sheet = source.addWorksheet('Formula');
  sheet.getCell('A1').value = { formula: 'NOW()' };
  const parsed = await parseSpreadsheetWorkbook(await source.xlsx.writeBuffer());
  assert.equal(parsed.sheets[0].rows[0].cells[0].text, '=NOW()');
});

test('renders the error code when a formula caches an error result', async () => {
  const source = new ExcelJS.Workbook();
  const sheet = source.addWorksheet('Errors');
  sheet.getCell('A1').value = { formula: '1/0', result: { error: '#DIV/0!' } };
  sheet.getCell('B1').value = { error: '#DIV/0!' };

  const parsed = await parseSpreadsheetWorkbook(await source.xlsx.writeBuffer());
  const cells = parsed.sheets[0].rows[0].cells;

  assert.deepEqual(cells.map(cell => cell.text), ['#DIV/0!', '#DIV/0!']);
  assert.equal(cells[0].formula, '1/0');
});

test('applies common conditional-formatting rules without recalculating formulas', async () => {
  const source = new ExcelJS.Workbook();
  const sheet = source.addWorksheet('Conditional formatting');
  sheet.getCell('A1').value = 4;
  sheet.getCell('A2').value = 9;
  sheet.addConditionalFormatting({
    ref: 'A1:A2',
    rules: [
      {
        type: 'cellIs',
        operator: 'greaterThan',
        formulae: ['5'],
        style: { fill: { type: 'pattern', pattern: 'solid', fgColor: { argb: '00F4CCCC' } } },
      },
    ],
  });
  const parsed = await parseSpreadsheetWorkbook(await source.xlsx.writeBuffer());
  const highCell = parsed.sheets[0].rows.flatMap(row => row.cells).find(cell => cell.row === 2 && cell.column === 1);
  assert.equal(parsed.styles[highCell.styleId].backgroundColor, '#F4CCCC');
});

test('applies conditional formatting to a single cell alongside a rectangular range', async () => {
  const source = new ExcelJS.Workbook();
  const sheet = source.addWorksheet('Inventory');
  for (const address of ['B2', 'B3', 'B4', 'B5']) sheet.getCell(address).value = 9;
  sheet.addConditionalFormatting({
    ref: 'B2 B4:B5',
    rules: [
      {
        type: 'cellIs',
        operator: 'greaterThan',
        formulae: ['5'],
        style: { fill: { type: 'pattern', pattern: 'solid', fgColor: { argb: 'FFF4CCCC' } } },
      },
    ],
  });

  const parsed = await parseSpreadsheetWorkbook(await source.xlsx.writeBuffer());
  const cells = parsed.sheets[0].rows.flatMap(row => row.cells);
  const backgrounds = cells.map(cell => parsed.styles[cell.styleId].backgroundColor);
  assert.deepEqual(backgrounds, ['#F4CCCC', undefined, '#F4CCCC', '#F4CCCC']);
});

test('preserves opaque OOXML colours and embedded images', async () => {
  const source = new ExcelJS.Workbook();
  const sheet = source.addWorksheet('Assets');
  sheet.getCell('A1').value = 'Brand';
  sheet.getCell('A1').fill = { type: 'pattern', pattern: 'solid', fgColor: { argb: '0000AEEF' } };
  const imageId = source.addImage({
    base64: 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL6YQAAAABJRU5ErkJggg==',
    extension: 'png',
  });
  sheet.addImage(imageId, 'B2:C4');

  const parsed = await parseSpreadsheetWorkbook(await source.xlsx.writeBuffer());
  assert.equal(parsed.styles[parsed.sheets[0].rows[0].cells[0].styleId].backgroundColor, '#00AEEF');
  assert.equal(parsed.sheets[0].images.length, 1);
  assert.match(parsed.sheets[0].images[0].source, /^data:image\/png;base64,/);
  assert.equal(parsed.sheets[0].images[0].anchor.fromColumn, 2);
  assert.equal(parsed.sheets[0].images[0].anchor.fromRow, 2);
});

test('keeps spreadsheet preview messages complete in Chinese and English', async () => {
  const localeNames = ['zh', 'en'];
  const keys = [
    'spreadsheetPreviewFailed',
    'spreadsheetResourceLimitExceeded',
    'spreadsheetTooLarge',
    'spreadsheetEmptyWorkbook',
    'spreadsheetEmptySheet',
    'spreadsheetSheetTabsLabel',
    'spreadsheetTableLabel',
  ];

  for (const localeName of localeNames) {
    const locale = JSON.parse(await readFile(new URL(`../src/i18n/locales/${localeName}.json`, import.meta.url), 'utf8'));
    keys.forEach(key => assert.equal(typeof locale.artifacts[key], 'string', `${localeName} is missing artifacts.${key}`));
    assert.match(locale.artifacts.spreadsheetTooLarge, /\{\{size\}\}/);
    assert.match(locale.artifacts.spreadsheetTableLabel, /\{\{sheet\}\}/);
  }
});

async function windowsPackagedWorkbook(buffer) {
  const source = await JSZip.loadAsync(buffer);
  const archive = new JSZip();
  for (const entry of Object.values(source.files)) {
    if (entry.dir) continue;
    archive.file(entry.name.replace(/\//g, '\\'), await entry.async('uint8array'));
  }
  return archive.generateAsync({ type: 'arraybuffer' });
}

test('opens a workbook whose ZIP entries use the Windows path separator', async () => {
  // Windows PowerShell 5.1's Compress-Archive stores `xl\workbook.xml`, which
  // ExcelJS looks up by exact name.
  const source = new ExcelJS.Workbook();
  const sheet = source.addWorksheet('Data');
  sheet.getCell('A1').value = 'Windows packaged';
  sheet.getCell('B2').value = 42;

  const parsed = await parseSpreadsheetWorkbook(await windowsPackagedWorkbook(await source.xlsx.writeBuffer()));
  assert.equal(parsed.sheets.length, 1);
  assert.equal(parsed.sheets[0].name, 'Data');
  const cells = new Map(parsed.sheets[0].rows.flatMap(row => row.cells.map(cell => [`${cell.row}:${cell.column}`, cell])));
  assert.equal(cells.get('1:1').text, 'Windows packaged');
  assert.equal(cells.get('2:2').text, '42');
});
