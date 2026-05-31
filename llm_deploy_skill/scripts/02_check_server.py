#!/usr/bin/env python3
"""检查服务器 ECU 资源 + 获取最新镜像 + 清理旧容器"""
import re, json, sys, os, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import ssh, ssh_exec_raw, LOG, CODE_OK, CODE_ERROR


def get_available_ecu(server_ip: str, user: str, passwd: str):
    """返回 (可用卡数, [卡号列表])"""
    output = ssh(server_ip, user, passwd, "ersmi -dmon -c 1", timeout=15)
    available = 0
    idx_list = []
    for line in output.splitlines():
        line = line.strip()
        if not re.match(r'^\d', line):
            continue
        parts = re.split(r'\s+', line)
        if len(parts) >= 9:
            try:
                idx = int(parts[0])
                m_used = float(parts[7])
                if m_used < 80:
                    available += 1
                    idx_list.append(idx)
            except ValueError:
                continue
    return available, idx_list


def get_latest_image(server_ip: str, user: str, passwd: str):
    """获取最新的 all_in_one_x86 镜像名"""
    output = ssh(server_ip, user, passwd, "docker images | grep all_in_one", timeout=15)

    def version_key(img: tuple):
        name, tag = img
        m = re.search(r'_(\d+)_(\d+)_(\d+)_(\d+)', name)
        if m:
            return tuple(map(int, m.groups())) + (len(name),)
        return (0, 0, 0, 0, 0)

    images = []
    for line in output.splitlines():
        line = line.strip()
        if not line or line.startswith("REPOSITORY"):
            continue
        m = re.match(r'^(\S+)\s+(\S+)', line)
        if m and "all_in_one_x86" in m.group(1):
            images.append((m.group(1), m.group(2)))

    if not images:
        return None
    images.sort(key=version_key, reverse=True)
    name, tag = images[0]
    return f"{name}:{tag}"


def main():
    import argparse
    parser = argparse.ArgumentParser(description="检查服务器 ECU 资源")
    parser.add_argument("--server_ip", default="10.5.64.8")
    parser.add_argument("--user", default="enrigin")
    parser.add_argument("--passwd", default="Test@123#En")
    parser.add_argument("--container", default="vllm_test")
    args = parser.parse_args()

    # 清理旧容器
    ssh_exec_raw(args.server_ip, args.user, args.passwd,
                 f"docker stop {args.container} && docker rm -f {args.container} 2>/dev/null")
    time.sleep(1)

    ecu_num, idx_list = get_available_ecu(args.server_ip, args.user, args.passwd)
    latest_img = get_latest_image(args.server_ip, args.user, args.passwd)

    result = {
        "code": CODE_OK,
        "server_ip": args.server_ip,
        "available_ecu": ecu_num,
        "idx": idx_list,
        "latest_image": latest_img,
        "msg": f"可用ECU: {ecu_num}",
    }
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
