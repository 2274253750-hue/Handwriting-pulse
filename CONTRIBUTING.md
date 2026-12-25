# 参与开发笔迹脉搏

笔迹脉搏包括安卓手写应用和 Windows 本地教师端。开发时可以使用 Expo Go 查看平板界面。验收 USB 教师联动时，使用配套的教师端和独立 APK。安装和启动步骤见[项目说明](README.md)。

## 报告问题或建议

报告问题前先查找相同现象。请写明两端版本、设备、输入方式和可复现的动作，例如“在画布上轻点，再画一条短线，然后导出”。如果涉及采样，附上当时的“近 1 秒”和“点间隔”读数即可。示例笔迹可以用圆或直线。提功能建议时，说明使用场景和期望效果。[已有 Issue](https://github.com/2274253750-hue/Handwriting-pulse/issues)

## 定位改动

| 需要修改的行为 | 对应位置 |
| --- | --- |
| 触摸处理、笔迹绘制与采样诊断计算 | `src/capture/` |
| 停顿、涂改与速度特征，判定和冷却 | `src/stalls/` |
| USB 教师请求、本地回退、提示层级及超时 | `src/hints/` |
| 本机模型、老师画像、设备连接与课堂网页 | `desktop/` |
| 学生端 USB 实况、前摄共享和陪伴状态 | `src/classroom/`、`plugins/companion/` |
| 学生任务、作答和离线补传 | `src/assessment/` |
| 教师评测、报告生成与评分规则 | `desktop/assessment.py`、`desktop/assessment_grader.py`、`desktop/learning_bench/` |
| 可见动作模型的训练、封存评估和独立服务 | `expression_training/` |
| JSON 文件写入与 Android 文件夹选择 | `src/export/` |
| 诊断、题干、分层提示、会话历史和导出弹窗 | `src/ui/` |
| 安卓包名、应用版本、USB 回环网络配置和 APK 构建 | `app.json`、`plugins/`、`eas.json` |
| 画布、诊断和导出按钮之间的交互 | `App.tsx` |

## 验证改动

按[开发和打包](README.md#开发和打包)安装两端依赖后，在仓库根目录打开 PowerShell。以下命令分别检查学生端类型、学生端评测和停顿读秒逻辑、教师端功能。

```powershell
npm run typecheck
node --test tests/assessment.test.mjs tests/pause-readout.test.mjs
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s desktop
```

涉及 `expression_training/` 的改动可在[独立实验环境](expression_training/README.md#建立独立环境)运行下列测试。日常双端开发无需安装训练依赖。

```powershell
.\.venv-expression\Scripts\python.exe -B -X utf8 -m unittest tests.test_expression_experiment expression_training.test_data expression_training.test_service
```

教师课堂页面使用回环端口 17863，平板通过 USB 转发到 17864，本机 Ollama 使用 11434。核对实时笔迹、前摄、系统选图或朗读时，使用包含项目原生插件的 Android 构建。

- **采集与绘制**　在空白画布上轻点一下，抬手后画一条短线。导出时应显示 2 笔，JSON 中应有两个独立的 `strokes` 元素。
- **采样诊断**　持续画圈，观察“近 1 秒”的点数。抬手并等待超过一秒后，该读数应回到 0。隐藏和重新显示诊断面板后应能继续书写。
- **课堂联动**　用同一题目的两份手写草稿分别触发提示，核对电脑收到的题干及画布快照，并比较两端文字。确认升级提示沿用原事件和草稿、在「老师管理」中选择的画像应用于新事件。中途换题、收起提示、断开 USB 或停止 Ollama 时也要验证平板仍可继续书写。
- **评测与补传**　用虚构学生代号绑定平板，领取任务后断开 USB，提交一份作答。确认显示「待同步」。重新连接并点「立即同步」，检查状态变为「教师已收件」。再次同步时，教师端应仍只有一份作答。
- **报告预览**　选择同一学生、同一目标的两份作答，在预览中核对草稿、帮助条件和证据编号。验证预览时可停在此处。主动生成或重新评判报告会向 OpenAI 发送评测材料。
- **文件导出**　点“导出”，核对弹窗的笔数、采样点数与 JSON 的 `meta.strokeCount`、`meta.pointCount`。点“另存到设备文件夹”，选择可写目录后检查副本。也可以取消选择，确认原文件仍在应用文档目录。

## 提交与合并

涉及判定和提示的改动，请记录触发类型、阈值、提示层级及来源。导出改动请核对 `stallEvents` 和历史计数。使用演示题干、虚构老师和人工绘制的测试笔迹复现问题。教师端模型故障可记录模型名称、耗时及返回状态。涉及故障回退和 APK 安装的具体步骤见 [README 验收用例](README.md#验收用例)。

从最新的 `main` 创建分支。沿用 `feature/`、`fix/`、`docs/` 或 `refactor/` 前缀，例如 `fix/export-copy`。每个 PR 聚焦一个问题，目标分支选择 `main`。仓库使用 Squash merge。

提交信息沿用 Conventional Commits 格式，例如 `fix(export): 修复另存时的错误提示`。请在 PR 中用中文说明改动，列出实际运行的命令或设备上观察到的结果。笔迹导出文件、依赖目录和本地构建产物请留在本机。

贡献遵循仓库的 [MIT 许可证](LICENSE)。
