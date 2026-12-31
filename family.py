"""Live parent chain and descendants of a single process identity."""

import os
from collections import defaultdict

from classic import Dialog
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
)
from tables import fmt

_COLUMNS = (
    ("name", "Image Name", 280, ""),
    ("pid", "PID", 72, "id"),
    ("cpu", "CPU", 62, "pct"),
    ("rss", "Mem Usage", 102, "kb"),
    ("gpu", "GPU", 62, "pct"),
    ("vram", "GPU Memory", 99, "size"),
    ("user", "User Name", 109, ""),
    ("status", "Status", 95, ""),
)


def _key(row):
    return row["pid"], row["start"]


def _lineage(by_pid, pid):
    """Return the direct parent chain, rejecting stale links and cycles."""
    chain = []
    seen = {pid}
    child = by_pid.get(pid)
    while child:
        parent = by_pid.get(child["ppid"])
        if not parent or parent["pid"] in seen or parent["start"] > child["start"]:
            break
        seen.add(parent["pid"])
        chain.append(parent)
        child = parent
    return chain


def _family(by_pid, root):
    """Produce parent-before-child rows without recursing into deep trees."""
    ancestors = _lineage(by_pid, root["pid"])
    children = defaultdict(list)
    for row in by_pid.values():
        children[row["ppid"]].append(row)
    branch = [root]
    seen = {r["pid"] for r in ancestors + [root]}
    for parent in branch:
        for child in children.get(parent["pid"], ()):
            if child["pid"] not in seen and child["start"] >= parent["start"]:
                seen.add(child["pid"])
                branch.append(child)
    return ancestors[::-1] + branch, len(ancestors)


class Family(Dialog):
    def __init__(self, parent, row):
        super().__init__(parent, f"Process Tree - {row['name']} (PID {row['pid']})")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setModal(False)
        self.key = _key(row)
        self.exited = False
        self._rows = {}
        self._items = {}
        self._parents = {}
        self._protected = set()

        self.notice = QLabel()
        self.notice.setTextFormat(Qt.PlainText)
        self.content.addWidget(self.notice)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([caption for _, caption, _, _ in _COLUMNS])
        self.tree.setUniformRowHeights(True)
        self.tree.setStyleSheet("QTreeWidget::item { padding: 3px; }")
        self.tree.setIndentation(15)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.itemDoubleClicked.connect(self._go)
        self.tree.itemSelectionChanged.connect(self._enable_actions)
        self.tree.itemCollapsed.connect(self._enable_actions)
        self.tree.itemExpanded.connect(self._enable_actions)
        for index, (_, _, width, _) in enumerate(_COLUMNS):
            self.tree.setColumnWidth(index, width)
        self.content.addWidget(self.tree, 1)

        buttons = QHBoxLayout()
        self.content.addLayout(buttons)

        def button(title, action):
            control = QPushButton(title)
            control.setAutoDefault(False)
            control.clicked.connect(action)
            buttons.addWidget(control)
            return control

        button("E&xpand All", self.tree.expandAll)
        button("&Collapse All", self.tree.collapseAll)
        buttons.addStretch()
        self.go = button("&Go To Process", self._go)
        self.end = button("&End Process Tree", self._end)
        button("Close", self.close)
        self.setMinimumSize(635, 250)
        self.resize(938, 445)
        self.refresh({"processes": [row]})
        self.tree.setFocus()

    def _current(self):
        selected = self.tree.selectedItems()
        if not self.exited and selected:
            parent = selected[0].parent()
            while parent is not None:
                if not parent.isExpanded():
                    return None
                parent = parent.parent()
            return self._rows.get(selected[0].key)

    def _can_end(self, row):
        return bool(
            row
            and row["pid"] not in self._protected
            and not row.get("kernel")
            and row.get("state") not in ("Z", "X", "x")
        )

    def _enable_actions(self):
        row = self._current()
        self.go.setEnabled(bool(row))
        self.end.setEnabled(self._can_end(row))

    def _go(self):
        row = self._current()
        if row:
            self.parent().go_process(row["pid"])

    def _end(self):
        row = self._current()
        if self._can_end(row):
            self.parent().do_action(row, "kill_tree")

    def _menu(self, pos):
        item = self.tree.itemAt(pos)
        if self.exited or item is None:
            return
        self.tree.setCurrentItem(item)
        self.parent().process_menu(self._rows[item.key], self.tree.viewport().mapToGlobal(pos))

    def _make_item(self, key):
        item = QTreeWidgetItem()
        item.key = key
        for index, (_, _, _, kind) in enumerate(_COLUMNS):
            if kind:
                item.setTextAlignment(index, Qt.AlignVCenter | Qt.AlignRight)
        if key == self.key:
            font = self.tree.font()
            font.setBold(True)
            item.setFont(0, font)
        return item

    def _reconcile(self, parents):
        """Reparent live nodes before dropping stale branches. Keep the user's
        expansion choices, viewport and selection even when processes move.
        """
        tree = self.tree
        selected = tree.selectedItems()
        selected_key = selected[0].key if selected else None
        initial = not self._items
        old_item = tree.itemAt(0, 0)
        anchor = old_item.key if old_item else None
        collapsed = {
            key for key, item in self._items.items() if item.childCount() and not item.isExpanded()
        }
        tree.blockSignals(True)
        try:
            # Taking a node also detaches its entire subtree. Keep references to
            # all the items until the surviving branches have been reattached.
            for key, item in self._items.items():
                if key not in parents or parents[key] != self._parents[key]:
                    parent = item.parent() or tree.invisibleRootItem()
                    parent.takeChild(parent.indexOfChild(item))
            current = {}
            for key, parent_key in parents.items():
                item = self._items.get(key)
                if item is None:
                    item = self._make_item(key)
                if key not in self._parents or self._parents[key] != parent_key:
                    parent = current[parent_key] if parent_key else tree.invisibleRootItem()
                    parent.addChild(item)
                current[key] = item
            self._items, self._parents = current, parents
            for key, item in current.items():
                if item.childCount():
                    item.setExpanded(key not in collapsed)
            if initial:
                tree.setCurrentItem(current[self.key])
            elif selected_key in current:
                if tree.currentItem() is not current[selected_key]:
                    tree.setCurrentItem(current[selected_key])
            else:
                # Never redirect an action to the next PID when a row exits.
                tree.setCurrentItem(None)
            if selected_key == self.key and len(self._rows) == 1:
                tree.scrollToItem(current[self.key])
            elif anchor in current:
                tree.scrollToItem(current[anchor], QAbstractItemView.PositionAtTop)
        finally:
            tree.blockSignals(False)

    def refresh(self, snapshot):
        if self.exited:
            return
        by_pid = snapshot.get("index") or {r["pid"]: r for r in snapshot["processes"]}
        root = by_pid.get(self.key[0])
        if root is None or _key(root) != self.key or root.get("state") in ("Z", "X", "x"):
            self.exited = True
            self.notice.setText("This process has exited. The last process tree is shown.")
            self._enable_actions()
            return

        self._protected = {1, os.getpid()}
        self._protected.update(r["pid"] for r in _lineage(by_pid, os.getpid()))
        ordered, ancestors = _family(by_pid, root)
        parents = {_key(r): _key(by_pid[r["ppid"]]) if i else None for i, r in enumerate(ordered)}
        descendants = len(ordered) - ancestors - 1
        self.notice.setText(
            f"Parent processes: {ancestors:,}      Descendants: {descendants:,}      "
            "The original process is shown in bold."
        )
        self.tree.setUpdatesEnabled(False)
        try:
            if parents != self._parents:
                self._reconcile(parents)
            for row in ordered:
                key = _key(row)
                old = self._rows.get(key, {})
                item = self._items[key]
                for index, (field, _, _, kind) in enumerate(_COLUMNS):
                    if field not in old or old[field] != row.get(field):
                        item.setText(index, fmt(row.get(field), kind))
                if old.get("exe") != row.get("exe") or old.get("name") != row["name"]:
                    item.setToolTip(0, row.get("exe") or row["name"])
            self._rows = {_key(r): r for r in ordered}
            self._enable_actions()
        finally:
            self.tree.setUpdatesEnabled(True)
