"""Windows-style non-client painting, fonts and common controls for Qt/X11."""

from PyQt5.QtCore import Qt, QPoint
from PyQt5.QtGui import (
    QPainter,
    QColor,
    QPen,
    QPixmap,
    QIcon,
    QPolygon,
    QFont,
    QLinearGradient,
    QFontDatabase,
    QPalette,
)
from PyQt5.QtWidgets import (
    QApplication,
    QVBoxLayout,
    QWidget,
    QDialog,
    QMenu,
    QAbstractButton,
    QPushButton,
    QHBoxLayout,
)

FACE = "#d4d0c8"


def gradient(x, y, x1, y1, colors):
    g = QLinearGradient(x, y, x1, y1)
    for pos, color in colors:
        g.setColorAt(pos, QColor(color))
    return g


def icon(percent=None):
    pm = QPixmap(32, 32)
    pm.fill(Qt.transparent)
    p = QPainter(pm)

    def block(x, y, w, h, c):
        p.fillRect(x, y, w, h, QColor(c))

    if percent is None:
        block(5, 28, 22, 3, "#222938")
        block(7, 27, 18, 3, "#b6becd")
        block(10, 23, 12, 5, "#575f6e")
        block(1, 2, 30, 24, "#192136")
        block(2, 3, 28, 22, "#8f9cb4")
        block(2, 3, 27, 21, "#d7e3f2")
        block(3, 4, 25, 19, "#525a67")
        block(4, 5, 23, 17, "#020c0b")
        for i in range(5, 27, 4):
            block(i, 5, 1, 17, "#18442a")
        for i in range(6, 22, 4):
            block(4, i, 23, 1, "#18442a")
        p.setPen(QPen(QColor("#00ff44"), 1.7))
        p.drawPolyline(
            QPolygon(
                [
                    QPoint(*a)
                    for a in [
                        (4, 17),
                        (8, 17),
                        (10, 12),
                        (12, 16),
                        (15, 7),
                        (18, 19),
                        (21, 13),
                        (23, 15),
                        (26, 15),
                    ]
                ]
            )
        )
        block(25, 23, 2, 1, "#34bf53")
    else:
        block(0, 0, 32, 32, "#202020")
        for i in range(10):
            block(3, 28 - i * 3, 26, 2, "#00ff00" if i < percent / 10 else "#004500")
    p.end()
    return QIcon(pm)


def init_fonts():
    for name in ("tahoma", "tahomabd", "ms_sans_serif"):
        QFontDatabase.addApplicationFont("/usr/share/wine/fonts/" + name + ".ttf")


def font(family, px, bold=False):
    result = QFont(family)
    result.setPixelSize(px)
    result.setBold(bold)
    result.setHintingPreference(QFont.PreferFullHinting)
    return result


def apply_style():
    app = QApplication.instance()
    app.setStyle("Windows")
    face = FACE
    family = "Tahoma" if "Tahoma" in QFontDatabase().families() else "Arial"
    app.setFont(font(family, 12))
    pal = app.style().standardPalette()
    for role, color in [
        (QPalette.Window, face),
        (QPalette.Base, "white"),
        (QPalette.Button, face),
        (QPalette.WindowText, "black"),
        (QPalette.Text, "black"),
        (QPalette.ButtonText, "black"),
        (QPalette.Highlight, "#0a246a"),
        (QPalette.HighlightedText, "white"),
        (QPalette.Light, "white"),
        (QPalette.Dark, "#808080"),
        (QPalette.ToolTipBase, "#ffffe1"),
        (QPalette.ToolTipText, "black"),
    ]:
        pal.setColor(role, QColor(color))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, QColor("#808080"))
    app.setPalette(pal)
    css = """
    QToolTip { background: #ffffe1; border: 1px solid #555; color: black; padding: 3px; }
    QMenuBar { padding: 0px; spacing: 0px; }
    QMenuBar::item { padding: 3px 7px; background: transparent; }
    QMenuBar::item:selected { background: palette(highlight); color: white; }
    QMenu::item { padding: 4px 25px 4px 24px; }
    QMenu::item:selected {background: palette(highlight); color: white;}
    QMenu::item:disabled {color:#888;}
    QTabBar::tab { min-height: 20px; }
    QTableView { background: white; color: black; outline: none; }
    QTableView::item { padding: 0 3px; }
    QTableView::item:selected { background: palette(highlight); color: white; }
    QTableView::item:selected:!active {background:#d8d8d8; color:black;}
    QPushButton { min-width: 62px; min-height: 19px; padding: 0 6px; }
    QLineEdit, QComboBox { min-height: 19px; }
    """
    app.setStyleSheet(css)


def bevel(p, r, hi, lo):
    p.setPen(QColor(hi))
    p.drawLine(r.bottomLeft(), r.topLeft())
    p.drawLine(r.topLeft(), r.topRight())
    p.setPen(QColor(lo))
    p.drawLine(r.topRight(), r.bottomRight())
    p.drawLine(r.bottomLeft(), r.bottomRight())


class CaptionButton(QAbstractButton):
    def __init__(self, parent, kind, fn):
        super().__init__(parent)
        self.kind = kind
        self.clicked.connect(fn)
        self.setFocusPolicy(Qt.NoFocus)
        self.setToolTip(kind.capitalize())
        self.setAccessibleName(kind)
        self.setAttribute(Qt.WA_Hover)

    def paintEvent(self, e):
        p = QPainter(self)
        r = self.rect()
        p.fillRect(r, QColor(FACE))
        bevel(p, r, "#fff" if not self.isDown() else "#222", "#222" if not self.isDown() else "#fff")
        bevel(p, r.adjusted(1, 1, -1, -1), "#ddd", "#808080")
        p.translate(r.width() // 2, r.height() // 2)
        if self.isDown():
            p.translate(1, 1)
        p.setPen(QPen(Qt.black, 2))
        if self.kind == "close":
            p.drawLine(-3, -3, 3, 3)
            p.drawLine(-3, 3, 3, -3)
        elif self.kind == "minimize":
            p.fillRect(-5, 2, 6, 2, Qt.black)
        else:
            p.setPen(Qt.black)
            if self.window().isMaximized():
                p.drawRect(-2, -5, 6, 6)
                p.fillRect(-5, -2, 7, 7, QColor(FACE))
                p.drawRect(-5, -2, 6, 6)
                p.drawLine(-5, -1, 1, -1)
            else:
                p.drawRect(-5, -4, 9, 8)
                p.drawLine(-5, -3, 4, -3)


class Caption(QWidget):
    def __init__(self, parent, dialog):
        super().__init__(parent)
        self.dialog = dialog
        self.buttons = [CaptionButton(self, "close", parent.close)]
        if not dialog:
            self.buttons.extend(
                [
                    CaptionButton(self, "maximize", self.maximize),
                    CaptionButton(self, "minimize", parent.showMinimized),
                ]
            )
        self.drag = None

    def maximize(self):
        win = self.window()
        if not self.dialog:
            win.showNormal() if win.isMaximized() else win.showMaximized()

    def resizeEvent(self, e):
        self.place()

    def place(self):
        x = self.width() - 2
        for i, b in enumerate(self.buttons):
            x -= 16
            b.setGeometry(x, 3, 16, 14)
            if i == 0:
                x -= 2

    def paintEvent(self, e):
        p = QPainter(self)
        r = self.rect()
        active = self.window().isActiveWindow()
        colors = ["#0a246a", "#a6caf0"] if active else ["#808080", "#c0c0c0"]
        p.fillRect(r, gradient(0, 0, r.width(), 0, [(0, colors[0]), (1, colors[1])]))
        p.setFont(font(QApplication.font().family(), 12, True))
        x = 3
        p.drawPixmap(x, (self.height() - 16) // 2, self.window().windowIcon().pixmap(16, 16))
        box = r.adjusted(x + 20, 0, -(self.width() - self.buttons[-1].x() + 4), 0)
        title = p.fontMetrics().elidedText(self.window().windowTitle(), Qt.ElideRight, box.width())
        p.setPen(Qt.white if active else QColor("#e3e3e3"))
        p.drawText(box, Qt.AlignVCenter, title)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            if e.x() < 20:
                self.window().close()
            else:
                self.maximize()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            if not self.window().windowHandle().startSystemMove():
                self.drag = e.globalPos() - self.window().pos()
        if e.button() == Qt.RightButton:
            self.system_menu(e.globalPos())

    def system_menu(self, pos):
        menu = QMenu(self)
        w = self.window()
        menu.addAction("&Restore", w.showNormal).setEnabled(w.isMaximized())
        if not self.dialog:
            menu.addAction("Mi&nimize", w.showMinimized)
            menu.addAction("Ma&ximize", w.showMaximized).setEnabled(not w.isMaximized())
        menu.addSeparator()
        menu.addAction("&Close\tAlt+F4", w.close)
        menu.exec_(pos)
        menu.deleteLater()

    def mouseReleaseEvent(self, e):
        self.drag = None

    def mouseMoveEvent(self, e):
        if self.drag is not None and not self.window().isMaximized():
            self.window().move(e.globalPos() - self.drag)


class Chrome:
    def setup_frame(self, title, dialog=False):
        self.dialog = dialog
        self.setWindowTitle(title)
        self.setWindowFlag(Qt.FramelessWindowHint)
        self.setMouseTracking(True)
        self.outer = QVBoxLayout(self)
        self.outer.setSpacing(0)
        self.caption = Caption(self, dialog)
        self.outer.addWidget(self.caption)
        self.body = QWidget()
        self.body.setAutoFillBackground(True)
        self.outer.addWidget(self.body, 1)
        self.compact = False
        self.restyle()

    def restyle(self):
        self.outer.setContentsMargins(4, 4, 4, 4)
        self.caption.setFixedHeight(20)
        self.caption.place()
        self.caption.update()
        self.update()

    def changeEvent(self, e):
        super().changeEvent(e)
        if hasattr(self, "caption"):
            self.caption.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(FACE))
        bevel(p, self.rect(), FACE, "#404040")
        bevel(p, self.rect().adjusted(1, 1, -1, -1), "#fff", "#808080")

    def edge(self, pos):
        if self.isMaximized():
            return Qt.Edges()
        d = self.outer.contentsMargins().left()
        return Qt.Edges(
            (Qt.LeftEdge if pos.x() < d else Qt.RightEdge if pos.x() >= self.width() - d else 0)
            | (Qt.TopEdge if pos.y() < d else Qt.BottomEdge if pos.y() >= self.height() - d else 0)
        )

    def mouseMoveEvent(self, e):
        edge = self.edge(e.pos())
        if edge & (Qt.LeftEdge | Qt.RightEdge):
            if edge & (Qt.TopEdge | Qt.BottomEdge):
                self.setCursor(
                    Qt.SizeFDiagCursor
                    if edge in (Qt.LeftEdge | Qt.TopEdge, Qt.RightEdge | Qt.BottomEdge)
                    else Qt.SizeBDiagCursor
                )
            else:
                self.setCursor(Qt.SizeHorCursor)
        else:
            self.setCursor(Qt.SizeVerCursor if edge else Qt.ArrowCursor)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.edge(e.pos()):
            self.windowHandle().startSystemResize(self.edge(e.pos()))


class Dialog(Chrome, QDialog):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.setup_frame(title, True)
        self.content = QVBoxLayout(self.body)
        self.content.setContentsMargins(12, 12, 12, 12)
        self.content.setSpacing(9)

    def buttons(self, ok="OK", cancel="Cancel", safe=False):
        row = QHBoxLayout()
        row.addStretch()
        self.content.addLayout(row)
        yes = QPushButton(ok)
        yes.clicked.connect(self.accept)
        row.addWidget(yes)
        if cancel:
            no = QPushButton(cancel)
            no.clicked.connect(self.reject)
            row.addWidget(no)
            if safe:
                yes.setAutoDefault(False)
                no.setAutoDefault(False)
                no.setDefault(True)
                no.setFocus()
        if not safe:
            yes.setDefault(True)
        return yes
