# PyInstaller 单文件构建（v1.4.0）：一个 exe 下载即用，消灭分卷合并。
# 构建：pyinstaller packaging/RealtimeSubtitle.spec --noconfirm
# 说明：UPX 关闭（压缩壳是杀软误报主因）；版本信息资源写入 exe
# （无签名时也能降低误报）；模型首次使用自动下载到 exe 旁 models/；
# whisper/llama/ffmpeg 外部程序放 exe 旁同名目录即可被识别。
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
APP = os.path.join(ROOT, "app")
VERSION = open(os.path.join(APP, "VERSION.txt"), encoding="utf-8").read().strip()
ICON = os.path.join(ROOT, "packaging", "app.ico")

datas = [
    (os.path.join(APP, "fonts"), "fonts"),
    (os.path.join(APP, "icons"), "icons"),
    (os.path.join(APP, "VERSION.txt"), "."),
]
# sherpa-onnx 的原生库随包收集（SenseVoice/FunASR/Parakeet 引擎）
try:
    from PyInstaller.utils.hooks import collect_dynamic_libs, collect_data_files
    binaries = collect_dynamic_libs("sherpa_onnx")
    datas += collect_data_files("sherpa_onnx")
except Exception:
    binaries = []

a = Analysis(
    [os.path.join(APP, "main.py")],
    pathex=[APP],
    binaries=binaries,
    datas=datas,
    hiddenimports=[
        "pyaudiowpatch", "soundcard", "sherpa_onnx",
        "winsdk.windows.media.control",
        "cue_commit", "furigana", "process_capture",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=["matplotlib", "scipy", "pandas", "test"],
    noarchive=False,
)
pyz = PYZ(a.pure)

# Windows 版本信息资源（公司/产品/版本齐全，降杀软误报）
version_info = None
try:
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable,
        VarFileInfo, VarStruct, VSVersionInfo)
    vtuple = tuple(int(x) for x in VERSION.split(".")) + (0,)
    version_info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=vtuple, prodvers=vtuple),
        kids=[
            StringFileInfo([StringTable("080404B0", [
                StringStruct("CompanyName", "RealtimeSubtitle"),
                StringStruct("FileDescription", "实时语音转中文字幕"),
                StringStruct("FileVersion", VERSION),
                StringStruct("InternalName", "RealtimeSubtitle"),
                StringStruct("OriginalFilename",
                             f"RealtimeSubtitle-v{VERSION}-win64.exe"),
                StringStruct("ProductName", "实时语音转中文字幕"),
                StringStruct("ProductVersion", VERSION),
            ])]),
            VarFileInfo([VarStruct("Translation", [0x0804, 1200])]),
        ])
except Exception:
    version_info = None

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=f"RealtimeSubtitle-v{VERSION}-win64",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,               # 关 UPX：压缩壳显著提高杀软误报率
    runtime_tmpdir=None,
    console=False,           # GUI 程序无控制台窗口
    disable_windowed_traceback=False,
    icon=ICON if os.path.exists(ICON) else None,
    version=version_info,
)
