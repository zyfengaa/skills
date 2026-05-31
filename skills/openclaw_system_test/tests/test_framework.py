"""Unit tests for the OpenClaw system test framework (main.py)."""

import json
import sys
import os
from pathlib import Path
from contextlib import redirect_stdout
import io

# Ensure scripts dir is importable
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
os.chdir(str(Path(__file__).parent.parent))

import main

TEST_CASES_DIR = Path("test-cases")
RESULTS_DIR = Path("results")


def cleanup():
    """Remove all result files before/after tests."""
    for p in RESULTS_DIR.glob("*_result.json"):
        p.unlink(missing_ok=True)
    state = RESULTS_DIR / "state.json"
    if state.exists():
        state.unlink()


def get_next() -> dict:
    """Call cmd_next and return parsed action."""
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_next()
    return json.loads(f.getvalue())


def do_record(skill: str, step: int, status: str = "success", duration: float = 1.0) -> dict:
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_record(skill, step, status, duration)
    return json.loads(f.getvalue())


def do_finalize(skill: str, status: str = None, total_duration: float = None) -> dict:
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_finalize(skill, status, total_duration)
    return json.loads(f.getvalue())


# ─── Parse Tests ──────────────────────────────────────────

def test_parse_precheck():
    """Precheck should parse 3 instructions."""
    insts = main.parse_instructions(TEST_CASES_DIR / "precheck")
    assert len(insts) == 3
    assert "你好" in insts[0]["text"]
    assert "天气" in insts[1]["text"]


def test_parse_tc01():
    """tc01 should parse 1 instruction (single multi-step)."""
    insts = main.parse_instructions(TEST_CASES_DIR / "tc01-linear-planning")
    assert len(insts) == 1
    assert "人工智能" in insts[0]["text"]


def test_parse_tc05():
    """tc05 should parse 2 phases (original + goal change)."""
    insts = main.parse_instructions(TEST_CASES_DIR / "tc05-goal-change")
    assert len(insts) == 2
    assert "出行建议" in insts[0]["text"]
    assert "景点推荐" in insts[1]["text"]


def test_parse_tc14():
    """tc14 should parse 3 rounds (full-width, emoji, HTML)."""
    insts = main.parse_instructions(TEST_CASES_DIR / "tc14-special-chars")
    assert len(insts) == 3


def test_parse_all_skills():
    """Every test case directory should parse at least 1 instruction."""
    for skill_dir in sorted(TEST_CASES_DIR.iterdir()):
        if skill_dir.is_dir():
            insts = main.parse_instructions(skill_dir)
            assert len(insts) >= 1, f"{skill_dir.name} parsed 0 instructions"


# ─── State Machine Tests ──────────────────────────────────

def test_start_resets_state():
    cleanup()
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_start()
    result = json.loads(f.getvalue())
    assert result["ok"] is True
    # cmd_start 应创建 state 文件并记录开始时间
    state_file = RESULTS_DIR / "state.json"
    assert state_file.exists()
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert "start_time" in state
    assert state["skill_index"] == 0


def test_next_returns_execute_first():
    cleanup()
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_start()
    action = get_next()
    assert action["action"] == "execute"
    assert action["skill"] == "precheck"
    assert action["step"] == 1


def test_record_then_finalize():
    cleanup()
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_start()

    # Execute and record all precheck steps
    for _ in range(3):
        action = get_next()
        assert action["action"] == "execute"
        r = do_record(action["skill"], action["step"], "success", 2.0)
        assert r["status"] == "success"

    # Finalize
    action = get_next()
    assert action["action"] == "finalize"
    r = do_finalize(action["skill"])
    assert r["status"] == "passed"


def test_precheck_gate_allows_completed_with_issues():
    """Precheck 'completed_with_issues' is allowed to continue (non-blocking)."""
    cleanup()
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_start()

    for step, status in [(1, "success"), (2, "fail")]:
        action = get_next()
        do_record("precheck", step, status, 1.0)

    action = get_next()
    assert action["action"] == "execute"
    do_record("precheck", 3, "fail", 1.0)

    action = get_next()
    assert action["action"] == "finalize"
    r = do_finalize("precheck")
    assert r["status"] == "completed_with_issues"

    # 'completed_with_issues' gate allows continue
    action = get_next()
    assert action["action"] in ("execute", "finalize", "report")


def test_precheck_gate_rejects_unknown_status():
    """If precheck finalize sets non-allowed status, next() should stop."""
    cleanup()
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_start()

    for s in range(1, 4):
        get_next()
        do_record("precheck", s, "success", 1.0)

    get_next()  # finalize
    r = do_finalize("precheck", status="failed")
    assert r["status"] == "failed"

    action = get_next()
    assert action["action"] == "stop"


def test_full_flow_one_skill():
    """Complete flow through one skill should produce correct summary."""
    cleanup()
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_start()

    skill = "precheck"
    steps = main.parse_instructions(TEST_CASES_DIR / skill)

    for inst in steps:
        action = get_next()
        assert action["action"] == "execute"
        do_record(skill, inst["step"], "success", inst["step"] * 1.5)

    action = get_next()
    assert action["action"] == "finalize"
    r = do_finalize(skill)
    assert r["status"] == "passed"

    # Verify result file
    result = main.load_skill_result(skill)
    assert result["status"] == "passed"
    assert len(result["steps"]) == len(steps)
    assert result["total_duration"] is not None


def test_tc05_two_phases():
    """tc05 should have 2 steps (phase 1 + phase 2)."""
    insts = main.parse_instructions(TEST_CASES_DIR / "tc05-goal-change")
    assert len(insts) == 2
    assert insts[0]["scenario"] == "第一阶段：原始指令"
    assert insts[1]["scenario"] == "第二阶段：目标变更"


# ─── Report Tests ─────────────────────────────────────────

def test_report_generation():
    """Report should generate valid JSON and Markdown."""
    cleanup()
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_start()

    # Run through precheck
    for s in range(1, 4):
        get_next()
        do_record("precheck", s, "success", 1.0)
    get_next()  # finalize
    do_finalize("precheck")

    # Generate report
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_report()
    output = f.getvalue()

    assert "JSON:" in output
    assert "Report:" in output

    # Read the generated markdown report
    report_files = list(RESULTS_DIR.glob("report_*.md"))
    assert len(report_files) >= 1

    report_md = report_files[-1].read_text(encoding="utf-8")
    assert "OpenClaw" in report_md
    assert "precheck" in report_md
    assert "通过" in report_md


# ─── Order Tests ─────────────────────────────────────────

def test_test_order_complete():
    """TEST_ORDER should contain all 14 test cases."""
    assert len(main.TEST_ORDER) == 14
    assert main.TEST_ORDER[0] == "precheck"
    assert main.TEST_ORDER[-1] == "tc14-special-chars"
    assert "tc01-linear-planning" in main.TEST_ORDER


# ─── Edge Case Tests ──────────────────────────────────────

def test_unknown_skill_returns_empty_parse():
    """Parsing a non-existent skill directory should return empty list."""
    insts = main.parse_instructions(TEST_CASES_DIR / "nonexistent")
    assert insts == []


# ─── New Feature Tests ────────────────────────────────────────

def test_retry_count_increments():
    """Re-recording the same step should increment retry_count."""
    cleanup()
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_start()

    main.cmd_record("precheck", 1, "success", 1.0)

    result = main.load_skill_result("precheck")
    assert result["retry_count"] == 0

    # Re-record same step — this is a retry
    main.cmd_record("precheck", 1, "success", 2.0)

    result = main.load_skill_result("precheck")
    assert result["retry_count"] == 1


def test_report_summary_only():
    """--summary-only should output pure JSON without generating files."""
    cleanup()
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_start()

    # Run precheck
    for s in range(1, 4):
        main.cmd_record("precheck", s, "success", 1.0)
    main.cmd_finalize("precheck")

    # Capture summary-only output
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_report(summary_only=True)
    output = f.getvalue()

    data = json.loads(output)
    assert "session" in data
    assert "results" in data
    assert data["session"]["executed"] == 1
    assert data["session"]["not_run"] == 13
    assert data["session"]["pass_rate"] == 100.0  # 1/1 executed


def test_pass_rate_excludes_not_run():
    """pass_rate should be based on executed skills, not total."""
    cleanup()
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_start()

    # Only run precheck (1 out of 14)
    for s in range(1, 4):
        main.cmd_record("precheck", s, "success", 1.0)

    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_finalize("precheck")

    # Report
    f = io.StringIO()
    with redirect_stdout(f):
        main.cmd_report(summary_only=True)
    data = json.loads(f.getvalue())

    assert data["session"]["total"] == 14
    assert data["session"]["executed"] == 1
    assert data["session"]["passed"] == 1
    assert data["session"]["failed"] == 0
    assert data["session"]["not_run"] == 13
    assert data["session"]["pass_rate"] == 100.0  # 1/1 = 100%, not 1/14 = 7.1%
