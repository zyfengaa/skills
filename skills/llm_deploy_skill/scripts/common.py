"""
llm_deploy_skill 公共工具模块
统一 SSH 执行、日志、错误码定义
"""
import subprocess
import logging
import sys
from typing import Optional, Any

# ===================== 错误码定义 =====================
CODE_OK = 200
CODE_IN_PROGRESS = 201
CODE_ERROR = 500

# ===================== 日志 =====================
def setup_logger(name: str = "deploy") -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S"
    ))
    logger.addHandler(handler)
    return logger

LOG = setup_logger()

# ===================== SSH 执行 =====================
def ssh(server_ip: str, user: str, passwd: str, cmd: str, timeout: int = 15) -> str:
    """SSH 远程执行命令，返回 stdout。超时/失败返回空字符串。
    用 base64 编码绕过引号嵌套地狱。"""
    import base64
    b64 = base64.b64encode(cmd.encode()).decode()
    full_cmd = (
        f"sshpass -p '{passwd}' ssh -o StrictHostKeyChecking=no "
        f"-o LogLevel=ERROR -o ConnectTimeout=10 "
        f"{user}@{server_ip} 'echo {b64} | base64 -d | bash' 2>/dev/null"
    )
    try:
        r = subprocess.check_output(
            full_cmd, shell=True, timeout=timeout, stderr=subprocess.DEVNULL
        )
        return r.decode("utf-8", errors="ignore").strip()
    except subprocess.TimeoutExpired:
        return "__TIMEOUT__"
    except subprocess.CalledProcessError:
        return ""
    except Exception:
        return ""

def ssh_exec_raw(server_ip: str, user: str, passwd: str, cmd: str) -> None:
    """后台执行 SSH 命令，不等待结果（用于 docker run -d 等）"""
    import base64
    b64 = base64.b64encode(cmd.encode()).decode()
    full_cmd = (
        f"sshpass -p '{passwd}' ssh -o StrictHostKeyChecking=no "
        f"{user}@{server_ip} 'echo {b64} | base64 -d | bash'"
    )
    subprocess.Popen(full_cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

# ===================== JSON 输出辅助 =====================
def json_exit(code: int, **kwargs: Any) -> None:
    """输出 JSON 并退出"""
    payload = {"code": code, **kwargs}
    print(json.dumps(payload, ensure_ascii=False))
    sys.exit(0 if code == CODE_OK else 1)

# 延迟导入 json（仅在需要时）
import json
