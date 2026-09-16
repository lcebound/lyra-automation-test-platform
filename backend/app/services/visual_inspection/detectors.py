from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, UnidentifiedImageError

from .schemas import NormalizedRegion, VisualPolicy


@dataclass(frozen=True)
class ValidatedImage:
    image: Image.Image
    width: int
    height: int
    mode: str


def load_validated_image(path: Path, expected_width: int | None, expected_height: int | None) -> ValidatedImage:
    try:
        with Image.open(path) as opened:
            opened.verify()
        with Image.open(path) as opened:
            image = opened.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError(f"screenshot_decode_failed: {exc}") from exc
    width, height = image.size
    if width < 16 or height < 16 or width > 16384 or height > 16384:
        raise ValueError(f"screenshot_dimensions_unsupported: {width}x{height}")
    if expected_width and expected_width != width:
        raise ValueError(f"screenshot_width_mismatch: expected {expected_width}, got {width}")
    if expected_height and expected_height != height:
        raise ValueError(f"screenshot_height_mismatch: expected {expected_height}, got {height}")
    return ValidatedImage(image=image, width=width, height=height, mode="RGB")


def _box(region: NormalizedRegion | None, size: tuple[int, int]) -> tuple[int, int, int, int]:
    width, height = size
    if region is None:
        return (0, 0, width, height)
    return (
        round(region.x * width),
        round(region.y * height),
        max(round((region.x + region.width) * width), round(region.x * width) + 1),
        max(round((region.y + region.height) * height), round(region.y * height) + 1),
    )


def black_screen(image: Image.Image, policy: VisualPolicy, roi: NormalizedRegion | None = None) -> dict:
    box = _box(roi, image.size)
    luminance = image.crop(box).convert("L")
    histogram = luminance.histogram()
    pixels = max(1, luminance.width * luminance.height)
    cutoff = min(255, round(policy.black_luminance_threshold * 255))
    dark_ratio = sum(histogram[: cutoff + 1]) / pixels
    mean = sum(value * count for value, count in enumerate(histogram)) / pixels / 255
    failed = dark_ratio >= policy.black_pixel_ratio
    region = None
    if failed:
        region = {"x": box[0] / image.width, "y": box[1] / image.height,
                  "width": (box[2] - box[0]) / image.width, "height": (box[3] - box[1]) / image.height}
    return {"failed": failed, "score": dark_ratio, "mean_luminance": mean,
            "dark_pixel_ratio": dark_ratio, "region": region}


def baseline_difference(
    source: Image.Image,
    baseline: Image.Image,
    policy: VisualPolicy,
    roi: NormalizedRegion | None,
    masks: list[NormalizedRegion],
) -> tuple[dict, Image.Image]:
    if source.size != baseline.size:
        raise ValueError(f"baseline_dimensions_mismatch: source={source.size}, baseline={baseline.size}")
    difference = ImageChops.difference(source, baseline).convert("L")
    active = Image.new("L", source.size, 0)
    ImageDraw.Draw(active).rectangle(_box(roi, source.size), fill=255)
    draw = ImageDraw.Draw(active)
    for mask in masks:
        draw.rectangle(_box(mask, source.size), fill=0)
    histogram = ImageChops.multiply(difference, active).histogram()
    # Active mask pixels have value 255; count them rather than sum intensity.
    active_count = max(1, sum(active.histogram()[1:]))
    mean_difference = sum(value * count for value, count in enumerate(histogram)) / active_count / 255
    cutoff = round(policy.changed_pixel_threshold * 255)
    binary = difference.point(lambda value: 255 if value >= cutoff else 0)
    binary = ImageChops.multiply(binary, active)
    changed = sum(binary.histogram()[1:])
    changed_ratio = changed / active_count
    bbox = binary.getbbox()
    region = None
    if bbox:
        region = {"x": bbox[0] / source.width, "y": bbox[1] / source.height,
                  "width": (bbox[2] - bbox[0]) / source.width,
                  "height": (bbox[3] - bbox[1]) / source.height}
    overlay = Image.new("RGBA", source.size, (0, 0, 0, 0))
    if bbox:
        ImageDraw.Draw(overlay).rectangle(bbox, outline=(255, 32, 32, 255), width=max(2, source.width // 500))
    rendered = Image.alpha_composite(source.convert("RGBA"), overlay).convert("RGB")
    return ({"score": mean_difference, "changed_pixel_ratio": changed_ratio,
             "region": region, "masked_ratio": 1 - active_count / (source.width * source.height)}, rendered)
