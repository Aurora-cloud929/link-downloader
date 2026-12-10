# 链接解析下载器 macOS 版（Apple Silicon）

这是基于上游开源项目 [MoyerZhang-Claude/link-downloader](https://github.com/MoyerZhang-Claude/link-downloader)
（GPL-3.0，见 `LICENSE`）的 macOS 适配。目标机器为 Apple Silicon（arm64）Mac，
系统要求 macOS 13 或更高版本。

## 已适配内容

- 数据目录：`~/Library/Application Support/VideoDownloader`
  （设置、历史、登录信息、日志、内核更新都在这里）；默认下载目录为
  `~/Downloads/链接解析下载器`。
- 登录信息加密：随机主密钥保存在 macOS 登录钥匙串，数据用 AES-256-GCM 加密；
  网盘/Telegram 账号由 Go 引擎用钥匙串中的密钥 AES-GCM 加密保存。
- 内置浏览器登录/嗅探：自动查找 `/Applications` 或 `~/Applications` 里的
  Microsoft Edge、Google Chrome、Chromium、Brave，使用独立配置目录和本机
  随机调试端口，行为与 Windows 版一致。
- 网盘引擎：Go 源码交叉编译为 `darwin/arm64`，带文件锁；FFmpeg/FFprobe
  使用静态 arm64 构建并打进 `.app`；YouTube 需要的 Deno 会按需下载
  `aarch64-apple-darwin` 版并校验哈希。
- 打开文件、在 Finder 中显示、移到废纸篓、菜单栏图标、单实例唤醒、
  子进程进程组清理、系统浅色/深色与苹方字体。
- 软件更新检查识别 `LinkDownloader-<版本>-macos-arm64.dmg/.zip` 发布附件。

## 在 Mac 上构建

需要：Python 3.11+、Go（版本见 `pan/go.mod`）、Xcode Command Line Tools。

```bash
./build_macos.sh
```

脚本会：创建 `.venv-macos` 并安装 `requirements-macos.txt`、编译
`pan/bin/pan-engine`、下载静态 arm64 FFmpeg/FFprobe 到 `ffmpeg/`、生成
`.icns` 图标、用 PyInstaller（`build_macos.spec`）打包，并产出：

- `dist/链接解析下载器.app`
- `dist/LinkDownloader-<版本>-macos-arm64.zip`
- `dist/LinkDownloader-<版本>-macos-arm64.dmg`
- `dist/SHA256SUMS-macos.txt`

## 用 GitHub Actions 构建

仓库里有 `.github/workflows/build-macos.yml`：在 GitHub 的 Actions 页面手动
运行 **Build macOS (Apple Silicon)**，或推送 `v*` 标签，完成后在运行结果的
Artifacts 里下载 `LinkDownloader-macos-arm64`（内含 zip、dmg 和校验文件）。

## 首次打开（未签名/未公证）

构建产物只有 ad-hoc 签名，没有 Apple Developer ID 签名和公证。第一次打开
可能被 Gatekeeper 拦截：请在 Finder 里右键（或按住 Control 点击）应用，
选择「打开」，再确认一次；也可以到「系统设置 → 隐私与安全性」里点
「仍要打开」。如果提示应用已损坏，通常是下载后隔离属性导致的，可在终端执行：

```bash
xattr -dr com.apple.quarantine /Applications/链接解析下载器.app
```

只对你自己构建或从可信来源取得的应用这样做。

## 已知限制

- 全局快捷键暂未实现（Windows 的 RegisterHotKey 无直接对应）；可用菜单栏
  图标解析剪贴板链接。设置页会明确提示。
- 窗口使用 macOS 原生标题栏，不复刻 Windows 的自绘标题栏按钮。
- 子进程清理基于进程组 + 正常退出钩子；应用被强制杀死时，ffmpeg/浏览器等
  子进程可能残留（Windows Job Object 能覆盖这种情况，macOS 没有等价机制）。
- 应用内更新只负责下载并校验 dmg/zip 并打开它，替换 `.app` 需手动拖入
  「应用程序」；没有静默安装。
- 钥匙串首次访问时系统可能弹窗询问是否允许；拒绝后登录信息无法加密保存。
- 本适配在 Linux 上完成了 Python 离线测试与 Go 交叉编译验证，但 `.app`
  的实际启动、浏览器登录、扫码登录和下载流程仍需在真实 Mac 上验证。

## 源码运行（开发）

```bash
python3 -m venv .venv-macos
.venv-macos/bin/pip install -r requirements-macos.txt
(cd pan && CGO_ENABLED=0 go build -tags nowebtorrent,purego_utp -o bin/pan-engine ./cmd/pan-engine)
.venv-macos/bin/python main.py
```

源码运行时 FFmpeg 从 `ffmpeg/` 目录或系统 PATH 查找（可用
`brew install ffmpeg`）；打包版自带静态 FFmpeg。

## 许可证

本项目遵循 GPL-3.0，见 `LICENSE`。FFmpeg 静态构建为 GPL 构建，
yt-dlp、PySide6 等依赖的许可证见上游 README 的致谢部分。
