"""审批菜单状态：按请求 ID 排队，展示与业务决策相互独立。"""
from __future__ import annotations

from dataclasses import dataclass
import threading


@dataclass
class Approval:
    id: str
    title: str
    review: bool = False
    selected: int = 1  # 默认拒绝，只有显式确认才提交。
    submitted: bool = False


class ApprovalMenu:
    def __init__(self):
        self._requests: dict[str, Approval] = {}
        self._lock = threading.RLock()
        self.hidden = False

    def add(self, request_id: str, title: str, *, review=False):
        with self._lock:
            self._requests.setdefault(request_id, Approval(request_id, title, review))
            self.hidden = False

    def remove(self, request_id: str):
        with self._lock:
            self._requests.pop(request_id, None)

    def current(self) -> Approval | None:
        with self._lock:
            if self.hidden:
                return None
            return next((item for item in self._requests.values() if not item.submitted), None)

    def move(self, offset: int):
        with self._lock:
            item = self.current()
            if item:
                item.selected = (item.selected + offset) % 2

    def choose(self) -> dict | None:
        with self._lock:
            item = self.current()
            if item is None:
                return None
            item.submitted = True
            return {'type': 'decision', 'id': item.id, 'allowed': item.selected == 0,
                    'review': item.review, 'feedback': ''}

    def retry(self, request_id: str):
        with self._lock:
            if request_id in self._requests:
                self._requests[request_id].submitted = False
            self.hidden = True

    def render(self) -> str:
        with self._lock:
            item = self.current()
            if item is None:
                return ''
            choices = ('通过审查', '驳回并填写反馈') if item.review else ('允许此次操作', '拒绝此次操作')
            rows = [f'需要确认 · {item.title} · {item.id}']
            rows.extend(f'{"›" if index == item.selected else " "} {index + 1}. {label}'
                        for index, label in enumerate(choices))
            rows.append('↑↓ 选择 · enter 确认 · esc 返回编辑 · ctrl+g 重新打开')
            return '\n'.join(rows)
