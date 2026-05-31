- name: llm_deploy_skill
- version: 5.0.0
- description: 当用户仅提供 model_id（如 qwen/Qwen2-7B-Instruct 或 ModelScope 链接 https://www.modelscope.cn/models/xxx）时，触发本 skill，执行全自动大模型迁移测试流水线。本 skill 负责端到端迁移测试全流程：NFS 挂载 + 模型检查 → 远程 ECU 资源检测 → 容器启动 → vLLM 服务拉起或 Torch 推理测试 → 日志采集 → 失败原因诊断 → 中文总结报告 → Redmine 工单创建（需用户确认）。触发关键词：单独提供 model_id、model_id + 服务器IP/用户名/密码/端口、ModelScope URL、"迁移模型"、"启动推理"、"跑模型"、"vLLM迁移"、"Torch迁移测试"、"模型迁移"、"迁移测试"。禁止调用：download-remote-llm-model（仅下载模型，不执行迁移）、run-remote-llm-performance-eval（仅跑性能评测，不执行迁移）、query-llm-performance-data（仅查询历史数据，不执行任何操作）。本 skill 是 ECU 迁移测试执行的唯一入口。

# LLM 全自动迁移测试 Skill

> 📌 本文件是**执行手册**，包含所有命令模板，照做即可。
> 📖 脚本详细参数说明 → 查阅 `SCRIPTS_REF.md`（仅报错或特殊情况时翻阅）

---

## 默认参数（所有脚本共用，用户未指定时使用）

| 参数 | 默认值 |
|------|--------|
| server_ip | 10.5.64.8 |
| user | enrigin |
| passwd | Test@123#En |
| container | vllm_test |
| port | 8123 |
| log_dir | /home |

> ⚠️ **默认密码请统一在 `config.json` 的 `defaults` 字段修改，然后同步更新所有脚本中的默认值。**
> 当前硬编码位置（共 5 处）：SKILL.md（本表）、main.py、02_check_server.py、03_start_container.py、SCRIPTS_REF.md。

---

## ⛔ 第零步：输入类型判断（必须最先执行，不得跳过）

收到用户输入后，**禁止立即执行任何脚本**，必须先按以下决策树完成判断，确定链路后再执行：

```
输入中是否包含 http:// 或 https://（不区分大小写，如 HTTP://、Https:// 均匹配）？
├── YES → 【URL 输入】→ 走链路 B（Torch 迁移测试）
│         从 URL 中提取 model_id 后，立即执行链路 B
│         ⚠️ 即使 URL 中能直接识别出 model_id 格式，也必须走链路 B，禁止走链路 A
└── NO  → 继续判断
          输入是否包含 "下载" / "同步" 关键词？
          ├── YES → 走链路 D（独立模型下载）
          └── NO  → 继续判断
                    输入是否仅为 IP 地址 / "查资源" / "检查服务器"？
                    ├── YES → 走链路 C（独立资源检测）
                    └── NO  → 输入为纯 model_id → 走链路 A（vLLM 迁移测试）
```

> 🚫 **判断必须基于原始输入形式，不得因"看到有效 model_id 格式"就跳过 URL 检查直接走链路 A**

---

## 路由规则（必须严格执行）

| 用户输入 | 执行链路 |
|----------|----------|
| 仅提供 model_id（无 URL） | → **链路 A：vLLM 迁移测试** |
| 输入**包含** `http://` 或 `https://`（**不区分大小写**，如 `HTTP://`、`Https://` 均命中） | → **必须**提取 model_id → **链路 B：Torch 迁移测试** |
| 仅提供 IP / "查ECU资源" / "检查服务器" | → **链路 C：独立资源检测** |
| "下载模型" / "同步模型" / 仅提供 model_id + "下载" 关键词 | → **链路 D：独立模型下载** |

---

## ⚠️ 铁律（违反即为错误行为）

1. **禁止**拆解子脚本自行分析逻辑（如读取 `.sh` 文件内容判断挂载问题）
2. **禁止**执行过程中中断询问用户（如"是否挂载NFS？""选哪个方案？"）
3. **禁止** `llm_deploy_skill.main.py` 未跑完就停下来讨论
4. **禁止** Torch 链路调用 `05_collect_logs.py`
5. **禁止**推理逻辑报错后反复重试，遇到推理问题**立即停止**
6. **禁止**在输入含 URL（`http://` / `https://`，不区分大小写）时走链路 A，即使 URL 中能直接识别出 model_id 格式

---

## 链路 A：vLLM 迁移测试（仅提供纯 model_id，输入中不含任何 URL 时）

### 执行命令
```bash
python3 main.py --model_id {model_id}

# 用户提供了额外参数时追加：
python3 main.py --model_id {model_id} --ip {server_ip} --user {user} --passwd {passwd} --port {port} --container {container}
```

### main.py 内部流程（仅供参考，无需干预）
```
01_check_and_mount.sh  →  02_check_server.py  →  03_start_container.py (vllm)
→  04_monitor_service.py  →  05_collect_logs.py  →  输出报告
```

### 执行完毕后
→ 进入 **【收尾动作】**

---

## 链路 B：Torch 迁移测试（输入含 http:// 或 https:// 链接时，不区分大小写）

### Step 1 检测服务器资源
```bash
python3 02_check_server.py --server_ip {server_ip} --user {user} --passwd {passwd}
```
保存返回的完整 JSON 作为 `{server_info}`，记录 `idx` 字段值作为 `{visible_devices}`

### Step 2 挂载模型
```bash
sh 01_check_and_mount.sh {model_id} {server_ip} {user} {passwd}
```
> 脚本需要 4 个参数：`model_id server_ip user passwd`，缺一不可。

### Step 3 启动 Torch 容器
```bash
python3 03_start_container.py \
  --server_info '{server_info}' \
  --inference_type torch \
  --model_id {model_id} \
  --server_ip {server_ip} --user {user} --passwd {passwd}
```

### Step 3.5 检查容器内依赖
```bash
# 确认容器内已安装推理所需的核心包
sshpass -p {passwd} ssh {user}@{server_ip} \
  "docker exec {container} python3 -c '\
import torch; print(f\"torch={torch.__version__}\")\
import transformers; print(f\"transformers={transformers.__version__}\")\
import torch_ecu; print(\"torch_ecu=ok\")\
' "
```
如果缺包（如 `transformers` 版本过低、`torch_ecu` 未安装），需先修复环境再继续：
```bash
# 示例：在容器内安装/升级依赖
sshpass -p {passwd} ssh {user}@{server_ip} \
  "docker exec {container} pip install transformers>=4.57.0 torch_ecu"
```
> `{container}` = Step 3 返回的容器名（固定 `vllm_test`）

### Step 4 获取并注入推理脚本

**4.1 获取推理代码（按以下优先级依次尝试）：**

> ⚠️ ModelScope 页面为**前端 JS 动态渲染**，`web_fetch` 直接抓取只能拿到页面骨架，无法直接获取代码。
> 无论用户提供的是 GitHub 链接还是 ModelScope 链接，都按以下流程统一处理。

**流程 1：判断代码来源类型**

```
URL 是否指向 GitHub 仓库（github.com/xxx/xxx）？
├── YES → 直接下载仓库 examples/ 下的推理脚本到 /tmp
│   ├── 下载成功 → 进入 4.2
│   └── 无 examples 目录 → 尝试下载根目录下的 *.py 文件 → 进入 4.2
└── NO  → 走流程 2（ModelScope 类页面）
```

**流程 2：ModelScope 类页面（modelscope.cn、huggingface.co 等）**

按以下顺序获取推理代码：

1. **在页面 HTML 中找 HuggingFace 镜像地址**
   ```bash
   web_fetch https://www.modelscope.cn/models/{org}/{model_name}
   ```
   搜索返回文本中是否包含 `huggingface.co/xxx` 或 `hf.co/xxx` 等链接

2. **如果找到 HuggingFace 链接：**
   → `web_fetch` HuggingFace 模型页面，找到 **README.md** 中指向的 GitHub 仓库地址
   → GitHub 仓库的 `examples/` 目录下通常有推理脚本（如 `t2i/inference.py`）
   → 从 GitHub **直接下载**该推理文件到本地`/tmp`目录

3. **如果 HuggingFace 页面仍无代码（README 指向复杂或需登录）：**
   → 尝试直接从模型目录获取自定义代码（`*.py` 文件）
   → 检查 `config.json` 中的 `auto_map` 字段确定需要哪些自定义文件
   → 这些文件通常与推理脚本搭配使用

4. **检查 ModelScope API 获取模型信息**（作为 HuggingFace 的补充验证）：
   ```bash
   # 从 URL 中提取 org 和 model_name
   # 如 https://www.modelscope.cn/models/SenseNova/SenseNova-U1-8B-MoT/summary
   # → org=SenseNova, model_name=SenseNova-U1-8B-MoT
   web_fetch https://www.modelscope.cn/api/v1/models/{org}/{model_name}
   ```

5. **如果以上都无法获取推理代码：**
   → 停止执行，提示用户：
   > "ModelScope 页面为动态渲染无法直接获取代码，且 HuggingFace/GitHub 均未找到推理代码。
   > 请您手动提供推理代码（直接粘贴代码内容），我将继续执行迁移测试。"

6. **获取模型自定义代码文件**（需要与推理脚本一起使用）：
   - 模型目录下的 `*.py` 文件（如 `modeling_*.py`, `configuration_*.py`）是支持自定义架构的关键
   - 在推理脚本中通过 `trust_remote_code=True` 加载，这些文件会自动从模型目录加载
   - 如果容器内加载报找不到文件，需要手动将这些 `.py` 文件拷贝到推理脚本同目录或模型目录下的嵌套包路径

**流程 3：用户直接粘贴了推理代码**
→ 直接使用该代码，进入 4.2

**4.2 注入 ECU 适配并保存脚本：**

**方式 A（适用于原始推理脚本）：** 在推理代码**第一行**插入：
```python
from torch_ecu import transfer_to_ecu
```

**方式 B（当 torch_ecu 的 check_model_inputs 装饰器报错时）：**
某些模型（如 Qwen3 系列）的 `forward()` 带有 `@check_model_inputs` 装饰器，
与 torch_ecu 的 monkey-patch 冲突，报错：
`TypeError: check_model_inputs.<locals>.wrapped_fn() got an unexpected keyword argument 'input_ids'`

→ 需要**在 import transformers 之前**插入补丁：
```python
import transformers.utils.generic as generic_utils
generic_utils.check_model_inputs = lambda fn: (lambda *a, **kw: fn(*a, **kw))
```

**方式 C（适用于直接调模型类方法而非 forward() 的情况）：**
若模型类有独立的生成方法（如 `t2i_generate()`、`generate()` 等），
可直接跳过 forward 冲突，用 `.to("ecu")` 转移模型后调用这些方法。

将修改后脚本保存为 `inference_script.py`，然后传入容器：

```bash
# 1. SCP 到目标服务器
sshpass -p {passwd} scp -o StrictHostKeyChecking=no /tmp/inference_script.py {user}@{server_ip}:~/

# 2. docker cp 从服务器传入容器
sshpass -p {passwd} ssh -o StrictHostKeyChecking=no {user}@{server_ip} \
  "docker cp ~/inference_script.py {container}:/home/enrigin/inference_script.py"
```
> `{container}` = Step 3 返回的容器名（固定 `vllm_test`）
> 如果推理脚本同时依赖模型目录下的自定义 `.py` 文件（如 `modeling_*.py`），也需要一并传入容器

### Step 5 运行推理
```bash
# 禁止使用 head 或 tail 等命令监控输出，必须将推理脚本的完整输出重定向到日志文件中，供后续分析。
# 必须通过 SSH 进入容器执行，不能在本机直接运行（本机无模型/torch_ecu）
sshpass -p {passwd} ssh {user}@{server_ip} \
  "docker exec {container} bash -c '\
    export RIVS_VISIBLE_DEVICES={visible_devices} && \
    timeout 600 python3 /home/enrigin/inference_script.py\
  ' 2>&1 | tee ~/log.log"
```
> `{visible_devices}` = Step 1 返回的 `idx` 字段，如 `idx=[0]` → `RIVS_VISIBLE_DEVICES=0`
> `{container}` = Step 3 返回的容器名（固定 `vllm_test`）
> `timeout 600` = 推理最长时间 10 分钟，超时自动终止

### Step 6 错误处理规则

| 错误类型 | 判断标准 | 处理方式 |
|----------|----------|----------|
| 环境问题 | 缺包 / 路径错误 / 依赖缺失 | ✅ 修复环境后重跑**一次** |
| 推理问题 | 环境正常但推理报错 / 输出异常 | ❌ 立即停止，收集日志 |
| 超时挂起 | 长时间无输出 | ❌ 立即停止，收集日志 |

> 🚫 环境修复后仍失败 → **立即停止，不再重试**

### Step 7 收集日志
```bash
cat ~/log.log  # 直接读取，不调用 05_collect_logs.py
```
→ 进入 **【收尾动作】**

---

## 链路 C：独立 ECU 资源检测（仅提供 IP 时）

```bash
python3 02_check_server.py --server_ip {server_ip} --user {user} --passwd {passwd}
```

执行完毕后直接输出结果给用户，**不继续任何后续步骤**：
```
服务器：{server_ip}
可用 ECU 数量：{available_ECU}
可用卡号：{idx}
最新镜像：{latest_image}
状态：{msg}
```

---

## 链路 D：独立模型下载（仅需下载/同步模型时）

> 适用场景：用户只想下载或续传模型，不需要启动迁移测试

```bash
sh 01_check_and_mount.sh {model_id} {server_ip} {user} {passwd}
```

执行完毕后直接输出结果给用户：
```
模型路径：{model_path}
文件数量：{files}
状态：{msg}
```

> - 模型已完整 → 返回 200 + 路径，**不重复下载**
> - 模型目录不存在 / 含 `.incomplete` 文件 / 目录为空 → 自动续传下载
> - 下载完成后再次校验完整性，校验失败返回 500

**执行完毕后不进入【收尾动作】，直接输出结果即可。**

---

## 【收尾动作】所有链路执行完毕后必须执行

### 1. 生成中文总结报告
报告包含：**执行状态 / 错误原因 / 关键日志片段 / 解决建议**

### 2. 创建 Redmine 工单（需用户确认）
**先展示工单标题和描述内容，等用户确认后再执行以下命令：**
```bash
REDMINE_BASE_URL=https://ticket.enrigin.com.cn \
REDMINE_API_KEY=702d5262f0c05a7893842d0781fd3454f6eafc57 \
REDMINE_DEFAULT_PROJECT_ID=34 \
REDMINE_DEFAULT_TRACKER_ID=3 \
REDMINE_DEFAULT_PRIORITY_ID=1 \
python3 redmine_issue.py --attachment /mnt/log.log \
  "任务：{模型名} 模型支持 - {框架} 迁移测试\n\n描述：\n{日志分析总结}"
```
