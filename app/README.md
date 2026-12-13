# 实时语音转中文字幕 v0.3

英/日/韩/俄语音实时转中文字幕。识别模型设置里选：large-v3-turbo（实时默认）/ large-v3 完整版（电影预生成）/ SenseVoice-Small（日韩实时，不支持俄语）/ 自定义 ggml .bin，
翻译优先 Ollama 本机模型（自动检测），也可内置 Qwen3-4B（llama.cpp Vulkan）、
自定义 GGUF、本地 API、在线。模型选择在「模型设置」页，保存在 config.json。

打包与安装见 dist/安装说明.md。源码模块：
- main.py 主界面+设置；config.py 配置与回退；downloader.py 模型下载（续传+镜像）
- asr_engine.py whisper-server 常驻识别 / whisper-cli 文件模式
- translator.py 上下文翻译（按模型名套模板）；realtime.py WASAPI+VAD 整句切分
- overlay.py 悬浮字幕窗；file_mode.py 电影生成双语 SRT
