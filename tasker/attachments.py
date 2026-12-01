"""图片附件与两种执行器的输入格式；路径在提交时复制到会话工作区。"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import io
from pathlib import Path
import shlex
from urllib.parse import unquote, urlparse

from PIL import Image

MAX_IMAGES = 5
MAX_IMAGE_BYTES = 5 * 1024 * 1024
FORMATS = {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'GIF': 'image/gif', 'WEBP': 'image/webp'}


def image_path(value: str) -> Path:
    value = value.strip()
    if value.startswith('file://'):
        url = urlparse(value)
        if url.netloc not in ('', 'localhost'):
            raise ValueError('只支持本地图片')
        value = unquote(url.path)
    path = Path(value).expanduser()
    if not path.exists():
        parts = shlex.split(value)
        if len(parts) == 1:
            path = Path(parts[0]).expanduser()
    return path.resolve()


def read_image(value: str) -> tuple[Path, bytes, str]:
    path = image_path(value)
    if not path.is_file():
        raise ValueError(f'图片不存在：{path}')
    with path.open('rb') as stream:
        data = stream.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError('单张图片不能超过 5 MiB')
    try:
        with Image.open(io.BytesIO(data)) as image:
            mime = FORMATS.get(image.format)
            if not mime:
                raise ValueError('支持 PNG、JPEG、GIF、WebP 图片')
            image.verify()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError(f'无法读取图片：{path.name}') from exc
    return path, data, mime


def save_images(paths, directory: Path) -> tuple[str, ...]:
    """使用内容哈希命名，去重且不覆盖原文件。"""
    if len(paths) > MAX_IMAGES:
        raise ValueError('每条消息最多附加 5 张图片')
    saved = []
    for value in paths:
        path, data, mime = read_image(value)
        directory.mkdir(parents=True, exist_ok=True)
        suffix = {'image/jpeg': '.jpg', 'image/png': '.png', 'image/gif': '.gif', 'image/webp': '.webp'}[mime]
        target = directory / (hashlib.sha256(data).hexdigest() + suffix)
        if not target.exists():
            target.write_bytes(data)
        saved.append(str(target.resolve()))
    return tuple(saved)


@dataclass(frozen=True)
class UserInput:
    text: str
    images: tuple[str, ...] = ()

    def codex_content(self) -> list[dict]:
        return ([{'type': 'text', 'text': self.text}] if self.text else []) + [
            {'type': 'localImage', 'path': path} for path in self.images
        ]

    def claude_content(self) -> list[dict]:
        content = [{'type': 'text', 'text': self.text}] if self.text else []
        for path in self.images:
            _, data, mime = read_image(path)
            content.append({'type': 'image', 'source': {
                'type': 'base64', 'media_type': mime,
                'data': base64.b64encode(data).decode('ascii'),
            }})
        return content


def as_input(value: str | UserInput) -> UserInput:
    return value if isinstance(value, UserInput) else UserInput(value)
