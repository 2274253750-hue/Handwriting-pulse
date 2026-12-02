# Handwriting-pulse

## 简介

笔迹脉搏是一张安卓数学草稿纸。学生可以在平板上手写演算，在停顿涂改或书写明显减速时获得分层提示，并把笔迹和本次会话的事件导出为 JSON。

## 通过 USB 在平板上运行

应用源码和完整说明在 [`feature/stall-hints-history` 分支](https://github.com/2274253750-hue/Handwriting-pulse/tree/feature/stall-hints-history)。电脑准备 Node.js 24.x（至少 24.3.0）、npm 和 Android SDK Platform-Tools，平板安装与 Expo SDK 58 兼容的 Expo Go 并打开 USB 调试。用数据线连接并在平板上允许调试，确认 `adb devices -l` 显示 `device` 后运行以下命令。

```bash
git clone -b feature/stall-hints-history https://github.com/2274253750-hue/Handwriting-pulse.git
cd Handwriting-pulse
npm install
npm start
```

Expo 会在平板上打开项目，开发期间保持 USB 连接。[SDK 设置与 USB 连接排查](https://github.com/2274253750-hue/Handwriting-pulse/blob/feature/stall-hints-history/README.md#通过-usb-在安卓平板上运行)

## main 分支目录结构

```
.
├── .github/
│   ├── ISSUE_TEMPLATE/      # Issue 模板
│   └── PULL_REQUEST_TEMPLATE.md
├── .gitignore
├── CONTRIBUTING.md          # 贡献指南
├── LICENSE                  # MIT 许可证
└── README.md
```

## 参与贡献

欢迎参与本项目！开始之前请阅读 [贡献指南](CONTRIBUTING.md)。

协作流程简述：

1. 从 `main` 创建功能分支（如 `feature/xxx`）；
2. 提交改动并推送到自己的分支；
3. 发起 Pull Request，填写 PR 模板；
4. 合并方式为 **Squash merge**，合并后分支自动删除。

## 许可证

本项目采用 [MIT](LICENSE) 许可证。
