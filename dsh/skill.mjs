import { readFileSync } from 'node:fs';

export const inject = ['skills'];

export function apply(ctx) {
  const directory = new URL('./testcenter/', import.meta.url);
  ctx.skills.register({
    name: 'testcenter',
    description: 'TestCenter 添加本机台架、测试配置与真机执行、RFC、MAC 学习、VLAN 隔离与协议。普通测试只用 Skill、stc 工具和问答，按标准 Markdown 测试用例与回执输出。',
    source: 'bundled',
    content: ['SKILL.md', 'references/methods-and-report.md']
      .map(file => readFileSync(new URL(file, directory), 'utf8')).join('\n\n'),
  });
}
