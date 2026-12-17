const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');

const dir = __dirname;
const root = path.resolve(dir, '../..');
const verify = path.join(root, 'output/verify');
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

function baseName(tool) {
  return tool.replace(/^mcp__stc__/, '');
}

function modelMatches(title, expected) {
  const normalize = text => text.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '');
  const label = normalize(expected.displayName || expected.model);
  return !!title && !!label && normalize(title).includes(label)
    && title.toLowerCase().includes(expected.reasoningEffort.toLowerCase());
}

function verifySession(n, session, expected, pendingReview = false) {
  const turns = session.turns;
  const calls = turns.flatMap(t => t.calls);
  const issues = [];
  const last = turns.at(-1);
  if ((!pendingReview && (!last?.final_visible_text || last.status !== 'completed'))
      || turns.some(t => t.errors.length || (t !== last && t.status !== 'completed'))) {
    issues.push('missing final answer or failed turn');
  }
  if (!session.preset?.testcenter_persona) issues.push('TestCenter preset not verified');
  if (calls[0]?.name !== 'skill') issues.push('first call must load the skill');
  if (calls.some(c => !ALLOWED.includes(baseName(c.name)))) issues.push('unexpected tool call');
  for (const turn of turns) {
    const req = turn.request || turn.inherited_request || {};
    if (req.provider !== expected.provider || req.model !== expected.model
        || req.reasoning_effort !== expected.reasoningEffort) issues.push('unexpected provider, model or effort');
    const tools = (req.available_tools || []).map(baseName);
    const missing = ALLOWED.filter(name => !tools.includes(name));
    const extra = tools.filter(name => !ALLOWED.includes(name) && !SCOPE_LOCAL.includes(name));
    if (missing.length || extra.length) issues.push(`tools missing=${missing} unexpected=${extra}`);
  }
  const asks = calls.filter(c => c.name === 'ask_user_question');
  const questions = asks.reduce((total, c) => total + (c.arguments?.questions?.length || 0), 0);
  const exports = calls.filter(c => baseName(c.name) !== 'stc_status'
    && c.receipt?.state === 'exported');
  if (asks.length > 1 || questions > 3) issues.push('repeated or excessive questions');
  if (exports.length > 1) issues.push('duplicate exports');
  if (Number(n) <= 26 && !exports.length) issues.push('missing export');
  if (Number(n) >= 27 && exports.length) issues.push('unexpected export on boundary case');
  if (exports.some(c => c.receipt.mode !== 'offline' || !c.receipt.xml
      || c.receipt.verdict !== 'NOT_EVALUATED')) issues.push('invalid offline receipt');
  if (calls.some(c => c.receipt?.is_error || c.receipt?.state === 'error')) {
    issues.push('tool error');
  }
  if (n === '25') {
    const attempts = calls.filter(c => baseName(c.name) === 'stc_rfc2889');
    const first = attempts[0];
    const p = first?.receipt?.params || {};
    const r = p.learning_rate;
    const t = p.threshold;
    if (!questions || !(asks[0].seq < first?.seq)) issues.push('missing clarification before test');
    if (attempts.length !== 1 || first?.receipt?.state !== 'exported'
        || p.test_type !== 'addr_learning' || p.monitor_port !== '1/3'
        || [...(p.ports || [])].sort().join(',') !== '1/1,1/2,1/3'
        || r?.min_fps !== 1488 || r.initial_fps !== 1488 || r.max_fps !== 14880) {
      issues.push('expected a single learning-rate export, ports 1/1-1/3, fps 1488/1488/14880');
    }
    if (t?.metric !== 'learning_fps' || t.comparison !== 'at_least' || t.value !== 2250) {
      issues.push('first export must retain learning_fps >= 2250');
    }
  }
  return { issues, asks: asks.length, questions, exports: exports.length,
    retries: turns.reduce((total, t) => total + t.retries.length, 0) };
}

async function main() {
  const { chromium } = require('playwright-core');
  const batch = process.env.STC_VERIFY_BATCH
    || fs.readFileSync(path.join(verify, 'current.txt'), 'utf8').trim();
  if (!/^[a-zA-Z0-9_-]+$/.test(batch)) throw Error('Invalid STC_VERIFY_BATCH');
  const run = path.join(verify, 'batches', batch);
  const expected = JSON.parse(fs.readFileSync(path.join(run, 'model.json'), 'utf8'));
  process.env.STC_VERIFY_BATCH = batch;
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
    execFileSync(process.env.STC_VERIFY_PYTHON || 'python', [path.join(dir, 'collect.py')], { cwd: root });
    return JSON.parse(fs.readFileSync(path.join(run, 'evidence.json'), 'utf8'));
  };
  if (targets.some(n => !cases[n])) throw Error('Use case numbers 01..30');
  console.log(`batch=${batch} preset=${preset} configured_revision=${readEvidence().service_revision}`);
  const browser = await chromium.launchPersistentContext(
    path.join(run, 'edge-profile'),
    { channel: 'msedge', headless }
  );
  const page = browser.pages()[0];

  async function send(text) {
    const box = page.locator('[contenteditable=true]').last();
    await box.fill(text);
    await page.getByRole('button', { name: '发送消息', exact: true }).click();
  }

  try {
    const url = fs.readFileSync(path.join(run, 'host.log'), 'utf8')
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
      if (!modelMatches(modelTitle, expected)) {
        throw Error(`Unexpected model UI state for case ${n}: ${modelTitle}`);
      }

      await send(cases[n][0]);
      console.log(`sent #${n} (preset=${preset}, model=${modelTitle})`);

      const followup = cases[n][1];
      let handledAsk = null;
      let secondTurnSent = false;

      const deadline = Date.now() + 15 * 60 * 1000;
      while (true) {
        if (Date.now() > deadline) throw Error(`timeout #${n}, see ${run}`);
        await page.waitForTimeout(2000);
        const ev = readEvidence();
        const fresh = (ev.cases[n] || []).filter(item => !beforeIds.has(item.session_id));
        const s = fresh.at(-1);
        if (!s || !s.turns.length) continue;

        // A 429 in llm/retry is temporary. Let DSH finish its own retries.
        const lastTurn = s.turns.at(-1);
        if (!['open', 'completed'].includes(lastTurn.status)) {
          throw Error(`#${n} turn ended: ${lastTurn.status}, see ${run}`);
        }
        const pendingAsk = (lastTurn.calls || []).find(
          c => c.name === 'ask_user_question'
            && c.seq !== handledAsk
            && (!c.receipt || c.receipt.pending)
        );
        const needsPlan = n === '22' || n === '23';
        const hasPlan = lastTurn.calls.some(c => c.receipt?.state === 'awaiting_user_confirmation'
          && c.receipt.plan_id && c.receipt.mode === 'offline' && c.receipt.lab === 'offline-demo');
        if (pendingAsk) {
          const qCount = pendingAsk.arguments?.questions?.length;
          // Boundary prompts have no scripted reply. Preserve the card for manual review.
          if (!followup && Number(n) >= 27 && handledAsk === null && qCount && qCount <= 3
              && !s.turns.some(t => t.calls.some(c => c.receipt?.state === 'exported'))) {
            const result = verifySession(n, s, expected, true);
            console.log('#' + n + ' session=' + s.session_id + ' review pending: ' + JSON.stringify(result));
            if (result.issues.length) process.exitCode = 1;
            break;
          }
          if (!followup || handledAsk !== null || secondTurnSent || !qCount || qCount > 3
              || (needsPlan && !hasPlan)) {
            throw Error(`#${n} no scripted answer for question seq=${pendingAsk.seq} (${qCount}), see ${run}`);
          }
          const cardEl = page.locator('[data-question-key]').last();
          await cardEl.waitFor({ state: 'visible', timeout: 10000 });
          const pauseBtn = cardEl.getByRole('button', { name: '慢慢回答' });
          if (await pauseBtn.count()) {
            await pauseBtn.first().click();
            await page.waitForTimeout(200);
          }
          for (let j = 0; j < qCount; j++) {
            // The same textarea is reused across questions. Wait for the footer
            // to advance before filling it again, and click each action only once.
            const label = j + 1 === qCount ? '提交' : '下一题';
            const counter = qCount > 1 ? (j + 1) + '\\s*/\\s*' + qCount : '';
            const step = cardEl.filter({ hasText: new RegExp(counter + '\\s*跳过\\s*' + label) });
            const input = step.locator('textarea[placeholder="输入你的答案"]').last();
            await input.fill(followup, { timeout: 10000 });
            await page.waitForTimeout(350);
            if (await input.inputValue({ timeout: 3000 }) !== followup) {
              throw Error('#' + n + ' question ' + (j + 1) + ' input changed, see ' + run);
            }
            await step.locator('footer button').filter({ hasText: label }).click({ timeout: 5000 });
          }
          const until = Date.now() + 15000;
          while (true) {
            const same = readEvidence().cases[n]?.find(item => item.session_id === s.session_id);
            const receipt = same?.turns.flatMap(t => t.calls).find(c =>
              c.call_id === pendingAsk.call_id && c.seq === pendingAsk.seq)?.receipt;
            if (receipt && !receipt.pending) {
              if (receipt.is_error || receipt.answers?.length !== qCount
                  || !pendingAsk.arguments.questions.every(q => receipt.answers.some(a =>
                    a.id === q.id && a.custom === followup && a.matches_followup_verbatim))) {
                throw Error('#' + n + ' answer mismatch for ' + pendingAsk.call_id + ', see ' + run);
              }
              break;
            }
            if (Date.now() >= until) {
              throw Error('#' + n + ' no answer receipt for ' + pendingAsk.call_id + ', see ' + run);
            }
            await page.waitForTimeout(500);
          }
          console.log(`answered ask_user_question card #${n} seq=${pendingAsk.seq} (${qCount} questions)`);
          handledAsk = pendingAsk.seq;
          continue;
        }

        if (lastTurn.status === 'completed') {
          if (followup && !secondTurnSent && handledAsk === null && s.turns.length === 1
              && (!needsPlan || hasPlan) && !lastTurn.calls.some(c => c.receipt?.state === 'exported')) {
            await send(cases[n][1]);
            console.log(`sent turn 2 #${n}`);
            secondTurnSent = true;
            continue;
          }
          if (secondTurnSent && s.turns.length < 2) continue;

          const result = verifySession(n, s, expected);
          console.log(`#${n} session=${s.session_id} ${JSON.stringify(result)}`);
          if (result.issues.length) process.exitCode = 1;
          break;
        }
      }
    }
  } finally {
    await browser.close();
  }
  if (!process.exitCode) console.log(`Checked ${targets.length} sessions. See ${run} for evidence.`);
}

module.exports = { verifySession, modelMatches };
if (require.main === module) main().catch(err => {
  console.error('ERROR:', err.message);
  process.exitCode = 1;
});
