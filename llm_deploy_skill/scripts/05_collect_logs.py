#!/usr/bin/env python3
"""拉取容器日志、推理测试、清理容器"""
import json, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import ssh, ssh_exec_raw, LOG, CODE_OK


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--server_ip", default="10.5.64.8")
    parser.add_argument("--user", default="enrigin")
    parser.add_argument("--passwd", default="Test@123#En")
    parser.add_argument("--container", default="vllm_test")
    parser.add_argument("--model_id", default="Qwen/Qwen3-14B")
    parser.add_argument("--port", default="8123")
    parser.add_argument("--log_dir", default="/log/vllm_deploy")
    args = parser.parse_args()

    os.makedirs(args.log_dir, exist_ok=True)
    fn = f"vllm_{args.model_id.replace('/', '_')}.log"
    local_log = os.path.join(args.log_dir, fn)

    # 拉取容器日志
    log_content = ssh(args.server_ip, args.user, args.passwd,
                      f"docker logs {args.container} 2>&1", timeout=60)
    with open(local_log, "w", encoding="utf-8") as f:
        f.write(log_content)

    # 推理测试（单次，含 CUDA Graph 冷启动时间）
    payload = (
        '{"model":"vllm","messages":['
        '{"role":"user","content":"简单介绍一下你自己"}],'
        '"temperature":0.7,"max_tokens":128}'
    )
    cmd = (
        f'curl -s --max-time 180 http://127.0.0.1:{args.port}/v1/chat/completions'
        f" -H 'Content-Type: application/json'"
        f" -d '{payload}'"
    )
    resp = ssh(args.server_ip, args.user, args.passwd, cmd, timeout=200)
    if resp and resp.startswith("{"):
        try:
            result = json.loads(resp)
            answer = result["choices"][0]["message"]["content"]
            LOG.info("推理测试 ✅ 模型回答: %s ...", answer[:100])
            with open(local_log, "a", encoding="utf-8") as f:
                f.write("\n" + "*" * 20 + "模型回答" + "*" * 20 + "\n")
                f.write(answer)
        except (json.JSONDecodeError, KeyError, IndexError) as e:
            LOG.warning("解析回答失败: %s\n原始响应前500字符: %s", e, resp[:500])
    else:
        preview = resp[:100] if resp else "空响应"
        LOG.warning("推理测试超时或未响应（冷启动慢）: %s", preview)

    # 清理容器
    for _ in range(3):
        out = ssh(args.server_ip, args.user, args.passwd,
                  f"docker stop {args.container} && docker rm -f {args.container} 2>/dev/null", timeout=15)
        if out:
            LOG.info("容器已清理: %s", args.container)
            break
        time.sleep(2)

    print(json.dumps({
        "code": CODE_OK,
        "log": local_log,
        "msg": "日志拉取完成",
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
