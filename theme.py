"""SnapPin 统一视觉主题系统 — Apple macOS HIG 双主题（Light / Dark / System）+ 自绘控件。

设计规范：
- Apple System Settings 色阶：浅色冷灰侧栏 `#ECECEF` + 柔灰画布 `#F5F5F7` + 纯白卡片 `#FFFFFF`；
  深色 `#262629` 侧栏 + `#1E1E20` 画布 + `#2C2C2E` 分组卡片；
- Apple System Blue 强调色（Light `#007AFF` / Dark `#0A84FF`），中性三阶文字（`#1D1D1F` / `#515154` / `#86868B`）；
- 自绘控件：Apple 质感 `ToggleSwitch`、`ModernComboBox`（双箭头）、`AppleStepper`（无丑箭头步进数值）。
"""
import sys

from PySide6.QtCore import (Property, QEasingCurve, QPropertyAnimation, QRectF,
                            QSize, Qt, Signal)
from PySide6.QtGui import QColor, QFont, QPainter, QPalette, QPen
from PySide6.QtWidgets import (QApplication, QComboBox, QFrame, QHBoxLayout,
                               QLineEdit, QToolButton, QWidget)

# ---------------------------------------------------------------- Apple HIG 色板 Token
LIGHT = {
    "name": "light",
    "bg": "#F5F5F7",              # Apple 主画布浅灰
    "sidebar": "#ECECEF",         # Apple 侧边栏磨砂冷灰
    "card": "#FFFFFF",            # 分组卡片纯白
    "raised": "#E9E9EE",          # 控件浅灰槽 / 次级填充
    "hover": "#E2E2E8",           # 列表悬停
    "active_bg": "#E5F1FF",       # 轻蓝选中底
    "border": "#E3E3E8",          # 极轻描边
    "border_strong": "#D1D1D6",   # 输入框/按钮边
    "divider": "#E8E8ED",         # 卡片内缩 hairline 分隔线
    "text": "#1D1D1F",            # Apple 主文字
    "text2": "#515154",           # Apple 次文字
    "muted": "#86868B",           # Apple 弱文字 / 副标题
    "accent": "#007AFF",          # Apple System Blue
    "accent_hover": "#0066D6",
    "accent_press": "#0055B3",
    "accent_fg": "#FFFFFF",
    "danger": "#FF3B30",
    "danger_bg": "#FFEBEA",
    "success": "#248A3D",
    "success_bg": "#E4F7E9",
    "warn": "#D97706",
    "warn_bg": "#FEF3C7",
    "toolbar_bg": "#FFFFFF",
    "toolbar_border": "#DCDCE2",
    "toolbar_btn_hover": "#EFEFF4",
    "toolbar_active": "#E5F1FF",
    "keycap_bg": "#F2F2F7",
    "keycap_border": "#D1D1D6",
    "track_off": "#D1D1D6",       # Apple Switch 关
    "thumb": "#FFFFFF",
    "shadow": QColor(0, 0, 0, 34),
    "toolbar_shadow": QColor(0, 0, 0, 82),
}

DARK = {
    "name": "dark",
    "bg": "#1E1E20",              # Apple Dark 主画布
    "sidebar": "#262629",         # Apple Dark 侧边栏
    "card": "#2C2C2E",            # Apple secondarySystemGroupedBackground
    "raised": "#3A3A3C",          # Apple tertiarySystemFill
    "hover": "#363639",
    "active_bg": "#1B3554",
    "border": "#38383A",
    "border_strong": "#48484A",
    "divider": "#38383A",
    "text": "#F5F5F7",
    "text2": "#AEAEB2",
    "muted": "#8E8E93",
    "accent": "#0A84FF",          # Apple Dark System Blue
    "accent_hover": "#3399FF",
    "accent_press": "#006EE6",
    "accent_fg": "#FFFFFF",
    "danger": "#FF453A",
    "danger_bg": "#3D1F21",
    "success": "#30D158",
    "success_bg": "#1A3422",
    "warn": "#FFD60A",
    "warn_bg": "#3B3114",
    "toolbar_bg": "#252528",
    "toolbar_border": "#3A3A3E",
    "toolbar_btn_hover": "#343438",
    "toolbar_active": "#1B3554",
    "keycap_bg": "#3A3A3C",
    "keycap_border": "#4C4C50",
    "track_off": "#48484A",
    "thumb": "#FFFFFF",
    "shadow": QColor(0, 0, 0, 125),
    "toolbar_shadow": QColor(0, 0, 0, 165),
}

FONT_UI = "'Microsoft YaHei UI', 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif"
FONT_MONO = "'Cascadia Mono', 'SF Mono', 'Consolas', monospace"


def system_is_dark() -> bool:
    """检测 Windows 系统应用浅/深色偏好；失败默认浅色。"""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        winreg.CloseKey(key)
        return int(val) == 0
    except Exception:
        return False


def resolve_mode(cfg_or_mode) -> str:
    """'light' | 'dark' | 'system' 或 cfg dict → 实际生效 'light' / 'dark'。"""
    if isinstance(cfg_or_mode, dict):
        mode = cfg_or_mode.get("system", {}).get("theme", "light")
    else:
        mode = str(cfg_or_mode or "light")
    mode = mode.lower().strip()
    if mode == "dark":
        return "dark"
    if mode == "system":
        return "dark" if system_is_dark() else "light"
    return "light"


def tokens(cfg_or_mode="light") -> dict:
    return DARK if resolve_mode(cfg_or_mode) == "dark" else LIGHT


def menu_qss(t: dict) -> str:
    """全应用统一苹果风格弹出菜单样式（托盘 / 贴图右键 / 剪贴板右键）。"""
    return (
        f"QMenu{{background:{t['card']};color:{t['text']};"
        f"border:1px solid {t['border_strong']};border-radius:10px;padding:4px;"
        f"font-family:{FONT_UI};font-size:12.5px;}}"
        f"QMenu::item{{padding:6px 26px 6px 12px;border-radius:6px;margin:1px 2px;}}"
        f"QMenu::item:selected{{background:{t['accent']};color:{t['accent_fg']};}}"
        f"QMenu::item:disabled{{color:{t['muted']};}}"
        f"QMenu::separator{{height:1px;background:{t['divider']};margin:4px 10px;}}"
    )


def apply_app_palette(qapp: QApplication, cfg_or_mode="light") -> dict:
    """把选定主题同步到 QApplication 调色板。"""
    t = tokens(cfg_or_mode)
    pal = qapp.palette()
    pairs = (
        (QPalette.Window, t["bg"]),
        (QPalette.WindowText, t["text"]),
        (QPalette.Base, t["card"]),
        (QPalette.AlternateBase, t["raised"]),
        (QPalette.Text, t["text"]),
        (QPalette.Button, t["card"]),
        (QPalette.ButtonText, t["text"]),
        (QPalette.ToolTipBase, t["card"]),
        (QPalette.ToolTipText, t["text"]),
        (QPalette.Highlight, t["accent"]),
        (QPalette.HighlightedText, t["accent_fg"]),
        (QPalette.PlaceholderText, t["muted"]),
    )
    for role, color in pairs:
        pal.setColor(role, QColor(color))
    qapp.setPalette(pal)
    return t


# ---------------------------------------------------------------- 自绘苹果风控件
class ToggleSwitch(QWidget):
    """macOS / iOS 风格平滑拨动开关（带细腻滑块阴影）。

    对外 API 与 QCheckBox 兼容：isChecked() / setChecked() / toggled(bool)。"""
    toggled = Signal(bool)

    def __init__(self, checked: bool = False, theme_tokens: dict = None, parent=None):
        super().__init__(parent)
        self._checked = bool(checked)
        self._t = theme_tokens or LIGHT
        self._pos = 1.0 if self._checked else 0.0
        self._hovered = False
        self.setFixedSize(40, 22)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self._anim = QPropertyAnimation(self, b"thumbPos", self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)

    def set_theme(self, t: dict):
        self._t = t
        self.update()

    def _get_pos(self) -> float:
        return self._pos

    def _set_pos(self, v: float):
        self._pos = float(v)
        self.update()

    thumbPos = Property(float, _get_pos, _set_pos)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, checked: bool, animate: bool = False):
        checked = bool(checked)
        if checked == self._checked:
            return
        self._checked = checked
        target = 1.0 if checked else 0.0
        if animate and self.isVisible():
            self._anim.stop()
            self._anim.setStartValue(self._pos)
            self._anim.setEndValue(target)
            self._anim.start()
        else:
            self._pos = target
            self.update()
        self.toggled.emit(self._checked)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.setChecked(not self._checked, animate=True)
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self.setChecked(not self._checked, animate=True)
            e.accept()
            return
        super().keyPressEvent(e)

    def enterEvent(self, e):
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        r = h / 2.0
        if self._checked:
            bg = QColor(self._t["accent_hover"] if self._hovered else self._t["accent"])
        else:
            bg = QColor(self._t["border_strong"] if self._hovered else self._t["track_off"])
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(0, 0, w, h), r, r)
        # 滑块微阴影 + 洁白圆形拨钮（macOS 原生比例）
        pad = 2.0
        d = h - 2 * pad
        cx = pad + self._pos * (w - d - 2 * pad)
        p.setBrush(QColor(0, 0, 0, 28))
        p.drawEllipse(QRectF(cx, pad + 0.8, d, d))
        p.setBrush(QColor(self._t["thumb"]))
        p.drawEllipse(QRectF(cx, pad, d, d))
        p.end()


class ModernComboBox(QComboBox):
    """macOS Pop-Up Button 风格下拉框（自绘上下双 chevron，弹出层透明去黑边）。"""

    def __init__(self, theme_tokens: dict = None, parent=None):
        super().__init__(parent)
        self._t = theme_tokens or LIGHT
        self.setCursor(Qt.PointingHandCursor)
        self._init_popup()

    def _init_popup(self):
        v = self.view()
        if v is None:
            return
        v.setFrameShape(QFrame.NoFrame)
        vp = v.viewport()
        if vp is not None:
            vp.setAutoFillBackground(False)
        box = v.window()
        if box is not None and box is not self.window():
            box.setWindowFlags(
                Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
            box.setAttribute(Qt.WA_TranslucentBackground, True)
            box.setAutoFillBackground(False)
            # 只清空外层容器自身，避免误伤继承自 QFrame 的内层 QAbstractItemView 边框与圆角
            box.setObjectName("ModernComboPopup")
            box.setStyleSheet("QFrame#ModernComboPopup{background:transparent;border:none;}")
        t = self._t
        v.setStyleSheet(
            f"QAbstractItemView{{background:{t['card']};color:{t['text']};"
            f"border:1px solid {t['border_strong']};border-radius:8px;outline:0;padding:4px;"
            f"selection-background-color:{t['accent']};selection-color:{t['accent_fg']};}}"
            f"QAbstractItemView::item{{background:transparent;color:{t['text']};"
            f"min-height:26px;padding:3px 10px;border-radius:5px;border:none;}}"
            f"QAbstractItemView::item:hover{{background:{t['hover']};color:{t['text']};}}"
            f"QAbstractItemView::item:selected{{background:{t['accent']};color:{t['accent_fg']};}}")

    def showPopup(self):
        # 每次弹出前确保容器保持透明无系统黑边，并与框体留出 4px 呼吸间距
        self._init_popup()
        super().showPopup()
        v = self.view()
        box = v.window() if v is not None else None
        if box is not None and box is not self.window():
            g_top = self.mapToGlobal(self.rect().bottomLeft())
            if box.y() >= g_top.y() - 2:
                box.move(box.x(), g_top.y() + 4)

    def set_theme(self, t: dict):
        self._t = t
        self._init_popup()
        self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        cx = self.width() - 13
        cy = self.height() // 2
        # macOS Pop-Up 标志性双小箭头（上^ 下v）
        pen = QPen(QColor(self._t["muted"]), 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.drawLine(cx - 3, cy - 2, cx, cy - 5)
        p.drawLine(cx, cy - 5, cx + 3, cy - 2)
        p.drawLine(cx - 3, cy + 2, cx, cy + 5)
        p.drawLine(cx, cy + 5, cx + 3, cy + 2)
        p.end()


class AppleStepper(QWidget):
    """苹果风数字步进控件（清爽输入 + 精致 − / + 按钮），接口兼容 QSpinBox。"""
    valueChanged = Signal(int)

    def __init__(self, lo: int = 0, hi: int = 100, val: int = 0,
                 suffix: str = "", theme_tokens: dict = None, parent=None):
        super().__init__(parent)
        self._lo = int(lo)
        self._hi = int(hi)
        self._val = max(self._lo, min(self._hi, int(val)))
        self._suffix = suffix
        self._t = theme_tokens or LIGHT
        self.setFixedHeight(28)

        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)

        self._edit = QLineEdit(self)
        self._edit.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._edit.setFixedSize(76, 28)
        self._edit.editingFinished.connect(self._commit_edit)
        h.addWidget(self._edit)

        self._btn_minus = QToolButton(self)
        self._btn_minus.setText("−")
        self._btn_minus.setFixedSize(26, 26)
        self._btn_minus.setCursor(Qt.PointingHandCursor)
        self._btn_minus.setFocusPolicy(Qt.NoFocus)
        self._btn_minus.clicked.connect(self._dec)

        self._btn_plus = QToolButton(self)
        self._btn_plus.setText("+")
        self._btn_plus.setFixedSize(26, 26)
        self._btn_plus.setCursor(Qt.PointingHandCursor)
        self._btn_plus.setFocusPolicy(Qt.NoFocus)
        self._btn_plus.clicked.connect(self._inc)

        h.addWidget(self._btn_minus)
        h.addWidget(self._btn_plus)
        self.set_theme(self._t)
        self._sync_text()

    def set_theme(self, t: dict):
        self._t = t
        self._edit.setStyleSheet(
            f"QLineEdit{{background:{t['card']};color:{t['text']};"
            f"border:1px solid {t['border_strong']};border-radius:7px;"
            f"padding:2px 8px;font-size:12.5px;font-family:{FONT_MONO};}}"
            f"QLineEdit:focus{{border-color:{t['accent']};}}")
        btn_qss = (
            f"QToolButton{{background:{t['raised']};color:{t['text']};"
            f"border:1px solid {t['border']};border-radius:7px;"
            f"font-size:14px;font-weight:500;padding:0;}}"
            f"QToolButton:hover{{background:{t['hover']};border-color:{t['border_strong']};}}"
            f"QToolButton:pressed{{background:{t['active_bg']};color:{t['accent']};}}"
        )
        self._btn_minus.setStyleSheet(btn_qss)
        self._btn_plus.setStyleSheet(btn_qss)

    def setRange(self, lo: int, hi: int):
        self._lo, self._hi = int(lo), int(hi)
        self.setValue(self._val)

    def setSuffix(self, suffix: str):
        self._suffix = suffix or ""
        self._sync_text()

    def value(self) -> int:
        return self._val

    def setValue(self, v: int):
        nv = max(self._lo, min(self._hi, int(v)))
        changed = (nv != self._val)
        self._val = nv
        self._sync_text()
        if changed:
            self.valueChanged.emit(self._val)

    def _sync_text(self):
        self._edit.setText(f"{self._val}{self._suffix}")

    def _commit_edit(self):
        raw = self._edit.text().strip()
        if self._suffix and raw.endswith(self._suffix):
            raw = raw[:-len(self._suffix)].strip()
        digits = "".join(ch for ch in raw if ch.isdigit() or ch == "-")
        try:
            self.setValue(int(digits))
        except ValueError:
            self._sync_text()

    def _dec(self):
        self.setValue(self._val - 1)

    def _inc(self):
        self.setValue(self._val + 1)


if __name__ == "__main__":
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication(sys.argv)
    assert tokens("light")["accent"] == "#007AFF"
    assert tokens("dark")["accent"] == "#0A84FF"
    sw = ToggleSwitch(False, LIGHT)
    seen = []
    sw.toggled.connect(seen.append)
    sw.setChecked(True)
    assert sw.isChecked() and seen == [True]
    st = AppleStepper(1, 10, 3, " px", LIGHT)
    st.setValue(6)
    assert st.value() == 6
    cb = ModernComboBox(DARK)
    cb.addItems(["A", "B"])
    apply_app_palette(app, "dark")
    apply_app_palette(app, "light")
    print("theme 自测通过: Apple HIG 双主题 + ToggleSwitch + ModernComboBox + AppleStepper OK")
