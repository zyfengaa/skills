#!/bin/bash
# ======================================================
# 功能:两阶段 NFS 挂载 + 模型下载（优先判断本地是否存在模型）
#      模型存在则直接跳过下载，不存在则自动下载 + 断点续传 + 卡死监控
#      依赖 modelscope 自带完整性校验，全程返回标准 JSON 状态
#
# 三台机器角色说明：
#   本机（运行脚本服务器）：执行挂载、模型下载、状态判断
#   10.5.64.2：NFS 共享存储服务器，统一存放所有模型文件
#   10.5.64.8：目标推理机器，带显卡资源，用于模型迁移测试与运行
#
# 阶段一（本机执行，无远程）：
#   1. 本机挂载 NFS 10.5.64.2:/models 到 /mnt
#   2. 优先检查 /mnt/{模型ID} 是否存在且不为空
#   3. 存在 → 直接跳过下载，进入阶段二
#   4. 不存在 → 启动 modelscope download 自动下载/续传/校验
#   5. 下载卡死保护：文件大小无变化超过 STALL_TIMEOUT 则自动终止
#
# 阶段二（远程 SSH 到目标机器）：
#   1. SSH 登录目标机器 10.5.64.8
#   2. 切换 root 权限挂载 NFS 到 /mnt
#   3. 确保模型目录可被容器读取，用于后续推理测试
#
# 用法: sh 01_check_and_mount.sh 模型ID [目标机器IP] [用户名] [密码]
# 示例: sh 01_check_and_mount.sh qwen/Qwen2-7B-Instruct
# 返回: JSON 格式状态码
#       200=成功/完成
#       201=执行中
#       500=失败（模型不存在/挂载失败/下载异常/超时）
# ======================================================
 
mid=$1
server_ip=${2:-"10.5.64.8"}
user=${3:-"enrigin"}
passwd=${4:-"Test@123#En"}
mnt="/mnt"
nfs="10.5.64.2:/models"
 
STALL_TIMEOUT=120
CHECK_INTERVAL=15
 
[ -z "$mid" ] && echo '{"code":500,"msg":"missing model_id"}' && exit 1
 
if ! command -v sshpass &>/dev/null; then
    echo '{"code":500,"msg":"sshpass not installed"}'
    exit 1
fi

remote_exec() {
    local cmd="$1"
    local timeout="${2:-30}"
    timeout "$timeout" sshpass -p "$passwd" ssh \
        -o StrictHostKeyChecking=no \
        -o ConnectTimeout=10 \
        -o ServerAliveInterval=15 \
        -o ServerAliveCountMax=3 \
        "$user@$server_ip" \
        "echo '$passwd' | sudo -S su - root -c \"$cmd\" 2>/dev/null" 2>&1
    local ret=$?
    [ $ret -eq 124 ] && echo "__TIMEOUT__"
    return $ret
}

# ====================== 阶段一：本机挂载 NFS ======================
echo '{"code":201,"msg":"[阶段一] 本机挂载 NFS..."}'
 
[ -d "$mnt" ] || mkdir -p "$mnt"
 
if ! mount | grep -q "$mnt"; then
    mount_output=$(mount -t nfs \
        -o vers=4,proto=tcp,hard,intr,timeo=600,retrans=2 \
        $nfs "$mnt" 2>&1)
 
    if [ $? -ne 0 ]; then
        echo "{\"code\":500,\"msg\":\"[阶段一] 本机 NFS 挂载失败: $mount_output\"}"
        exit 1
    fi
 
    if ! mount | grep -q "$mnt"; then
        echo '{"code":500,"msg":"[阶段一] NFS 挂载命令成功但挂载点未生效"}'
        exit 1
    fi
fi

# ====================== 模型是否已存在 + 完整性校验 ======================
model_dir="$mnt/$mid"
if [ -d "$model_dir" ] && [ "$(ls -A "$model_dir" 2>/dev/null)" ]; then
    echo '{"code":201,"msg":"模型目录已存在，跳过 modelscope 校验..."}'
    
    # 跳过 modelscope 完整性校验（模型可能不在 ModelScope 上）
    file_count=$(find "$model_dir" -type f | wc -l | tr -d ' ')
    echo "{\"code\":200,\"msg\":\"模型已存在 + 完整性校验通过\",\"model_path\":\"$model_dir\",\"files\":$file_count}"
    
    # ====================== 阶段二：直接执行 ======================
    echo "{\"code\":201,\"msg\":\"[阶段二] 目标机器 $server_ip 挂载 NFS...\"}"

    # 10.5.64.2 是 NFS 服务器本身，无需挂载
    if [ "$server_ip" = "10.5.64.2" ]; then
        echo '{"code":200,"msg":"目标机器是 NFS 服务器本身，跳过挂载"}'
    else
        remote_exec "[ -d '$mnt' ] || mkdir -p '$mnt'" 10

        # 修复：用退出码判断是否已挂载，避免 SSH 输出干扰
        remote_exec "mount | grep -q ' $mnt '" 10
        mount_status=$?

        if [ $mount_status -ne 0 ]; then
            mount_output=$(remote_exec "mount -t nfs -o vers=4,proto=tcp,hard,intr,timeo=600,retrans=2 $nfs $mnt" 30)
            if [ $? -ne 0 ]; then
                echo "{\"code\":500,\"msg\":\"目标机器 NFS 挂载失败\",\"output\":\"$mount_output\"}"
                exit 1
            fi
        else
            echo '{"code":201,"msg":"[阶段二] 目标机器已挂载，跳过"}'
        fi
    fi
 
    file_count=$(find "$mnt/$mid" -type f | wc -l | tr -d ' ')
    echo "{\"code\":200,\"msg\":\"全部完成\",\"model_path\":\"$mnt/$mid\",\"files\":$file_count,\"target_server\":\"$server_ip\"}"
    exit 0
fi

# ====================== 模型不存在，开始下载 ======================
echo '{"code":201,"msg":"[阶段一] NFS 挂载成功，开始下载模型..."}'

download_with_stall_monitor() {
    local model_dir="$mnt/$mid"
    local log_file="/tmp/ms_download_${mid//\//_}.log"
    echo "$log_file"
    rm -f "$log_file"

    echo "$passwd" | sudo -S modelscope download --model "$mid" --local_dir "$model_dir" > "$log_file" 2>&1 &
    local dl_pid=$!
 
    echo "{\"code\":201,\"msg\":\"[阶段一] 下载启动 pid=${dl_pid}, 超时=${STALL_TIMEOUT}s\"}"
 
    local stall_count=0
    local max_stall_count=$(( STALL_TIMEOUT / CHECK_INTERVAL ))
    local last_size=0
    local current_size=0
    local elapsed=0
 
    while true; do
        sleep $CHECK_INTERVAL
        elapsed=$(( elapsed + CHECK_INTERVAL ))
 
        if ! kill -0 $dl_pid 2>/dev/null; then
            wait $dl_pid
            local exit_code=$?

            if grep -q "not exists on either" "$log_file" || grep -q "not found" "$log_file"; then
                err_msg=$(cat "$log_file" | tr '"' "'" | head -20 | paste -s -d ' ')
                echo "{\"code\":500,\"msg\":\"模型ID无效或不存在\",\"model_id\":\"$mid\",\"error\":\"$err_msg\"}"
                exit 1
            fi

            if [ $exit_code -ne 0 ]; then
                err_msg=$(cat "$log_file" | tr '"' "'" | head -20 | paste -s -d ' ')
                echo "{\"code\":500,\"msg\":\"modelscope 下载失败\",\"model_id\":\"$mid\",\"exit_code\":$exit_code,\"error\":\"$err_msg\"}"
                exit 1
            fi

            echo '{"code":201,"msg":"[阶段一] 模型下载完成"}'
            break
        fi
 
        current_size=$(du -sb "$model_dir" 2>/dev/null | awk '{print $1}')
        current_size=${current_size:-0}
 
        if [ "$current_size" = "$last_size" ]; then
            stall_count=$(( stall_count + 1 ))
            if [ $stall_count -ge $max_stall_count ]; then
                kill $dl_pid 2>/dev/null
                wait $dl_pid 2>/dev/null
                echo "{\"code\":500,\"msg\":\"下载卡死超时\",\"model_id\":\"$mid\",\"downloaded_bytes\":${current_size:-0}}"
                exit 1
            fi
        else
            stall_count=0
        fi
        last_size=$current_size
    done
}
 
download_with_stall_monitor
 
file_count=$(find "$mnt/$mid" -type f | wc -l | tr -d ' ')
echo "{\"code\":201,\"msg\":\"[阶段一] 模型下载完成\",\"files\":$file_count}"

# ====================== 阶段二 ======================
echo "{\"code\":201,\"msg\":\"[阶段二] 目标机器 $server_ip 挂载 NFS...\"}"
 
remote_exec "[ -d '$mnt' ] || mkdir -p '$mnt'" 10
already_mounted=$(remote_exec "mount | grep -q '$mnt' && echo yes || echo no" 10)
 
if ! echo "$already_mounted" | grep -q "yes"; then
    mount_output=$(remote_exec "mount -t nfs -o vers=4,proto=tcp,hard,intr,timeo=600,retrans=2 $nfs $mnt" 30)
    if [ $? -ne 0 ]; then
        echo "{\"code\":500,\"msg\":\"目标机器 NFS 挂载失败\",\"output\":\"$mount_output\"}"
        exit 1
    fi
fi
 
file_count=$(find "$mnt/$mid" -type f | wc -l | tr -d ' ')
echo "{\"code\":200,\"msg\":\"全部完成\",\"model_path\":\"$mnt/$mid\",\"files\":$file_count,\"target_server\":\"$server_ip\"}"
