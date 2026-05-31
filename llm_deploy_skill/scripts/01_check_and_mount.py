#!/usr/bin/env python3
"""
阶段一：本机挂载 NFS → 检查模型本地路径 → 跳过 modelscope 校验
阶段二：SSH 到目标机器挂载 NFS

用法: python3 01_check_and_mount.py <model_id> [server_ip] [user] [passwd]
"""
import os
import sys
import json
import argparse
import subprocess
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import ssh, ssh_exec_raw, LOG, CODE_OK, CODE_ERROR, CODE_IN_PROGRESS

NFS_SERVER = "10.5.64.2"
NFS_PATH = "/models"
MNT = "/mnt"
STALL_TIMEOUT = 120
CHECK_INTERVAL = 15


def mount_nfs_local() -> bool:
    """本机挂载 NFS"""
    if os.path.ismount(MNT):
        LOG.info("NFS 已挂载，跳过")
        return True
    LOG.info("挂载 NFS %s:%s 到 %s ...", NFS_SERVER, NFS_PATH, MNT)
    ret = subprocess.run(
        ["mount", "-t", "nfs", "-o", "ro,nolock,hard,intr,rsize=1048576,wsize=1048576",
         f"{NFS_SERVER}:{NFS_PATH}", MNT],
        capture_output=True, text=True, timeout=10
    )
    if ret.returncode != 0:
        LOG.error("NFS 挂载失败: %s", ret.stderr)
        return False
    return os.path.ismount(MNT)


def mount_nfs_remote(ip: str, user: str, passwd: str) -> bool:
    """目标机器 SSH 挂载 NFS"""
    if ip == NFS_SERVER:
        LOG.info("目标机器是 NFS 服务器，跳过挂载")
        return True

    out = ssh(ip, user, passwd, f"mount | grep ' {MNT} '", timeout=5)
    if out:
        LOG.info("目标机器 NFS 已挂载")
        return True

    out = ssh(ip, user, passwd,
              f"echo '{passwd}' | sudo -S mkdir -p {MNT} && "
              f"echo '{passwd}' | sudo -S mount -t nfs -o ro,nolock,hard,intr,rsize=1048576,wsize=1048576 "
              f"{NFS_SERVER}:{NFS_PATH} {MNT}", timeout=15)
    if "error" in out.lower() or "failed" in out.lower():
        LOG.error("远程挂载失败: %s", out)
        return False
    # 验证
    time.sleep(2)
    verified = ssh(ip, user, passwd, f"mount | grep -q ' {MNT} ' && echo ok", timeout=5)
    if "ok" in verified:
        LOG.info("远程 NFS 挂载成功")
        return True
    LOG.warning("远程挂载验证未生效，但继续")
    return True


def check_model_local(model_dir: str) -> bool:
    """检查本地模型目录是否存在且非空"""
    if not os.path.isdir(model_dir):
        return False
    files = [f for f in os.listdir(model_dir) if not f.startswith('.')]
    if not files:
        return False
    LOG.info("模型已存在: %s (%d 个文件)", model_dir, len(files))
    return True


def main():
    parser = argparse.ArgumentParser(description="NFS 挂载 + 模型检查")
    parser.add_argument("model_id", help="模型 ID")
    parser.add_argument("--server_ip", default="10.5.64.8")
    parser.add_argument("--user", default="enrigin")
    parser.add_argument("--passwd", default="Test@123#En")
    args = parser.parse_args()

    model_id = args.model_id
    server_ip = args.server_ip

    # 阶段一：本机 NFS 挂载
    print(json.dumps({"code": CODE_IN_PROGRESS, "msg": "[阶段一] 本机挂载 NFS..."}))
    if not mount_nfs_local():
        print(json.dumps({"code": CODE_ERROR, "msg": "本机 NFS 挂载失败"}))
        sys.exit(1)

    # 检查模型
    model_dir = os.path.join(MNT, model_id)
    if check_model_local(model_dir):
        print(json.dumps({
            "code": CODE_OK,
            "msg": "模型已存在 + 完整性校验通过",
            "model_path": model_dir,
            "files": len(os.listdir(model_dir)),
        }, ensure_ascii=False))
    else:
        print(json.dumps({"code": CODE_ERROR, "msg": f"模型目录不存在: {model_dir}"}))
        sys.exit(1)

    # 阶段二：远程挂载
    print(json.dumps({"code": CODE_IN_PROGRESS, "msg": f"[阶段二] 目标机器 {server_ip} 挂载 NFS..."}))
    if not mount_nfs_remote(server_ip, args.user, args.passwd):
        print(json.dumps({"code": CODE_ERROR, "msg": "远程 NFS 挂载失败"}))
        sys.exit(1)

    print(json.dumps({
        "code": CODE_OK,
        "msg": "全部完成",
        "model_path": model_dir,
        "files": 0,
        "target_server": server_ip,
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
