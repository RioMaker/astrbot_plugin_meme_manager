"""Read QQ image components and build small, numbered contact sheets."""

import base64
import binascii
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

THUMB = 160


class MemeError(Exception):
    """A short message suitable for display in the current conversation."""


def read_image(source: str, temp_dir: Path, limit: int) -> bytes:
    """Read only image components localized by AstrBot, or embedded image bytes."""
    if source.startswith("base64://"):
        encoded = source[len("base64://") :]
        if len(encoded) > 4 * ((limit + 2) // 3):
            raise MemeError("图片超过单张大小上限。")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise MemeError("图片数据无效，请重新发送原图。") from exc
    else:
        # AstrBot preprocesses both inline images and Reply.chain into data/temp.
        # Reject non-local and unrelated paths before opening any file.
        path = Path(source)
        if not path.is_absolute() or source.startswith(("//", "\\")):
            raise MemeError("未收到可用的图片缓存，请重新发送原图再收藏。")
        try:
            root = temp_dir.resolve()
            path.relative_to(root)
            path = path.resolve(strict=True)
            path.relative_to(root)
            if not path.is_file():
                raise MemeError("图片缓存不可用，请重新发送原图。")
            with path.open("rb") as stream:
                data = stream.read(limit + 1)
        except (OSError, ValueError, RuntimeError) as exc:
            raise MemeError("图片缓存不可用，请重新发送原图。") from exc
    if len(data) > limit:
        raise MemeError("图片超过单张大小上限。")
    return data


def make_preview(data: bytes) -> bytes:
    formats = ("PNG", "JPEG", "GIF", "WEBP")
    try:
        with Image.open(BytesIO(data), formats=formats) as image:
            if image.width * image.height > 16_000_000:
                raise MemeError("图片分辨率过高，请缩小到 1600 万像素以内。")
            image.verify()
        # Decode only the first frame. The original animation is stored unchanged.
        with Image.open(BytesIO(data), formats=formats) as image:
            image.thumbnail((THUMB, THUMB), Image.Resampling.LANCZOS)
            frame = ImageOps.exif_transpose(image).convert("RGBA")
            preview = Image.new("RGB", (THUMB, THUMB), "white")
            preview.paste(
                frame, ((THUMB - frame.width) // 2, (THUMB - frame.height) // 2), frame
            )
            output = BytesIO()
            preview.save(output, "JPEG", quality=86)
            return output.getvalue()
    except (
        OSError,
        ValueError,
        SyntaxError,
        Image.DecompressionBombError,
        EOFError,
        OverflowError,
    ) as exc:
        raise MemeError(
            "无法识别这张图片，请使用完整的 PNG、JPEG、GIF 或 WebP。"
        ) from exc


def contact_sheet(rows: list[tuple[int, str, bytes]]) -> bytes:
    columns = min(4, len(rows))
    lines = (len(rows) + columns - 1) // columns
    width, height, gap = THUMB + 16, THUMB + 48, 10
    canvas = Image.new(
        "RGB", ((width + gap) * columns + gap, (height + gap) * lines + gap), "#e8edf5"
    )
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=23)
    for index, (number, _, preview) in enumerate(rows):
        x = gap + index % columns * (width + gap)
        y = gap + index // columns * (height + gap)
        draw.rounded_rectangle((x, y, x + width, y + height), radius=12, fill="white")
        with Image.open(BytesIO(preview)) as thumb:
            canvas.paste(thumb, (x + 8, y + 8))
        draw.text(
            (x + width // 2, y + height - 21),
            f"#{number}",
            anchor="mm",
            fill="#2442a3",
            font=font,
        )
    result = BytesIO()
    canvas.save(result, "JPEG", quality=90)
    return result.getvalue()
