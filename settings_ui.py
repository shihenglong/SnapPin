"""设置窗口 — Apple macOS System Settings 风格工作台（Light / Dark / System 三态主题）。

视觉设计（对标 macOS Sonoma / Sequoia 系统设置）：
- 左侧磨砂冷灰侧栏（#ECECEF / #262629）：顶部精简品牌 + 苹果圆角搜索栏 + 22×22 彩色 Squircle 图标徽章；
- 右侧 Grouped Inset 卡片（#F5F5F7 / #1E1E20 画布 + 12px 圆角卡片 + 左缩进 16px hairline 分割线）；
- 通用页内置 macOS 同款「浅色 / 深色 / 跟随系统」三张迷你桌面缩略图外观选择器；
- 全面采用自绘 Apple 控件：ToggleSwitch、双箭头 ModernComboBox、AppleStepper、苹果风键帽 HotkeyEdit。
"""
import os
import sys

from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import (QBrush, QColor, QDesktopServices, QIcon, QKeyEvent,
                           QPainter, QPainterPath, QPen, QPixmap)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QProgressBar,
                               QPushButton, QScrollArea, QStackedWidget,
                               QToolButton, QVBoxLayout, QWidget)

import config
import ocr
import theme
import translate
import updater
import version
from hotkeys import combo_key, split_combos
from icons import APP_ICON_SVG, icon, pixmap as svg_pixmap

_TR_ENGINES = [
    ("online", "在线直连（免 Key · 推荐）"),
    ("glm", "GLM API（智谱）"),
    ("minimax", "MiniMax API"),
    ("custom", "自定义 OpenAI 兼容"),
    ("ollama", "Ollama（本地大模型）"),
    ("local", "内置轻量词典（纯离线）"),
]

_TR_PRESET_TIP = {
    "online": "免 Key 免配置：必应批量直连 → Google GTX → MyMemory 容灾；断网自动降级至内置超轻词典。",
    "glm": "预设 https://open.bigmodel.cn/api/paas/v4 · glm-4.7-flash；未填 Key 自动退回免 Key 在线直连。",
    "minimax": "预设 https://api.minimaxi.com/v1 · MiniMax-M2；未填 Key 自动退回免 Key 在线直连。",
    "custom": "填写 OpenAI 兼容端点（至 /v1）与模型名；未填 Key 自动退回免 Key 在线直连。",
    "ollama": "本机 Ollama（http://localhost:11434）自动探测 Qwen/DeepSeek；兼容 LM Studio /v1 端点。",
    "local": "内置英汉/汉英双向超轻词典（39.8 万词条 · 3.8 MB · 零外部进程），纯离线即开即用。",
}

_HK_PUNCT_KEYS = {
    Qt.Key_QuoteLeft: "`", Qt.Key_Minus: "-", Qt.Key_Equal: "=",
    Qt.Key_BracketLeft: "[", Qt.Key_BracketRight: "]", Qt.Key_Backslash: "\\",
    Qt.Key_Semicolon: ";", Qt.Key_Apostrophe: "'", Qt.Key_Comma: ",",
    Qt.Key_Period: ".", Qt.Key_Slash: "/",
}

_HK_SHIFT_KEYS = {
    Qt.Key_Exclam: "1", Qt.Key_At: "2", Qt.Key_NumberSign: "3",
    Qt.Key_Dollar: "4", Qt.Key_Percent: "5", Qt.Key_AsciiCircum: "6",
    Qt.Key_Ampersand: "7", Qt.Key_Asterisk: "8", Qt.Key_ParenLeft: "9",
    Qt.Key_ParenRight: "0", Qt.Key_AsciiTilde: "`", Qt.Key_Underscore: "-",
    Qt.Key_Plus: "=", Qt.Key_BraceLeft: "[", Qt.Key_BraceRight: "]",
    Qt.Key_Bar: "\\", Qt.Key_Colon: ";", Qt.Key_QuoteDbl: "'",
    Qt.Key_Less: ",", Qt.Key_Greater: ".", Qt.Key_Question: "/",
}

# (icon_name, label, apple_squircle_color, search_keywords)
_NAV = [
    ("nav_system", "通用", "#8E8E93", "通用 外观 主题 浅色 深色 跟随系统 开机 自启 托盘"),
    ("nav_shot", "截图", "#007AFF", "截图 选区 吸附 放大镜 取色 马赛克 高斯模糊 边框 圆角 自动保存"),
    ("nav_pin", "贴图", "#FF9500", "贴图 透明度 阴影 划词 翻译 搜索"),
    ("nav_clip", "剪贴板", "#30B0C7", "剪贴板 历史 弹出 保留 局域网 同步 好友 端口"),
    ("nav_pw", "密码管理", "#5856D6", "密码 账号 加密 DPAPI 数据库"),
    ("nav_tr", "OCR 与翻译", "#34C759", "OCR 文字 识别 排版 翻译 必应 Google Ollama GLM MiniMax 离线 词典 语言"),
    ("nav_hotkey", "快捷键", "#AF52DE", "快捷键 热键 截图 贴图 剪贴板 Alt Ctrl Shift"),
    ("nav_about", "关于", "#636366", "关于 版本 更新 检查 数据 目录"),
]


def _brand_pixmap(size: int = 26) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    QSvgRenderer(APP_ICON_SVG.encode()).render(p)
    p.end()
    return pm


def _squircle_icon(icon_name: str, bg_hex: str, size: int = 22) -> QIcon:
    """绘制 Apple System Settings 招牌 22×22 彩色圆角方徽章 + 居中白色细线性图标。"""
    dpr = 2
    px = size * dpr
    pm = QPixmap(px, px)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(bg_hex))
    p.drawRoundedRect(QRectF(0, 0, px, px), 5.5 * dpr, 5.5 * dpr)
    inner = svg_pixmap(icon_name, "#FFFFFF", int(14 * dpr), 1.8)
    off = (px - inner.width()) // 2
    p.drawPixmap(off, off, inner)
    p.end()
    pm.setDevicePixelRatio(dpr)
    return QIcon(pm)


def _build_qss(t: dict) -> str:
    return (
        f"#SettingsWin{{background:transparent;color:{t['text']};font-family:{theme.FONT_UI};}}"
        f"#SettingsShell{{background:{t['bg']};border:1px solid {t['border_strong']};border-radius:12px;}}"
        f"#Sidebar{{background:{t['sidebar']};border-right:1px solid {t['border']};"
        f"border-top-left-radius:12px;border-bottom-left-radius:12px;}}"
        f"#BrandName{{font-size:14px;font-weight:700;color:{t['text']};background:transparent;}}"
        f"#BrandVer{{font-size:11px;font-weight:500;color:{t['muted']};background:transparent;"
        f"font-family:{theme.FONT_MONO};}}"
        f"#WinCloseBtn{{border:none;border-radius:7px;background:transparent;padding:0;}}"
        f"#WinCloseBtn:hover{{background:#EF4444;}}"
        f"#WinCloseBtn:pressed{{background:#DC2626;}}"
        f"#SideSearch{{border:1px solid {t['border']};border-radius:8px;"
        f"background:{t['card']};color:{t['text']};padding:4px 8px 4px 4px;font-size:12px;}}"
        f"#SideSearch:focus{{border-color:{t['accent']};}}"
        f"#NavList{{background:transparent;border:none;outline:0;}}"
        f"#NavList::item{{color:{t['text']};padding:0 10px;height:36px;border-radius:8px;"
        f"margin:1px 10px;font-size:13px;font-weight:500;}}"
        f"#NavList::item:hover{{background:{t['hover']};}}"
        f"#NavList::item:selected{{background:{t['accent']};color:{t['accent_fg']};font-weight:600;}}"
        f"#PageTitle{{font-size:20px;font-weight:700;color:{t['text']};background:transparent;}}"
        f"#GroupHeader{{font-size:12px;font-weight:600;color:{t['muted']};"
        f"background:transparent;padding:0 0 2px 14px;}}"
        f"#PageCard{{background:{t['card']};border-radius:12px;border:1px solid {t['border']};}}"
        f"#Hairline{{background:{t['divider']};border:none;}}"
        f"QLabel[rowname]{{font-size:13px;font-weight:500;color:{t['text']};background:transparent;}}"
        f"QLabel[rowdesc]{{font-size:11.5px;color:{t['muted']};background:transparent;}}"
        f"QLabel[note]{{font-size:11.5px;color:{t['muted']};background:transparent;}}"
        f"#PillOk{{font-size:11.5px;font-weight:600;color:{t['success']};"
        f"background:{t['success_bg']};border-radius:7px;padding:4px 10px;}}"
        f"#PillInfo{{font-size:11.5px;font-weight:500;color:{t['text2']};"
        f"background:{t['raised']};border-radius:7px;padding:4px 10px;}}"
        f"QPushButton{{border:1px solid {t['border_strong']};border-radius:8px;"
        f"background:{t['card']};padding:6px 16px;color:{t['text']};font-size:12.5px;font-weight:500;}}"
        f"QPushButton:hover{{background:{t['hover']};border-color:{t['border_strong']};}}"
        f"QPushButton:pressed{{background:{t['raised']};}}"
        f"QPushButton[primary=\"true\"]{{background:{t['accent']};color:{t['accent_fg']};"
        f"border:none;border-radius:8px;padding:6px 18px;font-weight:600;}}"
        f"QPushButton[primary=\"true\"]:hover{{background:{t['accent_hover']};color:{t['accent_fg']};}}"
        f"QPushButton[primary=\"true\"]:pressed{{background:{t['accent_press']};}}"
        f"QComboBox{{border:1px solid {t['border_strong']};border-radius:8px;"
        f"padding:4px 28px 4px 10px;background:{t['card']};color:{t['text']};"
        f"min-height:22px;font-size:12.5px;}}"
        f"QComboBox:hover{{border-color:{t['accent']};}}"
        f"QComboBox::drop-down{{border:none;width:24px;background:transparent;}}"
        f"QComboBox::down-arrow{{image:none;border:none;}}"
        f"QComboBox QAbstractItemView{{background:{t['card']};border:1px solid {t['border_strong']};"
        f"border-radius:8px;color:{t['text']};outline:0;padding:4px;"
        f"selection-background-color:{t['accent']};selection-color:{t['accent_fg']};}}"
        f"QComboBox QAbstractItemView::item{{background:{t['card']};color:{t['text']};"
        f"min-height:26px;padding:3px 10px;border-radius:5px;border:none;}}"
        f"QComboBox QAbstractItemView::item:hover{{background:{t['hover']};}}"
        f"QComboBox QAbstractItemView::item:selected{{background:{t['accent']};color:{t['accent_fg']};}}"
        f"QLineEdit{{border:1px solid {t['border_strong']};border-radius:8px;padding:5px 10px;"
        f"background:{t['card']};color:{t['text']};font-size:12.5px;}}"
        f"QLineEdit:focus{{border-color:{t['accent']};}}"
        f"QToolButton{{border:1px solid {t['border_strong']};border-radius:7px;"
        f"background:{t['card']};padding:4px 10px;color:{t['text2']};font-size:12px;}}"
        f"QToolButton:hover{{background:{t['hover']};color:{t['text']};}}"
        f"#BtnBar{{background:{t['bg']};border-top:1px solid {t['border']};"
        f"border-bottom-right-radius:12px;}}"
        f"QProgressBar{{border:none;border-radius:3px;background:{t['raised']};text-align:center;}}"
        f"QProgressBar::chunk{{background:{t['accent']};border-radius:3px;}}"
        f"QScrollArea{{background:transparent;border:none;}}"
        f"QScrollBar:vertical{{background:transparent;width:6px;margin:2px;}}"
        f"QScrollBar::handle:vertical{{background:{t['border_strong']};border-radius:3px;min-height:24px;}}"
        f"QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0px;}}"
    )


class _AppearanceCard(QWidget):
    """macOS 外观设置同款迷你窗口缩略图选择器（浅色 / 深色 / 跟随系统）。"""
    clicked = Signal(str)

    def __init__(self, mode: str, label: str, t: dict, parent=None):
        super().__init__(parent)
        self._mode = mode
        self._label = label
        self._t = t
        self._active = False
        self._hovered = False
        self.setFixedSize(96, 84)
        self.setCursor(Qt.PointingHandCursor)

    def set_state(self, active: bool, t: dict):
        self._active = active
        self._t = t
        self.update()

    def enterEvent(self, e):
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit(self._mode)
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def _draw_mini_window(self, p: QPainter, r: QRectF, dark: bool):
        wall = QColor("#253652" if dark else "#C7DCFA")
        win_bg = QColor("#2C2C2E" if dark else "#FFFFFF")
        side_bg = QColor("#242426" if dark else "#ECECEF")
        line_c = QColor("#48484A" if dark else "#E5E5EA")
        p.setPen(Qt.NoPen)
        p.setBrush(wall)
        p.drawRect(r)
        # 迷你应用窗口
        wr = QRectF(r.left() + 10, r.top() + 9, r.width() - 20, r.height() - 16)
        p.setBrush(win_bg)
        p.drawRoundedRect(wr, 4, 4)
        # 迷你侧栏
        p.setBrush(side_bg)
        p.drawRoundedRect(QRectF(wr.left(), wr.top(), wr.width() * 0.34, wr.height()), 4, 4)
        p.drawRect(QRectF(wr.left() + wr.width() * 0.25, wr.top(), wr.width() * 0.1, wr.height()))
        # macOS 红黄绿三圆点
        for idx, dot_c in enumerate(("#FF5F57", "#FEBC2E", "#28C840")):
            p.setBrush(QColor(dot_c))
            p.drawEllipse(QRectF(wr.left() + 4 + idx * 5.2, wr.top() + 4, 3.2, 3.2))
        # 右侧内容骨架条
        cx = wr.left() + wr.width() * 0.42
        cw = wr.width() * 0.48
        p.setBrush(QColor("#0A84FF" if dark else "#007AFF"))
        p.drawRoundedRect(QRectF(cx, wr.top() + 7, cw * 0.55, 3.5), 1.5, 1.5)
        p.setBrush(line_c)
        p.drawRoundedRect(QRectF(cx, wr.top() + 14, cw, 3), 1.5, 1.5)
        p.drawRoundedRect(QRectF(cx, wr.top() + 20, cw * 0.8, 3), 1.5, 1.5)
        p.drawRoundedRect(QRectF(cx, wr.top() + 26, cw * 0.65, 3), 1.5, 1.5)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        box = QRectF(4, 3, self.width() - 8, 56)
        path = QPainterPath()
        path.addRoundedRect(box, 9, 9)
        p.save()
        p.setClipPath(path)
        if self._mode == "light":
            self._draw_mini_window(p, box, dark=False)
        elif self._mode == "dark":
            self._draw_mini_window(p, box, dark=True)
        else:
            # 跟随系统：左半浅色、右半深色对半拼接（macOS 标志性 Auto 预览）
            self._draw_mini_window(p, box, dark=False)
            p.setClipRect(QRectF(box.center().x(), box.top(), box.width() / 2.0 + 1, box.height()),
                          Qt.IntersectClip)
            self._draw_mini_window(p, box, dark=True)
        p.restore()

        # 选中蓝圈 / 常规极细边框
        if self._active:
            p.setPen(QPen(QColor(self._t["accent"]), 2.2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(box.adjusted(-1.5, -1.5, 1.5, 1.5), 10.5, 10.5)
        else:
            bc = self._t["border_strong"] if self._hovered else self._t["border"]
            p.setPen(QPen(QColor(bc), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(box, 9, 9)

        # 底部标签文字
        p.setPen(QColor(self._t["accent"] if self._active else self._t["text2"]))
        f = p.font()
        f.setPointSize(9)
        f.setBold(self._active)
        p.setFont(f)
        p.drawText(QRectF(0, 64, self.width(), 18), Qt.AlignCenter, self._label)
        p.end()


class HotkeyEdit(QPushButton):
    """macOS 扁平浅灰圆角键帽快捷键录入器；Delete/Backspace/Esc 清空绑定，空值显示「未设置」。"""
    changed = Signal(str)
    capture_changed = Signal(bool)
    _EMPTY_TEXT = "未设置"

    def __init__(self, combo, theme_tokens: dict = None, parent=None):
        super().__init__(parent)
        self.combo = combo or ""
        self._capturing = False
        self._t = theme_tokens or theme.LIGHT
        self.conflict_checker = None
        self.setFixedSize(148, 28)
        self.setCursor(Qt.PointingHandCursor)
        self._sync_text()

    def set_capturing(self, on: bool):
        on = bool(on)
        if self._capturing == on:
            return
        self._capturing = on
        self._sync_text()
        self.capture_changed.emit(on)

    def is_capturing(self) -> bool:
        return self._capturing

    def set_theme(self, t: dict):
        self._t = t
        self._sync_text()

    def _sync_text(self):
        t = self._t
        if self._capturing:
            self.setText("请按下快捷键…")
            self.setStyleSheet(
                f"QPushButton{{border:1.5px solid {t['accent']};border-radius:7px;"
                f"background:{t['active_bg']};color:{t['accent']};font-size:11.5px;"
                f"font-weight:600;font-family:{theme.FONT_UI};padding:0 8px;}}")
        elif self.combo:
            self.setText(self.combo)
            self.setStyleSheet(
                f"QPushButton{{border:1px solid {t['keycap_border']};"
                f"border-radius:7px;background:{t['keycap_bg']};color:{t['text']};"
                f"font-size:12px;font-weight:600;font-family:{theme.FONT_MONO};padding:0 8px;}}"
                f"QPushButton:hover{{border-color:{t['accent']};color:{t['accent']};}}")
        else:
            self.setText(self._EMPTY_TEXT)
            self.setStyleSheet(
                f"QPushButton{{border:1px dashed {t['border_strong']};border-radius:7px;"
                f"background:transparent;color:{t['muted']};font-size:11.5px;"
                f"font-family:{theme.FONT_UI};padding:0 8px;}}"
                f"QPushButton:hover{{border-color:{t['accent']};color:{t['accent']};}}")

    def mousePressEvent(self, e):
        if not self._capturing:
            self.set_capturing(True)
        e.accept()

    def focusOutEvent(self, e):
        if self._capturing:
            self.set_capturing(False)
        super().focusOutEvent(e)

    def keyPressEvent(self, ev: QKeyEvent):
        if not self._capturing:
            return super().keyPressEvent(ev)
        key = ev.key()
        mods = ev.modifiers()
        if key in (Qt.Key_Escape, Qt.Key_Delete, Qt.Key_Backspace):
            self.combo = ""
            self.set_capturing(False)
            self.changed.emit("")
            ev.accept()
            return
        if key in (Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Meta):
            ev.accept()
            return
        names = []
        if mods & Qt.ControlModifier:
            names.append("Ctrl")
        if mods & Qt.AltModifier:
            names.append("Alt")
        if mods & Qt.ShiftModifier:
            names.append("Shift")
        if mods & Qt.MetaModifier:
            names.append("Win")
        if Qt.Key_A <= key <= Qt.Key_Z or Qt.Key_0 <= key <= Qt.Key_9:
            k = chr(key)
        else:
            kmap = {
                Qt.Key_F1: "F1", Qt.Key_F2: "F2", Qt.Key_F3: "F3", Qt.Key_F4: "F4",
                Qt.Key_F5: "F5", Qt.Key_F6: "F6", Qt.Key_F7: "F7", Qt.Key_F8: "F8",
                Qt.Key_F9: "F9", Qt.Key_F10: "F10", Qt.Key_F11: "F11", Qt.Key_F12: "F12",
                Qt.Key_Home: "Home", Qt.Key_End: "End", Qt.Key_PageUp: "PgUp",
                Qt.Key_PageDown: "PgDn", Qt.Key_Insert: "Ins", Qt.Key_Delete: "Del",
                Qt.Key_Space: "Space", Qt.Key_Tab: "Tab",
                Qt.Key_Left: "Left", Qt.Key_Up: "Up",
                Qt.Key_Right: "Right", Qt.Key_Down: "Down",
            }
            k = (kmap.get(key) or _HK_PUNCT_KEYS.get(key)
                 or _HK_SHIFT_KEYS.get(key) or ev.text().strip().upper())
        if not k:
            ev.accept()
            return
        names.append(k)
        new_combo = "+".join(names)
        # 冲突检查：若与其他（或同功能另一槽位）冲突则拒绝绑定并保持原值
        if callable(self.conflict_checker):
            msg = self.conflict_checker(self, new_combo)
            if msg:
                self.set_capturing(False)
                ev.accept()
                return
        self.combo = new_combo
        self.set_capturing(False)
        self.changed.emit(self.combo)
        ev.accept()


def _join_combos(*combos) -> str:
    return ", ".join([c for c in combos if c])


class SettingsDialog(QDialog):
    """SnapPin 设置 — Apple macOS System Settings 风格。"""

    upd_status = Signal(str, object)

    def __init__(self, cfg, on_apply, parent=None):
        super().__init__(parent)
        self._cfg = cfg
        self._on_apply = on_apply
        self._t = theme.tokens(cfg)
        self._theme_choice = cfg.get("system", {}).get("theme", "light")
        self._switches: list[theme.ToggleSwitch] = []
        self._combos: list[theme.ModernComboBox] = []
        self._steppers: list[theme.AppleStepper] = []
        self._hotkeys: list[HotkeyEdit] = []
        self._hk_labels: dict[HotkeyEdit, str] = {}
        self.upd_status.connect(self._on_upd_status)
        self._wired_flow = None
        self._own_flow = None
        self._upd_prompted = False

        self._drag_off: QPoint | None = None

        self.setWindowTitle("SnapPin 设置")
        self.setObjectName("SettingsWin")
        # 无边框一体式圆角窗口：消除重复系统标题栏，只保留左上角单一品牌区与右上角内置关闭按钮
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(920, 628)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self._shell = QFrame(self)
        self._shell.setObjectName("SettingsShell")
        root.addWidget(self._shell)

        body = QHBoxLayout(self._shell)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        # ---- 左侧 Apple 磨砂感侧栏
        sidebar = QWidget(self._shell)
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(226)
        navbox = QVBoxLayout(sidebar)
        navbox.setContentsMargins(0, 0, 0, 14)
        navbox.setSpacing(0)

        brand = QWidget(sidebar)
        bh_brand = QHBoxLayout(brand)
        bh_brand.setContentsMargins(16, 16, 16, 10)
        bh_brand.setSpacing(9)
        logo = QLabel(brand)
        logo.setPixmap(_brand_pixmap(24))
        logo.setFixedSize(24, 24)
        bname = QLabel(version.APP_NAME, brand)
        bname.setObjectName("BrandName")
        bver = QLabel(f"v{version.APP_VERSION}", brand)
        bver.setObjectName("BrandVer")
        bh_brand.addWidget(logo)
        bh_brand.addWidget(bname)
        bh_brand.addStretch(1)
        bh_brand.addWidget(bver)
        navbox.addWidget(brand)

        # 苹果风格侧栏搜索框
        search_wrap = QWidget(sidebar)
        sw_lay = QHBoxLayout(search_wrap)
        sw_lay.setContentsMargins(12, 0, 12, 10)
        self._side_search = QLineEdit(search_wrap)
        self._side_search.setObjectName("SideSearch")
        self._side_search.setPlaceholderText("搜索设置")
        self._side_search.setClearButtonEnabled(True)
        self._side_search_act = self._side_search.addAction(
            icon("search", self._t["muted"], 14, 1.5), QLineEdit.LeadingPosition)
        self._side_search.textChanged.connect(self._filter_nav)
        sw_lay.addWidget(self._side_search)
        navbox.addWidget(search_wrap)

        self.nav = QListWidget(sidebar)
        self.nav.setObjectName("NavList")
        self.nav.setIconSize(QSize(22, 22))
        self.nav.setSpacing(2)
        for key, label, bg_hex, _kw in _NAV:
            it = QListWidgetItem(_squircle_icon(key, bg_hex, 22), label)
            it.setSizeHint(QSize(0, 36))
            self.nav.addItem(it)
        navbox.addWidget(self.nav, 1)
        body.addWidget(sidebar)

        # ---- 右侧内容区
        right = QWidget(self._shell)
        rcol = QVBoxLayout(right)
        rcol.setContentsMargins(0, 0, 0, 0)
        rcol.setSpacing(0)

        hdr = QWidget(right)
        hrow = QHBoxLayout(hdr)
        hrow.setContentsMargins(28, 18, 14, 10)
        hrow.setSpacing(8)
        self._page_title = QLabel("", hdr)
        self._page_title.setObjectName("PageTitle")
        hrow.addWidget(self._page_title, 1)

        self._btn_win_close = QToolButton(hdr)
        self._btn_win_close.setObjectName("WinCloseBtn")
        self._btn_win_close.setIconSize(QSize(14, 14))
        self._btn_win_close.setFixedSize(28, 28)
        self._btn_win_close.setCursor(Qt.PointingHandCursor)
        self._btn_win_close.setFocusPolicy(Qt.NoFocus)
        self._btn_win_close.setToolTip("关闭 (Esc)")
        self._btn_win_close.clicked.connect(self.reject)
        self._btn_win_close.installEventFilter(self)
        hrow.addWidget(self._btn_win_close, 0, Qt.AlignTop | Qt.AlignRight)
        rcol.addWidget(hdr)

        self.stack = QStackedWidget(right)
        for page in (self._page_general(), self._page_capture(), self._page_pin(),
                     self._page_clip(), self._page_pw(), self._page_translate(),
                     self._page_hotkey(), self._page_about()):
            self.stack.addWidget(page)
        rcol.addWidget(self.stack, 1)

        # ---- 底部极简提交条（放在右侧区底部，左侧侧栏通底更有 macOS 原生一体感）
        bar = QWidget(right)
        bar.setObjectName("BtnBar")
        bh = QHBoxLayout(bar)
        bh.setContentsMargins(28, 12, 28, 12)
        bh.setSpacing(8)
        self._saved_tip = QLabel("", bar)
        self._saved_tip.setProperty("note", True)
        bh.addWidget(self._saved_tip, 1)
        self._saved_timer = QTimer(self, singleShot=True)
        self._saved_timer.timeout.connect(self._clear_saved_tip)

        btn_cancel = QPushButton("取消", bar)
        btn_cancel.setCursor(Qt.PointingHandCursor)
        btn_cancel.clicked.connect(self.reject)
        btn_apply = QPushButton("应用", bar)
        btn_apply.setCursor(Qt.PointingHandCursor)
        btn_apply.clicked.connect(self._on_apply_clicked)
        btn_ok = QPushButton("确定", bar)
        btn_ok.setProperty("primary", "true")
        btn_ok.setCursor(Qt.PointingHandCursor)
        btn_ok.clicked.connect(self._on_ok_clicked)
        bh.addWidget(btn_cancel)
        bh.addWidget(btn_apply)
        bh.addWidget(btn_ok)
        rcol.addWidget(bar)

        body.addWidget(right, 1)

        self.nav.currentRowChanged.connect(self._on_nav_changed)
        self.apply_theme(self._t)
        self.nav.setCurrentRow(0)
        self.nav.setFocus()

    def _clear_saved_tip(self):
        self._saved_tip.setStyleSheet("")
        self._saved_tip.setText("")

    def _filter_nav(self, text: str):
        kw = (text or "").strip().lower()
        first_vis = -1
        best_title = -1
        for i, (_key, label, _bg, words) in enumerate(_NAV):
            hay = (label + " " + words).lower()
            match = (not kw) or (kw in hay)
            it = self.nav.item(i)
            if it is not None:
                it.setHidden(not match)
                if match and first_vis < 0:
                    first_vis = i
                if match and kw and kw in label.lower() and best_title < 0:
                    best_title = i
        pick = best_title if best_title >= 0 else first_vis
        if kw and pick >= 0:
            cur = self.nav.currentRow()
            if cur < 0 or self.nav.item(cur).isHidden() or (best_title >= 0 and cur != best_title):
                self.nav.setCurrentRow(pick)

    def _on_nav_changed(self, row: int):
        if 0 <= row < len(_NAV):
            self.stack.setCurrentIndex(row)
            self._page_title.setText(_NAV[row][1])

    def apply_theme(self, t: dict):
        self._t = t
        self.setStyleSheet(_build_qss(t))
        self._side_search_act.setIcon(icon("search", t["muted"], 14, 1.5))
        self._btn_win_close.setIcon(icon("close", t["text2"], 14, 1.6))
        for sw in self._switches:
            sw.set_theme(t)
        for cb in self._combos:
            cb.set_theme(t)
        for st in self._steppers:
            st.set_theme(t)
        for hk in self._hotkeys:
            hk.set_theme(t)
        self._sync_theme_cards()

    def eventFilter(self, obj, e):
        if obj is self._btn_win_close:
            if e.type() == QEvent.Enter:
                self._btn_win_close.setIcon(icon("close", "#FFFFFF", 14, 1.8))
            elif e.type() == QEvent.Leave:
                self._btn_win_close.setIcon(icon("close", self._t["text2"], 14, 1.6))
        return super().eventFilter(obj, e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag_off = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag_off is not None and (e.buttons() & Qt.LeftButton):
            self.move(e.globalPosition().toPoint() - self._drag_off)
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._drag_off is not None:
            self._drag_off = None
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def show_up(self):
        self._sync_from_cfg()
        self._wire_flow()
        self.show()
        import winfront
        winfront.force_front(self)

    def is_capturing_hotkey(self) -> bool:
        return any(hk.is_capturing() for hk in self._hotkeys)

    def _on_hk_capture_changed(self, _on: bool):
        app = getattr(self, "_app", None)
        if app is None or not hasattr(app, "set_hotkeys_paused"):
            return
        app.set_hotkeys_paused(self.is_capturing_hotkey())

    def _show_hk_warning(self, msg: str, popup: bool = True):
        # 统一用底部醒目红底胶囊提示，不再弹模态 QMessageBox 阻塞设置页或全局截图
        self._saved_tip.setStyleSheet(
            "color:#DC2626;background:rgba(239,68,68,0.12);border-radius:6px;"
            "padding:3px 10px;font-size:11.5px;font-weight:600;")
        self._saved_tip.setText(f"⚠ {msg}")
        self._saved_timer.start(5000)

    def _check_hk_conflict(self, editor: HotkeyEdit, new_combo: str) -> str:
        nk = combo_key(new_combo)
        if nk is None:
            msg = f"无法识别快捷键「{new_combo}」"
            self._show_hk_warning(msg, popup=False)
            return msg
        my_name = self._hk_labels.get(editor, "")
        for other in self._hotkeys:
            if other is editor or not other.combo:
                continue
            if combo_key(other.combo) == nk:
                other_name = self._hk_labels.get(other, "其他功能")
                if other_name == my_name:
                    msg = f"「{new_combo}」已绑定在当前功能，无需重复设置"
                else:
                    msg = f"「{new_combo}」已被「{other_name}」使用，请换一个组合键"
                self._show_hk_warning(msg, popup=True)
                return msg
        return ""

    def show_hk_notice(self, text: str):
        """供主程序回传全局热键注册失败/外部软件占用提示。"""
        if text:
            self._show_hk_warning(text, popup=False)

    def hideEvent(self, e):
        for hk in self._hotkeys:
            if hk.is_capturing():
                hk.set_capturing(False)
        app = getattr(self, "_app", None)
        if app is not None and hasattr(app, "set_hotkeys_paused"):
            app.set_hotkeys_paused(False)
        super().hideEvent(e)

    def _sync_from_cfg(self):
        c = self._cfg
        sys_c = c.get("system", {})
        self._theme_choice = sys_c.get("theme", "light")
        self.apply_theme(theme.tokens(self._theme_choice))
        self.tray_click.setCurrentIndex(
            {"settings": 0, "capture": 1, "pin": 2, "none": 3}.get(
                sys_c.get("tray_single_click", "settings"), 0))
        self.autostart.setChecked(bool(sys_c.get("autostart", False)))
        self.chk_updates.setChecked(bool(sys_c.get("check_updates", True)))

        cap = c.get("capture", {})
        self.ui_detect.setChecked(bool(cap.get("ui_detect", True)))
        self.show_magnifier.setChecked(bool(cap.get("show_magnifier", True)))
        self.show_hint.setChecked(bool(cap.get("show_hint", True)))
        self.mosaic_mode.setCurrentIndex(
            1 if cap.get("mosaic_mode", "mosaic") == "blur" else 0)
        self.border_w.setValue(int(cap.get("border_width", 3)))
        self.corner.setValue(int(cap.get("corner_radius", 8)))
        self.autosave.setChecked(bool(cap.get("autosave", False)))
        self.retention.setValue(int(cap.get("retention_days", 30)))

        pin = c.get("pin", {})
        self.pin_opacity.setValue(int(pin.get("opacity", 100)))
        self.pin_shadow.setChecked(bool(pin.get("shadow", True)))

        cc = c.get("clip", {})
        self.clip_enabled.setChecked(bool(cc.get("enabled", True)))
        self.clip_pos.setCurrentIndex(
            {"cursor": 0, "center": 1, "remember": 2}.get(
                cc.get("popup_pos", "cursor"), 0))
        self.clip_days.setValue(int(cc.get("retention_days", 7)))
        self.clip_max.setValue(int(cc.get("max_entries", 500)))
        self.clip_db.setText(str(cc.get("db_path", "")))
        self.lan_sync.setChecked(bool(cc.get("sync_enabled", False)))
        self.lan_port.setValue(int(cc.get("sync_port", 43110)))
        self.lan_friends.setText(str(cc.get("sync_friends", "")))
        self.lan_pwd.setText(str(cc.get("sync_password", "")))
        self.pw_db.setText(str(c.get("pwman", {}).get("db_path", "")))

        oc = c.get("ocr", {})
        lm = oc.get("layout_mode", "paragraph")
        self.ocr_layout_mode.setCurrentIndex(
            {"paragraph": 0, "code": 1, "table": 2, "lines": 3}.get(lm, 0))
        self._ocr_model_pill.setText(ocr.active_model_label())

        tc = c.get("translate", {})
        eng_keys = [k for k, _ in _TR_ENGINES]
        eng = tc.get("engine", "online")
        self.tr_engine.setCurrentIndex(eng_keys.index(eng) if eng in eng_keys else 0)
        self.tr_base.setText(str(tc.get("api_base", "")))
        self.tr_key.setText(str(tc.get("api_key", "")))
        self.tr_model.setText(str(tc.get("model", "")))
        tgt = tc.get("target", "zh-CN")
        tgt_idx = [i for i in range(self.tr_target.count())
                   if self.tr_target.itemData(i) == tgt]
        self.tr_target.setCurrentIndex(tgt_idx[0] if tgt_idx else 0)
        self._offline_pill.setText(translate.offline_summary())
        self._sync_tr_page()

        hk = c.get("hotkeys", {})
        for value, e1, e2 in (
            (hk.get("capture", ""), self.hk_capture, self.hk_capture2),
            (hk.get("pin_clipboard", ""), self.hk_pin, self.hk_pin2),
            (hk.get("close_all_pins", ""), self.hk_close, self.hk_close2),
            (hk.get("hide_show_pins", ""), self.hk_hide, self.hk_hide2),
            (hk.get("capture_pin", ""), self.hk_cap_pin, self.hk_cap_pin2),
            (hk.get("capture_live_tr", ""), self.hk_cap_live_tr, self.hk_cap_live_tr2),
            (hk.get("capture_translate", ""), self.hk_cap_tr, self.hk_cap_tr2),
            (hk.get("capture_longshot", ""), self.hk_cap_longshot, self.hk_cap_longshot2),
            (hk.get("capture_qr", ""), self.hk_cap_qr, self.hk_cap_qr2),
            (hk.get("capture_gif", ""), self.hk_cap_gif, self.hk_cap_gif2),
            (cc.get("hotkey", "Alt+V"), self.hk_clip, self.hk_clip2),
        ):
            parts = split_combos(value)
            e1.combo = parts[0] if parts else ""
            e2.combo = parts[1] if len(parts) > 1 else ""
            e1._capturing = e2._capturing = False
            e1._sync_text()
            e2._sync_text()

    # ================================================== 更新流程
    def _flow(self):
        app = getattr(self, "_app", None)
        flow = getattr(app, "_upd_flow", None) if app is not None else None
        if flow is None:
            if self._own_flow is None:
                self._own_flow = updater.UpdateFlow()
            flow = self._own_flow
        return flow

    def _wire_flow(self):
        flow = self._flow()
        if self._wired_flow is flow:
            return flow
        flow.subscribe(self.upd_status.emit)
        self._wired_flow = flow
        return flow

    # ================================================== Apple Grouped Inset 骨架
    def _page(self, *groups):
        page = QWidget()
        page.setStyleSheet("background:transparent;")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(28, 4, 28, 22)
        outer.setSpacing(18)
        for g in groups:
            outer.addWidget(g)
        outer.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidget(page)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.viewport().setStyleSheet("background:transparent;")
        return scroll

    def _card(self, section_title: str, rows: list, footer_note: str = "") -> QWidget:
        """Apple Grouped Inset 分组：外置分组标题 + 12px 圆角卡片 + 左缩进 16px hairline 分割线。"""
        wrap = QWidget()
        wrap.setStyleSheet("background:transparent;")
        wv = QVBoxLayout(wrap)
        wv.setContentsMargins(0, 0, 0, 0)
        wv.setSpacing(6)

        if section_title:
            hdr = QLabel(section_title, wrap)
            hdr.setObjectName("GroupHeader")
            wv.addWidget(hdr)

        card = QFrame(wrap)
        card.setObjectName("PageCard")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(0, 2, 0, 2)
        cv.setSpacing(0)

        for i, r in enumerate(rows):
            cv.addWidget(r)
            if i < len(rows) - 1:
                sep_wrap = QWidget(card)
                sep_wrap.setStyleSheet("background:transparent;")
                sh = QHBoxLayout(sep_wrap)
                sh.setContentsMargins(16, 0, 0, 0)
                sh.setSpacing(0)
                hl = QFrame(sep_wrap)
                hl.setObjectName("Hairline")
                hl.setFixedHeight(1)
                sh.addWidget(hl)
                # 行本身被隐藏时同步联动它的下分割线
                r._sep_after = sep_wrap
                cv.addWidget(sep_wrap)
        wv.addWidget(card)

        if footer_note:
            ft = QLabel(footer_note, wrap)
            ft.setProperty("note", True)
            ft.setWordWrap(True)
            ft.setContentsMargins(14, 2, 14, 0)
            wv.addWidget(ft)
        return wrap

    @staticmethod
    def _set_row_visible(row: QWidget, visible: bool):
        row.setVisible(visible)
        sep = getattr(row, "_sep_after", None)
        if sep is not None:
            sep.setVisible(visible)

    def _row(self, name: str, ctrl: QWidget, desc: str = "") -> QWidget:
        w = QWidget()
        w.setStyleSheet("background:transparent;")
        h = QHBoxLayout(w)
        h.setContentsMargins(16, 11, 16, 11)
        h.setSpacing(14)
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(2)
        lab = QLabel(name, w)
        lab.setProperty("rowname", True)
        left.addWidget(lab)
        if desc:
            d = QLabel(desc, w)
            d.setProperty("rowdesc", True)
            d.setWordWrap(True)
            left.addWidget(d)
        h.addLayout(left, 1)
        if ctrl is not None:
            h.addWidget(ctrl, 0, Qt.AlignVCenter)
        return w

    def _switch(self, checked: bool) -> theme.ToggleSwitch:
        sw = theme.ToggleSwitch(checked, self._t)
        self._switches.append(sw)
        return sw

    def _combo(self, items=None) -> theme.ModernComboBox:
        cb = theme.ModernComboBox(self._t)
        cb.setMinimumWidth(164)
        if items:
            for item in items:
                if isinstance(item, tuple):
                    cb.addItem(item[1], item[0])
                else:
                    cb.addItem(item)
        self._combos.append(cb)
        return cb

    def _stepper(self, lo: int, hi: int, val: int, suffix: str = "") -> theme.AppleStepper:
        st = theme.AppleStepper(lo, hi, val, suffix, self._t)
        self._steppers.append(st)
        return st

    def _note(self, text: str) -> QLabel:
        lab = QLabel(text)
        lab.setProperty("note", True)
        lab.setWordWrap(True)
        lab.setContentsMargins(16, 10, 16, 10)
        return lab

    def _db_row(self, edit: QLineEdit) -> QWidget:
        h = QHBoxLayout()
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        browse = QToolButton()
        browse.setText("浏览")
        browse.setCursor(Qt.PointingHandCursor)
        browse.clicked.connect(lambda: self._pick_db(edit))
        reset = QToolButton()
        reset.setText("默认")
        reset.setCursor(Qt.PointingHandCursor)
        reset.setToolTip("恢复为默认位置（%APPDATA%\\SnapPin）")
        reset.clicked.connect(lambda: edit.setText(""))
        h.addWidget(edit, 1)
        h.addWidget(browse)
        h.addWidget(reset)
        w = QWidget()
        w.setLayout(h)
        w.setFixedWidth(390)
        return w

    def _pick_db(self, edit: QLineEdit):
        path, _ = QFileDialog.getSaveFileName(
            None, "选择数据库文件", edit.text().strip() or "snappin.db",
            "SQLite 数据库 (*.db);;所有文件 (*.*)", "SQLite 数据库 (*.db)",
            QFileDialog.Option.DontConfirmOverwrite)
        if path:
            edit.setText(os.path.normpath(path))

    # ================================================== 主题外观缩略图选择器
    def _select_theme(self, mode: str):
        self._theme_choice = mode
        self.apply_theme(theme.tokens(mode))

    def _sync_theme_cards(self):
        for key, card in getattr(self, "_appearance_cards", {}).items():
            card.set_state(key == self._theme_choice, self._t)

    # ================================================== 各页
    def _page_general(self):
        # macOS 外观三卡片（浅色 / 深色 / 跟随系统）
        app_row = QWidget()
        app_row.setStyleSheet("background:transparent;")
        ah = QHBoxLayout(app_row)
        ah.setContentsMargins(16, 14, 16, 12)
        ah.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(2)
        lt = QLabel("外观", app_row)
        lt.setProperty("rowname", True)
        ld = QLabel("切换浅色、深色或跟随 Windows 系统外观", app_row)
        ld.setProperty("rowdesc", True)
        left.addWidget(lt)
        left.addWidget(ld)
        left.addStretch(1)
        ah.addLayout(left, 1)

        cards_h = QHBoxLayout()
        cards_h.setSpacing(10)
        self._appearance_cards = {}
        for key, label in (("light", "浅色"), ("dark", "深色"), ("system", "自动")):
            c = _AppearanceCard(key, label, self._t, app_row)
            c.clicked.connect(self._select_theme)
            cards_h.addWidget(c)
            self._appearance_cards[key] = c
        ah.addLayout(cards_h)

        self.autostart = self._switch(bool(self._cfg["system"].get("autostart", False)))
        self.tray_click = self._combo(["打开设置", "截图", "贴图（剪贴板）", "无动作"])
        self.tray_click.setCurrentIndex(
            {"settings": 0, "capture": 1, "pin": 2, "none": 3}.get(
                self._cfg["system"].get("tray_single_click", "settings"), 0))

        return self._page(
            self._card("外观风格", [app_row]),
            self._card("启动与托盘", [
                self._row("开机自动启动", self.autostart, "随 Windows 登录自动启动 SnapPin"),
                self._row("托盘图标单击", self.tray_click, "右键托盘始终展开完整菜单"),
            ]))

    def _page_capture(self):
        c = self._cfg["capture"]
        self.ui_detect = self._switch(bool(c.get("ui_detect", True)))
        self.show_magnifier = self._switch(bool(c.get("show_magnifier", True)))
        self.show_hint = self._switch(bool(c.get("show_hint", True)))
        self.mosaic_mode = self._combo(["马赛克", "高斯模糊"])
        self.mosaic_mode.setCurrentIndex(1 if c.get("mosaic_mode", "mosaic") == "blur" else 0)
        self.border_w = self._stepper(1, 8, int(c.get("border_width", 3)), " px")
        self.corner = self._stepper(0, 24, int(c.get("corner_radius", 8)), " px")
        self.autosave = self._switch(bool(c.get("autosave", False)))
        self.retention = self._stepper(0, 365, int(c.get("retention_days", 30)), " 天")

        return self._page(
            self._card("选区与工具", [
                self._row("窗口吸附（UI 检测）", self.ui_detect, "框选前移动鼠标自动识别并吸附窗口"),
                self._row("像素放大镜与取色器", self.show_magnifier,
                          "未框选时在光标旁显示 11×11 放大镜；按 C 复制色值、Shift 切换 HEX/RGB"),
                self._row("快捷键操作提示", self.show_hint, "截图界面左下角显示常用操作速查"),
                self._row("默认打码方式", self.mosaic_mode, "工具栏内可随时在马赛克与高斯模糊间切换"),
                self._row("选区边框宽度", self.border_w),
                self._row("导出圆角半径", self.corner, "0 为直角；对复制、贴图和保存同时生效"),
            ]),
            self._card("自动保存", [
                self._row("自动保存到 图片/SnapPin", self.autosave,
                          "复制/贴图的同时自动归档一份 PNG"),
                self._row("自动清理保留期", self.retention, "超过天数自动删除；0 表示永久保留"),
            ]))

    def _page_pin(self):
        p = self._cfg["pin"]
        self.pin_opacity = self._stepper(20, 100, int(p.get("opacity", 100)), " %")
        self.pin_shadow = self._switch(bool(p.get("shadow", True)))
        return self._page(
            self._card("贴图窗口", [
                self._row("默认不透明度", self.pin_opacity, "贴图后按 Ctrl+滚轮 可随时调节"),
                self._row("窗口投影阴影", self.pin_shadow, "为置顶贴图呈现柔和投影边界"),
            ], footer_note="操作速查：滚轮缩放 · Ctrl+滚轮调透明度 · 拖动文字即可划选复制或划词翻译（弹窗可独立选语种）"
                           " · 译文模式下按住 Space 对照原文 · Ctrl+F 贴图内搜索 · 双击复制 · 连按两次 Esc 关闭"))

    def _page_clip(self):
        cc = self._cfg["clip"]
        self.clip_enabled = self._switch(bool(cc.get("enabled", True)))
        self.clip_pos = self._combo(["跟随鼠标", "屏幕中央", "记住上次位置"])
        self.clip_pos.setCurrentIndex(
            {"cursor": 0, "center": 1, "remember": 2}.get(cc.get("popup_pos", "cursor"), 0))
        self.clip_days = self._stepper(0, 365, int(cc.get("retention_days", 7)), " 天")
        self.clip_max = self._stepper(0, 100000, int(cc.get("max_entries", 500)), " 条")
        self.clip_db = QLineEdit(cc.get("db_path", ""))
        self.clip_db.setPlaceholderText(f"默认：{config.clip_db_path()}")

        self.lan_sync = self._switch(bool(cc.get("sync_enabled", False)))
        self.lan_port = self._stepper(1024, 65535, int(cc.get("sync_port", 43110)), "")
        self.lan_friends = QLineEdit(str(cc.get("sync_friends", "")))
        self.lan_friends.setFixedWidth(280)
        self.lan_friends.setPlaceholderText("192.168.1.20, DESKTOP-ABC:43110")
        self.lan_pwd = QLineEdit(str(cc.get("sync_password", "")))
        self.lan_pwd.setFixedWidth(220)
        self.lan_pwd.setEchoMode(QLineEdit.Password)
        self.lan_pwd.setPlaceholderText("两端保持一致")

        return self._page(
            self._card("历史记录", [
                self._row("启用剪贴板历史", self.clip_enabled,
                          "自动记录文本、无损图片、文件列表与 HTML"),
                self._row("快贴窗口弹出位置", self.clip_pos),
            ], footer_note="单击条目即回放并粘贴；搜索框同时检索密码库名称与账号；点顶栏锁图标可锁定连续粘贴。"),
            self._card("存储与清理", [
                self._row("历史保留天数", self.clip_days, "0 表示永久保留；标星常用项永不自动清理"),
                self._row("最大保留条数", self.clip_max, "超出自动清理最旧条目；0 表示不限"),
                self._row("数据库路径", self._db_row(self.clip_db), "修改后立即切换到新路径"),
            ]),
            self._card("局域网同步", [
                self._row("启用局域网互传", self.lan_sync,
                          "与同局域网内可信设备自动同步新复制的剪贴板内容"),
                self._row("监听端口", self.lan_port, "两端需一致，也可在好友列表中指定 host:端口"),
                self._row("好友列表", self.lan_friends, "逗号分隔 IP 或主机名；仅接收白名单内设备"),
                self._row("同步口令", self.lan_pwd, "口令不一致的入站同步会被自动拒绝"),
            ]))

    def _page_pw(self):
        pc = self._cfg["pwman"]
        self.pw_db = QLineEdit(pc.get("db_path", ""))
        self.pw_db.setPlaceholderText(f"默认：{config.pw_db_path()}")
        open_btn = QPushButton("打开密码管理…")
        open_btn.setProperty("primary", "true")
        open_btn.setCursor(Qt.PointingHandCursor)
        open_btn.clicked.connect(self._open_pwman)
        return self._page(
            self._card("快捷入口", [
                self._row("密码库管理", open_btn,
                          "维护名称 / 账号 / 密码；在剪贴板历史里可直接搜名称并一键粘贴"),
            ]),
            self._card("存储与安全", [
                self._row("数据库路径", self._db_row(self.pw_db), "保存后下次打开密码库生效"),
            ], footer_note="所有密码均经 Windows DPAPI 加密落盘，仅本机当前登录用户可解密；"
                           "复制或粘贴密码不进入剪贴板历史，30 秒后自动清空。"))

    def _page_translate(self):
        oc = self._cfg.get("ocr", {})
        self._ocr_model_pill = QLabel(ocr.active_model_label())
        self._ocr_model_pill.setObjectName("PillOk")

        self.ocr_layout_mode = self._combo([
            ("paragraph", "自然段智能合并（推荐）"),
            ("code", "代码缩进还原"),
            ("table", "表格 TSV（贴入 Excel）"),
            ("lines", "原样逐行"),
        ])
        lm = oc.get("layout_mode", "paragraph")
        self.ocr_layout_mode.setCurrentIndex(
            {"paragraph": 0, "code": 1, "table": 2, "lines": 3}.get(lm, 0))

        tc = self._cfg.get("translate", {})
        self.tr_engine = self._combo(_TR_ENGINES)
        self.tr_engine.setMinimumWidth(210)
        eng_keys = [k for k, _ in _TR_ENGINES]
        cur_eng = tc.get("engine", "online")
        self.tr_engine.setCurrentIndex(eng_keys.index(cur_eng) if cur_eng in eng_keys else 0)

        self.tr_base = QLineEdit(tc.get("api_base", ""))
        self.tr_base.setFixedWidth(340)
        self.tr_base.setPlaceholderText("留空使用预设端点")
        self.tr_key = QLineEdit(tc.get("api_key", ""))
        self.tr_key.setEchoMode(QLineEdit.Password)
        self.tr_key.setPlaceholderText("sk-…（免 Key 在线直连与离线词典无需填写）")
        eye = QToolButton()
        eye.setText("显示")
        eye.setCursor(Qt.PointingHandCursor)

        def _toggle_eye():
            hidden = self.tr_key.echoMode() == QLineEdit.Password
            self.tr_key.setEchoMode(QLineEdit.Normal if hidden else QLineEdit.Password)
            eye.setText("隐藏" if hidden else "显示")

        eye.clicked.connect(_toggle_eye)
        key_wrap = QWidget()
        kh = QHBoxLayout(key_wrap)
        kh.setContentsMargins(0, 0, 0, 0)
        kh.setSpacing(6)
        kh.addWidget(self.tr_key, 1)
        kh.addWidget(eye)
        key_wrap.setFixedWidth(340)

        self.tr_model = QLineEdit(tc.get("model", ""))
        self.tr_model.setFixedWidth(340)
        self.tr_model.setPlaceholderText("留空使用预设模型")

        self.tr_target = self._combo([
            ("zh-CN", "简体中文"),
            ("zh-TW", "繁體中文"),
            ("en", "English"),
            ("ja", "日本語"),
            ("ko", "한국어"),
        ])
        tgt = tc.get("target", "zh-CN")
        tgt_idx = [i for i in range(self.tr_target.count())
                   if self.tr_target.itemData(i) == tgt]
        self.tr_target.setCurrentIndex(tgt_idx[0] if tgt_idx else 0)

        self._tr_preset_tip = self._note("")
        self._offline_pill = QLabel(translate.offline_summary())
        self._offline_pill.setObjectName(
            "PillOk" if translate.local_available() else "PillInfo")
        self.tr_status = self._note("")

        self.tr_engine.currentIndexChanged.connect(self._sync_tr_page)
        self._row_base = self._row("API 端点", self.tr_base)
        self._row_key = self._row("API 密钥", key_wrap)
        self._row_model = self._row("模型名称", self.tr_model)

        ocr_card = self._card("本地文字识别", [
            self._row("识别模型", self._ocr_model_pill,
                      "纯本地 ONNX 推理，支持中英日竖排、深色反色重试与二维码识别"),
            self._row("复制文字默认格式", self.ocr_layout_mode,
                      "贴图右键「复制全部」时的默认排版模式"),
        ])
        tr_card = self._card("原文翻译与离线兜底", [
            self._row("主翻译通道", self.tr_engine),
            self._tr_preset_tip,
            self._row_base,
            self._row_key,
            self._row_model,
            self._row("默认目标语言", self.tr_target,
                      "划词翻译与实时翻译弹窗内可临时切换语种，不影响此处全局设置"),
            self._row("离线兜底词典", self._offline_pill,
                      "在线翻译不可用时自动退化，零外部进程"),
            self.tr_status,
        ])
        self._sync_tr_page()
        return self._page(ocr_card, tr_card)

    def _sync_tr_page(self):
        key = self.tr_engine.currentData()
        self._tr_preset_tip.setText(_TR_PRESET_TIP.get(key, ""))
        self._set_row_visible(self._row_base, key in ("glm", "minimax", "custom", "ollama"))
        self._set_row_visible(self._row_key, key in ("glm", "minimax", "custom"))
        self._set_row_visible(self._row_model, key in ("glm", "minimax", "custom", "ollama"))
        self._refresh_tr_status()

    def _refresh_tr_status(self):
        app = getattr(self, "_app", None)
        translator = getattr(app, "translator", None) if app is not None else None
        if translator is not None:
            ok, tip = translator.engine_ready()
            self.tr_status.setText(("● " if ok else "○ ") + tip)
            self._set_row_visible(self.tr_status, bool(tip))
        else:
            self.tr_status.setText("")
            self._set_row_visible(self.tr_status, False)

    def _hk_row(self, name: str, value, desc: str = ""):
        parts = split_combos(value)
        first = HotkeyEdit(parts[0] if parts else "", self._t)
        second = HotkeyEdit(parts[1] if len(parts) > 1 else "", self._t)
        for ed in (first, second):
            self._hotkeys.append(ed)
            self._hk_labels[ed] = name
            ed.capture_changed.connect(self._on_hk_capture_changed)
            ed.conflict_checker = self._check_hk_conflict
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        h.addWidget(first)
        h.addWidget(second)
        return self._row(name, box, desc), first, second

    def _page_hotkey(self):
        hk = self._cfg["hotkeys"]
        r_cap, self.hk_capture, self.hk_capture2 = self._hk_row(
            "区域截图", hk.get("capture"), "自动吸附、点外扩展、滚动长图、GIF 与实时翻译")
        r_pin, self.hk_pin, self.hk_pin2 = self._hk_row(
            "剪贴板贴图", hk.get("pin_clipboard"), "将剪贴板图片立即贴为置顶贴图")
        r_close, self.hk_close, self.hk_close2 = self._hk_row(
            "关闭所有贴图", hk.get("close_all_pins"))
        r_hide, self.hk_hide, self.hk_hide2 = self._hk_row(
            "隐藏 / 显示贴图", hk.get("hide_show_pins"))
        r_clip, self.hk_clip, self.hk_clip2 = self._hk_row(
            "剪贴板历史", self._cfg["clip"].get("hotkey", "Alt+V"),
            "呼出或隐藏剪贴板与密码快贴面板")
        r_cpin, self.hk_cap_pin, self.hk_cap_pin2 = self._hk_row(
            "钉图", hk.get("capture_pin"), "框选区域后直接钉到桌面")
        r_clive, self.hk_cap_live_tr, self.hk_cap_live_tr2 = self._hk_row(
            "实时翻译", hk.get("capture_live_tr"), "框选区域后直接启动屏幕实时翻译")
        r_ctr, self.hk_cap_tr, self.hk_cap_tr2 = self._hk_row(
            "原图翻译", hk.get("capture_translate"), "框选区域后直接钉图并整图翻译替换")
        r_cls, self.hk_cap_longshot, self.hk_cap_longshot2 = self._hk_row(
            "长截图", hk.get("capture_longshot"), "框选区域后直接进入滚动长截图")
        r_cqr, self.hk_cap_qr, self.hk_cap_qr2 = self._hk_row(
            "二维码扫描", hk.get("capture_qr"), "框选区域后直接识别二维码")
        r_cgif, self.hk_cap_gif, self.hk_cap_gif2 = self._hk_row(
            "GIF 录制", hk.get("capture_gif"), "框选区域后直接进入 GIF 录制")
        return self._page(
            self._card("截图与贴图", [r_cap, r_pin, r_close, r_hide]),
            self._card("一键快捷动作（框选松手即直达）",
                       [r_cpin, r_clive, r_ctr, r_cls, r_cqr, r_cgif]),
            self._card("剪贴板", [r_clip],
                       footer_note="每个功能可绑主、备两组快捷键；单击键帽后直接按下目标组合键录入，Esc / Delete / Backspace 取消绑定。"))

    def _page_about(self):
        self.chk_updates = self._switch(bool(self._cfg["system"].get("check_updates", True)))
        self.btn_check = QPushButton("检查更新")
        self.btn_check.setCursor(Qt.PointingHandCursor)
        self.btn_check.clicked.connect(self._on_check_updates)

        btn_dir = QPushButton("打开数据目录")
        btn_dir.setCursor(Qt.PointingHandCursor)
        btn_dir.clicked.connect(self._open_data_dir)

        btn_wechat = QPushButton("查看微信二维码")
        btn_wechat.setCursor(Qt.PointingHandCursor)
        btn_wechat.clicked.connect(self._show_wechat_qr)

        btn_issues = QPushButton("GitHub Issues")
        btn_issues.setCursor(Qt.PointingHandCursor)
        btn_issues.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(f"https://github.com/{version.REPO}/issues")))

        btn_star = QPushButton("★ GitHub Star")
        btn_star.setCursor(Qt.PointingHandCursor)
        btn_star.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(f"https://github.com/{version.REPO}")))

        self.upd_label = self._note("")
        self.upd_bar = QProgressBar()
        self.upd_bar.setRange(0, 1000)
        self.upd_bar.setTextVisible(False)
        self.upd_bar.setFixedHeight(6)
        bar_wrap = QWidget()
        bw_lay = QVBoxLayout(bar_wrap)
        bw_lay.setContentsMargins(16, 4, 16, 10)
        bw_lay.addWidget(self.upd_bar)
        self._upd_bar_wrap = bar_wrap

        paths = (f"配置文件　{config.CONFIG_PATH}\n"
                 f"剪贴板库　{config.clip_db_path()}\n"
                 f"密码库　　{config.pw_db_path()}")
        card_ver = self._card("版本与更新", [
            self._row(f"{version.APP_NAME}  v{version.APP_VERSION}", self.btn_check,
                      "轻量高效的 Windows 截图 / 滚动长图 / OCR / 翻译 / 剪贴板与密码工作台"),
            self.upd_label,
            bar_wrap,
            self._row("启动时自动检查更新", self.chk_updates, "静默检测 GitHub Release 新版本"),
        ])
        self._set_row_visible(self.upd_label, False)
        self._set_row_visible(bar_wrap, False)
        return self._page(
            card_ver,
            self._card("联系与支持", [
                self._row("微信联系", btn_wechat, "有问题、建议或想请作者喝杯咖啡，扫码联系"),
                self._row("问题反馈", btn_issues, f"github.com/{version.REPO}/issues"),
                self._row("支持项目", btn_star, "如果 SnapPin 帮到了你，欢迎点个 Star 支持"),
            ], footer_note="添加微信时备注 SnapPin 通过更快。"),
            self._card("本地数据", [
                self._row("数据目录", btn_dir, "所有配置、剪贴板与加密密码均存储于本机"),
                self._note(paths),
            ]))

    @staticmethod
    def _wechat_qr_path() -> str:
        rel = os.path.join("docs", "img", "wechat_qr.png")
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            p = os.path.join(meipass, rel)
            if os.path.isfile(p):
                return p
        return os.path.join(config.app_root(), rel)

    def _show_wechat_qr(self):
        old = getattr(self, "_qr_dlg", None)
        if old is not None:
            try:
                old.show()
                old.raise_()
                old.activateWindow()
                return
            except RuntimeError:
                self._qr_dlg = None

        t = self._t
        dlg = QDialog(self)
        dlg.setWindowTitle("联系作者（微信）")
        dlg.setWindowFlags(Qt.Dialog | Qt.WindowCloseButtonHint)
        # 必须非模态：否则触发截图快捷键时 Qt 模态机制会拦截并吞掉截图覆盖层的鼠标框选事件
        dlg.setWindowModality(Qt.NonModal)
        dlg.setModal(False)
        dlg.setAttribute(Qt.WA_DeleteOnClose, True)
        dlg.setFixedWidth(296)
        dlg.setStyleSheet(
            f"QDialog{{background:{t['card']};font-family:{theme.FONT_UI};}}"
            f"QLabel{{color:{t['text']};background:transparent;}}"
            f"QPushButton{{background:{t['raised']};color:{t['text']};"
            f"border:1px solid {t['border_strong']};border-radius:8px;padding:6px 18px;font-size:12.5px;}}"
            f"QPushButton:hover{{background:{t['hover']};}}")
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(12)

        title = QLabel("微信扫码联系作者", dlg)
        title.setAlignment(Qt.AlignCenter)
        title.setStyleSheet(f"font-size:14.5px;font-weight:700;color:{t['text']};")
        lay.addWidget(title)

        qr_lab = QLabel(dlg)
        qr_lab.setAlignment(Qt.AlignCenter)
        qr_path = self._wechat_qr_path()
        pm = QPixmap(qr_path) if os.path.isfile(qr_path) else QPixmap()
        if not pm.isNull():
            qr_lab.setPixmap(pm.scaled(220, 220, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            qr_lab.setText("未找到二维码图片")
            qr_lab.setStyleSheet(f"color:{t['muted']};padding:40px 0;")
        lay.addWidget(qr_lab, 0, Qt.AlignCenter)

        hint = QLabel("遇到问题、功能建议或投喂请喝咖啡\n备注 SnapPin 通过更快", dlg)
        hint.setAlignment(Qt.AlignCenter)
        hint.setStyleSheet(f"font-size:12px;color:{t['muted']};")
        lay.addWidget(hint)

        btn_ok = QPushButton("关闭", dlg)
        btn_ok.setCursor(Qt.PointingHandCursor)
        btn_ok.clicked.connect(dlg.close)
        lay.addWidget(btn_ok, 0, Qt.AlignCenter)

        dlg.destroyed.connect(lambda: setattr(self, "_qr_dlg", None))
        self._qr_dlg = dlg
        dlg.adjustSize()
        g = self.frameGeometry()
        dlg.move(g.center().x() - dlg.width() // 2, g.center().y() - dlg.height() // 2)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _open_data_dir(self):
        try:
            os.makedirs(config.APP_DIR, exist_ok=True)
            os.startfile(config.APP_DIR)
        except Exception:
            pass

    # ================================================== 检查更新
    def _on_check_updates(self):
        flow = self._wire_flow()
        if flow.package:
            self._confirm_install()
            return
        if not flow.start():
            return
        self._upd_prompted = False
        self.btn_check.setEnabled(False)
        self.btn_check.setText("正在检查…")
        self._set_row_visible(self.upd_label, False)
        self._set_row_visible(self._upd_bar_wrap, False)

    def _on_upd_status(self, status, payload):
        if status == "checking":
            self.btn_check.setEnabled(False)
            self.btn_check.setText("正在检查…")
            return
        if status == "latest":
            self._set_row_visible(self._upd_bar_wrap, False)
            self.btn_check.setEnabled(True)
            self.btn_check.setText("检查更新")
            self.upd_label.setText(f"当前已是最新版本 v{version.APP_VERSION}。")
            self._set_row_visible(self.upd_label, True)
            return
        if status == "update":
            self.upd_bar.setRange(0, 1000)
            self.upd_bar.setValue(0)
            self._set_row_visible(self._upd_bar_wrap, True)
            if not payload.get("can_install"):
                self._set_row_visible(self._upd_bar_wrap, False)
                self.btn_check.setEnabled(True)
                self.btn_check.setText("检查更新")
                self.upd_label.setText(
                    f"发现新版本 {payload['tag']}（当前 v{version.APP_VERSION}），源码运行模式请 git pull 更新。")
                self._set_row_visible(self.upd_label, True)
                return
            self.btn_check.setEnabled(False)
            self.btn_check.setText("正在下载…")
            self.upd_label.setText(f"正在后台下载 {payload['tag']}…")
            self._set_row_visible(self.upd_label, True)
            return
        if status == "downloading":
            got, total = payload
            if total:
                self.upd_bar.setValue(int(got * 1000 / total))
                self.upd_label.setText(
                    f"正在下载 {got / 1048576:.1f} / {total / 1048576:.1f} MB（{got * 100 // total}%）")
            else:
                self.upd_label.setText(f"正在下载 {got / 1048576:.1f} MB…")
            self._set_row_visible(self.upd_label, True)
            return
        if status == "downloaded":
            self.upd_bar.setValue(1000)
            self._set_row_visible(self._upd_bar_wrap, True)
            self.btn_check.setEnabled(True)
            self.btn_check.setText("立即更新")
            self.upd_label.setText(f"{payload['tag']} 已下载校验完成。")
            self._set_row_visible(self.upd_label, True)
            if not self._upd_prompted:
                self._upd_prompted = True
                self._confirm_install()
            return
        if status == "installing":
            self.btn_check.setEnabled(False)
            self.btn_check.setText("正在更新…")
            self.upd_label.setText("程序即将重启完成更新…")
            self._set_row_visible(self.upd_label, True)
            return
        flow = self._flow()
        self._set_row_visible(self._upd_bar_wrap, False)
        self.btn_check.setEnabled(True)
        self.btn_check.setText("立即更新" if flow.package else "检查更新")
        self.upd_label.setText(str(payload))
        self._set_row_visible(self.upd_label, True)

    def _confirm_install(self):
        flow = self._flow()
        if not flow.package:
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
        box = QMessageBox(self)
        box.setWindowModality(Qt.NonModal)
        box.setAttribute(Qt.WA_DeleteOnClose, True)
        box.setWindowTitle("更新已就绪")
        box.setText(f"{version.APP_NAME} {flow.tag or ''} 已下载完成。")
        box.setInformativeText("点击「立即更新」将退出程序、替换文件并自动重启。")
        ok = box.addButton("立即更新", QMessageBox.AcceptRole)
        box.addButton("稍后", QMessageBox.RejectRole)
        box.setDefaultButton(ok)

        def _on_clicked(btn):
            if btn is ok:
                self._do_install()

        box.buttonClicked.connect(_on_clicked)
        box.destroyed.connect(lambda: setattr(self, "_upd_box", None))
        self._upd_box = box
        box.show()
        box.raise_()
        box.activateWindow()

    def _do_install(self):
        flow = self._flow()
        try:
            self._collect()
            config.save(self._cfg)
            flow.install()
        except Exception as exc:
            self.upd_label.setText(str(exc).splitlines()[0])
            self._set_row_visible(self.upd_label, True)
            QMessageBox.warning(self, "无法自动更新", str(exc))
            self.btn_check.setEnabled(True)
            self.btn_check.setText("立即更新" if flow.package else "检查更新")
            return
        app = getattr(self, "_app", None)
        QTimer.singleShot(400, app.quit if app is not None
                          else lambda: QApplication.instance().quit())

    # ================================================== 提交
    def _open_pwman(self):
        self._collect()
        self._on_apply()
        self.accept()
        app = getattr(self, "_app", None)
        if app is not None:
            app.open_pwman()

    def _collect(self):
        c = self._cfg
        c["system"]["theme"] = self._theme_choice
        c["system"]["tray_single_click"] = {
            0: "settings", 1: "capture", 2: "pin", 3: "none"
        }[self.tray_click.currentIndex()]
        c["system"]["autostart"] = self.autostart.isChecked()
        c["system"]["check_updates"] = self.chk_updates.isChecked()
        c["capture"]["ui_detect"] = self.ui_detect.isChecked()
        c["capture"]["show_magnifier"] = self.show_magnifier.isChecked()
        c["capture"]["show_hint"] = self.show_hint.isChecked()
        c["capture"]["mosaic_mode"] = "blur" if self.mosaic_mode.currentIndex() == 1 else "mosaic"
        c["capture"]["border_width"] = self.border_w.value()
        c["capture"]["corner_radius"] = self.corner.value()
        c["capture"]["autosave"] = self.autosave.isChecked()
        c["capture"]["retention_days"] = self.retention.value()
        c["pin"]["opacity"] = self.pin_opacity.value()
        c["pin"]["shadow"] = self.pin_shadow.isChecked()
        c["clip"]["enabled"] = self.clip_enabled.isChecked()
        c["clip"]["hotkey"] = _join_combos(self.hk_clip.combo, self.hk_clip2.combo)
        c["clip"]["popup_pos"] = {
            0: "cursor", 1: "center", 2: "remember"
        }[self.clip_pos.currentIndex()]
        c["clip"]["retention_days"] = self.clip_days.value()
        c["clip"]["max_entries"] = self.clip_max.value()
        c["clip"]["db_path"] = self.clip_db.text().strip()
        c["clip"]["sync_enabled"] = self.lan_sync.isChecked()
        c["clip"]["sync_port"] = self.lan_port.value()
        c["clip"]["sync_friends"] = self.lan_friends.text().strip()
        c["clip"]["sync_password"] = self.lan_pwd.text()
        c["pwman"]["db_path"] = self.pw_db.text().strip()
        c.setdefault("ocr", {})["layout_mode"] = self.ocr_layout_mode.currentData()
        c["translate"]["engine"] = self.tr_engine.currentData()
        c["translate"]["api_base"] = self.tr_base.text().strip()
        c["translate"]["api_key"] = self.tr_key.text().strip()
        c["translate"]["model"] = self.tr_model.text().strip()
        c["translate"]["target"] = self.tr_target.currentData()
        c["hotkeys"]["capture"] = _join_combos(self.hk_capture.combo, self.hk_capture2.combo)
        c["hotkeys"]["pin_clipboard"] = _join_combos(self.hk_pin.combo, self.hk_pin2.combo)
        c["hotkeys"]["close_all_pins"] = _join_combos(self.hk_close.combo, self.hk_close2.combo)
        c["hotkeys"]["hide_show_pins"] = _join_combos(self.hk_hide.combo, self.hk_hide2.combo)
        c["hotkeys"]["capture_pin"] = _join_combos(self.hk_cap_pin.combo, self.hk_cap_pin2.combo)
        c["hotkeys"]["capture_live_tr"] = _join_combos(self.hk_cap_live_tr.combo, self.hk_cap_live_tr2.combo)
        c["hotkeys"]["capture_translate"] = _join_combos(self.hk_cap_tr.combo, self.hk_cap_tr2.combo)
        c["hotkeys"]["capture_longshot"] = _join_combos(self.hk_cap_longshot.combo, self.hk_cap_longshot2.combo)
        c["hotkeys"]["capture_qr"] = _join_combos(self.hk_cap_qr.combo, self.hk_cap_qr2.combo)
        c["hotkeys"]["capture_gif"] = _join_combos(self.hk_cap_gif.combo, self.hk_cap_gif2.combo)

    def _apply_all(self):
        self._collect()
        self._on_apply()
        self._refresh_tr_status()

    def _on_apply_clicked(self):
        self._saved_tip.setStyleSheet("")
        self._apply_all()
        if not self._saved_tip.text().startswith("⚠"):
            self._saved_tip.setText("✓ 已应用并保存")
            self._saved_timer.start(1800)

    def _on_ok_clicked(self):
        self._apply_all()
        self.accept()


if __name__ == "__main__":
    import shutil
    import sys
    import tempfile

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    tmp = tempfile.mkdtemp(prefix="snappin_settings_selftest_")
    config.APP_DIR = tmp
    config.CONFIG_PATH = os.path.join(tmp, "config.json")

    app = QApplication(sys.argv)
    cfg = config.load()
    applied = []

    dlg = SettingsDialog(cfg, lambda: applied.append(True))
    dlg.show()
    assert dlg.nav.count() == 8 and dlg.stack.count() == 8
    assert dlg.hk_clip.combo == cfg["clip"]["hotkey"] == "Alt+V"

    # 侧栏搜索过滤
    dlg._side_search.setText("翻译")
    assert dlg.nav.currentRow() == 5 and not dlg.nav.item(5).isHidden()
    assert dlg.nav.item(0).isHidden()
    dlg._side_search.clear()
    assert not dlg.nav.item(0).isHidden()

    from PySide6.QtCore import QEvent
    from hotkeys import parse_combo as _pc

    he = HotkeyEdit("Ctrl+1")
    he._capturing = True
    he.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_V,
                               Qt.ControlModifier | Qt.ShiftModifier, text="\x16"))
    assert he.combo == "Ctrl+Shift+V"
    for qt_key, name in ((Qt.Key_QuoteLeft, "`"), (Qt.Key_Semicolon, ";"),
                         (Qt.Key_Minus, "-"), (Qt.Key_Slash, "/")):
        he._capturing = True
        he.combo = ""
        he.keyPressEvent(QKeyEvent(QEvent.KeyPress, qt_key,
                                   Qt.ControlModifier | Qt.AltModifier, text="x"))
        assert he.combo == f"Ctrl+Alt+{name}" and _pc(he.combo) is not None
    he._capturing = True
    he.combo = ""
    he.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_At,
                               Qt.ControlModifier | Qt.ShiftModifier, text="@"))
    assert he.combo == "Ctrl+Shift+2" and _pc(he.combo) is not None

    # 外观卡片切换即时预览 + 取消同步复原
    dlg._select_theme("dark")
    assert dlg._t["name"] == "dark"
    dlg.border_w.setValue(7)
    dlg._sync_from_cfg()
    assert dlg.border_w.value() == cfg["capture"]["border_width"]
    assert dlg._t["name"] == "light"

    # 双快捷键录入与清空
    he2 = dlg.hk_capture2
    he2._capturing = True
    he2.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_9,
                                Qt.ControlModifier | Qt.AltModifier, text="9"))
    assert he2.combo == "Ctrl+Alt+9"
    dlg._collect()
    assert dlg._cfg["hotkeys"]["capture"] == "Ctrl+1, Ctrl+Alt+9"
    he2._capturing = True
    he2.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier))
    assert he2.combo == "" and he2.text() == "未设置"
    dlg._collect()
    assert dlg._cfg["hotkeys"]["capture"] == "Ctrl+1"
    # 按 Esc 同样取消该快捷键绑定
    he2._capturing = True
    he2.combo = "Ctrl+Alt+8"
    he2.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    assert he2.combo == "" and he2.text() == "未设置" and not he2._capturing
    # 快捷键录入态：暂停/恢复回调 + 冲突检测拒绝覆盖并提示
    pause_log = []
    class _FakeApp:
        def set_hotkeys_paused(self, paused):
            pause_log.append(paused)
    dlg._app = _FakeApp()
    dlg.hk_cap_pin.set_capturing(True)
    assert pause_log == [True] and dlg.is_capturing_hotkey()
    dlg.hk_cap_pin.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_1, Qt.ControlModifier, text="1"))
    assert dlg.hk_cap_pin.combo == "" and "区域截图" in dlg._saved_tip.text()
    assert pause_log == [True, False] and not dlg.is_capturing_hotkey()
    dlg._app = None

    # 应用 & 确定语义
    dlg._select_theme("dark")
    dlg.show_magnifier.setChecked(False)
    dlg.mosaic_mode.setCurrentIndex(1)
    dlg.lan_sync.setChecked(True)
    dlg.lan_port.setValue(43111)
    dlg.lan_friends.setText("192.168.1.20,DESKTOP-A")
    dlg.lan_pwd.setText("LetMeIn")
    dlg.hk_clip.combo = "Ctrl+Shift+V"
    dlg.autostart.setChecked(True)
    dlg.clip_days.setValue(14)
    dlg._on_apply_clicked()
    assert applied == [True] and dlg.isVisible()
    assert cfg["system"]["theme"] == "dark"
    assert cfg["capture"]["show_magnifier"] is False
    assert cfg["capture"]["mosaic_mode"] == "blur"
    assert cfg["clip"]["retention_days"] == 14
    dlg._on_ok_clicked()
    assert applied == [True, True] and not dlg.isVisible()
    print("settings_ui 自测通过: Apple macOS 风格 8 页工作台/迷你外观卡/侧栏搜索/AppleStepper/双主题 全部 OK")
    shutil.rmtree(tmp, ignore_errors=True)
