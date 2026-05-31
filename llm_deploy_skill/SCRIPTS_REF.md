# SCRIPTS_REF.md — 脚本参数参考手册

> 📌 本文件是**查阅手册**，仅在报错、参数不确定或特殊情况时翻阅。
> 正常执行流程请看 `SKILL.md`。

---

## 01_check_and_mount.sh

### 三台机器角色

| 机器 | 地址 | 说明 |
|------|------|------|
| 本机 | - | 龙虾所在服务器，运行本脚本 |
| NFS 存储服务器 | 10.5.64.2 | 专用大容量存储，存放所有模型文件，**不是普通业务机器** |
| 目标机器 | 10.5.64.8（默认） | 有 ECU 显卡资源，执行模型迁移测试 |

### 两阶段执行逻辑

**阶段一（本机本地执行，无需 SSH）：**
1. 本机挂载 `10.5.64.2:/models` → `/mnt`
2. 直接执行 `modelscope download`（**自带完整性校验 + 断点续传**）
   - 模型已完整 → 自动跳过，无需手动判断
   - 模型不完整 → 自动续传，无需手动判断
3. 卡死监控：本地 `du` 检测文件大小，连续无变化超过 `STALL_TIMEOUT` 秒则终止并报错

> ✅ 不再使用 `.incomplete` / 文件数量 等手动完整性判断，完全依赖 modelscope 自身校验机制

**阶段二（SSH 到目标机器执行）：**
1. SSH 连通性预检
2. 目标机器挂载 `10.5.64.2:/models` → `/mnt`（`sudo su - root` 执行）
3. 验证挂载生效，供后续容器读取模型

```bash
sh 01_check_and_mount.sh {model_id} [{server_ip}] [{user}] [{passwd}]
```

| 参数 | 位置 | 默认值 | 说明 |
|------|------|--------|------|
| model_id | $1 | 必填 | 如 qwen/Qwen2-7B-Instruct |
| server_ip | $2 | 10.5.64.8 | 目标机器 IP（ECU 服务器） |
| user | $3 | enrigin | 目标机器 SSH 用户名（无 sudo 直接权限，脚本内部 sudo su - root） |
| passwd | $4 | Test@123#En | 目标机器 SSH 密码 |

### 内置卡死检测参数（脚本顶部可调整）

| 参数 | 默认值 | 说明 |
|------|--------|------|
| STALL_TIMEOUT | 120s | 文件大小无变化超过此时间判定卡死 |
| CHECK_INTERVAL | 15s | 每隔多少秒检查一次文件大小 |

### 返回码

| code | 含义 |
|------|------|
| 200 | 两阶段全部完成（含 files 文件数、target_server 目标机器 IP） |
| 201 | 进行中（挂载中 / 下载进度实时输出） |
| 500 | 本机 NFS 挂载失败 / modelscope 下载失败 / 下载卡死 / 目标机器 SSH 失败 / 目标机器挂载失败 |

> 卡死时返回示例：
> `{"code":500,"msg":"[阶段一] 下载卡死 120s 已终止，已下载 1234567 bytes，请检查网络后重试"}`
>
> 两阶段成功返回示例：
> `{"code":200,"msg":"完成","model_path":"/mnt/qwen/Qwen2-7B-Instruct","files":16,"target_server":"10.5.64.8"}`
---

## 02_check_server.py

功能：SSH 远程检测服务器 ECU 可用资源（使用率 <80%），获取最新 all_in_one_x86 镜像
> ✅ 当默认目标服务器：10.5.64.8， 没有可用ECU资源时，要即使向用户询问其他服务器信息如：--server_ip {ip} --user {user} --passwd {passwd}
```bash
python3 02_check_server.py --server_ip {ip} --user {user} --passwd {passwd}
```

| 参数 | 默认值 | 说明 |
|------|--------|------|
| --server_ip | 10.5.64.8 | 目标服务器 IP |
| --user | enrigin | SSH 登录用户名 |
| --passwd | Test@123#En | SSH 登录密码 |

返回字段：

| 字段 | 说明 |
|------|------|
| code | 200 = 成功 |
| server_ip | 检测的服务器地址 |
| available_ECU | 可用 ECU 数量（使用率 <80%）|
| idx | 可用 ECU 卡号列表，如 [0, 1] |
| latest_image | 最新 all_in_one_x86 镜像完整名称 |
| msg | 状态描述 |

---

## 03_start_container.py

功能：清理旧容器，启动新容器，识别模型量化格式（AWQ/MoE），支持 vllm / torch / none 三种模式

```bash
python3 03_start_container.py \
  --server_info '{server_info}' \
  --inference_type {vllm|torch|none} \
  --model_id {model_id} \
  --server_ip {ip} --user {user} --passwd {passwd}
```

| 参数 | 默认值 | 说明 |
|------|--------|------|
| --server_info | 必填 | 02 脚本输出的完整 JSON |
| --inference_type | none | vllm=启动vLLM服务 / torch=仅启动容器 / none=仅启动容器 |
| --model_id | Qwen/Qwen3-14B | 模型 ID |
| --server_ip | 10.5.64.8 | 服务器 IP |
| --user | enrigin | SSH 用户名 |
| --passwd | Test@123#En | SSH 密码 |

固定值：容器名 `vllm_test`，端口 `8123`，模型路径自动匹配（10.5.64.2 用 /models，否则用 /mnt）

返回字段：

| 字段 | 说明 |
|------|------|
| code | 200 = 启动成功 |
| container | 固定 vllm_test |
| port | 固定 8123 |
| inference_type | 当前推理方式 |
| tips | torch 模式下返回进入容器的命令 |

---

## 04_monitor_service.py

功能：循环检测 vLLM 服务健康状态，每 5 秒一次，最长等待 120 秒
检测地址：`http://127.0.0.1:8123/v1/models`，响应含 `data` 字段则判定正常

```bash
python3 04_monitor_service.py \
  --server_ip {ip} --user {user} --passwd {passwd} \
  --container {container} --port {port}
```

| 参数 | 默认值 | 说明 |
|------|--------|------|
| --server_ip | 10.5.64.8 | 服务器 IP |
| --user | enrigin | SSH 用户名 |
| --passwd | Test@123#En | SSH 密码 |
| --container | vllm_test | 容器名称 |
| --port | 8123 | 服务端口 |

返回码：200 = 服务正常 / 500 = 120 秒超时

---

## 05_collect_logs.py

> ⚠️ 仅适用于 **vLLM 链路**，Torch 链路禁止调用

功能：远程拉取容器日志，自动识别 CUDA 失败 / 显存不足 / 端口占用 / 引擎崩溃

```bash
python3 05_collect_logs.py \
  --model_id {model_id} --log_dir {log_dir} \
  --server_ip {ip} --user {user} --passwd {passwd} \
  --container {container}
```

| 参数 | 默认值 | 说明 |
|------|--------|------|
| --server_ip | 10.5.64.8 | 服务器 IP |
| --user | enrigin | SSH 用户名 |
| --passwd | Test@123#En | SSH 密码 |
| --container | vllm_test | 容器名称 |
| --model_id | Qwen/Qwen3-14B | 模型 ID |
| --log_dir | /home/enrigin/logs | 本地日志目录 |

返回字段：

| 字段 | 说明 |
|------|------|
| code | 200 = 拉取成功（成功时调用） / 500 = 拉取失败（失败时调用） |
| error | CUDA初始化失败 / 显存不足 / 端口占用 / 引擎崩溃 / 未知错误（仅失败时存在） |
| log | 日志文件完整路径 |

> 拉取完成后自动清理容器，释放资源。



