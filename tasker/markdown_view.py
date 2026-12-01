"""把 Markdown 渲染为终端文本，输出仍由 LiveTui 统一调度。"""
from __future__ import annotations

import io
import os
import shutil

from rich.console import Console
from rich.markdown import Markdown


def render_markdown(text: str, *, width: int | None = None, color: bool = True) -> str:
    stream = io.StringIO()
    renderer = Console(file=stream, width=width or shutil.get_terminal_size().columns,
                       force_terminal=color, no_color=not color or 'NO_COLOR' in os.environ,
                       color_system='standard' if color else None)
    renderer.print(Markdown(text, code_theme='ansi_dark', hyperlinks=False))
    return stream.getvalue().rstrip('\n')
