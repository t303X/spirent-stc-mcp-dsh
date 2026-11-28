import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { isAbsolute } from 'node:path'
import { test } from 'node:test'
import { runInNewContext } from 'node:vm'

const bundle = new URL('../', import.meta.url)
const manifest = JSON.parse(readFileSync(new URL('package.json', bundle), 'utf8'))

test('the file URL host entry still registers the three bundled skills without a GUI', async () => {
  const { apply } = await import(new URL(manifest.exports['.'], bundle))
  const registrations = []
  apply({ skills: { register: (skill) => registrations.push(skill) } })
  assert.deepEqual(registrations.map(({ name }) => name).sort(), [
    'net-perf-report', 'net-perf-testcase', 'net-perf-topology',
  ])
  for (const { content, resourceBase } of registrations) {
    assert.ok(content.startsWith('---'))
    assert.equal(resourceBase.kind, 'directory')
    assert.ok(isAbsolute(resourceBase.path))
  }
})

function loadClient() {
  const toolRows = new Map()
  const React = {
    createElement: (type, props, ...children) => ({ type, props, children }),
  }
  const renderer = runInNewContext(readFileSync(new URL(manifest.exports['./client'], bundle), 'utf8'), {
    window: {
      __ModuleLoader__: {
        load({ id, factory }) {
          assert.equal(id, manifest.name)
          return factory((name) => {
            assert.equal(name, 'react')
            return React
          })
        },
      },
    },
  })

  renderer.apply({
    slots: {
      inject(name, activate) {
        assert.equal(name, 'tool.call.toolview')
        const result = activate()
        if (typeof result.next === 'function') {
          for (const dispose of result) assert.equal(typeof dispose, 'function')
        }
      },
      register(options, view) {
        assert.equal(options.name, 'tool.call.toolview')
        toolRows.set(options.key, view)
        return () => toolRows.delete(options.key)
      },
    },
  })

  return toolRows
}

function* elements(node, type) {
  if (!node || typeof node !== 'object') return
  if (node.type === type) yield node
  for (const child of node.children) yield* elements(child, type)
}

test('only the six TestCenter MCP wire names use the dedicated result card', () => {
  assert.equal(manifest.dsh.client.platform, 'web')
  assert.equal(manifest.dsh.client.immediately, true)
  assert.ok(manifest.files.includes('client.js'))
  const toolRows = loadClient()
  assert.deepEqual([...toolRows.keys()], [
    'mcp__stc-orchestrator__stc_orch_list_methods',
    'mcp__stc-orchestrator__stc_orch_ask',
    'mcp__stc-orchestrator__stc_orch_prepare',
    'mcp__stc-orchestrator__stc_orch_run',
    'mcp__stc-orchestrator__stc_orch_status',
    'mcp__stc-orchestrator__stc_orch_stop',
  ])
  const toolName = 'mcp__stc-orchestrator__stc_orch_ask'
  const render = toolRows.get(toolName)
  assert.match(render({ phase: 'preparing', toolName }).children[0], /准备调用/)
  assert.match(render({ phase: 'start', toolName }).children[0], /运行中/)
})

test('the result card renders the recorded tool message as literal text and retains call details', () => {
  const toolRows = loadClient()
  const toolName = 'mcp__stc-orchestrator__stc_orch_ask'
  const message = '请补充时延阈值。\n\n- 平均还是最大值？\n- 单位是什么？<img src=x>'
  const output = JSON.stringify({ ok: true, user_message: message, summary: '不是主文案' }, null, 2)
  let inspected = false
  const card = toolRows.get(toolName)({
    phase: 'result',
    toolName,
    inspect() { inspected = true },
    block: { name: toolName, kind: 'tool-result', content: [{ type: 'text', text: output }] },
  })
  const [display] = elements(card, 'p')
  assert.equal(display.children[0], message)
  assert.equal(display.props.dangerouslySetInnerHTML, undefined)
  assert.deepEqual([...elements(card, 'img')], [])
  const [raw] = elements(card, 'pre')
  assert.equal(raw.children[0], output)
  const [inspect] = elements(card, 'button')
  inspect.props.onClick()
  assert.equal(inspected, true)
})

test('a recorded incomplete intake result is labeled as waiting for input', () => {
  const toolRows = loadClient()
  const toolName = 'mcp__stc-orchestrator__stc_orch_prepare'
  const reply = { ok: false, error: { code: 'E_INTAKE_INCOMPLETE' }, user_message: '请补充链路速率。' }
  const card = toolRows.get(toolName)({
    phase: 'result',
    toolName,
    block: { content: [{ type: 'text', text: JSON.stringify(reply) }] },
  })
  assert.deepEqual([...elements(card, 'p')].map(({ children }) => children[0]), [
    '待补充', '请补充链路速率。',
  ])
})

test('the result card preserves report paths and falls back to raw transport errors', () => {
  const toolRows = loadClient()
  const toolName = 'mcp__stc-orchestrator__stc_orch_status'
  const render = toolRows.get(toolName)
  const report = 'C:\\离线演练\\output\\report.md'
  const result = {
    structuredContent: {
      ok: true, files: { toolkit_report: report }, user_message: '本次模拟运行已完成。',
    },
  }
  const card = render({
    phase: 'result',
    toolName,
    block: { content: [{ type: 'text', text: JSON.stringify(result) }] },
  })
  const [path] = elements(card, 'input')
  assert.equal([...elements(card, 'p')][0].children[0], '本次模拟运行已完成。')
  assert.equal(path.props.value, report)
  assert.equal(path.props.readOnly, true)
  let selected = false
  path.props.onFocus({ currentTarget: { select() { selected = true } } })
  assert.equal(selected, true)

  const failed = render({
    phase: 'result',
    toolName,
    block: {
      isError: true,
      error: { name: 'MCP', code: 'disconnected' },
      content: [{ type: 'text', text: '连接已断开' }],
    },
  })
  assert.equal([...elements(failed, 'p')][0].children[0], 'MCP disconnected')
  assert.equal([...elements(failed, 'pre')][0].children[0], '连接已断开')
  assert.deepEqual([...elements(failed, 'input')], [])
})
