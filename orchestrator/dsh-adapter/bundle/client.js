window.__ModuleLoader__.load({
  id: '@local/stc-orchestrator-adapter',
  factory(require) {
    const { createElement: h } = require('react')
    const tools = [
      ['stc_orch_list_methods', '查看方法和台架'],
      ['stc_orch_ask', '澄清测试需求'],
      ['stc_orch_prepare', '准备测试用例'],
      ['stc_orch_run', '启动测试'],
      ['stc_orch_status', '查看测试状态'],
      ['stc_orch_stop', '停止测试'],
    ]
    const toolLabels = new Map(tools.map(([name, label]) => [`mcp__stc-orchestrator__${name}`, label]))

    const secondaryText = { color: 'var(--dsw-alias-label-secondary)', margin: '0.5em 0' }
    const rowStyle = {
      border: '1px solid var(--dsw-alias-border-l1)',
      borderRadius: 10,
      padding: '12px 16px',
    }
    const buttonStyle = {
      border: '1px solid var(--dsw-alias-border-l1)',
      borderRadius: 6,
      padding: '6px 10px',
      font: 'inherit',
      color: 'inherit',
      background: 'var(--dsw-alias-bg-layer-2)',
      cursor: 'pointer',
    }
    const resultTextStyle = { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', margin: '0.5em 0' }

    function ToolResult({ phase, block, toolName, inspect }) {
      const label = toolLabels.get(toolName) ?? 'TestCenter'
      if (phase !== 'result') {
        return h('p', { style: secondaryText }, `${label} · ${phase === 'preparing' ? '准备调用' : '运行中'}`)
      }

      // The DSH MCP client persists FastMCP's JSON text in the tool result's content blocks.
      const output = (block.content ?? []).map((item) =>
        item.type === 'text' ? item.text : JSON.stringify(item)).join('\n')
      let reply
      try {
        reply = JSON.parse(output)
        const structured = reply?.structuredContent
        if (structured && typeof structured === 'object' && !Array.isArray(structured)) {
          reply = structured
        }
      } catch {
        // Transport errors and older recorded tools can return plain text.
      }
      const message = [reply?.user_message, reply?.summary, reply?.error?.message]
        .find((value) => typeof value === 'string' && value.trim())
      const report = [reply?.files?.report, reply?.files?.toolkit_report]
        .find((value) => typeof value === 'string' && value.trim())
      const hostError = [block.error?.name, block.error?.code].filter(Boolean).join(' ')
      const failed = block.isError || reply?.ok === false
      const waitingForInput = !block.isError && reply?.error?.code === 'E_INTAKE_INCOMPLETE'
      const status = waitingForInput ? '待补充' : failed ? hostError || '工具返回错误' : ''

      return h('section', { style: rowStyle, 'aria-label': `TestCenter 工具回执 · ${label}` },
        h('strong', null, `TestCenter 工具回执 · ${label}`),
        status ? h('p', { style: secondaryText }, status) : null,
        message ? h('p', { style: resultTextStyle }, message) : null,
        report ? h('label', { style: { display: 'block', marginTop: '0.5em' } },
          '报告路径',
          h('input', {
            type: 'text',
            value: report,
            readOnly: true,
            style: { display: 'block', width: '100%', boxSizing: 'border-box', font: 'inherit' },
            onFocus: (event) => event.currentTarget.select(),
          }),
        ) : null,
        output ? h('details', { style: { marginTop: '0.5em' } },
          h('summary', null, '查看原始回执'),
          h('pre', { style: resultTextStyle }, output),
        ) : h('p', { style: secondaryText }, '没有记录工具输出。'),
        typeof inspect === 'function' ? h('button', {
          type: 'button',
          style: buttonStyle,
          onClick: inspect,
        }, '查看调用详情') : null,
      )
    }

    return {
      inject: ['slots'],
      apply(ctx) {
        ctx.slots.inject('tool.call.toolview', function* () {
          for (const key of toolLabels.keys()) {
            yield ctx.slots.register({ name: 'tool.call.toolview', key }, ToolResult)
          }
        })
      },
    }
  },
})
