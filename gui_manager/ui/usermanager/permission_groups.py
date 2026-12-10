"""UserManager 用户权限组编辑页。"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ui.usermanager import services


CATEGORY_ORDER = ("project", "entity", "step", "other")
CATEGORY_LABELS = {
    "project": "项目",
    "entity": "实体",
    "step": "环节",
    "other": "其他",
}
_CATEGORY_STYLES = {
    "project": "permissionProject",
    "entity": "permissionEntity",
    "step": "permissionStep",
    "other": "permissionOther",
}


def _sorted_groups(groups: Iterable[str], categories: dict[str, str]) -> list[str]:
    order = {category: index for index, category in enumerate(CATEGORY_ORDER)}
    return sorted(
        set(groups),
        key=lambda group: (
            order.get(categories.get(group, "other"), len(order)),
            group.lower(),
        ),
    )


def _text_matches_search(value: str, query: str) -> bool:
    """名称的模糊、大小写不敏感匹配。"""
    normalized_query = query.strip().casefold()
    if not normalized_query:
        return True
    normalized_group = value.casefold()
    if normalized_query in normalized_group:
        return True

    # 允许输入中带空格或下划线时仍匹配同一段名称，例如
    # “hero rig”和“hero_rig”。
    compact_query = "".join(
        char for char in normalized_query if char.isalnum()
    )
    compact_group = "".join(
        char for char in normalized_group if char.isalnum()
    )
    return bool(compact_query) and compact_query in compact_group


class CollapsiblePermissionSection(QFrame):
    """带可点击标题的权限组分类分栏。"""

    def __init__(
        self,
        category: str,
        count: int,
        *,
        expanded: bool = True,
        expanded_changed: Callable[[bool], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._category = category
        self._count = count
        self._expanded_changed = expanded_changed

        self.setObjectName("permissionSection")
        self.setProperty("category", category)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 8)
        layout.setSpacing(0)

        self.header = QPushButton()
        self.header.setObjectName("permissionSectionHeader")
        self.header.setProperty("category", category)
        self.header.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header.setCheckable(True)
        self.header.toggled.connect(self._on_toggled)
        layout.addWidget(self.header)

        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(10, 0, 10, 2)
        self.body_layout.setSpacing(7)
        layout.addWidget(self.body)

        self.set_expanded(expanded)

    @property
    def is_expanded(self) -> bool:
        return self.header.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        self.header.blockSignals(True)
        self.header.setChecked(expanded)
        self.header.blockSignals(False)
        self._apply_expanded(expanded)

    def set_count(self, count: int) -> None:
        self._count = count
        self._apply_expanded(self.header.isChecked())

    def _on_toggled(self, expanded: bool) -> None:
        self._apply_expanded(expanded)
        if self._expanded_changed is not None:
            self._expanded_changed(expanded)

    def _apply_expanded(self, expanded: bool) -> None:
        arrow = "▾" if expanded else "▸"
        label = CATEGORY_LABELS[self._category]
        self.header.setText(f"{arrow}  {label}权限组  ·  {self._count}")
        self.body.setVisible(expanded)


class PermissionGroupsDialog(QDialog):
    """按权限组类型多选某个用户的完整权限列表。"""

    def __init__(
        self,
        username: str,
        all_groups: list[str],
        current_groups: list[str],
        categories: dict[str, str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._username = username
        self._groups = _sorted_groups(
            list(all_groups) + list(current_groups),
            categories,
        )
        self._categories = categories
        self._checked_groups = set(current_groups)
        self._boxes: list[QCheckBox] = []
        self._boxes_by_category: dict[str, list[QCheckBox]] = {}
        self._grid_wraps: dict[str, QWidget] = {}
        self._sections: dict[str, CollapsiblePermissionSection] = {}
        self._section_match_counts: dict[str, int] = {}
        self._last_search_query = ""

        self.setWindowTitle(f"编辑权限组 · {username}")
        self.setModal(True)
        self.resize(760, 620)
        self.setMinimumSize(560, 420)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)

        title = QLabel(f"编辑用户「{self._username}」的权限组")
        title.setObjectName("cardTitle")
        layout.addWidget(title)

        hint = QLabel(
            "勾选要保留或新增的权限组。点击「确定」只会更新本地草稿，"
            "仍需回到权限管理页点击右下角「提交修改」才会写入服务器。"
        )
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        search_row = QHBoxLayout()
        search_row.setSpacing(10)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(
            "搜索权限组名称，支持模糊匹配，不区分大小写"
        )
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._filter_groups)
        search_row.addWidget(self.search_edit, 1)

        self.search_status = QLabel("")
        self.search_status.setObjectName("muted")
        search_row.addWidget(self.search_status)
        layout.addLayout(search_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 8, 0)
        content_layout.setSpacing(12)

        for category in CATEGORY_ORDER:
            groups = [
                group for group in self._groups
                if self._categories.get(group, "other") == category
            ]
            if not groups:
                continue

            section = CollapsiblePermissionSection(category, len(groups))
            self._sections[category] = section

            grid_wrap = QWidget()
            self._grid_wraps[category] = grid_wrap
            grid = QGridLayout(grid_wrap)
            grid.setContentsMargins(0, 4, 0, 4)
            grid.setHorizontalSpacing(18)
            grid.setVerticalSpacing(7)
            category_boxes: list[QCheckBox] = []
            for index, group in enumerate(groups):
                box = QCheckBox(group)
                box.setChecked(group in self._checked_groups)
                box.toggled.connect(self._update_count)
                box.setToolTip(f"{CATEGORY_LABELS[category]}权限组")
                self._boxes.append(box)
                category_boxes.append(box)
                grid.addWidget(box, index // 3, index % 3)
            self._boxes_by_category[category] = category_boxes
            section.body_layout.addWidget(grid_wrap)
            content_layout.addWidget(section)

        if not self._groups:
            empty = QLabel("服务器暂无可选权限组")
            empty.setObjectName("emptyState")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            content_layout.addWidget(empty)

        self.search_empty_label = QLabel(
            "没有找到匹配的权限组，请尝试其他关键词。"
        )
        self.search_empty_label.setObjectName("emptyState")
        self.search_empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.search_empty_label.setVisible(False)
        content_layout.addWidget(self.search_empty_label)

        content_layout.addStretch(1)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        footer = QHBoxLayout()
        self.count_label = QLabel("")
        self.count_label.setObjectName("muted")
        footer.addWidget(self.count_label)
        footer.addStretch(1)

        buttons = QDialogButtonBox()
        ok_btn = buttons.addButton("确定", QDialogButtonBox.ButtonRole.AcceptRole)
        ok_btn.setObjectName("primary")
        cancel_btn = buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        cancel_btn.setObjectName("ghost")
        ok_btn.setAutoDefault(False)
        cancel_btn.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        layout.addLayout(footer)

        self._update_count()
        self._filter_groups("")
        self.search_edit.setEnabled(bool(self._boxes))
        self.search_edit.setFocus()

    def _update_count(self, _checked: bool | None = None) -> None:
        if hasattr(self, "count_label"):
            self.count_label.setText(f"已选择 {len(self.selected_groups())} 个权限组")

    def _filter_groups(self, text: str) -> None:
        query = text.strip()
        first_active_search = bool(query) and not bool(
            self._last_search_query
        )
        visible_total = 0

        for category, section in self._sections.items():
            boxes = self._boxes_by_category.get(category, [])
            visible_boxes = [
                box for box in boxes
                if _text_matches_search(box.text(), query)
            ]
            visible_count = len(visible_boxes)
            visible_set = set(visible_boxes)

            for box in boxes:
                box.setVisible(box in visible_set)

            grid_wrap = self._grid_wraps.get(category)
            if grid_wrap is not None:
                grid_wrap.setVisible(visible_count > 0)
            section.setVisible(visible_count > 0)
            section.set_count(visible_count)

            if visible_count and (
                first_active_search
                or self._section_match_counts.get(category, 0) == 0
            ):
                section.set_expanded(True)
            self._section_match_counts[category] = visible_count
            visible_total += visible_count

        self._last_search_query = query
        if query:
            self.search_status.setText(
                f"找到 {visible_total} / {len(self._boxes)} 个"
            )
        else:
            self.search_status.setText(f"共 {len(self._boxes)} 个权限组")
        self.search_empty_label.setVisible(
            bool(self._boxes) and visible_total == 0
        )

    def selected_groups(self) -> list[str]:
        return sorted(
            box.text() for box in self._boxes if box.isChecked()
        )


class PermissionGroupsTab(QWidget):
    """用户权限组草稿编辑页。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._orig_maps: dict[str, list[str]] = {}
        self._draft_maps: dict[str, list[str]] = {}
        self._all_groups: list[str] = []
        self._categories: dict[str, str] = {}
        self._expanded_sections: dict[tuple[str, str], bool] = {}
        self._user_expanded: dict[str, bool] = {}
        self._loading = False
        self._saving = False

        self._build_ui()
        self._render_users()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 10, 8, 4)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(10)

        heading_wrap = QVBoxLayout()
        heading_wrap.setSpacing(2)
        title = QLabel("用户权限组")
        title.setObjectName("cardTitle")
        hint = QLabel(
            "点击用户按钮编辑权限；点击权限组按钮从草稿中删除。"
            "每位用户可独立收起或展开；所有修改仅在点击「提交修改」后写入服务器。"
        )
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        heading_wrap.addWidget(title)
        heading_wrap.addWidget(hint)
        header.addLayout(heading_wrap, 1)

        self.expand_all_btn = QPushButton("全部展开")
        self.expand_all_btn.setObjectName("ghost")
        self.expand_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.expand_all_btn.clicked.connect(
            lambda _checked=False: self._set_all_sections(True)
        )
        header.addWidget(self.expand_all_btn, 0, Qt.AlignmentFlag.AlignTop)

        self.collapse_all_btn = QPushButton("全部折叠")
        self.collapse_all_btn.setObjectName("ghost")
        self.collapse_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.collapse_all_btn.clicked.connect(
            lambda _checked=False: self._set_all_sections(False)
        )
        header.addWidget(self.collapse_all_btn, 0, Qt.AlignmentFlag.AlignTop)

        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.setObjectName("ghost")
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.clicked.connect(self._on_refresh_clicked)
        header.addWidget(self.refresh_btn, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)

        search_row = QHBoxLayout()
        search_row.setSpacing(10)
        self.user_search_edit = QLineEdit()
        self.user_search_edit.setPlaceholderText(
            "搜索用户名，支持模糊匹配，不区分大小写"
        )
        self.user_search_edit.setClearButtonEnabled(True)
        self.user_search_edit.textChanged.connect(self._on_user_search_changed)
        search_row.addWidget(self.user_search_edit, 1)

        self.user_search_status = QLabel("")
        self.user_search_status.setObjectName("muted")
        search_row.addWidget(self.user_search_status)
        layout.addLayout(search_row)

        legend = QLabel(
            "权限按项目、实体、环节、其他独立分栏；点击分栏标题可折叠或展开。"
            "颜色仅用于辅助识别。"
        )
        legend.setObjectName("muted")
        layout.addWidget(legend)

        self.status_label = QLabel("")
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)

        self.rows_container = QWidget()
        self.rows_layout = QVBoxLayout(self.rows_container)
        self.rows_layout.setContentsMargins(0, 0, 8, 0)
        self.rows_layout.setSpacing(10)
        self.scroll.setWidget(self.rows_container)
        layout.addWidget(self.scroll, 1)

        footer = QHBoxLayout()
        footer.setSpacing(12)
        self.unsaved_label = QLabel("")
        self.unsaved_label.setObjectName("muted")
        footer.addWidget(self.unsaved_label)
        footer.addStretch(1)

        self.submit_btn = QPushButton("提交修改")
        self.submit_btn.setObjectName("primary")
        self.submit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.submit_btn.clicked.connect(self._submit_changes)
        footer.addWidget(self.submit_btn)
        layout.addLayout(footer)

    # ---------- 数据加载与展示 ----------

    def load_permissions(self) -> None:
        """从 /ug_maps 与 /get_group 重新读取权限快照。"""
        if self._loading or self._saving:
            return
        self._loading = True
        self.refresh_btn.setEnabled(False)
        self.status_label.setText("正在读取用户与权限组，并分析权限类型…")
        QTimer.singleShot(0, self._finish_load)

    def _finish_load(self) -> None:
        try:
            orig_maps, all_groups, categories = services.fetch_permission_snapshot()
        except Exception as exc:
            self._loading = False
            self.refresh_btn.setEnabled(True)
            self._set_status(f"读取权限数据失败：{exc}", danger=True)
            return

        self._loading = False
        self.refresh_btn.setEnabled(True)
        self._orig_maps = {
            str(user): sorted(set(groups))
            for user, groups in orig_maps.items()
        }
        self._draft_maps = {
            user: list(groups) for user, groups in self._orig_maps.items()
        }
        self._all_groups = all_groups
        self._categories = categories
        self._set_status(
            f"已读取 {len(self._draft_maps)} 位用户、{len(self._all_groups)} 个权限组"
        )
        self._render_users()
        self._refresh_change_state()

    def _set_status(self, text: str, *, danger: bool = False) -> None:
        self.status_label.setObjectName("danger" if danger else "muted")
        self.status_label.setText(text)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    def _render_users(self) -> None:
        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

        all_users = sorted(self._draft_maps, key=str.lower)
        query = self.user_search_edit.text().strip()
        visible_users = [
            username for username in all_users
            if _text_matches_search(username, query)
        ]
        self.user_search_edit.setEnabled(bool(all_users))
        self.user_search_status.setText(
            f"找到 {len(visible_users)} / {len(all_users)} 位用户"
            if query else f"共 {len(all_users)} 位用户"
        )

        if not all_users:
            empty = QLabel("暂无用户权限数据，请点击「刷新」重试")
            empty.setObjectName("emptyState")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.rows_layout.addWidget(empty)
            self.rows_layout.addStretch(1)
            return

        if not visible_users:
            empty = QLabel("没有找到匹配的用户，请尝试其他关键词。")
            empty.setObjectName("emptyState")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.rows_layout.addWidget(empty)
            self.rows_layout.addStretch(1)
            return

        for username in visible_users:
            self.rows_layout.addWidget(self._build_user_card(username))
        self.rows_layout.addStretch(1)

    def _on_user_search_changed(self, _text: str) -> None:
        self._render_users()

    def _build_user_card(self, username: str) -> QFrame:
        groups = _sorted_groups(self._draft_maps.get(username, []), self._categories)
        changed = self._user_changed(username)

        card = QFrame()
        card.setObjectName("rowCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 14)
        layout.setSpacing(9)

        top = QHBoxLayout()
        top.setSpacing(10)
        user_btn = QPushButton(username + ("  · 已修改" if changed else ""))
        user_btn.setObjectName("userButton")
        user_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        user_btn.setToolTip("点击编辑该用户的全部权限组")
        user_btn.clicked.connect(
            lambda _checked=False, user=username: self._edit_user(user)
        )
        top.addWidget(user_btn)
        top.addStretch(1)

        count = QLabel(f"共 {len(groups)} 个权限组")
        count.setObjectName("muted")
        top.addWidget(count)

        expanded = self._user_expanded.get(username, True)
        user_toggle = QPushButton()
        user_toggle.setObjectName("userCollapse")
        user_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        user_toggle.setCheckable(True)
        user_toggle.setChecked(expanded)
        user_toggle.setText("▾ 收起" if expanded else "▸ 展开")
        user_toggle.setToolTip(f"折叠或展开 {username} 的权限列表")
        top.addWidget(user_toggle)
        layout.addLayout(top)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(9)
        body.setVisible(expanded)
        user_toggle.toggled.connect(
            lambda checked, user=username, container=body, button=user_toggle:
            self._on_user_toggled(user, container, button, checked)
        )
        layout.addWidget(body)

        if not groups:
            empty = QLabel("暂无权限组，点击用户按钮可添加")
            empty.setObjectName("muted")
            body_layout.addWidget(empty)
            return card

        for category in CATEGORY_ORDER:
            category_groups = [
                group for group in groups
                if self._categories.get(group, "other") == category
            ]
            if not category_groups:
                continue

            section_key = (username, category)
            section = CollapsiblePermissionSection(
                category,
                len(category_groups),
                expanded=self._expanded_sections.get(section_key, True),
                expanded_changed=(
                    lambda expanded, user=username, cat=category:
                    self._expanded_sections.__setitem__((user, cat), expanded)
                ),
            )

            group_grid_wrap = QWidget()
            grid = QGridLayout(group_grid_wrap)
            grid.setContentsMargins(0, 3, 0, 3)
            grid.setHorizontalSpacing(8)
            grid.setVerticalSpacing(7)
            for index, group in enumerate(category_groups):
                button = QPushButton(group)
                button.setObjectName(_CATEGORY_STYLES[category])
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setToolTip(
                    f"{CATEGORY_LABELS[category]}权限组；点击从草稿中删除"
                )
                button.clicked.connect(
                    lambda _checked=False, user=username, name=group:
                    self._remove_group(user, name)
                )
                grid.addWidget(button, index // 4, index % 4)
            section.body_layout.addWidget(group_grid_wrap)
            body_layout.addWidget(section)
        return card

    def _on_user_toggled(
        self,
        username: str,
        body: QWidget,
        button: QPushButton,
        expanded: bool,
    ) -> None:
        self._user_expanded[username] = expanded
        body.setVisible(expanded)
        button.setText("▾ 收起" if expanded else "▸ 展开")

    def _set_all_sections(self, expanded: bool) -> None:
        for username, groups in self._draft_maps.items():
            self._user_expanded[username] = expanded
            for category in CATEGORY_ORDER:
                if any(
                    self._categories.get(group, "other") == category
                    for group in groups
                ):
                    self._expanded_sections[(username, category)] = expanded
        self._render_users()

    # ---------- 草稿编辑 ----------

    def _edit_user(self, username: str) -> None:
        dialog = PermissionGroupsDialog(
            username=username,
            all_groups=self._all_groups,
            current_groups=self._draft_maps.get(username, []),
            categories=self._categories,
            parent=self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        selected = dialog.selected_groups()
        if set(selected) == set(self._draft_maps.get(username, [])):
            return
        self._draft_maps[username] = selected
        self._render_users()
        self._refresh_change_state()

    def _remove_group(self, username: str, group: str) -> None:
        if group not in self._draft_maps.get(username, []):
            return
        ret = QMessageBox.question(
            self,
            "确认删除权限",
            f"是否确认删除该用户的{group}权限，"
            "删除后会导致用户无法访问ftp上这类文件！",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ret != QMessageBox.StandardButton.Yes:
            return

        self._draft_maps[username] = [
            name for name in self._draft_maps[username] if name != group
        ]
        self._render_users()
        self._refresh_change_state()

    def _user_changed(self, username: str) -> bool:
        return (
            set(self._orig_maps.get(username, []))
            != set(self._draft_maps.get(username, []))
        )

    def changed_users(self) -> list[str]:
        users = set(self._orig_maps) | set(self._draft_maps)
        return sorted(
            (user for user in users if self._user_changed(user)),
            key=str.lower,
        )

    def has_unsaved_changes(self) -> bool:
        return bool(self.changed_users())

    def _refresh_change_state(self) -> None:
        changed_users = self.changed_users()
        count = len(changed_users)
        self.submit_btn.setEnabled(count > 0 and not self._saving)
        self.unsaved_label.setObjectName("danger" if count else "muted")
        self.unsaved_label.setText(
            f"有 {count} 位用户权限未提交" if count else "当前没有未提交修改"
        )
        # 切换 objectName 后需要重新应用 QSS。
        self.unsaved_label.style().unpolish(self.unsaved_label)
        self.unsaved_label.style().polish(self.unsaved_label)

    def _on_refresh_clicked(self) -> None:
        if self.has_unsaved_changes():
            ret = QMessageBox.question(
                self,
                "放弃未提交修改",
                "刷新会丢弃当前未提交的权限修改，是否继续？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ret != QMessageBox.StandardButton.Yes:
                return
        self.load_permissions()

    # ---------- 提交 ----------

    def _submit_changes(self) -> None:
        changed_users = self.changed_users()
        if not changed_users or self._saving:
            return

        self._saving = True
        self.submit_btn.setEnabled(False)
        self.submit_btn.setText("正在提交…")
        self.refresh_btn.setEnabled(False)
        self._set_status(f"正在提交 {len(changed_users)} 位用户的权限变更…")
        QTimer.singleShot(0, self._finish_submit)

    def _finish_submit(self) -> None:
        changed_users = self.changed_users()
        failures: list[str] = []

        for username in changed_users:
            groups = list(self._draft_maps.get(username, []))
            try:
                services.overwrite_user_groups(username, groups)
            except Exception as exc:
                failures.append(f"{username}: {exc}")
                continue
            self._orig_maps[username] = groups

        self._saving = False
        self.submit_btn.setText("提交修改")
        self.refresh_btn.setEnabled(True)
        self._render_users()
        self._refresh_change_state()

        if failures:
            self._set_status(
                f"有 {len(failures)} 位用户提交失败，未失败的修改已写入服务器",
                danger=True,
            )
            QMessageBox.warning(
                self,
                "部分权限提交失败",
                "以下用户权限提交失败：\n" + "\n".join(failures),
            )
            return

        self._set_status(
            f"已成功提交 {len(changed_users)} 位用户的权限变更"
        )
        QMessageBox.information(
            self,
            "提交成功",
            f"已提交 {len(changed_users)} 位用户的权限变更。",
        )
