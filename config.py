"""SnapPin 配置持久化 — 参照 PixPin 的配置结构。"""
import json
import os
import sys


def app_root() -> str:
    """应用根目录：源码运行 = 本文件所在目录；打包运行 = exe 所在目录
    （vendor 引擎随包放在 exe 旁边，onefile 解包临时目录里没有）。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


APP_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "SnapPin")
CONFIG_PATH = os.path.join(APP_DIR, "config.json")

DEFAULTS = {
    "hotkeys": {
        # 每个功能可绑两个组合：写成 "Ctrl+1, Ctrl+Alt+1"（第二个可省略）
        "capture": "Ctrl+1",          # 截图
        "close_all_pins": "Alt+2",    # 关闭所有贴图窗口
        "hide_show_pins": "Ctrl+Shift+2",  # 隐藏/显示所有贴图
        "pin_clipboard": "Ctrl+Alt+V",     # 剪贴板贴图
        # 截图后快捷动作（默认留空，按需在 设置→快捷键 绑定；框选松手即直达）
        "capture_pin": "",            # 框选即钉图
        "capture_live_tr": "",        # 框选即实时翻译
        "capture_translate": "",      # 框选即原图翻译
        "capture_longshot": "",       # 框选即长截图
        "capture_qr": "",             # 框选即二维码扫描
        "capture_gif": "",            # 框选即 GIF 录制
    },
    "capture": {
        "ui_detect": True,          # 窗口吸附
        "border_width": 3,          # 选区边框宽度
        "show_hint": True,          # 显示快捷键提示面板
        "show_magnifier": True,     # 框选前显示像素放大镜 + 吸色器
        "last_color": "#2563EB",    # 记住上次画笔颜色
        "line_width": 3,            # 记住上次线条粗细（1-10，值=像素宽）
        "mosaic_mode": "mosaic",    # mosaic / blur（马赛克 / 高斯模糊）
        "autosave": False,          # 截图完成后自动保存
        "retention_days": 30,       # 自动保存保留天数（0=永久）
        "corner_radius": 8,         # 截图圆角半径（0=直角）
    },
    "pin": {
        "opacity": 100,             # 贴图窗口默认透明度
        "shadow": True,             # 显示窗口阴影
        "wheel_zoom_anchor": "topleft",
    },
    "system": {
        "theme": "light",           # light / dark / system
        "tray_single_click": "settings",  # settings / capture / pin / none
        "autostart": False,
        "check_updates": True,     # 启动后静默检查新版本（GitHub Releases）
    },
    "ocr": {
        "layout_mode": "paragraph",  # paragraph / code / lines
    },
    "translate": {
        "engine": "online",     # online / glm / minimax / custom / ollama / local
        "api_base": "",         # 空 = 引擎预设端点（Ollama: http://localhost:11434）
        "api_key": "",          # API 密钥（在线直连 / Ollama / 离线插件无需）
        "model": "",            # 空 = 引擎预设模型（Ollama 自动检测，Qwen/DeepSeek 优先）
        "target": "zh-CN",      # 翻译目标语言
    },
    # === clip/pwman 挂载点：剪贴板历史 + 密码管理 ===
    "clip": {
        "enabled": True,           # 复制即自动记录
        "hotkey": "Alt+V",         # 打开剪贴板历史（可写 "Alt+V, Ctrl+Alt+V"）
        "db_path": "",             # 空 = %APPDATA%/SnapPin/clip.db
        "popup_pos": "cursor",     # cursor / center / remember
        "pin_stay": False,         # 锁定状态：粘贴后窗口保持打开
        "retention_days": 7,       # 历史保留天数（0=永久，常用项不受影响）
        "max_entries": 500,        # 最大条数（0=不限）
        "sync_enabled": False,     # 局域网同步（Ditto「朋友」式）
        "sync_port": 43110,        # 监听端口（两端需一致或用 host:port 指明）
        "sync_friends": "",        # 好友 IP/主机名，逗号分隔；空 = 只发不收不到
        "sync_password": "",       # 网络密码（两端需一致，明文不进网络）
    },
    "pwman": {
        "db_path": "",             # 空 = %APPDATA%/SnapPin/pw.db
    },
}


def load() -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))  # deep copy
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        for k, v in saved.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    except Exception:
        pass
    return cfg


def clip_db_path() -> str:
    """剪贴板历史默认数据库路径。"""
    return os.path.join(APP_DIR, "clip.db")


def pw_db_path() -> str:
    """密码管理默认数据库路径。"""
    return os.path.join(APP_DIR, "pw.db")


def save(cfg: dict) -> None:
    try:
        os.makedirs(APP_DIR, exist_ok=True)
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except Exception:
        pass


def cleanup_old_shots(days: int) -> int:
    """删除超过保留天数的自动保存截图，返回删除数。"""
    import glob
    import time
    if not days or days <= 0:
        return 0
    d = os.path.join(os.path.expanduser("~"), "Pictures", "SnapPin")
    cutoff = time.time() - days * 86400
    removed = 0
    for f in glob.glob(os.path.join(d, "*.png")):
        try:
            if os.path.getmtime(f) < cutoff:
                os.remove(f)
                removed += 1
        except Exception:
            pass
    return removed


def set_autostart(enable: bool) -> None:
    """开机自启 — 写 HKCU Run 键：打包运行启动 exe；源码运行用 pythonw 启动 main.py。"""
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0, winreg.KEY_SET_VALUE)
        if enable:
            if getattr(sys, "frozen", False):
                cmd = f'"{sys.executable}"'
            else:
                python = sys.executable.replace("python.exe", "pythonw.exe")
                main_py = os.path.join(app_root(), "main.py")
                cmd = f'"{python}" "{main_py}"'
            winreg.SetValueEx(key, "SnapPin", 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(key, "SnapPin")
            except FileNotFoundError:
                pass
        winreg.CloseKey(key)
    except Exception:
        pass
