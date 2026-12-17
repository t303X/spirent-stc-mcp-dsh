// Run with the installed Harness runtime. Read only the isolated profile prepared by setup.
import { existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { pathToFileURL } from 'node:url';

const resources = join(dirname(process.execPath), 'resources');
const app = existsSync(join(resources, 'app.asar')) ? 'app.asar' : 'app';
const install = join(resources, app, 'dsh');
const boot = await import(pathToFileURL(join(install, 'node_modules/@deepseek-ai/dsh-app-boot/lib/index.js')));
const profile = process.argv[2];
const anchor = join(install, 'package.json');
const name = 'dsh-testcenter';
const loaded = boot.loadProfileDirectory('dsh', profile, anchor);
const skipped = loaded.skippedBundles?.find(item => item.packageName === name);
if (skipped) throw new Error(skipped.reason);
const rows = boot.composeEntries(loaded.layers.map(layer => layer.patches));
const [mcp, skill, preset] = rows;
if (rows.length !== 3 || mcp.config?.serverName !== 'stc' || preset.config?.id !== 'testcenter') {
  throw new Error('Harness 未能解析 TestCenter 的 MCP、Skill 与预设。');
}
const scope = preset.config.plugins.find(row => row.id === 'tool-scope');
for (const row of [skill, scope]) {
  if (typeof (await import(row.name)).apply !== 'function') throw new Error('插件模块不完整。');
}
console.log('Harness 已解析 TestCenter 插件、工具范围和预设。');
