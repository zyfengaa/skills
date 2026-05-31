#!/usr/bin/env python3
"""启动 vLLM/Torch 推理容器"""
import json, sys, os, time, base64

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import ssh, ssh_exec_raw, LOG, CODE_OK, CODE_ERROR
from calc_cards import calc_required_cards


def detect_quant_flag(server_ip: str, user: str, passwd: str, model_path: str) -> str:
    """从 config.json 检测量化类型"""
    raw = ssh(server_ip, user, passwd, f"cat {model_path}/config.json 2>/dev/null", timeout=15)
    if not raw:
        return ""
    try:
        cfg = json.loads(raw)
        moe = any("Moe" in a for a in cfg.get("architectures", []))
        quant = cfg.get("quantization_config", {}).get("quant_method", "").lower()
        if quant == "awq":
            return "--quantization moe_wna16_ecu" if moe else "--quantization awq"
    except json.JSONDecodeError:
        pass
    return ""


def main():
    import argparse
    p = argparse.ArgumentParser(description="启动 vLLM/Torch 推理容器")
    p.add_argument("--model_id", required=True)
    p.add_argument("--server_ip", default="10.5.64.8")
    p.add_argument("--user", default="enrigin")
    p.add_argument("--passwd", default="Test@123#En")
    p.add_argument("--server_info", required=True)
    p.add_argument("--inference_type", default="vllm", choices=["vllm", "torch"])
    p.add_argument("--gpu-memory-utilization", type=float, default=0.8)
    args = p.parse_args()

    info = json.loads(args.server_info)
    server_ip = info["server_ip"]
    user = args.user
    passwd = args.passwd
    model_id = args.model_id
    latest_image = info["latest_image"]
    idx = info["idx"]
    gpu_mem = min(max(args.gpu_memory_utilization, 0.5), 0.99)

    result = calc_required_cards(model_id, idx, gpu_mem)
    ecu_visible = result["ecu_visible"]
    tp = result["tp"]

    port = "8123"
    container_name = "vllm_test"
    model_path = f"/models/{model_id}" if server_ip == "10.5.64.2" else f"/mnt/{model_id}"
    quant_flag = detect_quant_flag(server_ip, user, passwd, model_path) if args.inference_type == "vllm" else ""

    # 清理旧容器
    ssh_exec_raw(server_ip, user, passwd, f"docker rm -f {container_name}")
    time.sleep(2)

    # Volume mounts（确保 /home 挂载，让容器能访问启动脚本）
    volumes = (
        "--volume=/home:/home --volume=/models:/models -v /mnt:/mnt "
        "--volume=/log:/log --volume=/root:/root "
        "--volume=/lib/modules/:/lib/modules/ --volume=/usr/src/:/usr/src/ "
    )
    # 用空入口点绕过 dev_entrypoint 的限制，直接执行 bash
    entrypoint_override = "--entrypoint '' --init"
    docker_args = "--ipc=host --ulimit core=-1 --security-opt seccomp=unconfined --network host --privileged"

    if args.inference_type == "vllm":
        # 方法：先把启动脚本写到远程服务器的 /home/enrigin/ 下
        # 然后用 docker run bash -c "cd / && bash /home/enrigin/start_vllm.sh"
        # 避免多层转义地狱
        script_path = "/home/enrigin/start_vllm.sh"
        script_content = (
            f"source /etc/profile && python -m vllm.entrypoints.openai.api_server "
            f"--model {model_path} --served-model-name vllm "
            f"--tensor-parallel-size {tp} --port {port} "
            f"--gpu-memory-utilization {gpu_mem} --trust-remote-code "
            f"--compilation-config '{{\"cudagraph_capture_sizes\": [1,2,4,8,16,24,32]}}' "
            f"{quant_flag}"
        )
        # base64 编码写入，彻底安全
        b64 = base64.b64encode(script_content.encode()).decode()
        ssh(server_ip, user, passwd,
            f"echo {b64} | base64 -d > {script_path} && chmod +x {script_path}", timeout=10)

        docker_run = (
            f"docker run -d {entrypoint_override} --name={container_name} "
            f"{volumes} "
            f"-e TZ=Asia/Shanghai -e RIVS_VISIBLE_DEVICES={ecu_visible} "
            f"{docker_args} "
            f"{latest_image} "
            f"bash {script_path}"
        )
    else:
        docker_run = (
            f"docker run -d {entrypoint_override} --name={container_name} "
            f"{volumes} -e TZ=Asia/Shanghai {docker_args} "
            f"{latest_image} bash -c 'tail -f /dev/null'"
        )

    ssh_exec_raw(server_ip, user, passwd, docker_run)
    time.sleep(4)

    print(json.dumps({
        "code": CODE_OK,
        "container": container_name,
        "port": port,
        "inference_type": args.inference_type,
        "tp": tp,
        "gpu_memory_utilization": gpu_mem,
        "quant_flag": quant_flag,
        "msg": "容器启动成功" if args.inference_type != "vllm" else "容器已启动，等待服务就绪",
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
