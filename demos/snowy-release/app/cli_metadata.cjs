const fs = require('node:fs');
const read = p => JSON.parse(fs.readFileSync(p, 'utf8'));
if (process.argv[2] === 'qoder') {
  const base = require('node:path').join(require('node:path').dirname(process.execPath),'resources','app.asar') + '/';
  console.log(JSON.stringify({
    desktop_version: read(base + 'package.json').version,
    sdk_version: read(base + 'node_modules/@qoder-ai/qoder-agent-sdk/package.json').version,
  }));
}
