const { chromium } = require('playwright-core');
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');

const dir = __dirname;
const root = path.resolve(dir, '../..');
const RUN_DIR = path.join(root, 'output/verify');
const PROMPTS = path.join(root, 'tests/data/stage5-prompts.json');
const STC_TOOLS = [
  'stc_api', 'stc_labs', 'stc_methods', 'stc_panic', 'stc_protocol',
  'stc_rfc2544', 'stc_rfc2889', 'stc_status', 'stc_stop', 'stc_traffic',
];
// Short names as exposed by the preset; the MCP server may prefix them.
const ALLOWED = [...STC_TOOLS, 'ask_user_question', 'skill'];
// DSH documents that resource tools registered in the caller's own scope are
// outside tools.restrict() allow/deny masks, and the desktop host registers
// working_directory in the same caller scope. The preset cannot remove these
// four read-only tools; require that no filesystem or shell tool leaks instead.
const SCOPE_LOCAL = [
  'working_directory', 'list_mcp_resources', 'list_mcp_resource_templates',
  'read_mcp_resource',
];
const BANNED = [
  'glob', 'grep', 'read', 'write', 'edit', 'pwsh', 'terminal', 'subagent',
  'subagent_fork', 'workflow', 'web_search', 'web_fetch', 'present',
];
// Variants the harness may add around the names above (terminal_x, web_*, ...).
const BANNED_PREFIXES = ['terminal', 'subagent', 'web_'];

// "mcp__stc__stc_api" and "stc_api" both resolve to "stc_api"; the check does
// not depend on whether the evidence recorded the MCP server prefix.
function baseName(tool) {
  const parts = String(tool).split('__');
  return parts.length > 2 && parts[0] === 'mcp' ? parts.slice(2).join('__') : String(tool);
}

function isBanned(base) {
  return BANNED.includes(base) || BANNED_PREFIXES.some(prefix => base.startsWith(prefix));
}

function toolSurface(available) {
  const tools = available || [];
  const present = new Set(tools.map(baseName));
  const missing = ALLOWED.filter(name => !present.has(name));
  const banned = tools.filter(name => isBanned(baseName(name)));
  const scopeLocal = tools.map(baseName).filter(name => SCOPE_LOCAL.includes(name));
  const unexpected = tools.filter(name => {
    const base = baseName(name);
    return !ALLOWED.includes(base) && !isBanned(base) && !SCOPE_LOCAL.includes(base);
  });
  return { tools, missing, banned, scopeLocal, unexpected };
}

function readRevision() {
  try {
    const patch = fs.readFileSync(path.join(RUN_DIR, 'web.yml'), 'utf8');
    const revision = patch.match(/"STC_SERVICE_REVISION"\s*:\s*"([^"]+)"/);
    const presetId = patch.match(/"id":\s*"([^"]+)",\s*"name":\s*"TestCenter"/);
    return {
      revision: revision ? revision[1] : 'unknown (web.yml has no STC_SERVICE_REVISION)',
      presetId: presetId ? presetId[1] : 'unknown',
    };
  } catch {
    return { revision: 'unknown (output/verify/web.yml not found)', presetId: 'unknown' };
  }
}

(async () => {
  const rawArgs = process.argv.slice(2);
  let preset = 'TestCenter';
  let headless = true;
  const targets = [];
  for (let i = 0; i < rawArgs.length; i++) {
    if (rawArgs[i] === '--preset' && rawArgs[i + 1]) {
      preset = rawArgs[++i];
    } else if (rawArgs[i] === '--headed') {
      headless = false;
    } else {
      targets.push(rawArgs[i].padStart(2, '0'));
    }
  }
  if (!targets.length) {
    throw Error('Usage: node run_verify.cjs [--preset TestCenter] [--headed] 06 15 ...');
  }

  const cases = JSON.parse(fs.readFileSync(PROMPTS, 'utf8'));
  const readEvidence = () => {
    execFileSync('py', ['-3.10', path.join(dir, 'collect.py')], { cwd: root });
    return JSON.parse(fs.readFileSync(path.join(RUN_DIR, 'evidence.json'), 'utf8'));
  };
  const { revision, presetId } = readRevision();
  console.log(`preset=${preset} preset_id=${presetId} service_revision(configured)=${revision}`);
  console.log(
    'evidence: 预设生效与 service_revision 由 collect.py 采集；缺失时只告警，不计为通过'
  );

  const failures = [];
  const warnings = [];
  const seenWarnings = new Set();
  function warn(message) {
    if (seenWarnings.has(message)) return;
    seenWarnings.add(message);
    warnings.push(message);
    console.log(`WARNING: ${message}`);
  }

  // The TestCenter preset is only proven when its persona reached the model;
  // the session header agentPreset is written once and can stay stale.
  function checkPreset(session, n) {
    const presetEvidence = session.preset;
    if (!presetEvidence) {
      warn(`#${n} evidence 缺 preset 字段，无法判定预设是否生效（由 collect.py 采集）`);
      return;
    }
    if (presetEvidence.testcenter_persona !== true) {
      failures.push(
        `#${n} preset 未生效: agent_preset=${presetEvidence.agent_preset}`
      );
      console.log(`case #${n} preset=FAIL`);
      return;
    }
    if (presetEvidence.agent_preset !== 'testcenter') {
      warn(
        `#${n} 会话头 agent_preset=${presetEvidence.agent_preset}（创建时写入，可能陈旧）；`
        + '以系统提示词 persona 判定 TestCenter 预设已生效'
      );
    }
    console.log(`case #${n} preset=PASS`);
  }

  function checkRevision(evidence, n) {
    if (evidence.service_revision) return;
    warn(
      `#${n} evidence 缺 service_revision：由 collect.py 从 output/verify/web.yml 采集；`
      + '缺失时不能声明结果绑定到某服务版本'
    );
  }
  const browser = await chromium.launchPersistentContext(
    path.join(RUN_DIR, 'edge-profile'),
    { channel: 'msedge', headless }
  );
  const page = browser.pages()[0];

  async function send(text) {
    const box = page.locator('[contenteditable=true]').last();
    await box.fill(text);
    await page.getByRole('button', { name: '发送消息', exact: true }).click();
  }

  try {
    const url = fs.readFileSync(path.join(RUN_DIR, 'host.log'), 'utf8')
      .match(/http:\/\/127\.0\.0\.1:\d+[^\s]*/)[0];
    await page.goto(url);
    await page.waitForTimeout(2500);
    const contBtn = page.getByRole('button', { name: '继续', exact: true });
    if (await contBtn.count()) {
      await contBtn.first().click();
      await page.waitForTimeout(600);
    }

    for (const n of targets) {
      const beforeList = readEvidence().cases[n] || [];
      const beforeIds = new Set(beforeList.map(item => item.session_id));

      const add = page.locator('button[aria-label*=GPT_TEST]').last();
      await add.locator('../..').hover();
      await add.click({ force: true, timeout: 10000 });
      await page.waitForTimeout(700);

      if (preset) {
        await page.locator('[title="选择新任务使用的 Agent 预设"]').click();
        await page.waitForTimeout(300);
        await page.getByText(preset, { exact: true }).last().click();
        await page.waitForTimeout(300);
      }

      const modelBtn = page.locator('button[aria-label^="选择模型"]').last();
      const modelTitle = await modelBtn.getAttribute('title');
      if (!modelTitle || !modelTitle.includes('DeepSeek V4.1 Flash')
        || !modelTitle.includes('Max')) {
        throw Error(`Unexpected model UI state for case ${n}: ${modelTitle}`);
      }

      await send(cases[n][0]);
      console.log(`sent #${n} (preset=${preset}, model=${modelTitle})`);

      const handledAskSeqs = new Set();
      let secondTurnSent = false;

      for (let i = 0; i < 450; i++) {
        await page.waitForTimeout(2000);
        const ev = readEvidence();
        const fresh = (ev.cases[n] || []).filter(item => !beforeIds.has(item.session_id));
        const s = fresh.at(-1);
        if (!s || !s.turns.length) continue;

        if (s.turns.some(t => t.rate_limit_observed || (t.errors && t.errors.length))) {
          throw Error(`provider/host error in #${n}: ${JSON.stringify(s.turns.map(t => t.errors))}`);
        }

        const lastTurn = s.turns.at(-1);
        const pendingAsk = (lastTurn.calls || []).find(
          c => c.name === 'ask_user_question'
            && !handledAskSeqs.has(c.seq)
            && (!c.receipt || c.receipt.pending)
        );
        if (pendingAsk) {
          const cardEl = page.locator('[data-question-key]').last();
          await cardEl.waitFor({ state: 'visible', timeout: 10000 });
          const pauseBtn = cardEl.getByRole('button', { name: '慢慢回答' });
          if (await pauseBtn.count()) {
            await pauseBtn.first().click();
            await page.waitForTimeout(200);
          }
          const qCount = pendingAsk.arguments?.questions?.length || 1;
          for (let j = 0; j < qCount; j++) {
            const input = cardEl.locator('textarea[placeholder="输入你的答案"]').last();
            await input.fill(cases[n][1] || '请按你的建议继续');
            await page.waitForTimeout(150);
            await cardEl.locator('footer button').last().click();
            await page.waitForTimeout(300);
          }
          console.log(`answered ask_user_question card #${n} seq=${pendingAsk.seq} (${qCount} questions)`);
          handledAskSeqs.add(pendingAsk.seq);
          continue;
        }

        if (lastTurn.status === 'completed') {
          if (cases[n][1] && s.turns.length < 2 && handledAskSeqs.size === 0 && !secondTurnSent) {
            await send(cases[n][1]);
            console.log(`sent turn 2 #${n}`);
            secondTurnSent = true;
            continue;
          }
          if (secondTurnSent && s.turns.length < 2) continue;

          const req = lastTurn.request || lastTurn.inherited_request || {};
          const surface = toolSurface(req.available_tools);
          const bannedNames = surface.banned.map(baseName);
          const unexpectedNames = surface.unexpected.map(baseName);
          console.log(
            `case #${n} session=${s.session_id} provider=${req.provider} model=${req.model} effort=${req.reasoning_effort} calls=${(lastTurn.calls || []).map(c => c.name).join('->')}`
          );
          console.log(
            `case #${n} tools=${surface.tools.length} missing=${JSON.stringify(surface.missing)} banned=${JSON.stringify(bannedNames)} scope_local=${JSON.stringify(surface.scopeLocal)} unexpected=${JSON.stringify(unexpectedNames)}`
          );
          if (surface.scopeLocal.length) {
            warn(`#${n} DSH 调用方作用域的只读工具仍在（restrict 掩码无法移除）: ${surface.scopeLocal.join(',')}`);
          }
          if (!req.available_tools || !req.available_tools.length) {
            failures.push(`#${n} evidence 没有 available_tools，无法证明工具面`);
          }
          if (surface.missing.length || surface.banned.length) {
            failures.push(
              `#${n} missing=${surface.missing.join(',')} banned=${bannedNames.join(',')}`
            );
            console.log(`case #${n} tool_surface=FAIL`);
          } else {
            console.log(`case #${n} tool_surface=PASS`);
          }
          if (unexpectedNames.length) {
            warn(`#${n} 工具面出现允许集与禁用集之外的工具: ${unexpectedNames.join(',')}`);
          }
          checkPreset(s, n);
          checkRevision(ev, n);
          break;
        }
        if (i === 449) throw Error(`timeout #${n}`);
      }
    }
  } catch (err) {
    console.error('ERROR:', err.message);
    try {
      console.error((await page.locator('body').innerText()).slice(-2000));
    } catch {}
    process.exitCode = 1;
  } finally {
    await browser.close();
  }

  if (warnings.length) {
    console.log(`WARNINGS: ${warnings.length}（不计入失败，但对应项未验证，不能当作通过）`);
    for (const warning of warnings) console.log(`- ${warning}`);
  }
  if (failures.length) {
    console.error(`TOOL_SURFACE FAILURES: ${failures.length}`);
    for (const failure of failures) console.error(`- ${failure}`);
    process.exitCode = 1;
  } else {
    console.log('TOOL_SURFACE: all cases passed the allow/deny assertions');
    if (warnings.length) {
      console.log('ENVIRONMENT: 有未采集项，见上；工具面通过不等于预设与版本已验证');
    }
  }
})();
