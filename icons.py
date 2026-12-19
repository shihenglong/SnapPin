"""SVG 线性图标集 — 手绘原始 SVG，仿 PixPin 细线性风格（不提取任何第三方资源）。"""
from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

# 全部 24x24 viewBox，stroke 风格
_P = {
    "rect":      '<rect x="3.5" y="5.5" width="17" height="13" rx="1.5"/>',
    "ellipse":   '<ellipse cx="12" cy="12" rx="8.5" ry="6.5"/>',
    "line":      '<path d="M4 18 L20 6"/>',
    "arrow":     '<path d="M4 19 L19 5 M19 5 h-6 M19 5 v6"/>',
    "pen":       '<path d="M4 20 l1-4 L16.5 4.5 a1.8 1.8 0 0 1 3 3 L8 19 l-4 1 z M14.5 6.5 l3 3"/>',
    "marker":    '<path d="M9 17 L5 13 l8-8 4 4 -8 8 z M5 13 l-1.5 4.5 L8 16 M13 20 h7"/>',
    "mosaic":    '<path d="M4 4h4v4H4z M8 8h4v4H8z M12 4h4v4h-4z M16 8h4v4h-4z M4 12h4v4H4z M12 12h4v4h-4z M8 16h4v4H8z M16 16h4v4h-4z"/>',
    "blur":      '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="4.5" stroke-dasharray="2 2"/><circle cx="12" cy="12" r="1.5"/>',
    "text":      '<path d="M5 6 V4.5 h14 V6 M12 4.5 V20 M9 20 h6"/>',
    "eraser":    '<path d="M8.5 20 L3.8 15.3 a1.5 1.5 0 0 1 0-2.1 L13.2 3.8 a1.5 1.5 0 0 1 2.1 0 l4.9 4.9 a1.5 1.5 0 0 1 0 2.1 L11 20 H8.5 z M7 9.5 l7 7 M11 20 h9"/>',
    "undo":      '<path d="M8 5 L3.5 9.5 L8 14 M3.5 9.5 H15 a5.5 5.5 0 0 1 0 11 H9"/>',
    "redo":      '<path d="M16 5 l4.5 4.5 L16 14 M20.5 9.5 H9 a5.5 5.5 0 0 0 0 11 h6"/>',
    "pin":       '<path d="M9 3 v6.5 L5.5 14 v1.5 h13 V14 L15 9.5 V3 M9 3 h6 M12 15.5 V21 M12 15.5 a1.2 1.2 0 0 0 0-.01"/>',
    "gif":       '<rect x="3" y="6" width="18" height="12" rx="2"/>'
                 '<text x="12" y="15.4" font-size="6.5" font-family="Segoe UI" font-weight="600" text-anchor="middle" stroke="none" fill="currentColor">GIF</text>',
    "serial":    '<circle cx="12" cy="12" r="8.5"/>'
                 '<text x="12" y="15.8" font-size="9" font-family="Segoe UI" font-weight="600" text-anchor="middle" stroke="none" fill="currentColor">1</text>',
    "close":     '<path d="M6 6 L18 18 M18 6 L6 18"/>',
    "check":     '<path d="M5 12.5 L9.5 17 L19 7"/>',
    "dir_v":     '<path d="M12 3 v18 M8.5 6.5 L12 3 L15.5 6.5 M8.5 17.5 L12 21 L15.5 17.5"/>',
    "dir_h":     '<path d="M3 12 h18 M6.5 8.5 L3 12 L6.5 15.5 M17.5 8.5 L21 12 L17.5 15.5"/>',
    "auto_up":   '<path d="M12 20 V5 M7 10 L12 5 L17 10"/>',
    "auto_down": '<path d="M12 4 V19 M7 14 L12 19 L17 14"/>',
    "stop":      '<rect x="7" y="7" width="10" height="10" rx="1.6"/>',
    "ocr":       '<path d="M4 8 V5.5 A1.5 1.5 0 0 1 5.5 4 H8 M16 4 h2.5 A1.5 1.5 0 0 1 20 5.5 V8 M20 16 v2.5 a1.5 1.5 0 0 1 -1.5 1.5 H16 M8 20 H5.5 A1.5 1.5 0 0 1 4 18.5 V16 M8 10 v4 M12 9.5 v5 M16 10 v4"/>',
    "save":      '<path d="M12 4 v10 M8 10.5 l4 4 4-4 M5 19.5 h14"/>',
    "copy":      '<rect x="8.5" y="8.5" width="11" height="11" rx="1.5"/>'
                 '<path d="M5.5 15.5 h-1 a1 1 0 0 1 -1-1 v-10 a1 1 0 0 1 1-1 h10 a1 1 0 0 1 1 1 v1"/>',
    "longshot":  '<rect x="4" y="4" width="16" height="13" rx="1.5"/>'
                 '<path d="M12 6.5 v5.5 M9.5 9.5 l2.5 2.5 2.5-2.5"/>'
                 '<path d="M4 20.5 h16" stroke-dasharray="2.5 2.5"/>',
    "qrcode":    '<rect x="4" y="4" width="6" height="6" rx="1"/><rect x="14" y="4" width="6" height="6" rx="1"/>'
                 '<rect x="4" y="14" width="6" height="6" rx="1"/>'
                 '<path d="M14 14 h2 v2 h-2 z M18 14 h2 v2 M14 18 h6 v2"/>',
    "live_tr":   '<rect x="3" y="4.5" width="18" height="15" rx="2"/>'
                 '<path d="M6.5 9.5 h5 M9 8 v5 M7.2 13 h3.6 M13.5 15.5 l2-5 2 5 M14.2 13.8 h2.6"/>',
    "search":    '<circle cx="10.5" cy="10.5" r="6"/><path d="M15 15 L20 20"/>',
    "lock":      '<rect x="5.5" y="10.5" width="13" height="9" rx="2"/><path d="M8.5 10.5 V8 a3.5 3.5 0 0 1 7 0 v2.5 M12 14 v3"/>',
    "unlock":    '<rect x="5.5" y="10.5" width="13" height="9" rx="2"/><path d="M8.5 10.5 V8 a3.5 3.5 0 0 1 7 -.8"/>',
    "sun":       '<circle cx="12" cy="12" r="4"/><path d="M12 3 v2 M12 19 v2 M4.9 4.9 l1.4 1.4 M17.7 17.7 l1.4 1.4 M3 12 h2 M19 12 h2 M4.9 19.1 l1.4-1.4 M17.7 6.3 l1.4-1.4"/>',
    "moon":      '<path d="M20 14.5 A7.5 7.5 0 1 1 9.5 4 A6 6 0 0 0 20 14.5 z"/>',
    "split":     '<rect x="3.5" y="5" width="17" height="14" rx="2"/><path d="M12 5 v14"/>',
    "table":     '<rect x="3.5" y="5" width="17" height="14" rx="1.5"/><path d="M3.5 10 h17 M3.5 14.5 h17 M9.5 5 v14 M15 5 v14"/>',
    "camera":    '<path d="M4 8.5 a2 2 0 0 1 2-2 h2 l1.5-2 h5 l1.5 2 h2 a2 2 0 0 1 2 2 v9 a2 2 0 0 1-2 2 H6 a2 2 0 0 1-2-2 z"/><circle cx="12" cy="13" r="3.2"/>',
    "dots":      '<circle cx="5" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="19" cy="12" r="1.4"/>',
    "img":       '<rect x="4" y="5" width="16" height="14" rx="2"/><circle cx="9" cy="10" r="1.5"/><path d="M4.5 17 l4.5-4.5 3 3 3.5-3.5 4 4"/>',
    "file":      '<path d="M7 3.5 h7 l4 4 V20.5 H7 z M14 3.5 V7.5 h4"/>',
    "box":       '<rect x="4.5" y="6.5" width="15" height="12" rx="1.5"/><path d="M4.5 10.5 h15 M9.5 6.5 v4"/>',
    "trash":     '<path d="M4.5 7 h15 M9.5 7 V5 h5 v2 M7 7 l1 13 h8 l1-13 M10 11 v6 M14 11 v6"/>',
    "settings":  '<circle cx="12" cy="12" r="3"/><path d="M12 3.5 v2 M12 18.5 v2 M5 7 l1.7 1 M17.3 16 l1.7 1 M5 17 l1.7-1 M17.3 8 l1.7-1"/>',
    # 设置导航
    "nav_system":'<path d="M5 7 h9 M17.5 7 H19 M5 12 h2 M10.5 12 H19 M5 17 h9 M17.5 17 H19"/>'
                 '<circle cx="15.7" cy="7" r="1.8"/><circle cx="8.7" cy="12" r="1.8"/><circle cx="15.7" cy="17" r="1.8"/>',
    "nav_look":  '<path d="M12 3.5 a8.5 8.5 0 1 0 0 17 a2.4 2.4 0 0 1 0-4.8 a2.6 2.6 0 0 0 0-5.2 a2.3 2.3 0 0 1 0-4.6 a8.5 8.5 0 0 1 0-2.4 z"/>'
                 '<circle cx="8" cy="9" r="1.2"/><circle cx="7.5" cy="14.5" r="1.2"/><circle cx="11" cy="18" r="1.2"/>',
    "nav_shot":  '<path d="M4 8 V6 a2 2 0 0 1 2-2 h2 M16 4 h2 a2 2 0 0 1 2 2 v2 M20 16 v2 a2 2 0 0 1 -2 2 h-2 M8 20 H6 a2 2 0 0 1 -2-2 v-2"/>'
                 '<rect x="8" y="8" width="8" height="8" rx="1"/>',
    "nav_pin":   '<rect x="4" y="4" width="10" height="12" rx="1.5"/>'
                 '<path d="M17 9 h1.5 a1.5 1.5 0 0 1 1.5 1.5 V19 a1.5 1.5 0 0 1 -1.5 1.5 H11 A1.5 1.5 0 0 1 9.5 19 v-1"/>',
    "nav_hotkey":'<rect x="3" y="7" width="18" height="11" rx="2"/>'
                 '<path d="M6.5 10.5 h.01 M10 10.5 h.01 M13.5 10.5 h.01 M17 10.5 h.01 M6.5 13.5 h.01 M17 13.5 h.01 M9 14.8 h6"/>',
    "nav_clip":  '<rect x="5" y="4.5" width="14" height="16" rx="2"/>'
                 '<path d="M9 4.5 V3.5 h6 v1 M9 9.5 h6 M9 13.5 h6 M9 17 h3.5"/>',
    "nav_pw":    '<circle cx="8" cy="12" r="3.5"/>'
                 '<path d="M11.5 12 H20 M16.5 12 v3 M19.5 12 v2.5"/>',
    "nav_tr":    '<path d="M4 7 V5 h8 v2 M8 5 v8 M5.5 13 h5"/>'
                 '<path d="M13.5 19.5 l3-7 3 7 M14.8 16.8 h3.6"/>',
    "nav_about": '<circle cx="12" cy="12" r="8.5"/>'
                 '<path d="M12 11 v5 M12 7.6 v.01"/>',
}


def icon(name: str, color: str = "#5F6368", size: int = 24, stroke: float = 1.5) -> QIcon:
    body = _P[name].replace("currentColor", color)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
           f'color="{color}" stroke="{color}" stroke-width="{stroke}" stroke-linecap="round" '
           f'stroke-linejoin="round">{body}</svg>')
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    QSvgRenderer(QByteArray(svg.encode())).render(p)
    p.end()
    return QIcon(QPixmap.fromImage(img))


def pixmap(name: str, color: str = "#5F6368", size: int = 24, stroke: float = 1.5) -> QPixmap:
    return icon(name, color, size, stroke).pixmap(size, size)


APP_ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
    '<defs><linearGradient id="appbg" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0" stop-color="#FB923C"/><stop offset="1" stop-color="#EA580C"/></linearGradient></defs>'
    '<rect x="32" y="32" width="448" height="448" rx="104" fill="url(#appbg)"/>'
    '<rect x="146" y="196" width="220" height="150" rx="20" fill="#FFEFD9" transform="rotate(-20 256 271)" opacity="0.4"/>'
    '<rect x="146" y="196" width="220" height="150" rx="20" fill="#FFEFD9" transform="rotate(-10 256 271)" opacity="0.7"/>'
    '<rect x="146" y="196" width="220" height="150" rx="20" fill="#FFF7ED"/>'
    '<rect x="176" y="238" width="110" height="14" rx="7" fill="#FDBA74"/>'
    '<rect x="176" y="268" width="150" height="14" rx="7" fill="#FDBA74"/>'
    '<rect x="176" y="298" width="88" height="14" rx="7" fill="#FDBA74"/>'
    '<rect x="250" y="198" width="12" height="52" rx="6" fill="#7F1D1D"/>'
    '<circle cx="256" cy="192" r="26" fill="#DC2626"/>'
    '<circle cx="246" cy="182" r="8" fill="#FCA5A5"/></svg>')
