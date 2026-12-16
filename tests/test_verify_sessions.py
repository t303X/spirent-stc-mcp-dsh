"""Check the DSH verifier without starting a browser, host or model."""

import subprocess
from pathlib import Path


def test_learning_rate_session_preserves_first_export_and_retry_history():
    subprocess.run(
        ["node", "-e", """
const assert = require('node:assert/strict');
const { verifySession } = require('./scripts/verify/run_verify.cjs');
const ask = { name: 'ask_user_question', seq: 2, arguments: { questions: [{}, {}, {}] } };
const params = {
  test_type: 'addr_learning', ports: ['1/1', '1/2', '1/3'], monitor_port: '1/3',
  learning_rate: { min_fps: 1488, initial_fps: 1488, max_fps: 14880 },
  threshold: { metric: 'learning_fps', comparison: 'at_least', value: 2250 },
};
const test = { name: 'mcp__stc__stc_rfc2889', seq: 4, receipt: {
  state: 'exported', mode: 'offline', xml: 'config.xml', verdict: 'NOT_EVALUATED', params,
}};
const request = {
  provider: 'opencode-go', model: 'deepseek-v4.1-flash', reasoning_effort: 'max',
  available_tools: ['skill', 'ask_user_question', 'stc_labs', 'stc_api', 'stc_methods',
    'stc_panic', 'stc_protocol', 'stc_rfc2544', 'stc_rfc2889', 'stc_status',
    'stc_stop', 'stc_traffic', 'list_mcp_resources'],
};
const turn = {
  request, status: 'completed', final_visible_text: 'offline', errors: [],
  retries: [{failure: {code: 429}}], calls: [{name: 'skill'}, ask, test],
};
const check = () => verifySession('25', {preset: {testcenter_persona: true}, turns: [turn]});
assert.deepEqual(check().issues, []);
turn.status = 'open';
assert.ok(check().issues.length);
turn.status = 'completed';
turn.calls.splice(2, 0, {...ask, seq: 3, arguments: {questions: [{}, {}]}});
turn.calls.push(structuredClone(test));
delete params.threshold;
const result = check();
assert.deepEqual([result.asks, result.questions, result.exports], [2, 5, 2]);
assert.match(result.issues.join(' '), /repeated.*duplicate.*2250/);
"""],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
    )
