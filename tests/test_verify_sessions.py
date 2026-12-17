"""Check the DSH verifier without starting a browser, host or model."""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from verify import start  # noqa: E402


def test_verifier_launch_uses_batch_settings_and_only_persists_key_reference(
    tmp_path, monkeypatch, capsys,
):
    app = tmp_path / "another location" / "DeepSeek Harness.exe"
    app.parent.mkdir()
    app.touch()
    monkeypatch.setattr(start, "VERIFY", tmp_path)
    monkeypatch.setenv("STC_VERIFY_BATCH", "sample")
    monkeypatch.setenv("STC_VERIFY_PROVIDER", "example-ai")
    monkeypatch.setenv("STC_VERIFY_MODEL", "older")
    monkeypatch.setenv("STC_VERIFY_EFFORT", "high")
    monkeypatch.setenv("STC_VERIFY_DSH_EXE", str(app))
    monkeypatch.delenv("STC_VERIFY_KEY_ENV", raising=False)
    monkeypatch.setenv("EXAMPLE_AI_API_KEY", "test-credential-value")
    monkeypatch.setattr(sys, "argv", [
        "start.py", "--repo", "--model", "new-model", "--model-name", "New Model",
    ])

    def intercept(argv, **options):
        assert Path(argv[0]) == app
        assert options["env"]["EXAMPLE_AI_API_KEY"] == "test-credential-value"
        assert "test-credential-value" not in " ".join(argv)
        options["stdout"].write(b"http://127.0.0.1:1234\n")
        options["stdout"].flush()
        return SimpleNamespace(pid=1234)

    monkeypatch.setattr(subprocess, "Popen", intercept)
    start.main()
    run = tmp_path / "batches/sample"
    expected = json.loads((run / "model.json").read_text(encoding="utf-8"))
    assert expected == {"provider": "example-ai", "model": "new-model",
                        "reasoningEffort": "high", "displayName": "New Model"}
    rows = (run / "web.yml").read_text(encoding="utf-8").splitlines()
    assert json.loads(rows[0][2:])["config"]["providers"] == {
        "example-ai": {"apiKeyEnv": "EXAMPLE_AI_API_KEY"},
    }
    expected.pop("displayName")
    assert json.loads(rows[1][2:])["config"] == expected
    assert "test-credential-value" not in capsys.readouterr().out
    for path in run.rglob("*"):
        if path.is_file():
            assert b"test-credential-value" not in path.read_bytes()


def test_verify_requires_explicit_key_reference(monkeypatch):
    monkeypatch.delenv("NO_SUCH_VARIABLE", raising=False)
    with pytest.raises(SystemExit, match="launching environment"):
        start.model_patch({"provider": "sample"}, "NO_SUCH_VARIABLE")
    with pytest.raises(SystemExit, match="must name"):
        start.model_patch({"provider": "sample"}, "raw-key")


def test_learning_rate_session_preserves_first_export_and_retry_history():
    subprocess.run(
        ["node", "-e", """
const assert = require('node:assert/strict');
const { verifySession, modelMatches } = require('./scripts/verify/run_verify.cjs');
const expected = {provider: 'example-ai', model: 'new-model', reasoningEffort: 'high'};
assert.ok(modelMatches('New Model (High)', expected));
assert.ok(!modelMatches('New Model (Max)', expected));
assert.ok(!modelMatches('Other (High)', expected));
assert.ok(modelMatches('Other (High)', {...expected, displayName: 'Other'}));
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
  provider: expected.provider, model: expected.model, reasoning_effort: 'high',
  available_tools: ['skill', 'ask_user_question', 'stc_labs', 'stc_api', 'stc_methods',
    'stc_panic', 'stc_protocol', 'stc_rfc2544', 'stc_rfc2889', 'stc_status',
    'stc_stop', 'stc_traffic', 'list_mcp_resources'],
};
const turn = {
  request, status: 'completed', final_visible_text: 'offline', errors: [],
  retries: [{failure: {code: 429}}], calls: [{name: 'skill'}, ask, test],
};
const session = {preset: {testcenter_persona: true}, turns: [turn]};
const check = () => verifySession('25', session, expected);
assert.deepEqual(check().issues, []);
for (const key of Object.keys(expected)) {
  const issues = verifySession('25', session, {...expected, [key]: 'wrong'}).issues;
  assert.match(issues.join(' '), /unexpected provider, model or effort/);
}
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
