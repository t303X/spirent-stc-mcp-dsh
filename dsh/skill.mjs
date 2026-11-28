import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

export const inject = ['skills'];

export function apply(ctx) {
  const directory = new URL('./testcenter/', import.meta.url);
  ctx.skills.register({
    name: 'testcenter',
    description: '用 Spirent TestCenter 规划和执行交换机 RFC 测试、MAC 学习、VLAN 隔离、固定流量和协议仿真。',
    source: 'bundled',
    content: readFileSync(new URL('SKILL.md', directory), 'utf8'),
    resourceBase: { kind: 'directory', path: fileURLToPath(directory) },
  });
}
