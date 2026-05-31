#!/usr/bin/env python3
"""
LLM 模型自动部署工具（vLLM）
流水线：资源检测 → NFS 挂载 → 起容器 → 等就绪 → 拉日志
"""
import asyncio, os, json, argparse
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"


def load_config_defaults() -> dict:
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH) as f:
                return json.load(f).get("defaults", {})
        except Exception:
            pass
    return {}


class LLMDeploySkill:
    """全自动 LLM 部署流水线"""

    def __init__(self):
        self.name = "llm_deploy_skill"
        self.version = "5.1.0"

    async def _run_script(self, script: str, *args) -> dict:
        """执行 scripts/ 下的子脚本，解析最后一行 JSON 返回"""
        path = BASE_DIR / "scripts" / script
        ext = path.suffix
        runner = "bash" if ext == ".sh" else "python3"

        try:
            proc = await asyncio.create_subprocess_exec(
                runner, str(path), *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, err = await proc.communicate()
            stdout = out.decode().strip()
            stderr = err.decode().strip()

            print(f"\n🔨 执行: {script}")
            if stdout:
                print(f"📤 {stdout[:800]}")
            if stderr:
                print(f"📥 {stderr[:400]}")
            print("=" * 60)

            if not stdout:
                return {"code": 500, "msg": "脚本无输出", "stderr": stderr[:300]}

            last_line = stdout.splitlines()[-1].strip()
            return json.loads(last_line)

        except json.JSONDecodeError as e:
            return {"code": 500, "msg": f"JSON 解析失败: {e}", "raw": stdout[:300]}
        except Exception as e:
            return {"code": 500, "msg": f"脚本异常: {e}"}

    async def execute(
        self,
        model_id: str,
        server_ip: str = "10.5.64.8",
        user: str = "enrigin",
        passwd: str = "Test@123#En",
        port: str = "8123",
        log_dir: str = "/log/vllm_deploy",
        inference_type: str = "vllm",
        gpu_memory_utilization: float = 0.8,
    ) -> dict:
        try:
            # ========== 步骤 1：ECU 资源检查 ==========
            print("\n🚀 【1/5】检查服务器 ecu 资源...")
            res = await self._run_script(
                "02_check_server.py",
                "--server_ip", server_ip,
                "--user", user,
                "--passwd", passwd,
            )
            if res.get("code") != 200:
                return {"code": 500, "data": {"reply": f"❌ 服务器检查失败: {res.get('msg', '未知')}"}}
            if res.get("available_ecu", 0) <= 0:
                return {"code": 500, "data": {"reply": f"❌ 服务器 {server_ip} 无可用 ECU"}}
            print(f"✅ ecu 检查通过: {res['available_ecu']} 卡可用")

            # ========== 步骤 2：NFS 挂载 ==========
            print("\n🚀 【2/5】检查并挂载 NFS...")
            mount = await self._run_script(
                "01_check_and_mount.py",
                model_id,
                "--server_ip", server_ip,
                "--user", user,
                "--passwd", passwd,
            )
            if mount.get("code") != 200:
                return {"code": 500, "data": {"reply": f"❌ NFS 挂载失败: {mount.get('msg', '未知')}"}}
            print("✅ NFS 挂载成功")

            # ========== 步骤 3：起容器 ==========
            print("\n🚀 【3/5】启动 vLLM 模型容器...")
            start = await self._run_script(
                "03_start_container.py",
                "--model_id", model_id,
                "--server_ip", server_ip,
                "--user", user,
                "--passwd", passwd,
                "--server_info", json.dumps(res, ensure_ascii=False),
                "--inference_type", inference_type,
                "--gpu-memory-utilization", str(gpu_memory_utilization),
            )
            if start.get("code") != 200:
                return {"code": 500, "data": {"reply": f"❌ 容器启动失败: {start.get('msg', '未知')}"}}
            print(f"✅ 容器启动: {start.get('container')} | TP={start.get('tp')} | GPU_MEM={start.get('gpu_memory_utilization')}")

            # ========== 步骤 4：等就绪 ==========
            print("\n🚀 【4/5】等待 vLLM 服务就绪...")
            while True:
                monitor = await self._run_script(
                    "04_monitor_service.py",
                    "--server_ip", server_ip,
                    "--user", user,
                    "--passwd", passwd,
                    "--container", start["container"],
                    "--port", port,
                )
                code = monitor.get("code")
                if code == 200:
                    print("✅ 服务就绪！")
                    break
                if code == 500:
                    return {"code": 500, "data": {"reply": f"❌ 服务启动失败: {monitor.get('msg')}"}}
                print("⏳ 等待中，10 秒后重试...")
                await asyncio.sleep(10)

            # ========== 步骤 5：拉日志 ==========
            print("\n🚀 【5/5】拉取容器运行日志...")
            log_res = await self._run_script(
                "05_collect_logs.py",
                "--server_ip", server_ip,
                "--user", user,
                "--passwd", passwd,
                "--container", start["container"],
                "--model_id", model_id,
                "--log_dir", log_dir,
                "--port", port,
            )
            log_path = log_res.get("log", "获取失败")
            print(f"✅ 日志保存: {log_path}")

            return {
                "code": 200,
                "data": {
                    "reply": (
                        f"✅ 模型 {model_id} vLLM 迁移完成！\n"
                        f"服务器: {server_ip}:{port}\n"
                        f"TP={start.get('tp')} | GPU_MEM_UTIL={gpu_memory_utilization}\n"
                        f"日志: {log_path}\n"
                        f"状态: 已清理容器 {start['container']}"
                    )
                },
            }

        except Exception as e:
            return {"code": 500, "data": {"reply": f"💥 流程崩溃: {e}"}}


async def main():
    defaults = load_config_defaults()

    parser = argparse.ArgumentParser(description="LLM 模型自动部署工具（vLLM）")
    parser.add_argument("--model_id", default="Qwen/Qwen3-14B", help="模型名称")
    parser.add_argument("--server_ip", default=defaults.get("server_ip", "10.5.64.8"))
    parser.add_argument("--user", default=defaults.get("user", "enrigin"))
    parser.add_argument(
        "--passwd",
        default=os.environ.get("DEPLOY_SERVER_PASSWD", defaults.get("passwd", "Test@123#En")),
        help="服务器密码（环境变量 DEPLOY_SERVER_PASSWD 覆盖）",
    )
    parser.add_argument("--inference_type", default="vllm", choices=["vllm", "torch"])
    parser.add_argument("--port", default=str(defaults.get("port", "8123")))
    parser.add_argument("--log_dir", default=defaults.get("log_dir", "/log/vllm_deploy"))
    parser.add_argument("--gpu-memory-utilization", type=float, default=0.8)
    args = parser.parse_args()

    skill = LLMDeploySkill()
    result = await skill.execute(**vars(args))

    print("\n" + "=" * 50)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    print("=" * 50)


if __name__ == "__main__":
    asyncio.run(main())
