"""Lifecycle lint tests (offline, no chassis)."""
from __future__ import annotations

from stc_toolkit import lint


def _rules(script: str) -> set[str]:
    return {item["rule"] for item in lint.lint_tcl(script)}


def test_clean_script_has_no_warnings():
    script = "\n".join([
        "set hProject [stc::create project]",
        "set hPort [stc::create port -under $hProject -location //1.1.1.1/1/1]",
        "stc::config $hPort -Location //1.1.1.1/1/1",
        "stc::apply",
        "stc::perform GeneratorStart -GeneratorList $hPort",
    ])
    assert lint.lint_tcl(script) == []


def test_generator_start_before_apply_warns():
    script = "\n".join([
        "set hProject [stc::create project]",
        "stc::perform GeneratorStart -GeneratorList $hProject",
    ])
    assert "start-before-apply" in _rules(script)


def test_unknown_handle_warns():
    assert "config-unknown-handle" in _rules("stc::config $ghost -Name x")


def test_create_without_parent_warns():
    assert "create-without-parent" in _rules(
        "set hSb [stc::create StreamBlock]")


def test_config_after_last_apply_warns():
    script = "\n".join([
        "set hProject [stc::create project]",
        "set hPort [stc::create port -under $hProject]",
        "stc::apply",
        "stc::config $hPort -Name x",
    ])
    assert "config-after-apply" in _rules(script)


def test_subscribe_before_apply_is_allowed():
    script = "\n".join([
        "set hProject [stc::create project]",
        "stc::subscribe -Parent $hProject -configType Analyzer "
        "-resultType AnalyzerPortResults",
        "stc::apply",
    ])
    assert lint.lint_tcl(script) == []


def test_streamblock_without_explicit_load_warns():
    script = "\n".join([
        "set hProject [stc::create project]",
        "set hPort [stc::create port -under $hProject]",
        "set hSb [stc::create StreamBlock -under $hPort -FixedFrameLength 128]",
        "stc::apply",
    ])
    assert "streamblock-without-load" in _rules(script)


def test_streamblock_with_load_unit_is_clean():
    script = "\n".join([
        "set hProject [stc::create project]",
        "set hPort [stc::create port -under $hProject]",
        "set hSb [stc::create StreamBlock -under $hPort -FixedFrameLength 128]",
        "stc::config $hSb -Load 100 -LoadUnit PERCENT_LINE_RATE",
        "stc::apply",
    ])
    assert "streamblock-without-load" not in _rules(script)
