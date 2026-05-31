#!/usr/bin/env python3
"""
OpenClaw 系统测试工具模块 — Agent 驱动版

不再有主循环和 input()，改为纯工具函数 + CLI 入口。
供 OpenClaw Agent 调用:  python scripts/main.py <command> <args>
"""
# Windows UTF-8 兼容
import sys
if sys.platform == "win32" and sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf-8"):
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import json
import sys
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
TEST_CASES_DIR = BASE_DIR / "test-cases"
RESULTS_DIR = BASE_DIR / "results"
STATE_FILE = RESULTS_DIR / "state.json"

TEST_ORDER = [
    "precheck",
    "tc01-linear-planning",
    "tc02-branch-planning",
    "tc03-parallel-planning",
    "tc04-dag-planning",
    "tc05-goal-change",
    "tc06-critical-context",
    "tc07-overlimit-context",
    "tc08-noise-context",
    "tc09-cross-session",
    "tc10-retry-storm",
    "tc11-boundary-context",
    "tc12-boundary-complexity",
    "tc14-special-chars",
]

SKILL_DISPLAY = {
    "precheck": "precheck 模型可用性预检",
    "tc01-linear-planning": "tc01 线性串行多步骤",
    "tc02-branch-planning": "tc02 分支条件判断",
    "tc03-parallel-planning": "tc03 并行子步骤",
    "tc04-dag-planning": "tc04 复杂DAG依赖",
    "tc05-goal-change": "tc05 中途目标变更",
    "tc06-critical-context": "tc06 多轮精度退化",
    "tc07-overlimit-context": "tc07 长链稳定性",
    "tc08-noise-context": "tc08 噪声干扰",
    "tc09-cross-session": "tc09 跨轮次复用",
    "tc10-retry-storm": "tc10 重试风暴",
    "tc11-boundary-context": "tc11 超长工具链",
    "tc12-boundary-complexity": "tc12 复杂度边界",
    "tc14-special-chars": "tc14 特殊字符编码",
}

STATUS_ICON = {
    "passed": "✅ 通过",
    "completed_with_issues": "⚠️ 有问题",
    "failed": "❌ 失败",
    "timeout": "❌ 超时",
    "skipped": "⏭ 跳过",
    "not_run": "— 未执行",
}


def _format_duration(seconds):
    if seconds is None:
        return "-"
    if seconds < 60:
        return f"{seconds:.1f}s"
    m, s = divmod(int(seconds), 60)
    return f"{m}分{s}秒"


def _status_icon(status):
    return STATUS_ICON.get(status, status)


# ─── 解析 ───────────────────────────────────────────────

def parse_instructions(skill_dir: Path) -> list[dict]:
    """从技能目录的 Markdown 文件中解析出可执行指令列表。"""
    md_files = list(skill_dir.glob("*.md"))
    if not md_files:
        return []
    skill_file = md_files[0]

    content = skill_file.read_text(encoding="utf-8")
    lines = content.split("\n")

    in_steps = False
    steps_section = []
    for line in lines:
        if line.strip().startswith("## ") and "执行步骤" in line.strip():
            in_steps = True
            continue
        if in_steps:
            if line.strip().startswith("## "):
                break
            steps_section.append(line)

    instructions = []
    current_scenario = ""
    current_text = []

    for line in steps_section:
        stripped = line.strip()

        if stripped.startswith("### "):
            if current_text:
                text = "\n".join(current_text).strip()
                if text:
                    instructions.append({
                        "step": len(instructions) + 1,
                        "text": text,
                        "scenario": current_scenario,
                    })
                current_text = []
            current_scenario = stripped.replace("### ", "").strip()
            continue

        if stripped == "---":
            if current_text:
                text = "\n".join(current_text).strip()
                if text:
                    instructions.append({
                        "step": len(instructions) + 1,
                        "text": text,
                        "scenario": current_scenario,
                    })
                current_text = []
            continue

        if not stripped or stripped.startswith("|") or stripped.startswith("**"):
            continue
        if stripped.startswith("观测"):
            continue
        if stripped.startswith("（") and stripped.endswith("）"):
            continue

        current_text.append(stripped)

    if current_text:
        text = "\n".join(current_text).strip()
        if text:
            instructions.append({
                "step": len(instructions) + 1,
                "text": text,
                "scenario": current_scenario,
            })

    return instructions


# ─── 结果读写 ───────────────────────────────────────────

def _skill_result_path(skill_name: str) -> Path:
    return RESULTS_DIR / f"{skill_name}_result.json"


def load_skill_result(skill_name: str) -> dict:
    """读取已有结果，不存在则返回空结构。"""
    path = _skill_result_path(skill_name)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {
        "skill": skill_name,
        "status": "running",
        "start_time": datetime.now().isoformat(),
        "steps": [],
        "total_duration": None,
        "tool_error_count": 0,
        "retry_count": 0,
    }


def save_skill_result(skill_name: str, data: dict):
    """写入单技能结果。"""
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = _skill_result_path(skill_name)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


# ─── Agent 调用的 CLI 命令 ──────────────────────────────

def cmd_parse(skill_name: str):
    """解析指定技能的指令列表，输出 JSON。"""
    skill_dir = TEST_CASES_DIR / skill_name
    if not skill_dir.exists():
        print(json.dumps({"error": f"skill_dir not found: {skill_name}"}))
        return
    instructions = parse_instructions(skill_dir)
    print(json.dumps(instructions, ensure_ascii=False, indent=2))


# ─── 状态机 ──────────────────────────────────────────────

def _new_state() -> dict:
    return {
        "skill_index": 0,
        "start_time": datetime.now().isoformat(),
        "status": "running",
    }


def _load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return _new_state()


def _save_state(state: dict):
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def cmd_start():
    """重置全部结果，初始化状态机，记录开始时间。

    支持参数（从 sys.argv 解析，放在 "start" 之后）：
      --quick         : 快速模式，仅执行 precheck + tc01~tc04
      --skip X,Y,Z    : 跳过指定测试（支持前缀匹配，如 tc07 匹配 tc07-overlimit-context）
    """
    # 解析 --quick 和 --skip
    args = sys.argv[2:]  # "python main.py start --quick" → args = ["--quick"]
    quick = False
    skip_raw = []

    i = 0
    while i < len(args):
        if args[i] == '--quick':
            quick = True
        elif args[i] == '--skip' and i + 1 < len(args):
            i += 1
            skip_raw.extend(s.strip() for s in args[i].split(','))
        i += 1

    # 解析别名：tc07 → tc07-overlimit-context
    resolved_skip = set()
    for name in skip_raw:
        if name in TEST_ORDER:
            resolved_skip.add(name)
        else:
            matches = [t for t in TEST_ORDER if t.startswith(name)]
            resolved_skip.update(matches)

    # --quick 跳过 tc05~tc14（保留 precheck + tc01~tc04）
    QUICK_KEEP = {
        "precheck", "tc01-linear-planning", "tc02-branch-planning",
        "tc03-parallel-planning", "tc04-dag-planning",
    }
    if quick:
        resolved_skip.update(t for t in TEST_ORDER if t not in QUICK_KEEP)

    # 清空上次结果
    for p in RESULTS_DIR.glob("*_result.json"):
        p.unlink()

    # 预创建跳过用例的结果文件（状态机自动跳过 status != "running" 的项）
    for name in resolved_skip:
        skipped_result = {
            "skill": name,
            "status": "skipped",
            "start_time": datetime.now().isoformat(),
            "steps": [],
            "total_duration": None,
            "tool_error_count": 0,
            "retry_count": 0,
            "end_time": datetime.now().isoformat(),
        }
        save_skill_result(name, skipped_result)

    state = _new_state()
    state["skip_list"] = sorted(resolved_skip)
    _save_state(state)

    active_count = len(TEST_ORDER) - len(resolved_skip)
    skip_count = len(resolved_skip)
    if skip_count > 0:
        msg = f"已重置，将执行 {active_count} 个用例（跳过 {skip_count} 个）"
    else:
        msg = "全部已重置，从 precheck 开始"
    print(json.dumps({"ok": True, "message": msg}))


def cmd_next():
    """
    状态机：告诉 agent 下一步该做什么。
    agent 必须严格按照输出执行，不要自己做决策。
    """
    state = _load_state()
    skill_index = state["skill_index"]

    # ── 所有技能已跑完 → report ──
    if skill_index >= len(TEST_ORDER):
        print(json.dumps({"action": "report"}))
        return

    skill_name = TEST_ORDER[skill_index]
    result = load_skill_result(skill_name)
    instructions = parse_instructions(TEST_CASES_DIR / skill_name)

    # ── 当前技能已 finalize（status 不是 running）→ 检查门禁，进下一个技能 ──
    if result["status"] != "running":
        # precheck 门禁：只有 passed / completed_with_issues 允许继续
        if skill_name == "precheck" and result["status"] not in ("passed", "completed_with_issues"):
            print(json.dumps({
                "action": "stop",
                "reason": f"precheck 未通过 (status={result['status']})，终止测试",
            }))
            return

        # 进下一个技能
        state["skill_index"] = skill_index + 1
        _save_state(state)
        cmd_next()  # 递归，返回下一个技能的第一个 action
        return

    # ── 找第一个未记录的步骤 ──
    recorded_steps = {s["step"] for s in result["steps"]}
    for inst in instructions:
        if inst["step"] not in recorded_steps:
            print(json.dumps({
                "action": "execute",
                "skill": skill_name,
                "step": inst["step"],
                "instruction": inst["text"],
                "scenario": inst.get("scenario", ""),
            }, ensure_ascii=False))
            return

    # ── 所有步骤已记录但未 finalize → 让 agent finalize ──
    if result["status"] == "running":
        print(json.dumps({
            "action": "finalize",
            "skill": skill_name,
        }))
        return

    # fallback（不应到达这里）
    print(json.dumps({"action": "done"}))


def cmd_record(skill_name: str, step_index: int, status: str,
               duration_s: float, session_key: str = "",
               error_msg: str = ""):
    """记录单步执行结果。"""
    data = load_skill_result(skill_name)

    is_error_status = status in ("timeout", "fail")

    # 查找已有记录，判断是否需要调整 error_count
    step_found = False
    for i, s in enumerate(data["steps"]):
        if s["step"] == step_index:
            prev_was_error = s["status"] in ("timeout", "fail")
            # error_count 调整: fail→success 减回去, success→fail 加上
            if prev_was_error and not is_error_status:
                data["tool_error_count"] = max(0, data["tool_error_count"] - 1)
            elif not prev_was_error and is_error_status:
                data["tool_error_count"] += 1

            data["steps"][i] = {
                "step": step_index,
                "status": status,
                "duration_s": round(duration_s, 2),
                "session_key": session_key,
                "error_msg": error_msg,
            }
            data["retry_count"] += 1
            step_found = True
            break

    if not step_found:
        data["steps"].append({
            "step": step_index,
            "status": status,
            "duration_s": round(duration_s, 2),
            "session_key": session_key,
            "error_msg": error_msg,
        })
        if is_error_status:
            data["tool_error_count"] += 1

    save_skill_result(skill_name, data)
    print(json.dumps({"ok": True, "skill": skill_name, "step": step_index, "status": status}))


def cmd_finalize(skill_name: str, status: str = None, total_duration: float = None):
    """完成一个技能，写入最终状态。"""
    data = load_skill_result(skill_name)
    step_statuses = [s["status"] for s in data["steps"]]

    if status:
        data["status"] = status
    elif all(s == "success" for s in step_statuses):
        data["status"] = "passed"
    elif any(s in ("timeout", "fail") for s in step_statuses):
        data["status"] = "completed_with_issues"
    else:
        data["status"] = "completed"

    if total_duration is not None:
        data["total_duration"] = round(total_duration, 2)
    elif data["steps"]:
        data["total_duration"] = round(sum(s["duration_s"] for s in data["steps"]), 2)

    data["end_time"] = datetime.now().isoformat()
    save_skill_result(skill_name, data)
    print(json.dumps({"ok": True, "skill": skill_name, "status": data["status"]}))


def cmd_pending():
    """列出尚未完成的技能。"""
    pending = []
    for name in TEST_ORDER:
        path = _skill_result_path(name)
        if not path.exists():
            pending.append(name)
        else:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("status") in ("running", None):
                pending.append(name)
    print(json.dumps(pending, ensure_ascii=False))


def cmd_result(skill_name: str):
    """输出单个技能的当前结果。"""
    data = load_skill_result(skill_name)
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_report(summary_only: bool = False):
    """汇总所有结果，生成最终报告（JSON + Markdown）。summary_only 仅输出纯 JSON。"""
    results = []
    for name in TEST_ORDER:
        path = _skill_result_path(name)
        if path.exists():
            results.append(json.loads(path.read_text(encoding="utf-8")))
        else:
            results.append({
                "skill": name,
                "status": "not_run",
                "steps": [],
                "total_duration": None,
                "tool_error_count": 0,
                "retry_count": 0,
            })

    total = len(results)
    passed = sum(1 for r in results if r["status"] == "passed")
    completed_with_issues = sum(1 for r in results if r["status"] == "completed_with_issues")
    failed = sum(1 for r in results if r["status"] in ("failed", "timeout"))
    skipped = sum(1 for r in results if r["status"] == "skipped")
    not_run = sum(1 for r in results if r["status"] == "not_run")

    executed = total - not_run - skipped

    # 从 state 读取会话开始时间，计算总耗时
    session_start = None
    if STATE_FILE.exists():
        try:
            state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            session_start = state.get("start_time")
        except (json.JSONDecodeError, OSError):
            pass

    total_duration = None
    if session_start:
        try:
            start_dt = datetime.fromisoformat(session_start)
            total_duration = round((datetime.now() - start_dt).total_seconds(), 2)
        except (ValueError, TypeError):
            pass

    session = {
        "session_id": datetime.now().strftime("%Y%m%d_%H%M%S"),
        "start_time": session_start,
        "end_time": datetime.now().isoformat(),
        "total_duration": total_duration,
        "total": total,
        "executed": executed,
        "passed": passed,
        "completed_with_issues": completed_with_issues,
        "failed": failed,
        "skipped": skipped,
        "not_run": not_run,
        "pass_rate": round(passed / executed * 100, 1) if executed > 0 else 0,
    }

    data = {"session": session, "results": results}

    if summary_only:
        print(json.dumps(data, ensure_ascii=False))
        return

    # JSON
    json_path = RESULTS_DIR / f"report_{session['session_id']}.json"
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"JSON: {json_path}")

    # Markdown
    dur_str = _format_duration(session["total_duration"])
    error_total = sum(r.get("tool_error_count", 0) for r in results)
    retry_total = sum(r.get("retry_count", 0) for r in results)

    if failed > 0:
        overall_icon = "❌"
    elif completed_with_issues > 0:
        overall_icon = "⚠️"
    else:
        overall_icon = "✅"

    report_lines = [
        "## 🧪 OpenClaw 系统测试完成",
        "",
        f"**总耗时**: {dur_str} | **通过率**: {session['pass_rate']}% ({session['passed']}/{session['executed']}) {overall_icon}",
        "",
        "| 序号 | 测试用例 | 状态 | 步骤 | 耗时 |",
        "|------|---------|------|------|------|",
    ]

    for idx, r in enumerate(results, 1):
        skill_name = r["skill"]
        display = SKILL_DISPLAY.get(skill_name, skill_name)
        status = _status_icon(r["status"])

        # 总步骤数（解析测试用例）
        skill_dir = TEST_CASES_DIR / skill_name
        total_steps = len(parse_instructions(skill_dir)) if skill_dir.exists() else 0
        recorded = len(r.get("steps", []))
        steps_str = f"{recorded}/{total_steps}" if r["status"] not in ("not_run", "skipped") else "-"

        duration = _format_duration(r.get("total_duration"))
        dur_val = "-" if r["status"] in ("not_run", "skipped") else duration

        report_lines.append(
            f"| {idx} | {display} | {status} | {steps_str} | {dur_val} |"
        )

    report_lines.append("")

    # 概要文案
    skip_note = f"（跳过 {skipped} 个）" if skipped > 0 else ""

    if failed == 0 and completed_with_issues == 0:
        report_lines.append(
            f"{session['executed']} 个测试用例全部通过，{error_total} 错误，{retry_total} 重试。{skip_note}"
        )
    else:
        parts = []
        if passed > 0:
            parts.append(f"通过 {passed}")
        if completed_with_issues > 0:
            parts.append(f"有问题 {completed_with_issues}")
        if failed > 0:
            parts.append(f"失败 {failed}")
        report_lines.append(
            f"执行 {executed} 个用例: {'，'.join(parts)}。{error_total} 错误，{retry_total} 重试。{skip_note}"
        )

    report_lines.append("")

    # 耗时差异说明
    report_lines.append(
        "> **耗时说明**：报告总耗时为真实墙钟时间"
        "（含 Agent 思考、工具调度、响应生成等开销）；"
        "各技能耗时仅为步骤工具执行的纯时长合计。"
        "两者差异属于正常现象，差额即为 Agent 思考与交互开销。"
    )
    report_lines.append("")

    # 步骤详情
    report_lines.append("## 步骤详情")
    for r in results:
        if not r.get("steps"):
            continue
        display = SKILL_DISPLAY.get(r["skill"], r["skill"])
        report_lines.append(f"\n### {display}")
        report_lines.append("| 步骤 | 场景 | 状态 | 耗时 |")
        report_lines.append("|------|------|------|------|")
        for s in r["steps"]:
            scenario = s.get("scenario", "-") or "-"
            report_lines.append(
                f"| {s['step']} | {scenario} | "
                f"{s['status']} | {s.get('duration_s', '-')}s |"
            )

    md_path = json_path.with_suffix(".md")
    md_path.write_text("\n".join(report_lines), encoding="utf-8")
    print(f"Report: {md_path}")


def cmd_reset(skill_name: str = None):
    """删除已有结果，重置测试。"""
    if skill_name:
        path = _skill_result_path(skill_name)
        if path.exists():
            path.unlink()
            print(f"Reset: {skill_name}")
    else:
        count = 0
        for path in RESULTS_DIR.glob("*_result.json"):
            path.unlink()
            count += 1
        print(f"Reset all: {count} files deleted")


# ─── CLI ────────────────────────────────────────────────

def main():
    if len(sys.argv) < 2:
        print("Usage: python main.py <command> [args...]")
        print("Commands: start, next, parse, record, finalize, pending, result, report, reset")
        return

    cmd = sys.argv[1]
    args = sys.argv[2:]

    if cmd == "parse":
        if not args:
            print('{"error": "need skill_name"}')
            return
        cmd_parse(args[0])

    elif cmd == "record":
        if len(args) < 4:
            print('{"error": "need: skill_name step_index status duration_s [session_key] [error_msg]"}')
            return
        cmd_record(args[0], int(args[1]), args[2], float(args[3]),
                   args[4] if len(args) > 4 else "",
                   args[5] if len(args) > 5 else "")

    elif cmd == "finalize":
        if not args:
            print('{"error": "need skill_name [status]"}')
            return
        cmd_finalize(args[0], args[1] if len(args) > 1 else None,
                     float(args[2]) if len(args) > 2 else None)

    elif cmd == "pending":
        cmd_pending()

    elif cmd == "result":
        if not args:
            print('{"error": "need skill_name"}')
            return
        cmd_result(args[0])

    elif cmd == "report":
        summary_only = len(args) > 0 and args[0] == "--summary-only"
        cmd_report(summary_only=summary_only)

    elif cmd == "reset":
        cmd_reset(args[0] if args else None)

    elif cmd == "start":
        cmd_start()

    elif cmd == "next":
        cmd_next()

    else:
        print(f'{{"error": "unknown command: {cmd}"}}')


if __name__ == "__main__":
    main()
