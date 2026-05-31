#!/usr/bin/env python3
"""检查 vLLM 服务是否就绪（单次检查，由 main.py 控制重试）"""
import json, sys, os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import ssh, CODE_OK, CODE_ERROR, CODE_IN_PROGRESS


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--server_ip", default="10.5.64.8")
    parser.add_argument("--user", default="enrigin")
    parser.add_argument("--passwd", default="Test@123#En")
    parser.add_argument("--container", default="vllm_test")
    parser.add_argument("--port", default="8123")
    args = parser.parse_args()

    # 1. 容器是否在运行
    status = ssh(args.server_ip, args.user, args.passwd,
                 f"docker inspect -f '{{{{.State.Running}}}}' {args.container} 2>/dev/null", timeout=5)
    if status != "true":
        print(json.dumps({
            "code": CODE_ERROR,
            "msg": f"容器 {args.container} 已退出，启动失败",
            "port": args.port,
            "container": args.container,
        }, ensure_ascii=False))
        return

    # 2. API 是否响应
    resp = ssh(args.server_ip, args.user, args.passwd,
               f"curl -s --max-time 5 http://127.0.0.1:{args.port}/v1/models", timeout=10)
    if "data" in resp:
        print(json.dumps({
            "code": CODE_OK,
            "msg": "服务启动成功",
            "port": args.port,
            "container": args.container,
        }, ensure_ascii=False))
        return

    # 3. 未就绪
    print(json.dumps({
        "code": CODE_IN_PROGRESS,
        "msg": "服务尚未就绪",
        "port": args.port,
        "container": args.container,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
