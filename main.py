"""SnapPin — PixPin 风格截图贴图工具（开源复刻 MVP）。

用法: pythonw main.py
快捷键: Ctrl+1 截图 · Ctrl+Alt+V 剪贴板贴图 · Alt+2 关闭全部贴图 · Ctrl+Shift+2 隐藏/显示
"""
import os
import sys
import threading
import faulthandler
import config as _config

if sys.stderr is None:            # pythonw/打包 exe 无控制台：重定向到日志文件
    try:
        os.makedirs(_config.APP_DIR, exist_ok=True)   # 新机器首启目录还不存在
        _log_path = os.path.join(_config.APP_DIR, "snappin.log")
        # 日志超过 2MB 自动轮转，避免常驻运行无限膨胀
        if os.path.isfile(_log_path) and os.path.getsize(_log_path) > 2 * 1024 * 1024:
            try:
                os.replace(_log_path, _log_path + ".bak")
            except OSError:
                pass
        sys.stderr = open(_log_path, "a", buffering=1, encoding="utf-8", errors="replace")
        sys.stdout = sys.stderr
    except Exception:
        sys.stderr = open(os.devnull, "w")   # 目录不可写也不能挡启动
        sys.stdout = sys.stderr
if sys.stderr is not None:
    faulthandler.enable()         # 崩溃栈也会写进日志

from PySide6.QtCore import QObject, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QIcon, QPixmap
from PySide6.QtWidgets import (QApplication, QMenu, QMessageBox,
                               QSystemTrayIcon)

import config
import theme
import updater
from icons import APP_ICON_SVG
from hotkeys import HotkeyManager, combo_key, split_combos
from ocr import OcrRunner, available as ocr_available
from translate import TranslateClient

HK_CAPTURE, HK_PIN, HK_CLOSE, HK_HIDE, HK_CLIP = 1, 2, 3, 4, 5
HK_CAP_PIN, HK_CAP_LIVE_TR, HK_CAP_TR, HK_CAP_LONGSHOT, HK_CAP_QR, HK_CAP_GIF = 6, 7, 8, 9, 10, 11


class _Relay(QObject):
    """App 非 QObject：更新检查子线程回调经此信号排队回主线程。"""
    fire = Signal(object)


def app_icon() -> QIcon:
    from PySide6.QtSvg import QSvgRenderer
    from PySide6.QtGui import QPainter
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    QSvgRenderer(APP_ICON_SVG.encode()).render(p)
    p.end()
    return QIcon(pm)


class SingleInstance:
    """单实例守卫：命名互斥体判唯一性，本地套接字只负责「第二次启动时
    通知首个实例打开设置」。

    旧实现只靠 QLocalSocket 探测：`waitForConnected(300)` 在冷启动/杀毒
    扫描下会超时，于是第二进程误判自己是首个实例，还对**正在运行的实例**
    执行 QLocalServer.removeServer() —— 两个实例并存，抢热键、抢托盘，
    表现为「快捷键失效 + 托盘图标消失」。互斥体不受连接时序影响。
    """
    name = "SnapPin-Instance-7f2a"
    _ERROR_ALREADY_EXISTS = 183

    def __init__(self, on_second):
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.CreateMutexW.restype = ctypes.c_void_p
        # handle 必须保活到进程结束：存成属性，交由 Python 对象生命周期持有
        self._mutex = k32.CreateMutexW(None, False, "Local\\" + self.name)
        already = (k32.GetLastError() == self._ERROR_ALREADY_EXISTS) \
            if self._mutex else False
        self.is_first = not already
        self.on_second = on_second
        if not self.is_first:
            self._notify_first()          # 已有实例：通知它打开设置后立刻退出
            return
        from PySide6.QtNetwork import QLocalServer
        QLocalServer.removeServer(self.name)   # 清理上次异常退出残留的管道
        self.server = QLocalServer()
        self.server.newConnection.connect(self._on_conn)
        self.server.listen(self.name)

    def _on_conn(self):
        c = self.server.nextPendingConnection()
        if c is not None:
            c.readAll()
            c.disconnectFromServer()
        if self.on_second:
            self.on_second()

    def _notify_first(self):
        from PySide6.QtNetwork import QLocalSocket
        s = QLocalSocket()
        s.connectToServer(self.name)
        if s.waitForConnected(1500):
            s.write(b"show")
            s.flush()
            s.waitForBytesWritten(300)
            s.disconnectFromServer()


class App:
    def __init__(self, qapp: QApplication):
        self.qapp = qapp
        self.qapp.setQuitOnLastWindowClosed(False)
        self.qapp.setWindowIcon(app_icon())
        self.cfg = config.load()
        self._t = theme.apply_app_palette(self.qapp, self.cfg)
        self._hk_fail_pending = []       # 热键失败提示聚合（防连发）
        self._hk_fail_timer = None
        self._settings_dlg = None        # 设置页单例（非模态，可与截图/贴图共存）
        self.ocr = OcrRunner() if ocr_available() else None
        self.translator = TranslateClient(self.cfg)
        self._pins_hidden = False

        self._make_tray()
        self._start_hotkeys()
        # === clip/pwman 挂载点：剪贴板历史 + 密码管理 ===
        self._pw_store = None
        self._pw_win = None
        self._pw_db = None
        self._init_clip()
        self._overlay = None
        self._warm_modules()             # 后台预热重依赖，首次热键不卡顿
        if self.cfg["capture"].get("autosave"):
            config.cleanup_old_shots(self.cfg["capture"].get("retention_days", 30))
        # 启动气泡：常驻应用每次启动给一次存在感提示（热键取实际配置）
        self.tray.showMessage("SnapPin 已启动",
                              f"{self._hk_text(self.cfg['hotkeys'].get('capture'))} 截图 · "
                              f"{self._hk_text(self.cfg['clip'].get('hotkey'))} 剪贴板历史 · "
                              f"双击托盘打开设置",
                              QSystemTrayIcon.Information, 2500)
        # 更新：启动 12s 后静默检查；发现新版自动后台下载，完成后气泡一键更新
        self._upd_ready = None
        self._relay = _Relay()
        self._relay.fire.connect(self._on_update_status)
        self._upd_flow = updater.UpdateFlow()
        self._upd_flow.subscribe(lambda k, p: self._relay.fire.emit((k, p)),
                                 replay=False)
        if self.cfg["system"].get("check_updates", True):
            QTimer.singleShot(12_000, self._check_updates_silent)

    # ------------------------------------------------ 检查更新
    def _check_updates_silent(self):
        self._upd_flow.start()

    def _on_update_status(self, pair):
        status, payload = pair
        if status == "update":
            if payload.get("can_install"):
                msg = "正在后台下载，完成后可一键更新"
            else:
                msg = "当前为源码运行，可到设置→关于 查看"
            self.tray.showMessage(f"SnapPin 发现新版本 {payload['tag']}", msg,
                                  QSystemTrayIcon.Information, 5000)
        elif status == "downloaded":
            self._upd_ready = payload
            self.tray.showMessage(
                f"SnapPin {payload['tag']} 已下载完成",
                "点击此气泡立即更新并重启（也可在 设置→关于 点「立即更新」）",
                QSystemTrayIcon.Information, 10000)
        # downloading / latest / error：启动检查保持静默，不打扰

    def _prompt_update(self):
        ready = self._upd_ready
        if not ready:
            return
        old = getattr(self, "_upd_box", None)
        if old is not None:
            try:
                old.show()
                old.raise_()
                old.activateWindow()
                return
            except RuntimeError:
                self._upd_box = None
        box = QMessageBox(None)
        box.setWindowFlags(box.windowFlags() | Qt.WindowStaysOnTopHint)
        box.setWindowModality(Qt.NonModal)
        box.setAttribute(Qt.WA_DeleteOnClose, True)
        box.setWindowTitle("更新已就绪")
        box.setText(f"SnapPin {ready['tag']} 已下载完成"
                    f"（{ready['size'] / 1048576:.0f} MB）。")
        box.setInformativeText("点「立即更新」会退出程序、替换文件并自动重新启动。")
        ok = box.addButton("立即更新", QMessageBox.AcceptRole)
        box.addButton("稍后", QMessageBox.RejectRole)
        box.setDefaultButton(ok)

        def _on_clicked(btn):
            if btn is not ok:
                return
            try:
                config.save(self.cfg)
                self._upd_flow.install()
            except Exception as exc:
                QMessageBox.warning(None, "无法自动更新", str(exc))
                return
            QTimer.singleShot(300, self.quit)

        box.buttonClicked.connect(_on_clicked)
        box.destroyed.connect(lambda: setattr(self, "_upd_box", None))
        self._upd_box = box
        box.show()
        box.raise_()
        box.activateWindow()

    def _on_tray_message_clicked(self):
        if self._upd_ready:
            self._prompt_update()

    @staticmethod
    def _warm_modules():
        """后台线程预 import 截图/贴图模块（numpy 等大依赖），并预热 OCR 模型。

        首次按热键时只剩抓屏一步同步开销；OCR 的 ONNX session 加载要 1~2 秒，
        放在这里预热后，用户钉图取字不用再等。"""
        def _do():
            for name in ("capture", "pinwin"):
                try:
                    __import__(name)
                except Exception:
                    pass
            try:
                import offline_dict as _od
                _od.warmup()
            except Exception:
                pass
            try:
                import ocr as _ocr
                if _ocr.available():
                    _ocr.OcrRunner().warmup()
            except Exception:
                pass
        threading.Thread(target=_do, daemon=True, name="snappin-warmup").start()

    # ------------------------------------------------ 托盘
    def _make_tray(self):
        self.tray = QSystemTrayIcon(app_icon())
        self.tray.setToolTip("SnapPin — 截图 / 贴图 / 剪贴板历史 / 密码管理")
        menu = QMenu()
        menu.setStyleSheet(theme.menu_qss(self._t))
        act_shot = QAction(f"截图 ({self._hk_text(self.cfg['hotkeys'].get('capture'))})", menu)
        act_pin = QAction("贴图（剪贴板）", menu)
        act_hide = QAction("隐藏/显示贴图", menu)
        act_close = QAction("关闭所有贴图", menu)
        act_clip = QAction(
            f"剪贴板历史 ({self._hk_text(self.cfg['clip'].get('hotkey'))})", menu)
        self._act_shot, self._act_clip = act_shot, act_clip
        act_pw = QAction("密码管理", menu)
        act_settings = QAction("设置…", menu)
        act_quit = QAction("退出", menu)
        act_shot.triggered.connect(self.start_capture)
        act_pin.triggered.connect(self.pin_clipboard)
        act_hide.triggered.connect(self.toggle_pins)
        act_close.triggered.connect(self.close_pins)
        act_clip.triggered.connect(self.toggle_clip)
        act_pw.triggered.connect(self.open_pwman)
        act_settings.triggered.connect(self.open_settings)
        act_quit.triggered.connect(self.quit)
        for a in (act_shot, act_pin, act_hide, act_close, act_clip):
            menu.addAction(a)
        menu.addSeparator()
        self._menu = menu
        menu.addAction(act_pw)
        menu.addAction(act_settings)
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        self.tray.messageClicked.connect(self._on_tray_message_clicked)
        self.tray.show()

    def _tray_activated(self, reason):
        act = self.cfg["system"].get("tray_single_click", "settings")
        if reason == QSystemTrayIcon.Trigger:
            if act == "settings":
                self.open_settings()
            elif act == "capture":
                self.start_capture()
            elif act == "pin":
                self.pin_clipboard()

    # ------------------------------------------------ 热键
    _HK_NAMES = {HK_CAPTURE: "截图", HK_PIN: "剪贴板贴图", HK_CLOSE: "关闭所有贴图",
                 HK_HIDE: "隐藏/显示贴图", HK_CLIP: "剪贴板历史",
                 HK_CAP_PIN: "快捷钉图", HK_CAP_LIVE_TR: "快捷实时翻译",
                 HK_CAP_TR: "快捷原图翻译", HK_CAP_LONGSHOT: "快捷长截图",
                 HK_CAP_QR: "快捷二维码扫描", HK_CAP_GIF: "快捷 GIF 录制"}

    @staticmethod
    def _hk_text(value) -> str:
        """热键展示文本：取首个组合（未配置时给「未设置」）。"""
        parts = split_combos(value)
        return parts[0] if parts else "未设置"

    def _start_hotkeys(self):
        self._hk_paused = False
        hk = self.cfg["hotkeys"]
        raw = {HK_CAPTURE: hk.get("capture", ""),
               HK_PIN: hk.get("pin_clipboard", ""),
               HK_CLOSE: hk.get("close_all_pins", ""),
               HK_HIDE: hk.get("hide_show_pins", ""),
               HK_CLIP: self.cfg["clip"].get("hotkey", ""),
               HK_CAP_PIN: hk.get("capture_pin", ""),
               HK_CAP_LIVE_TR: hk.get("capture_live_tr", ""),
               HK_CAP_TR: hk.get("capture_translate", ""),
               HK_CAP_LONGSHOT: hk.get("capture_longshot", ""),
               HK_CAP_QR: hk.get("capture_qr", ""),
               HK_CAP_GIF: hk.get("capture_gif", "")}
        # 每个功能可绑两个组合：逐组合校验，非法 / 与已占用组合重复的剔除并提示
        combos, owner = {}, {}
        for hid, value in raw.items():
            name = self._HK_NAMES[hid]
            keep = []
            for combo in split_combos(value):
                key = combo_key(combo)
                if key is None:
                    self._queue_hk_fail(f"{name}（{combo}）无法识别，已跳过")
                    continue
                if key in owner:
                    if owner[key] == hid:
                        continue            # 同一功能填了重复组合：静默去重
                    self._queue_hk_fail(f"{name}（{combo}）与其他功能重复，已跳过")
                    continue
                owner[key] = hid
                keep.append(combo)
            combos[hid] = keep
        self.hotkeys = HotkeyManager(combos)
        self.hotkeys.triggered.connect(self._on_hotkey)
        self.hotkeys.registration_failed.connect(self._hk_failed)

    def _hk_failed(self, hk_id, combo=""):
        tail = f"（{combo}）" if combo else ""
        self._queue_hk_fail(
            f"{self._HK_NAMES.get(hk_id, f'#{hk_id}')}{tail}注册失败"
            f"（可能被其他软件占用），可在 设置→快捷键 修改")

    def _queue_hk_fail(self, text: str):
        self._hk_fail_pending.append(text)
        if self._hk_fail_timer is None:
            self._hk_fail_timer = QTimer()  # App 非 QObject,不能作 parent,靠引用保活
            self._hk_fail_timer.setSingleShot(True)
            self._hk_fail_timer.setInterval(600)
            self._hk_fail_timer.timeout.connect(self._show_hk_failed)
        self._hk_fail_timer.start()

    def _show_hk_failed(self):
        if not self._hk_fail_pending:
            return
        msg = "\n".join(self._hk_fail_pending)
        self._hk_fail_pending = []
        if self._settings_dlg is not None and self._settings_dlg.isVisible():
            try:
                self._settings_dlg.show_hk_notice(msg.replace("\n", "；"))
            except Exception:
                pass
        self.tray.showMessage("SnapPin 快捷键", msg,
                              QSystemTrayIcon.Information, 4500)

    def set_hotkeys_paused(self, paused: bool):
        """录入快捷键期间临时屏蔽全局热键，防止按下已绑定热键触发死循环。
        仅切换标志位 + 异步防抖重挂，绝不在 focusOutEvent 等 UI 事件中同步 wait() 卡死主线程。"""
        paused = bool(paused)
        self._hk_paused = paused
        if not hasattr(self, "_hk_sync_timer") or self._hk_sync_timer is None:
            self._hk_sync_timer = QTimer()
            self._hk_sync_timer.setSingleShot(True)
            self._hk_sync_timer.setInterval(80)
            self._hk_sync_timer.timeout.connect(self._flush_hotkeys_paused)
        self._hk_sync_timer.start()

    def _flush_hotkeys_paused(self):
        paused = getattr(self, "_hk_paused", False)
        if paused:
            if getattr(self, "hotkeys", None) is not None:
                self.hotkeys.stop()
        else:
            if getattr(self, "hotkeys", None) is not None:
                self.hotkeys.stop()
            self._start_hotkeys()

    def _on_hotkey(self, hk_id):
        if getattr(self, "_hk_paused", False):
            return
        if self._settings_dlg is not None:
            try:
                if self._settings_dlg.isVisible() and self._settings_dlg.is_capturing_hotkey():
                    return
            except RuntimeError:
                self._settings_dlg = None
        if hk_id == HK_CAPTURE:
            self.start_capture()
        elif hk_id == HK_PIN:
            self.pin_clipboard()
        elif hk_id == HK_CLOSE:
            self.close_pins()
        elif hk_id == HK_HIDE:
            self.toggle_pins()
        elif hk_id == HK_CLIP:
            self.toggle_clip()
        elif hk_id == HK_CAP_PIN:
            self.start_capture(auto_action="pin")
        elif hk_id == HK_CAP_LIVE_TR:
            self.start_capture(auto_action="live_tr")
        elif hk_id == HK_CAP_TR:
            self.start_capture(auto_action="translate")
        elif hk_id == HK_CAP_LONGSHOT:
            self.start_capture(auto_action="longshot")
        elif hk_id == HK_CAP_QR:
            self.start_capture(auto_action="qrcode")
        elif hk_id == HK_CAP_GIF:
            self.start_capture(auto_action="gif")

    # ------------------------------------------------ 剪贴板历史/密码管理（clip/pwman 挂载点）
    def toggle_clip(self):
        if self.clip_win:
            self.clip_win.popup()

    def _ensure_pw_store(self, quiet: bool = False):
        """惰性创建/复用密码库连接；db 路径变更时重建（旧窗口一并关掉）。

        quiet=True 供剪贴板窗口搜索时调用：失败不弹窗只返回 None。
        """
        new_db = self.cfg["pwman"].get("db_path") or config.pw_db_path()
        if self._pw_store is not None and self._pw_db == new_db:
            return self._pw_store
        if self._pw_win is not None:      # 旧窗口指向旧库
            self._pw_win.hide()
            self._pw_win.deleteLater()
            self._pw_win = None
        if self._pw_store is not None:
            try:
                self._pw_store.close()
            except Exception:
                pass
        try:
            d = os.path.dirname(new_db)
            if d:
                os.makedirs(d, exist_ok=True)
            from pwman import PasswordStore
            self._pw_store = PasswordStore(new_db)
            self._pw_db = new_db
            return self._pw_store
        except Exception as exc:
            self._pw_store = None
            self._pw_db = None
            if not quiet:
                QMessageBox.critical(None, "SnapPin 密码管理",
                                     f"密码库打开失败：{exc}\n\n路径：{new_db}")
            return None

    def open_pwman(self):
        store = self._ensure_pw_store()
        if store is None:
            return
        if self._pw_win is None:
            from pwmanwin import PwmanWindow
            sup = self.clip_monitor.suppress_next if self.clip_monitor else None
            self._pw_win = PwmanWindow(store, self.cfg, sup)
        self._pw_win.show_up()

    def _init_clip(self):
        self.clip_store = None
        self.clip_monitor = None
        self.clip_win = None
        self.clip_sync = None
        self._clip_db = None
        cc = self.cfg["clip"]
        if not cc.get("enabled", True):
            return
        from clip import ClipStore, ClipMonitor
        from clipwin import ClipWindow
        self._clip_db = cc.get("db_path") or config.clip_db_path()
        d = os.path.dirname(self._clip_db)
        if d:
            os.makedirs(d, exist_ok=True)
        self.clip_store = ClipStore(self._clip_db)
        self.clip_monitor = ClipMonitor(self.clip_store, enabled=True)
        self.clip_win = ClipWindow(self.clip_store, self.cfg, self.clip_monitor,
                                   on_settings=self.open_settings,
                                   pw_provider=lambda: self._ensure_pw_store(quiet=True),
                                   on_pwman=self.open_pwman)
        # 局域网同步（Ditto「朋友」式）：本机新条目发给好友，收到的回放剪贴板
        from clipsync import ClipSync
        self.clip_sync = ClipSync(self.clip_store, self.cfg,
                                  suppress=self.clip_monitor.suppress_next)
        self.clip_monitor.changed.connect(self.clip_sync.send_clip)
        self.clip_sync.received.connect(self._on_clip_received)

    def _on_clip_received(self, _cid):
        """收到局域网条目：历史窗口开着就刷新，让远端条目立刻可见。"""
        if self.clip_win is not None and self.clip_win.isVisible():
            self.clip_win.refresh()

    def _teardown_clip(self):
        for attr in ("clip_sync", "clip_monitor", "clip_win"):
            obj = getattr(self, attr, None)
            if obj:
                try:
                    if hasattr(obj, "stop"):
                        obj.stop()
                    if hasattr(obj, "hide"):
                        obj.hide()
                except Exception:
                    pass
                obj.deleteLater()
        if getattr(self, "clip_store", None) is not None:
            self.clip_store.close()
        self.clip_monitor = None
        self.clip_win = None
        self.clip_sync = None
        self.clip_store = None
        self._clip_db = None

    def _apply_clip_settings(self):
        """设置保存后同步剪贴板模块：开关/数据库路径变更时重建，保留策略即时生效。"""
        cc = self.cfg["clip"]
        enabled = cc.get("enabled", True)
        new_db = cc.get("db_path") or config.clip_db_path()
        on = self.clip_monitor is not None
        if enabled != on or (on and self._clip_db != new_db):
            self._teardown_clip()
            self._init_clip()
        elif self.clip_store:
            self.clip_store.retention_days = int(cc.get("retention_days", 7) or 0)
            self.clip_store.max_entries = int(cc.get("max_entries", 500) or 0)
            if self.clip_sync is not None:
                self.clip_sync.reload()       # 局域网同步开关/端口/好友即时生效
        err = getattr(self.clip_sync, "last_error", "") if self.clip_sync else ""
        if err:
            self.tray.showMessage("SnapPin 局域网同步", err,
                                  QSystemTrayIcon.Warning, 6000)

    # ------------------------------------------------ 截图
    def start_capture(self, auto_action: str = ""):
        if self._overlay is not None:
            try:
                if self._overlay.isVisible() or getattr(self._overlay, "_longshot", False) \
                        or getattr(self._overlay, "_gif", False):
                    # 长截图/GIF 期间再次按截图热键：把工具栏与预览窗抬升置顶并提示，
                    # 绝不静默吞掉导致用户误以为工具失效
                    self._overlay.reveal_active_mode()
                    return
            except RuntimeError:
                self._overlay = None
        # 总闸防御：
        # 1) 若右键菜单正打开着，先收起菜单避免其拦截截图鼠标事件
        popup = self.qapp.activePopupWidget()
        if popup is not None:
            try:
                popup.close()
            except Exception:
                pass
        # 2) 若有真正必须模态的对话框（如保存路径/编辑密码/删除确认）正打开着，
        #    直接置前该对话框而不启动无法接收鼠标事件的「半死」截图覆盖层
        modal = self.qapp.activeModalWidget()
        if modal is not None:
            try:
                modal.raise_()
                modal.activateWindow()
            except Exception:
                pass
            return
        from PySide6.QtGui import QCursor
        from capture import CaptureOverlay
        screen = self.qapp.screenAt(QCursor.pos()) or self.qapp.primaryScreen()
        # 如果设置窗正在展示且处于快捷键录入态，直接忽略
        settings_dlg = getattr(self, "_settings_dlg", None)
        if settings_dlg is not None:
            try:
                if settings_dlg.isVisible() and settings_dlg.is_capturing_hotkey():
                    return
            except RuntimeError:
                self._settings_dlg = None
        self._overlay = CaptureOverlay(
            screen, self.cfg, ocr_runner=self.ocr, translator=self.translator,
            auto_action=auto_action)
        self._overlay.setAttribute(Qt.WA_DeleteOnClose, True)
        self._overlay.sig_pin.connect(self._on_pin)
        self._overlay.sig_pin_translate.connect(self._on_pin_translate)
        # 自动/手动保存不再弹托盘气泡（用户反馈太烦）；复制后显式落库一次，
        # 不依赖 dataChanged——抑制残留可能吞掉、50ms 合并可能晚于窗口关闭
        if self.clip_monitor is not None:
            self._overlay.sig_copied.connect(self.clip_monitor.capture_now)
        self._overlay.sig_cancelled.connect(lambda: setattr(self, "_overlay", None))
        self._overlay.destroyed.connect(lambda: setattr(self, "_overlay", None))
        self._overlay.start()
        self._overlay.raise_()
        self._overlay.activateWindow()

    def _on_pin(self, pix: QPixmap, glob: QRect, translate: bool = False):
        try:
            from pinwin import PinWindow
            op = self.cfg["pin"].get("opacity", 100) / 100.0
            w = PinWindow(pix, glob.topLeft(), self.cfg, self.ocr, self.translator)
            w.show()
            w.setWindowOpacity(op)
            # 新钉出贴图始终可见，并复位隐藏态（避免曾误按隐藏后新贴图全隐身）
            self._pins_hidden = False
            if translate:
                # 钉图即翻译：取字还在跑时 translate_replace 自己等 OCR 完成后重试
                w.translate_replace()
        except Exception:
            import traceback
            traceback.print_exc()

    def _on_pin_translate(self, pix: QPixmap, glob: QRect):
        """工具栏「钉图并翻译」：先钉到桌面，再立即开始整图翻译。"""
        self._on_pin(pix, glob, translate=True)

    def pin_clipboard(self):
        cb = QApplication.clipboard()
        pix = cb.pixmap()
        if pix.isNull():
            self.tray.showMessage("SnapPin", "剪贴板中没有图片", QSystemTrayIcon.Information, 2500)
            return
        from PySide6.QtGui import QCursor
        self._on_pin(pix, QRect(QCursor.pos(), pix.size()))

    # ------------------------------------------------ 贴图管理
    def close_pins(self):
        from pinwin import PinWindow
        PinWindow.close_all()
        self._pins_hidden = False

    def toggle_pins(self):
        from pinwin import PinWindow
        if not PinWindow.instances:
            self._pins_hidden = False
            return
        PinWindow.toggle_visible()
        self._pins_hidden = not any(w.isVisible() for w in PinWindow.instances)

    # ------------------------------------------------ 设置
    def open_settings(self):
        """非模态单例：已打开则激活；不阻塞截图/贴图/热键等任何窗口。

        pythonw 没有控制台，托盘槽里的异常会被静默吞掉（表现为「点了没
        反应」）——这里落盘日志 + 托盘气泡提示，不再无声失败。"""
        try:
            from settings_ui import SettingsDialog
            if self._settings_dlg is None:
                self._settings_dlg = SettingsDialog(self.cfg, self._apply_settings)
                self._settings_dlg._app = self  # 扩展设置页回调（打开密码管理等）
            self._settings_dlg.show_up()
        except Exception:
            import os
            import traceback
            log = os.path.join(os.environ.get("TEMP", os.getcwd()),
                               "SnapPin_error.log")
            try:
                with open(log, "a", encoding="utf-8") as f:
                    f.write(traceback.format_exc() + "\n")
            except OSError:
                pass
            self.tray.showMessage("SnapPin", f"打开设置失败，详见 {log}",
                                  QSystemTrayIcon.Warning, 4000)

    def _apply_theme(self):
        """将当前主题即时同步到 QApplication 调色板与全部已打开窗口/托盘菜单。"""
        self._t = theme.apply_app_palette(self.qapp, self.cfg)
        if getattr(self, "_menu", None) is not None:
            self._menu.setStyleSheet(theme.menu_qss(self._t))
        if getattr(self, "_settings_dlg", None) is not None:
            self._settings_dlg.apply_theme(self._t)
        if getattr(self, "clip_win", None) is not None:
            self.clip_win.apply_theme(self._t)
        if getattr(self, "_pw_win", None) is not None:
            self._pw_win.apply_theme(self._t)
        try:
            from pinwin import PinWindow
            for pw in list(PinWindow.instances):
                if hasattr(pw, "apply_theme"):
                    pw.apply_theme(self._t)
        except Exception:
            pass

    def _apply_settings(self):
        config.save(self.cfg)
        self._apply_theme()
        config.set_autostart(self.cfg["system"]["autostart"])
        if self.cfg["capture"].get("autosave"):
            n = config.cleanup_old_shots(self.cfg["capture"].get("retention_days", 30))
            if n:
                self.tray.showMessage("SnapPin", f"已清理 {n} 张过期截图",
                                      QSystemTrayIcon.Information, 2500)
        self.hotkeys.stop()
        self._start_hotkeys()
        self._apply_clip_settings()
        # 托盘菜单文案与换过的热键保持一致
        self._act_shot.setText(
            f"截图 ({self._hk_text(self.cfg['hotkeys'].get('capture'))})")
        self._act_clip.setText(
            f"剪贴板历史 ({self._hk_text(self.cfg['clip'].get('hotkey'))})")
        # 设置窗口可见时底部已有「✓ 已应用并保存」内联提示，不再重复弹系统通知打扰
        dlg = getattr(self, "_settings_dlg", None)
        if dlg is None or not dlg.isVisible():
            self.tray.showMessage("SnapPin", "设置已保存",
                                  QSystemTrayIcon.Information, 2000)

    def quit(self):
        self.hotkeys.stop()
        if self._overlay is not None:
            try:
                self._overlay.close()
            except Exception:
                pass
            self._overlay = None
        try:
            from pinwin import PinWindow
            PinWindow.close_all()
        except Exception:
            pass
        if self.ocr is not None and hasattr(self.ocr, "stop"):
            try:
                self.ocr.stop()
            except Exception:
                pass
        self._teardown_clip()
        if getattr(self, "_pw_store", None):
            try:
                self._pw_store.close()
            except Exception:
                pass
        self.tray.hide()
        self.qapp.quit()


def _setup_app_identity():
    """注册独立 Windows AppUserModelID，避免源码 pythonw 运行时通知横幅显示为 Python 图标/名称。"""
    if sys.platform != "win32":
        return
    aumid = "SnapPin.Desktop.App"
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(aumid)
    except Exception:
        pass
    try:
        import winreg
        ico = os.path.join(config.app_root(), "snappin.ico")
        if not os.path.isfile(ico):
            meipass = getattr(sys, "_MEIPASS", "")
            cand = os.path.join(meipass, "snappin.ico") if meipass else ""
            if cand and os.path.isfile(cand):
                ico = cand
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                              rf"Software\Classes\AppUserModelId\{aumid}") as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "SnapPin")
            if os.path.isfile(ico):
                winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, os.path.abspath(ico))
    except Exception:
        pass


def main():
    # 防呆：环境里若带着 QT_QPA_PLATFORM=offscreen（CI / 某些 shell 会导出），
    # 主程序会静默进入离屏模式——没有托盘图标、窗口不可见、热键按下去也没
    # 反应，表现就是「启动了但什么都没有」。除显式要求外一律清掉。
    if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
        os.environ.pop("QT_QPA_PLATFORM", None)
    _setup_app_identity()
    qapp = QApplication(sys.argv)
    qapp.setApplicationName("SnapPin")
    qapp.setApplicationDisplayName("SnapPin")
    qapp.setWindowIcon(app_icon())
    theme.apply_app_palette(qapp, config.load())
    app_holder = {}

    def on_second():
        a = app_holder.get("app")
        if a:
            a.open_settings()

    si = SingleInstance(on_second)
    if not si.is_first:
        return 0

    app = App(qapp)
    app_holder["app"] = app
    return qapp.exec()


if __name__ == "__main__":
    sys.exit(main())
