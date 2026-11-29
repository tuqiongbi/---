# 人工标注与小模型迭代

业务服务保存人审结论，训练在独立机器上执行。训练目标是现场原图对应的 JSON 隐患列表，包括类型、位置、可见证据和场景。漏检补录、误报排除、场景修正、人工消歧都可形成纠错样本。完整快照也包含安全员确认正确的有隐患图片和无隐患图片，并保留一组对应的原判与逐项决定供对照。整改措施、退回次数、整改后的凭证照片不作为原图标签。

同项目同内容原图按 SHA-256 去重，重复工单的人审结论冲突时整张排除并计数。对内容完全相同的照片，训练与验证归属跨批次固定，约 80% 训练、20% 验证。连续拍摄的相似照片仍可能具有相关性，发布验收宜另备其他现场或日期的照片。

## 训练节点

使用能访问该项目 Compose 部署的独立 Linux/macOS 训练节点，配置独占或共享的持久状态目录。正常业务启动不下载训练权重。建议 GPU 训练，在独立 Python 环境安装与硬件匹配的 PyTorch 2.8 和 torchvision 0.23，再安装本目录的依赖。准备本地 Hugging Face 格式 Qwen2.5-VL 基座。线上 Ollama 量化推理文件与此处使用的可训练权重格式不同。

在项目根目录执行以下命令。环境变量中的解释器和基座目录请替换为训练机实际路径。

```sh
export TRAIN_SITE=本机项目
export TRAIN_BASE=/models/Qwen2.5-VL-3B-Instruct
export TRAIN_PYTHON=/opt/inspection-training/bin/python
export TRAIN_STATE="$PWD/runtime/model-iterations"
"$TRAIN_PYTHON" -m pip install -r training/requirements.txt
sh training/run_batches.sh --watch
```

启动时检查一次，此后每 24 小时检查。省略 `--watch` 可单次执行，适合已有作业调度器。平时只读标签清单，满足条件时才读取原图；并发训练进程在同一状态目录按项目加锁并复查阈值。成功写出的训练批次才消耗新样本，失败可重试。数据需保存在训练方有权访问的项目私有空间。

| 项目策略 | 默认值 |
|---|---|
| 常规批次 | 距上一批成功训练至少 7 天，且有至少 200 张新的训练用纠错原图 |
| 低流量 | 至少 50 张且最早一张等满 28 天，仍遵守 7 天最短间隔 |
| 初次训练 | 以最早一张纠错图的人审时间为起点 |
| 每批样本 | 最早的最多 600 张新纠错图，加最多等量的对照和历史回放，整批最多 1,200 张；超额纠错图顺延 |
| 训练步长 | 默认训练 1 个 epoch，每次梯度更新 1 张图，LoRA rank 8，学习率 0.0001。每周开批量和每步显存开销分别计算 |
| 产物 | 项目状态目录内的 `batches/<批次>/`，包含适配器、基座指纹、冻结的标签清单、实际训练图片摘要和批次回执 |

训练采用监督微调，只对助手返回的标准答案计算损失。候选基于当前指定的基座训练，可用上一版已验收的合并权重继续迭代。模型、标签、证据与推理服务的版本应随发布记录保存。

## 独立验证与发布

在项目根目录导出完整快照，可用于离线训练、配对验证或人工核对。导出使用业务容器现有数据库和私有对象存储访问能力。

```sh
umask 077
mkdir -p runtime/training
docker compose exec -T worker python -m app.feedback --site "$TRAIN_SITE" > runtime/training/labels.tmp && mv runtime/training/labels.tmp runtime/training/labels.zip
"$TRAIN_PYTHON" training/batches.py --dataset runtime/training/labels.zip --state-dir "$TRAIN_STATE"
```

将 `CANDIDATE` 设置为训练命令输出的目录。评估用同一批验证图分别调用关闭适配器的基座和开启适配器的候选。默认至少 20 张验证图，并须覆盖有隐患、无隐患及人工纠错样本。候选须输出有效 JSON，各类型漏检、误报、负例误报、场景错误和待人工确认数均不能增加，且纠错图的类型和场景完全匹配数须提高。报告及逐图结果保存在输出目录，位置与证据描述仍须抽检。

```sh
"$TRAIN_PYTHON" training/iterate.py compare --base "$TRAIN_BASE" --adapter "$CANDIDATE" --dataset runtime/training/labels.zip --output runtime/training/check-v1
"$TRAIN_PYTHON" training/iterate.py merge --base "$TRAIN_BASE" --adapter "$CANDIDATE" --report runtime/training/check-v1/validation.json --output runtime/training/model-v1
```

只有与验证报告指纹一致且通过的候选才可合并。将合并权重部署为具有唯一版本名的 OpenAI 兼容视觉模型，保持独立审核模型固定，在题目验收集复测完整工作流后更新 worker 的 `VISION_BASE_URL`、`VISION_MODEL`、`REVIEW_MODEL`。回滚时恢复上一组配置并重新启动 worker。训练机只生成候选，业务服务不会随批次自动切换。

不足开批数量时，可用 `iterate.py smoke --base ... --dataset ... --output ...` 检查训练依赖和梯度更新。这类产物带测试标记，不计入批次，发布入口会拒绝合并。
