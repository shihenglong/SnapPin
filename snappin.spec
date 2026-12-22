# -*- mode: python ; coding: utf-8 -*-
# SnapPin 打包配置：onefile exe（精简版，剔除未用 FFmpeg/QML/PDF/OpenGL/AVIF/多语言死肉；
# vendor 精简 OCR 与离线词典不进 exe，随发布 zip 放 exe 旁边）
# 构建：python -m PyInstaller --noconfirm snappin.spec

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    datas=[("docs/img/wechat_qr.png", "docs/img")],
    hiddenimports=[
        "PySide6.QtSvg", "PySide6.QtNetwork",
        "PIL.Image", "PIL._imaging",
        "ocr_engine", "ocr_layout", "offline_dict", "theme",
        "onnxruntime", "onnxruntime.capi._pybind_state",
        "cv2", "zxingcpp",
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "tkinter", "unittest", "pydoc", "pydoc_data", "doctest", "test",
        "numpy.testing", "numpy.f2py",
        "PIL.ImageTk", "PIL.ImageCms", "PIL.ImageFont",
        "PIL.WebPImagePlugin", "PIL.AvifImagePlugin",
        "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtOpenGL",
        "PySide6.QtPdf", "PySide6.QtWebEngineCore", "PySide6.QtMultimedia",
        "PySide6.Qt3DCore",
    ],
    noarchive=False,
)

# 方案 A 零改代码瘦身：剔除实测未被运行时引用的大型二进制/插件/非中英翻译包
_DROP_SUBSTRS = (
    # OpenCV 未用视频编解码（cv2.pyd 零静态依赖，可安全移除 -12.4 MB）
    "opencv_videoio_ffmpeg",
    # Qt 软件 OpenGL / QML / Quick / 虚拟键盘 / PDF（纯 QWidgets 无需 -15.7 MB）
    "opengl32sw.dll",
    "qt6quick",
    "qt6qml",
    "qt6opengl",
    "qt6virtualkeyboard",
    "qtvirtualkeyboardplugin",
    "qmltooling",
    "qt6pdf",
    "qpdf.dll",
    # Qt 冗余平台/图像/TLS 插件（保留 qwindows/qoffscreen/qico/qjpeg/qsvg/qgif/qschannel）
    "qdirect2d.dll",
    "qminimal.dll",
    "qtiff.dll",
    "qwebp.dll",
    "qwbmp.dll",
    "qtga.dll",
    "qicns.dll",
    "qopensslbackend.dll",
    "qcertonlybackend.dll",
    # Pillow 未用编解码器（GIF 录制仅依赖 _imaging，剔除 _avif 等 -5.4 MB）
    "pil/_avif",
    "pil/_webp",
    "pil/_imagingft",
    "pil/_imagingcms",
    "pil/_imagingtk",
    "pil/_imagingmath",
    "pil/_imagingmorph",
)


def _keep_toc_entry(entry) -> bool:
    dest = entry[0].replace("\\", "/").lower()
    if any(k in dest for k in _DROP_SUBSTRS):
        return False
    # 仅保留简体中文与英文 Qt 翻译文件（剔除 93 个小语种 -1.9 MB）
    if "/translations/" in dest or dest.startswith("pyside6/translations/"):
        if not (dest.endswith("_zh_cn.qm") or dest.endswith("_en.qm")):
            return False
    return True


a.binaries = [e for e in a.binaries if _keep_toc_entry(e)]
a.datas = [e for e in a.datas if _keep_toc_entry(e)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SnapPin",
    debug=False,
    strip=False,
    upx=False,
    console=False,
    icon="snappin.ico",
    version=None,
)
