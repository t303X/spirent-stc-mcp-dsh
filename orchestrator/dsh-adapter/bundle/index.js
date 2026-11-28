// DSH 适配层 Host 入口：把 orchestrator/skills 下的技能注册进 DSH 的 skill 注册表。
// 只做接线，不含任何测试/编排业务逻辑。API 形状取自 0.2.2-rc.1 的
// @deepseek-ai/dsh-skill（ctx.skills.register + resourceBase{kind:'directory'}），
// DSH Host 验收步骤见同目录 README。
import { existsSync, readFileSync } from 'node:fs'
import { isAbsolute, join } from 'node:path'
import { fileURLToPath } from 'node:url'

// 需要 ctx.skills 服务；DSH 缺这个服务会拒绝激活本插件
export const inject = ['skills']

const SOURCE_SKILLS_ROOT = fileURLToPath(new URL('../../skills/', import.meta.url))
const SKILLS = [
  ['net-perf-topology', '画 Spirent TestCenter 测试拓扑图（Mermaid flowchart）'],
  ['net-perf-report', '根据编排器证据写测试报告，分别记录测量和产品验收'],
  ['net-perf-testcase', '优先选适用 RFC 方法，再查厂商高层配方，特殊场景评估具体目录；输入齐全且已授权时直接运行，需要预览时生成用例'],
]

export function apply(ctx, config = {}) {
  const root = config.skillsRoot ?? SOURCE_SKILLS_ROOT
  if (typeof root !== 'string' || !isAbsolute(root)) {
    throw new Error('[stc-adapter] skillsRoot 必须是本次发布目录下技能根的绝对路径')
  }
  const assets = SKILLS.map(([name, description]) => {
    const dir = join(root, name)
    const file = join(dir, 'SKILL.md')
    if (!existsSync(file)) {
      throw new Error(`[stc-adapter] 找不到 ${name}：${file}；请核对 skillsRoot`)
    }
    return { name, description, dir, content: readFileSync(file, 'utf8') }
  })
  for (const { name, description, content, dir } of assets) {
    ctx.skills.register({
      name,
      description,
      source: 'bundled',
      content,
      // directory 让 SKILL.md 里的相对引用（references/、scripts/）能落地
      resourceBase: { kind: 'directory', path: dir },
    })
  }
  console.log(`[stc-adapter] 已从 ${root} 注册 ${assets.length} 个技能`)
}
