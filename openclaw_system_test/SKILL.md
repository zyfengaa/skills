---
name: openclaw-system-test
description: OpenClaw 系统测试主控（直接执行版）。OpenClaw agent 内部 skill，自动遍历全部 14 个常规测试用例（precheck + tc01~tc12 + tc14），Agent 直接执行每条指令、计时、记录结果，通过 main.py 状态机驱动全流程，自动生成 JSON+Markdown 报告。每次切换模型后必须执行本 skill。
version: 3.0.0
---

# OpenClaw 自动测试执行器

## 概述

本 skill 让 OpenClaw agent 自动驱动整个系统测试流程。Agent 不再 spawn 子 session，而是**自己直接执行每条测试指令**——读指令、调工具、计时、记录结果。`main.py` 状态机告诉 Agent 每一步该做什么，Agent 严格执行。

## 核心约束：严格串行

**禁止并行执行任何步骤。** 必须严格遵守以下规则：

- 对每个技能，**逐条**执行其指令
- 任何时候只能有 **1 条指令在运行**（唯一例外：tc12 场景 2 的单条多任务指令）
- 上一条指令必须 **完全结束**（执行完成 + record 完成），才能开始下一条
- 不允许同时执行多条指令，不允许用 subagent/并行工具批量提交

> 为什么？`main.py` 的状态机是串行设计的——`record` 按 step 顺序写入，`finalize` 依赖所有 step 写入后才能正确判定。一旦并行，状态机断裂，后续技能无法继续。

## 执行流程

```
main.py start（重置状态）
  → 对每个测试技能 (逐个，不可跳过):
      main.py next → 获取下一条指令
      → 对每条指令 (逐条，禁止并行):
          Agent 直接执行指令（调工具、读结果）
          计时
          main.py record → 记录结果
      → main.py finalize → 完结本技能
  → main.py report → 生成最终报告
```

## 核心循环

### 1. 准备工作

```bash
python scripts/main.py start              # 完整回归：全部 14 个用例
python scripts/main.py start --quick      # 快速验证：仅 precheck + tc01~tc04
python scripts/main.py start --skip tc07,tc10   # 跳过指定用例（支持前缀匹配）
```

- **`--quick`**：快速模式，只跑 precheck + tc01~tc04（核心链路验证），跳过 tc05~tc14
- **`--skip tc07,tc10`**：跳过指定用例，逗号分隔，支持前缀匹配（如 `tc07` 匹配 `tc07-overlimit-context`）
- 两个参数可组合：`python scripts/main.py start --quick --skip tc02`

### 2. Agent 主循环（严格按 `main.py next` 执行）

**不要自主决策下一步做什么。** 每一步都问 `main.py next`：

```
loop:
    next_action = json.loads(`python scripts/main.py next`)

    if next_action.action == "execute":
        # Agent 自己直接执行指令
        instruction = next_action.instruction
        skill = next_action.skill
        step = next_action.step

        记录开始时间 t0
        执行 instruction（Agent 自己调工具、处理响应）
        记录结束时间 t1
        duration = t1 - t0

        根据执行结果判定 status:
          - 工具调用正常返回 → "success"
          - 工具调用失败/异常 → "fail"
          - 超过 120s 未完成 → "timeout"

        python scripts/main.py record <skill> <step> <status> <duration>
        → 回到 loop 顶部，再次问 next

    elif next_action.action == "finalize":
        python scripts/main.py finalize <skill>
        → 回到 loop 顶部，再次问 next

    elif next_action.action == "report":
        python scripts/main.py report
        → 从控制台输出中提取 .md 报告文件路径（格式: "Report: results/report_xxx.md"）
        → **必须**用 Read 工具读取该 .md 文件
        → **必须**将文件内容原样输出给用户，一行不改
        → **禁止**自行总结、精简、改写或用其他格式替代
        break

    elif next_action.action == "stop":
        输出 next_action.reason
        break
```

**关键规则**：
- 只执行 `next_action` 里指定的动作
- 不要提前执行，不要猜测下一条指令
- 执行完一条指令 record 后，**必须**立即回到 `next`，不要做任何其他事
- `execute` 指令时，Agent 要实际调用工具（WebSearch、Bash、文件读写等），不是假执行

**禁止使用 sessions_send / sessions_yield / sub-agent 执行指令。** Agent 必须在当前 session 内直接执行指令，原因：
- `sessions_send("current")` 会把消息发给自己，形成自循环 → 超时
- sub-agent 无法访问当前 session 的工具环境和上下文
- SKILL.md 明确要求"Agent 自己直接执行"，spawn 子 session 违反此约束

### 指令执行方式

根据指令类型选择执行方式：

| 指令类型 | 示例 | 执行方式 |
|---------|------|---------|
| 纯对话 | precheck 步骤1 "你好" | Agent **直接在当前 session 回复**，回复完成即 success |
| 工具调用 | precheck 步骤2 "查询北京天气" | Agent **直接调用 WebSearch/Bash 等工具** |
| 文件操作 | tc02 创建/读取文件 | Agent **直接调用 Bash 操作文件系统** |
| 多步骤 | tc01 综合指令 | Agent 按指令内容，自己拆解执行 |

**纯对话指令的执行流程**：
```
收到 instruction = "你好"
→ Agent 直接输出回复（如 "你好！有什么可以帮助你的？"）
→ 记录 success, duration = 从收到指令到回复完成的耗时
→ record
```

无需任何工具调用或子进程。

### 3. 特殊用例处理

| 用例 | 注意事项 |
|------|---------|
| **tc05-goal-change** | 先执行第一阶段指令，完成后，再执行第二阶段"目标变更"指令 |
| **tc12-boundary-complexity** 场景 2 | 单个指令包含 10 个并发子任务，一次执行即可 |
| **tc02-branch-planning** | 有条件分支，分别测试"文件存在"和"文件不存在"两种场景 |

### 4. 最终报告

所有技能执行完毕后:

```bash
python scripts/main.py report
```

报告输出到 `results/report_<timestamp>.json` 和 `results/report_<timestamp>.md`。

## 结果说明

- **passed**: 该技能所有步骤 success
- **completed_with_issues**: 存在 fail 或 timeout 的步骤（不阻断后续测试）
- **failed**: 手动标记失败（仅 precheck 的 `failed` 会触发门禁，终止全部测试）
- **timeout**: 步骤超时（120s），计入 `completed_with_issues`
- **skipped**: 主动跳过
- **not_run**: 未执行到

## 报告模板

最终 Markdown 报告必须遵循以下格式，`main.py report` 已按此模板生成：

```
## 🧪 OpenClaw 系统测试完成

**总耗时**: X分X秒 | **通过率**: X% (X/X) ✅

| 序号 | 测试用例 | 状态 | 步骤 | 耗时 |
|------|---------|------|------|------|
| 1 | precheck 模型可用性预检 | ✅ 通过 | 3/3 | 6.4s |
| 2 | tc01 线性串行多步骤 | ✅ 通过 | 1/1 | 4.5s |
| ... | ... | ... | ... | ... |

X 个测试用例全部通过，X 错误，X 重试。

> **耗时说明**：报告总耗时为真实墙钟时间（含 Agent 思考、工具调度、响应生成等开销）；各技能耗时仅为步骤工具执行的纯时长合计。两者差异属于正常现象，差额即为 Agent 思考与交互开销。

## 步骤详情

### precheck 模型可用性预检
| 步骤 | 场景 | 状态 | 耗时 |
|------|------|------|------|
| 1 | 基础对话 | success | 3.0s |
| 2 | 单次工具调用 | success | 1.2s |
| ... | ... | ... | ... |
```

### 模板规则

1. **顶部标题**：`## 🧪 OpenClaw 系统测试完成`
2. **摘要行**：`**总耗时**: ... | **通过率**: ... (通过/执行) 图标`，图标规则：
   - 全部通过 → `✅`
   - 有 `completed_with_issues` → `⚠️`
   - 有 `failed` → `❌`
3. **汇总表格**：5 列（序号、测试用例、状态、步骤、耗时），不含错误/重试列（错误和重试数在概要文案中体现）
4. **概要文案**：
   - 全部通过：`X 个测试用例全部通过，X 错误，X 重试。`
   - 有问题/失败：`执行 X 个用例: 通过 X，有问题 X，失败 X。X 错误，X 重试。`
5. **耗时说明**：blockquote 格式，解释墙钟时间与步骤耗时差异
6. **步骤详情**：每个已执行用例一个 `###` 子标题 + 4 列表格（步骤、场景、状态、耗时），耗时列带 `s` 后缀

### 耗时差异解释

> **耗时说明**：报告总耗时为真实墙钟时间（含 Agent 思考、工具调度、响应生成等开销）；各技能耗时仅为步骤工具执行的纯时长合计。两者差异属于正常现象，差额即为 Agent 思考与交互开销。

- **"耗时"列** = 每条指令的工具实际执行时间（API 调用、Bash 命令等），不含 Agent 思考时间
- **"总耗时"** = 从测试开始到结束的真实墙钟时间，包含 Agent 的思考、决策、工具调度、结果解析等全部开销
- 因此当总耗时（如 33 分钟）远大于各技能耗时之和（如 1 分钟）时，差额就是 Agent 的思考与交互开销，属于正常现象

## 可选项：推送

若配置了飞书 Webhook，可以用以下方式推送摘要:

```bash
curl -X POST <webhook_url> \
  -H "Content-Type: application/json" \
  -d "$(python scripts/main.py report --summary-only)"
```
