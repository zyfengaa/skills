"""
通用 Torch ECU 迁移推理测试脚本
使用方式：
  export MODEL_PATH=/mnt/Qwen/Qwen3.5-35B-A3B-AWQ
  export RIVS_VISIBLE_DEVICES=0
  python3 inference_script.py
"""
import os, sys, time, json, gc
import torch

MODEL_PATH = os.environ.get("MODEL_PATH", "")
if not MODEL_PATH:
    print("[ERROR] 请设置环境变量 MODEL_PATH")
    sys.exit(1)

RIVS_VISIBLE_DEVICES = os.environ.get("RIVS_VISIBLE_DEVICES", "0")
os.environ["RIVS_VISIBLE_DEVICES"] = RIVS_VISIBLE_DEVICES
print(f"[INFO] RIVS_VISIBLE_DEVICES={RIVS_VISIBLE_DEVICES}")
print(f"[INFO] MODEL_PATH={MODEL_PATH}")

results = {"passed": 0, "failed": 0, "details": []}

def test(name, fn):
    print(f"\n{'='*50}")
    print(f">>> {name}")
    try:
        fn()
        results["passed"] += 1
        print(f"<<< ✅ {name} 通过")
    except Exception as e:
        results["failed"] += 1
        import traceback; traceback.print_exc()
        print(f"<<< ❌ {name} 失败: {e}")

def check_ecu():
    x = torch.randn(4, 4).to("ecu")
    assert "ecu" in str(x.device), f"Wrong device: {x.device}"
    from torch_ecu import ecu
    assert ecu.device_count() >= 1
    print(f"[OK] ECU 设备: {ecu.device_count()} 张, 单卡 56GB")

def check_model_dir():
    assert os.path.isdir(MODEL_PATH), f"模型目录 {MODEL_PATH} 不存在"
    files = [f for f in os.listdir(MODEL_PATH) if f.endswith((".json", ".safetensors", ".py", ".txt"))]
    print(f"[OK] 模型文件数: {len(files)}")
    del files

def check_deps():
    for dep in ["torch", "transformers", "accelerate", "torch_ecu"]:
        mod = __import__(dep)
        ver = getattr(mod, '__version__', 'unknown')
        assert mod is not None
        print(f"[OK] {dep} == {ver}")
        
def check_config_and_tokenizer():
    from transformers import AutoConfig, AutoTokenizer
    config = AutoConfig.from_pretrained(MODEL_PATH, trust_remote_code=True)
    arch = config.architectures
    print(f"[OK] 架构: {arch}, 模型类型: {config.model_type}")

    tokenizer = AutoTokenizer.from_pretrained(MODEL_PATH, trust_remote_code=True)
    assert tokenizer.vocab_size > 1000
    print(f"[OK] Tokenizer: vocab_size={tokenizer.vocab_size}")
    del config, tokenizer

def check_weight_files():
    import json as j
    idx_path = f"{MODEL_PATH}/model.safetensors.index.json"
    if os.path.exists(idx_path):
        with open(idx_path) as f:
            index = j.load(f)
        weight_map = index["weight_map"]
        shard_files = sorted(set(weight_map.values()))
        print(f"[OK] 权重参数: {len(weight_map)} 个, 分片: {len(shard_files)} 个")
        total_size = sum(os.path.getsize(f"{MODEL_PATH}/{sf}") for sf in shard_files if os.path.exists(f"{MODEL_PATH}/{sf}"))
        print(f"[OK] 总大小: {total_size/1024**3:.1f}GB")
        del index, weight_map, shard_files
    else:
        # 单文件模型
        safetensors = [f for f in os.listdir(MODEL_PATH) if f.endswith(".safetensors")]
        print(f"[OK] 权重文件: {len(safetensors)} 个 safetensors 文件")
        del safetensors

def load_model_and_infer():
    """CPU 加载模型 → 转 ECU → 前向传播"""
    from transformers import AutoModelForCausalLM, AutoTokenizer

    torch.cuda.empty_cache()
    gc.collect()

    tokenizer = AutoTokenizer.from_pretrained(MODEL_PATH, trust_remote_code=True)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    print("[1] CPU 加载模型...")
    start = time.time()
    model = AutoModelForCausalLM.from_pretrained(
        MODEL_PATH,
        trust_remote_code=True,
        torch_dtype=torch.float16,
        low_cpu_mem_usage=True,
    )
    load_time = time.time() - start
    total = sum(p.numel() for p in model.parameters())
    print(f"[OK] 加载成功: {total/1e9:.2f}B 参数, 耗时 {load_time:.1f}s")

    print("[2] 转移到 ECU...")
    start = time.time()
    model = model.to("ecu")
    ecu_time = time.time() - start
    print(f"[OK] 转移耗时: {ecu_time:.1f}s")

    ecu_params = sum(1 for p in model.parameters() if "ecu" in str(p.device))
    all_params = sum(1 for _ in model.parameters())
    print(f"[OK] ECU 参数: {ecu_params}/{all_params}")
    assert ecu_params == all_params, "部分参数未转移到 ECU"

    print("[3] 推理测试...")
    prompt = "你好，请介绍一下你自己"
    inputs = tokenizer(prompt, return_tensors="pt").to("ecu")
    start = time.time()
    with torch.no_grad():
        outputs = model.generate(
            **inputs,
            max_new_tokens=50,
            temperature=0.7,
            do_sample=True,
        )
    infer_time = time.time() - start
    response = tokenizer.decode(outputs[0][inputs.input_ids.shape[1]:], skip_special_tokens=True)
    print(f"[OK] 推理响应 ({infer_time:.1f}s): {response[:100]}")

    del model, tokenizer, inputs, outputs
    torch.cuda.empty_cache()
    gc.collect()

print("=" * 60)
print(" Torch ECU 迁移测试")
print(f" 时间: {time.strftime('%Y-%m-%d %H:%M:%S')}")
print(f" 模型: {MODEL_PATH}")
print("=" * 60)

test("ECU 设备检查", check_ecu)
test("模型目录检查", check_model_dir)
test("依赖检查", check_deps)
test("配置+Tokenizer", check_config_and_tokenizer)
test("权重文件检查", check_weight_files)
test("模型加载+推理", load_model_and_infer)

print(f"\n{'='*60}")
r = results
print(f" 测试结果: {r['passed']}/{r['passed']+r['failed']} 通过")
if r['failed'] == 0:
    print(" ✅ 全部通过！迁移测试成功！")
else:
    print(f" ❌ {r['failed']} 项失败")
print(f"{'='*60}")
sys.exit(0 if r['failed'] == 0 else 1)
