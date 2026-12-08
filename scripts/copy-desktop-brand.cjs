// Copy the native launch screen into Electron resources.
const fs = require('node:fs');
const path = require('node:path');
const { fileURLToPath } = require('node:url');
const { readDesktopBrand } = require('../jiuwenswarm/channels/desktop/electron/desktop_webui_brand.cjs');

const [source, destination] = process.argv.slice(2);
const brand = readDesktopBrand(source, 'en');
if (!brand.splash) throw new Error('Missing desktop startup brand');
const splash = fileURLToPath(brand.splash);
fs.mkdirSync(destination);
for (const file of [path.join(source, 'brand.json'), splash]) {
  const target = path.join(destination, path.basename(file));
  fs.copyFileSync(file, target);
  fs.chmodSync(target, 0o644);
}
