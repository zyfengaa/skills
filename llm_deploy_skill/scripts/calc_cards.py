import re, math, json, subprocess
import argparse

SINGLE_CARD_MEM_GB  = 57340 / 1024  # ≈ 56.0 GB

# 每参数所需字节数（按量化类型）
QUANT_BYTES_PER_PARAM = {
    "fp16":  2.0,
    "bf16":  2.0,
    "int8":  1.0,
    "fp8":   1.0,
    "awq":   0.5,   # AWQ 4-bit weight-only
    "gptq":  0.5,   # GPTQ 4-bit
    "fp4":   0.5,
    "none":  2.0,
}

def detect_quantization(model_id: str) -> str:
    """从 model_id 推断量化类型"""
    mid_lower = model_id.lower()
    if "awq" in mid_lower:
        return "awq"
    if "gptq" in mid_lower or "int4" in mid_lower or "int-4" in mid_lower:
        return "gptq"
    if "int8" in mid_lower or "int-8" in mid_lower:
        return "int8"
    if "fp8" in mid_lower:
        return "fp8"
    return "none"

def detect_moe(model_id: str) -> bool:
    """检测是否为 MoE 架构"""
    return bool(re.search(r'[Aa]\d+[Bb]', model_id))

def calc_required_cards(
    model_id: str,
    available_idx: list,
    gpu_memory_utilization: float = 0.95,
) -> dict:
    # 解析总参数量
    match = re.search(r'(\d+(\.\d+)?)[Bb]', model_id)
    if not match:
        print("[WARN] 未能从 model_id 解析参数量，默认使用 1 卡 / TP=1")
        selected = available_idx[:1]
        return {
            "required_cards": 1, "selected_idx": selected,
            "param_b": None, "required_gb": None,
            "warn_oom": False, "tp": 1,
            "ecu_visible": ",".join(str(i) for i in selected),
        }

    param_b = float(match.group(1))
    quant = detect_quantization(model_id)
    is_moe = detect_moe(model_id)
    bytes_per_param = QUANT_BYTES_PER_PARAM.get(quant, 2.0)

    # 基础权重显存
    weight_gb = param_b * bytes_per_param

    # MoE 架构：活跃参数量通常为 total / 10~12
    if is_moe and quant in ("awq", "gptq"):
        # 从 model_id 提取活跃参数量，如 35B-A3B → 3B
        active_match = re.search(r'A(\d+(\.\d+)?)B', model_id)
        if active_match:
            active_b = float(active_match.group(1))
            # 权重显存按总参数量算，但激活/优化器按活跃量算
        else:
            active_b = param_b / 10  # 默认 MoE 活跃比 ~1/10

    # 额外开销：KV Cache + CUDA Graphs + Activations + Sampler
    # 实测：AWQ/MoE 35B 模型单卡占用 ~52 GiB（TP=2，gpu_mem=0.95）
    # 公式保守：weight_gb * 2.5 覆盖编译中间张量 + KV Cache + 激活值
    overhead_factor = 2.5 if quant in ("awq", "gptq") else 2.0
    weight_overhead_gb = weight_gb * overhead_factor

    # CUDA Graphs 固定开销 ~2.5 GB
    cudagraph_gb = 2.5

    # SAMPLER warmup 预留 ~1 GB
    sampler_gb = 1.0

    # 总估算
    required_gb = weight_overhead_gb + cudagraph_gb + sampler_gb

    # 安全系数：gpu_memory_utilization 越低，所需卡数越多
    effective_per_card = SINGLE_CARD_MEM_GB * gpu_memory_utilization
    required_cards = math.ceil(required_gb / effective_per_card)
    warn_oom = required_cards > len(available_idx)
    required_cards = min(required_cards, len(available_idx))
    selected = available_idx[:required_cards] if required_cards > 0 else []
    ecu_visible = ",".join(str(i) for i in selected)

    print(f"[INFO] 参数量: {param_b}B | MoE={is_moe} | 量化={quant}({bytes_per_param}B/param) "
          f"| 估算显存: {required_gb:.1f} GB | 每卡有效: {effective_per_card:.1f} GB "
          f"| 分配卡数/TP: {required_cards} | OOM风险: {warn_oom}")

    return {
        "required_cards": required_cards,
        "selected_idx": selected,
        "param_b": param_b,
        "required_gb": round(required_gb, 1),
        "warn_oom": warn_oom,
        "tp": required_cards,
        "ecu_visible": ecu_visible,
        "quantization": quant,
        "is_moe": is_moe,
    }


def main():
    parser = argparse.ArgumentParser(description="计算模型推理所需 GPU 卡数")
    parser.add_argument("--model_id", type=str, default="Qwen2.5-72B-Instruct")
    parser.add_argument("--available_idx", type=int, nargs="+", default=list(range(8)))
    parser.add_argument("--gpu-memory-utilization", type=float, default=0.95)
    args = parser.parse_args()

    result = calc_required_cards(
        args.model_id, args.available_idx, args.gpu_memory_utilization
    )
    print(json.dumps(result, ensure_ascii=False))

    if result["warn_oom"]:
        print("[⚠ WARNING] 可用卡数不足，存在 OOM 风险！请增加 GPU 或使用更小模型。")

if __name__ == "__main__":
    main()
