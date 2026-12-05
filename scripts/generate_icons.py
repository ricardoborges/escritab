"""Generate clean RGBA PNG and multi-size Windows ICO icons for EscriTab (pure Python stdlib)."""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + tag
        + data
        + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    )


def render_icon_rgba(size: int) -> bytes:
    """Render a dark rounded-square icon with 6 tablature staff lines and a glowing emerald wave/pick."""
    buf = bytearray(size * size * 4)
    s = float(size)
    radius = s * 0.22
    pad = s * 0.06

    for y in range(size):
        fy = y + 0.5
        for x in range(size):
            fx = x + 0.5
            idx = (y * size + x) * 4

            # Signed distance to rounded rectangle
            qx = abs(fx - s * 0.5) - (s * 0.5 - pad - radius)
            qy = abs(fy - s * 0.5) - (s * 0.5 - pad - radius)
            dist = math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - radius
            if dist > 0.75:
                continue
            alpha = 1.0 if dist < -0.75 else max(0.0, min(1.0, 0.5 - dist / 1.5))

            # Subtle dark studio gradient (#0f172a -> #1e1b4b)
            t = (fx * 0.35 + fy * 0.65) / s
            r = int(15 + 16 * t)
            g = int(23 + 8 * (1.0 - t))
            b = int(42 + 42 * t)

            # Border highlight
            if -2.2 < dist <= 0.5 and size >= 64:
                edge = max(0.0, 1.0 - abs(dist + 0.8) / 1.4) * 0.35
                r = int(r * (1 - edge) + 99 * edge)
                g = int(g * (1 - edge) + 102 * edge)
                b = int(b * (1 - edge) + 241 * edge)

            # 6 horizontal guitar tab lines across the middle
            if s * 0.18 <= fx <= s * 0.82:
                for i in range(6):
                    ly = s * (0.27 + i * 0.092)
                    d_line = abs(fy - ly)
                    thickness = max(0.75, s * 0.009)
                    if d_line < thickness + 0.7:
                        la = max(0.0, min(1.0, (thickness + 0.7 - d_line))) * 0.32
                        r = int(r * (1 - la) + 148 * la)
                        g = int(g * (1 - la) + 163 * la)
                        b = int(b * (1 - la) + 184 * la)

            # Stylized audio waveform bars (emerald #10b981 -> cyan #38bdf8)
            bars = [
                (0.27, 0.13),
                (0.385, 0.24),
                (0.50, 0.31),
                (0.615, 0.21),
                (0.73, 0.14),
            ]
            bar_half_w = max(1.1, s * 0.036)
            for bx_norm, bh_norm in bars:
                bx = s * bx_norm
                bh = s * bh_norm
                dx = max(abs(fx - bx) - bar_half_w * 0.35, 0.0)
                dy = max(abs(fy - s * 0.5) - bh, 0.0)
                bd = math.hypot(dx, dy) - bar_half_w * 0.65
                if bd < 0.8:
                    ba = 1.0 if bd < -0.6 else max(0.0, min(1.0, 0.5 - bd / 1.4))
                    mix = (bx_norm - 0.27) / 0.46
                    cr = int(16 * (1 - mix) + 56 * mix)
                    cg = int(185 * (1 - mix) + 189 * mix)
                    cb = int(129 * (1 - mix) + 248 * mix)
                    r = int(r * (1 - ba) + cr * ba)
                    g = int(g * (1 - ba) + cg * ba)
                    b = int(b * (1 - ba) + cb * ba)

            buf[idx] = max(0, min(255, r))
            buf[idx + 1] = max(0, min(255, g))
            buf[idx + 2] = max(0, min(255, b))
            buf[idx + 3] = int(alpha * 255)

    return bytes(buf)


def encode_png(size: int, rgba: bytes) -> bytes:
    stride = size * 4
    raw = bytearray()
    for y in range(size):
        raw.append(0)  # filter type 0 (None)
        raw.extend(rgba[y * stride : (y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + _png_chunk(b"IEND", b"")
    )


def encode_ico(png_by_size: list[tuple[int, bytes]]) -> bytes:
    count = len(png_by_size)
    header = struct.pack("<HHH", 0, 1, count)
    offset = 6 + 16 * count
    entries = bytearray()
    payload = bytearray()
    for size, png in png_by_size:
        dim = 0 if size >= 256 else size
        entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset))
        payload.extend(png)
        offset += len(png)
    return bytes(header + entries + payload)


def main() -> None:
    icons_dir = Path(__file__).resolve().parents[1] / "src-tauri" / "icons"
    icons_dir.mkdir(parents=True, exist_ok=True)
    png_32 = encode_png(32, render_icon_rgba(32))
    png_64 = encode_png(64, render_icon_rgba(64))
    png_128 = encode_png(128, render_icon_rgba(128))
    png_256 = encode_png(256, render_icon_rgba(256))

    (icons_dir / "32x32.png").write_bytes(png_32)
    (icons_dir / "128x128.png").write_bytes(png_128)
    (icons_dir / "128x128@2x.png").write_bytes(png_256)
    (icons_dir / "icon.png").write_bytes(png_256)
    (icons_dir / "icon.ico").write_bytes(encode_ico([(32, png_32), (64, png_64), (128, png_128), (256, png_256)]))
    print(f"Generated icons in {icons_dir}")


if __name__ == "__main__":
    main()
