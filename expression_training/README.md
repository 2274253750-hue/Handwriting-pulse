# Qwen3-VL-4B 可见表情识别实验

训练只用程序生成、通过几何和图像质量检查的样本。开发集汇总给出下一轮出题条件，测试集按身份隔离并封存。服务只返回单帧中可见的动作和模型版本。首次联调使用隔离教师档案及合成图。

| 代码 | 接口标签 | 标注判例 |
| --- | --- | --- |
| A | `neutral` | 未见明显目标动作。低头书写、自然嘴形和仅张口说话属于反例。 |
| B | `smile` | 嘴角明显上提，可伴面颊抬起。单独露齿不足。 |
| C | `brow_furrow` | 眉头明显内收或压低。单独出现眉间阴影不足。 |
| D | `surprise` | 明显睁眼并张口。打哈欠、单独抬眉或张嘴不足。 |
| E | `unknown` | 无脸、多人、关键区域被挡、严重模糊，或同时符合多个动作、无法给唯一标签。记录具体原因。 |

## 导入教师端 1.8.2 的陪伴模型

家人陪伴使用项目微调模型 `qwen3-vl-expression:c-r3`。仓库提供训练源码、LoRA 合并脚本和 Ollama 导入配置。运行已训练版本需要另外准备同次导出的两个 GGUF 权重文件。将它们与 [Modelfile](ollama/Modelfile) 放在同一目录，然后在该目录执行下列命令。

```text
Modelfile
qwen3-vl-expression-c-r3-q8_0.gguf
mmproj-qwen3-vl-expression-f16.gguf
```

```sh
ollama create qwen3-vl-expression:c-r3 -f Modelfile
ollama list
```

回到教师端「连接设置」点「重新检测」，检查陪伴模型是否就绪。需要从冻结的适配器开始重建时，[合并脚本](ollama/merge_lora.py) 可以校验基座与候选包并导出合并权重。下文的独立分类服务用于可见动作实验。

## 建立独立环境

从 `笔迹脉搏` 项目目录执行。以下版本针对 Windows NVIDIA RTX 5070 Laptop 的 CUDA 12.8 路径。`HF_HOME` 保存官方模型快照，部署主机需要相同的快照。训练进程按本地快照加载，教师版 Ollama 单独运行。

```powershell
python -m venv .venv-expression
$exprPy = '.\.venv-expression\Scripts\python.exe'
& $exprPy -m pip install --index-url https://download.pytorch.org/whl/cu128 'torch==2.8.0+cu128' 'torchvision==0.23.0+cu128'
& $exprPy -m pip install -r expression_training/requirements.txt
$env:HF_HOME = Join-Path $PWD 'expression-runs/hf'
& $exprPy -m expression_training.model download
& $exprPy -m expression_training.model cuda-check
```

固定基座为 `Qwen/Qwen3-VL-4B-Instruct@ebb281ec70b05090aa6165b016eac8ec08e71b17`。适配器内含各基座文件的 SHA-256、处理器、中文模板、五类 token、训练记录及安装版本清单。发布服务核验适配器和基座。显存不足时查看 `*.failure.json` 的失败阶段和峰值显存，再用同一实验口径转移到更大显存设备。修改输入尺寸或后端后，新建实验并重新验收。官方接口与权重见 [Qwen 模型卡](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct)、[Transformers 多模态说明](https://huggingface.co/docs/transformers/main/model_doc/qwen3_vl) 和 [PEFT NF4 说明](https://huggingface.co/docs/peft/developer_guides/quantization)。

## 生成、训练和封存

先用 `initial/train-review.jsonl` 的抽查清单查看原图，并核对 `initial/train-rejected.jsonl` 的验题失败原因。以下命令使用 64 张不同图片和 80 次样本曝光，执行十个真实优化步。

```powershell
& $exprPy -c "from pathlib import Path; from expression_training.data import generate_initial; generate_initial(Path('expression-runs/data-smoke'), 4217, counts={'train':13,'dev':5,'calibration':5,'test':5})"
& $exprPy -m expression_training.model smoke --data-root expression-runs/data-smoke --output expression-runs/adapter-smoke
& $exprPy -m expression_training.model probe --adapter expression-runs/adapter-smoke --image <同一张合成JPG>
```

正式对照实验默认每个种子生成 1,200/500/250/500 张训练/开发/校准/测试图片，最多追加三轮。初代共享，B/C 每轮新图类别数与训练步数配对。两组用同一抽样规则从各自保留的训练历史回放，每类回放数量一致。每轮留下实际消耗、开发混淆矩阵、错误桶和晋级结果，封存 A/B/C 适配器及阈值后才读取测试图。`smoke` 试验配置适合小预算流程检查，做性能比较应使用 `standard`。复现实验使用新的运行目录和预注册的配对种子。

```powershell
& $exprPy -m expression_training.experiment init --run-dir expression-runs/seed-4217 --profile standard --seed 4217 --release-arm C
& $exprPy -m expression_training.experiment train --run-dir expression-runs/seed-4217
& $exprPy -m expression_training.experiment evaluate --run-dir expression-runs/seed-4217
```

人工抽查按类别和难度看图，检查眉眼位置、动作对应关系和未知原因。成批错误发生时，在运行目录写入 `invalidated.json` 记录原因后另建运行目录。如果开发集的精细条件桶均不满足身份数或正误混合要求，先按同一姿态和灯光合并统计，再按实际发生误判的细条件生成对照对。两组中任一组连续两轮未晋级时同时停止，保持比较预算一致。目前生成器的画风为程序化人脸。留出画风可验证合成域迁移，性能试验还需要更真实的可控渲染或独立授权底图，真人测试结果需单列。

## 独立真人平板验收

准备已授权的平板片段，每段按预先确定的规则取一帧。每类目标至少 60 段，合计至少 300 段及 30 位同意参与的独立身份。按部署对象分组记录，例如 `adult` 和 `student`；学生组需要相应授权。真实图像和清单存放在实验目录之外，评估过程只读取。每行包含以下字段，分歧行另含 `adjudication` 对象，其键为 `annotator`、`label` 和 `reason`。未知类别须填写 `unknown_reason`。`subject`、`session` 和 `clip` 使用匿名编号。

```json
{"id":"tablet-001","image":"frames/tablet-001.jpg","sha256":"<图片 SHA-256>","audience":"adult","clip":"clip-001","session":"session-01","subject":"subject-01","frame_rule":"片段中心帧","consent":true,"verified_label":"neutral","annotations":[{"annotator":"r1","label":"neutral"},{"annotator":"r2","label":"neutral"}]}
```

```powershell
& $exprPy -m expression_training.experiment evaluate --run-dir expression-runs/seed-4217 --real-root <真人图片根目录> --real-manifest <真人JSONL清单>
```

报告保留固定五选一结果与用冻结阈值拒识后的结果，并记录宏平均 F1、逐类指标、混淆矩阵、错误条件、覆盖率、未知误接收率和按身份或场次聚类的配对区间。真人材料缺失时真人栏为“未评估”。部署分支在 `init` 时登记，其他分支成绩单列。单种子试验可筛选候选，宣称方法稳定占优至少使用三个配对种子。

## 旁路、单卡共存和回退

先冻结候选，真人报告生成后打包其对应版本。`--mode shadow` 的服务仅用于旁路或离线检查。单卡回放使用三张以上合成 JPEG，按 2.8 秒节拍分别测分类单跑、与课堂 8B 问答/OCR、与陪伴 4B 交错，每组固定输入三轮。回放还验证服务重启输出和停止后的原任务。门槛包含零显存溢出、热态分类 P95 ≤ 2 秒、原任务 P95 增幅 ≤ 10% 与成功率不降。本实现预设分类新鲜结果占比至少 80%。

```powershell
& $exprPy -m expression_training.benchmark --baseline-only --images <合成图1> --output expression-runs/baseline.json
& $exprPy -m expression_training.bundle --run-dir expression-runs/seed-4217 --arm C --output expression-runs/candidate-C
& $exprPy -m expression_training.benchmark --bundle expression-runs/candidate-C --images <合成图1> <合成图2> <合成图3> --output expression-runs/coexistence.json
& $exprPy -m expression_training.service --bundle expression-runs/candidate-C
```

支持表情接口的教师端读取其数据目录下的 `expression-service.json`。旁路配置为 `{"enabled":true,"shadow":true}`。仅在相机分享、家人陪伴、课堂会话和 USB 连接都有效时取最新帧。在教师端 `GET /api/expression/stats` 查看内存统计，暂不可用与无法判断分别计数。

真人验收和共存回放均通过时，可以停止旁路服务，用 `--mode release --audience student --coexistence expression-runs/coexistence.json` 启动服务并在隔离教师档案配置 `{"enabled":true}`，按实际目标人群选择 `--audience`。服务只绑定 `127.0.0.1:17865`。课堂显示取决于客户端启用配置与服务的发布模式。回退时写入 `{"enabled":false}` 并终止服务，再确认迟到结果消失、显存释放及原课堂任务可用。
