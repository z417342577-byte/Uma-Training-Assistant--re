from __future__ import annotations

import os
import struct
import time
import uuid
import zlib
from pathlib import Path

import numpy as np


def save_bgra_bmp(path: str | Path, captured) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    width, height = captured.width, captured.height
    row_bytes = width * 4
    if len(captured.data) < row_bytes * height:
        raise ValueError("截图像素数据长度不足")
    file_size = 54 + row_bytes * height
    header = struct.pack("<2sIHHI", b"BM", file_size, 0, 0, 54)
    dib = struct.pack("<IiiHHIIiiII", 40, width, height, 1, 32, 0, row_bytes * height, 0, 0, 0, 0)
    with target.open("wb") as handle:
        handle.write(header)
        handle.write(dib)
        for y in range(height - 1, -1, -1):
            handle.write(captured.data[y * captured.stride : y * captured.stride + row_bytes])
    return target


def save_bgra_png(
    path: str | Path,
    captured,
    *,
    compress_level: int = 6,
) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    width, height = captured.width, captured.height
    if width <= 0 or height <= 0:
        raise ValueError("截图尺寸无效")
    row_bytes = width * 4
    if len(captured.data) < row_bytes * height:
        raise ValueError("截图像素数据长度不足")
    source = np.frombuffer(captured.data, dtype=np.uint8, count=height * captured.stride)
    bgra = source.reshape(height, captured.stride)[:, :row_bytes].reshape(height, width, 4)
    raw = np.empty((height, 1 + width * 3), dtype=np.uint8)
    raw[:, 0] = 0
    raw[:, 1:] = bgra[:, :, [2, 1, 0]].reshape(height, width * 3)

    _write_rgb_png(target, width, height, raw, compress_level=compress_level)
    return target


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)


def _write_rgb_png(
    path: Path,
    width: int,
    height: int,
    raw_scanlines: bytes | bytearray | np.ndarray,
    *,
    compress_level: int = 6,
) -> None:
    signature = b"\x89PNG\r\n\x1a\n"
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    payload = raw_scanlines.tobytes() if hasattr(raw_scanlines, "tobytes") else bytes(raw_scanlines)
    compressed = zlib.compress(payload, compress_level)
    _atomic_write_bytes(
        path,
        signature
        + _png_chunk(b"IHDR", header)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b""),
    )


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    """Replace a screenshot without truncating a file still held by WinRT OCR."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes(payload)
        for attempt in range(6):
            try:
                os.replace(temporary, path)
                return
            except OSError:
                if attempt >= 5:
                    raise
                time.sleep(min(0.25, 0.02 * (attempt + 1)))
    finally:
        temporary.unlink(missing_ok=True)


def crop_rgb_png(source: str | Path, target: str | Path, box: tuple[float, float, float, float]) -> Path:
    """Crop a PNG created by save_bgra_png using normalized x/y/width/height coordinates."""
    source_path = Path(source)
    target_path = Path(target)
    data = source_path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("不是 PNG 文件")
    offset = 8
    width = height = 0
    compressed_parts: list[bytes] = []
    while offset + 8 <= len(data):
        length = struct.unpack(">I", data[offset : offset + 4])[0]
        kind = data[offset + 4 : offset + 8]
        payload = data[offset + 8 : offset + 8 + length]
        offset += 12 + length
        if kind == b"IHDR":
            width, height, bit_depth, color_type, _compression, _filter, interlace = struct.unpack(">IIBBBBB", payload)
            if bit_depth != 8 or color_type != 2 or interlace != 0:
                raise ValueError("裁剪器只支持本应用生成的非交错 RGB PNG")
        elif kind == b"IDAT":
            compressed_parts.append(payload)
        elif kind == b"IEND":
            break
    raw = zlib.decompress(b"".join(compressed_parts))
    row_bytes = width * 3
    stride = row_bytes + 1
    if len(raw) != stride * height:
        raise ValueError("PNG 像素数据长度不一致")
    x_ratio, y_ratio, width_ratio, height_ratio = box
    left = max(0, min(width - 1, round(width * x_ratio)))
    top = max(0, min(height - 1, round(height * y_ratio)))
    crop_width = max(1, min(width - left, round(width * width_ratio)))
    crop_height = max(1, min(height - top, round(height * height_ratio)))
    output = bytearray()
    for y in range(top, top + crop_height):
        row_start = y * stride
        if raw[row_start] != 0:
            raise ValueError("裁剪器只支持本应用写入的 filter=0 PNG")
        start = row_start + 1 + left * 3
        output.append(0)
        output.extend(raw[start : start + crop_width * 3])
    target_path.parent.mkdir(parents=True, exist_ok=True)
    _write_rgb_png(target_path, crop_width, crop_height, output)
    return target_path
