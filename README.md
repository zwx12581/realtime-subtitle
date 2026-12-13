# 实时语音转中文字幕（Realtime Subtitle）

Windows 桌面软件：把电脑正在播放的英/日/韩/俄等外语语音，实时识别并翻译成简体中文字幕，悬浮显示在播放器上方。当前版本 **v1.3.6**。

## 功能

- **实时字幕**：抓取系统声音（WASAPI loopback，耳机插拔自动跟随），整句切分后识别+翻译，悬浮窗显示大字中文 + 小字原文对照；字幕框可拖动缩放，字体/字号/颜色/描边/透明度可调。
- **多识别模型可选**（设置里切换，首次使用自动下载）：
  - SenseVoice-Small（约 163MB，中/英/日/韩，低延迟，不支持俄语）
  - Fun-ASR-Nano（中/英/日，识别干净）
  - Whisper large-v3-turbo（约 1.5GB，英/日/韩/俄等，实时默认）
  - Whisper large-v3 完整版（约 2.9GB，电影预生成）
  - Parakeet TDT 0.6B v3（25 种欧洲语言含俄语）
  - 自定义 ggml .bin 模型
- **本地翻译**：优先调用本机 Ollama 模型（如 Hunyuan-MT、TranslateGemma、Qwen3 等，自动检测已装模型）；也可内置 Qwen3-4B GGUF（llama.cpp Vulkan）、自定义 GGUF、本地 API 或在线翻译。带上下文与术语表，译文口语化本地化。
- **电影文件模式**：拖入电影预生成双语 SRT，看片零延迟。
- **播放同步**：自动扫描系统媒体会话（SMTC）读播放进度对齐字幕；读不到时可用 F8 手动锚点校准；暂停联动、快进校准。
- **字幕保存与延迟报告**：自动保存双语 SRT/TXT；状态栏实时显示切句/排队/识别/翻译延迟分解，可导出延迟与显示验证报告。
- 多轮校对、短句模式、语言锁定、静音标记过滤、译文去重等。

实测参考（日语电影，SenseVoice + Hunyuan-MT）：总延迟中位数约 3 秒。实时字幕受切句与翻译耗时限制，无法零延迟；需要完全同步请用电影文件模式预生成。

## 安装使用

普通用户：下载 Releases 里的 Windows 安装包（`RealtimeSubtitle-v1.3.6-setup.exe`），双击安装，桌面快捷方式启动。首次运行按提示下载识别模型；翻译推荐先装 [Ollama](https://ollama.com) 并拉一个翻译模型（如 `ollama pull huihui_ai/hunyuan-mt-abliterated:7b-chimera`），软件会自动检测。

从源码运行（Windows，Python 3.12）：

```bat
pip install -r app/requirements.txt
python app/main.py
```

另需 whisper.cpp / llama.cpp / ffmpeg 等外部程序，见 `app/README.md` 与 `app/requirements.txt` 注释。安装器源码在 `installer-src/`（Go，含 installer/launcher/uninstaller）。

## 目录

- `app/` 应用源码（Python + tkinter）
- `tests/` 单元与回归测试
- `installer-src/` Windows 安装器/启动器/卸载器源码（Go）

## 字体说明

`app/fonts/` 内置马善政毛笔体与志莽行书，均为 SIL Open Font License 开源字体，许可证见同目录 `OFL-*.txt`。不含任何商业字体；方正启体等商业字体请用户自行购买安装后在设置里选择。

## 许可证

MIT，见 [LICENSE](LICENSE)。
