"""Small modal dialogs. Only explicit choices dispatch actions."""

import os
import shlex
from PyQt5.QtCore import Qt, QProcess, QUrl, QSignalBlocker
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import (
    QApplication,
    QLabel,
    QHBoxLayout,
    QCheckBox,
    QGridLayout,
    QLineEdit,
    QPushButton,
    QFileDialog,
    QPlainTextEdit,
    QStyle,
    QWidget,
    QScrollArea,
)
from classic import Dialog


def message(parent, title, body, question=None, details=None, warning=False):
    dlg = Dialog(parent, title)
    box = QHBoxLayout()
    box.setSpacing(13)
    sym = QLabel()
    kind = QStyle.SP_MessageBoxWarning if question or warning else QStyle.SP_MessageBoxInformation
    sym.setPixmap(QApplication.style().standardIcon(kind).pixmap(32, 32))
    box.addWidget(sym, 0, Qt.AlignTop)
    text = QLabel()
    text.setTextFormat(Qt.PlainText)
    text.setText(body)
    text.setTextInteractionFlags(Qt.TextSelectableByMouse)
    text.setWordWrap(True)
    text.setMinimumWidth(320)
    box.addWidget(text, 1)
    dlg.content.addLayout(box)
    if details:
        info = QPlainTextEdit()
        info.setReadOnly(True)
        info.setPlainText(details)
        info.setFixedHeight(140)
        dlg.content.addWidget(info)
    dlg.buttons(question or "OK", "Cancel" if question else None, safe=bool(question))
    dlg.resize(465, 90)
    result = dlg.exec_()
    dlg.deleteLater()
    return bool(result)


class Affinity(Dialog):
    def __init__(self, parent, row, allowed, online):
        super().__init__(parent, "Processor Affinity")
        self.content.addWidget(
            QLabel("Which processors are allowed to run “" + row["name"] + "”?", textFormat=Qt.PlainText)
        )
        self.all = QCheckBox("<All Processors>")
        self.content.addWidget(self.all)
        area = QScrollArea()
        pane = QWidget()
        grid = QGridLayout(pane)
        self.choices = {}
        for i, num in enumerate(online):
            c = QCheckBox(f"CPU {num}")
            c.setChecked(num in allowed)
            self.choices[num] = c
            c.toggled.connect(self.changed)
            grid.addWidget(c, i // 6, i % 6)
        area.setWidget(pane)
        area.setWidgetResizable(True)
        self.content.addWidget(area)
        self.all.clicked.connect(self.toggle_all)
        self.ok = self.buttons()
        self.changed()
        self.resize(550, min(512, 165 + 32 * ((len(online) + 5) // 6)))

    def toggle_all(self, yes):
        for c in self.choices.values():
            with QSignalBlocker(c):
                c.setChecked(yes)
        self.changed()

    def changed(self):
        self.all.setChecked(all(c.isChecked() for c in self.choices.values()))
        self.ok.setEnabled(any(c.isChecked() for c in self.choices.values()))

    def cpus(self):
        return [n for n, c in self.choices.items() if c.isChecked()]


class Run(Dialog):
    def __init__(self, parent):
        super().__init__(parent, "Create New Task")
        head = QHBoxLayout()
        graphic = QLabel()
        graphic.setPixmap(parent.windowIcon().pixmap(32, 32))
        head.addWidget(graphic)
        label = QLabel("Type the name of a program, folder, document, or Internet resource to open.")
        label.setWordWrap(True)
        head.addWidget(label, 1)
        self.content.addLayout(head)
        body = QHBoxLayout()
        label = QLabel("&Open:")
        body.addWidget(label)
        self.command = QLineEdit()
        label.setBuddy(self.command)
        body.addWidget(self.command)
        self.content.addLayout(body)
        buttons = QHBoxLayout()
        buttons.addStretch()
        for title, fn in [("OK", self.accept), ("Cancel", self.reject), ("&Browse...", self.browse)]:
            btn = QPushButton(title)
            if title == "OK":
                btn.setDefault(True)
            btn.clicked.connect(fn)
            buttons.addWidget(btn)
        self.content.addLayout(buttons)
        self.command.setFocus()
        self.resize(428, 150)

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "Browse", os.path.expanduser("~"))
        if path:
            self.command.setText(shlex.quote(path))

    def accept(self):
        command = self.command.text().strip()
        if not command:
            return
        try:
            home = os.path.expanduser("~")
            args = shlex.split(command)
            path = os.path.expanduser(command)
            if os.path.exists(path):
                args = [path]
            first = os.path.expanduser(args[0])
            local = os.path.join(home, first)
            if (
                len(args) == 1
                and os.path.exists(local)
                and (os.path.isdir(local) or not os.access(local, os.X_OK))
            ):
                ok = QDesktopServices.openUrl(QUrl.fromLocalFile(local))
            elif len(args) == 1 and first.lower().startswith(
                ("https://", "http://", "mailto:", "file://")
            ):
                ok = QDesktopServices.openUrl(QUrl(first))
            else:
                ok, _ = QProcess.startDetached(first, args[1:], home)
            if not ok:
                raise RuntimeError(
                    "Could not open the specified program or file. Check the name and try again."
                )
        except (ValueError, RuntimeError, IndexError) as exc:
            message(self, "Create New Task", str(exc), warning=True)
            return
        super().accept()
