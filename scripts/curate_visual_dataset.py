from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageOps, ImageStat, UnidentifiedImageError


SUPPORTED_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}


@dataclass
class Candidate:
    source: Path
    run_id: str
    recording_id: str
    recording_name: str
    case_id: str
    checkpoint_id: str
    platform: str
    device_id: str
    build_id: str
    map_name: str
    run_status: str
    captured_at: str
    sha256: str
    perceptual_hash: int
    width: int
    height: int
    mean_luminance: float

    @property
    def group_key(self) -> str:
        return f"{self.case_id}|{self.platform}|{self.checkpoint_id}"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Curate a small, diverse visual-labeling batch from replay evidence.")
    parser.add_argument("--workspace", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--max-per-case", type=int, default=5)
    parser.add_argument("--minimum-width", type=int, default=320)
    parser.add_argument("--minimum-height", type=int, default=180)
    return parser.parse_args()


def load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def average_hash(image: Image.Image, size: int = 16) -> int:
    reduced = image.convert("L").resize((size, size), Image.Resampling.LANCZOS)
    values = list(reduced.getdata())
    mean = sum(values) / len(values)
    result = 0
    for value in values:
        result = (result << 1) | int(value >= mean)
    return result


def image_metadata(path: Path) -> tuple[int, int, int, float]:
    with Image.open(path) as opened:
        opened.verify()
    with Image.open(path) as opened:
        image = opened.convert("RGB")
        width, height = image.size
        perceptual = average_hash(image)
        luminance = ImageStat.Stat(image.convert("L").resize((64, 64))).mean[0] / 255
    return width, height, perceptual, luminance


def candidates(workspace: Path, minimum_width: int, minimum_height: int) -> tuple[list[Candidate], list[dict[str, str]]]:
    replay_root = workspace / "data" / "replay_runs"
    found: list[Candidate] = []
    excluded: list[dict[str, str]] = []
    if not replay_root.exists():
        return found, excluded
    for run_dir in sorted(path for path in replay_root.iterdir() if path.is_dir()):
        plan = load_json(run_dir / "plan.json")
        result = load_json(run_dir / "result.json")
        recording_id = str(plan.get("recording_id") or "unknown-recording")
        case_id = f"recorded-{recording_id}"
        recording = load_json(workspace / "data" / "recordings" / f"{recording_id}.json")
        recording_name = str(recording.get("name") or recording_id)
        run_status = str(result.get("status") or "unknown")
        if run_status not in {"passed", "failed"}:
            excluded.append({"source": str(run_dir), "reason": "incomplete_or_synthetic_run"})
            continue
        paths: list[tuple[Path, str]] = []
        final = run_dir / "final.png"
        if final.is_file():
            paths.append((final, "final"))
        checkpoint_dir = run_dir / "checkpoints"
        if checkpoint_dir.exists():
            paths.extend((path, path.stem) for path in sorted(checkpoint_dir.iterdir()) if path.is_file())
        for path, checkpoint_id in paths:
            if path.suffix.lower() not in SUPPORTED_SUFFIXES:
                continue
            try:
                width, height, perceptual, luminance = image_metadata(path)
            except (OSError, ValueError, UnidentifiedImageError) as exc:
                excluded.append({"source": str(path), "reason": f"decode_failed: {exc}"})
                continue
            if width < minimum_width or height < minimum_height:
                excluded.append({"source": str(path), "reason": f"too_small: {width}x{height}"})
                continue
            found.append(Candidate(
                source=path,
                run_id=run_dir.name,
                recording_id=recording_id,
                recording_name=recording_name,
                case_id=case_id,
                checkpoint_id=checkpoint_id,
                platform=str(plan.get("platform") or "unknown"),
                device_id=str(plan.get("device_id") or "unknown"),
                build_id=str(plan.get("build_id") or plan.get("options", {}).get("build_id") or "unknown"),
                map_name=str(plan.get("map_name") or ""),
                run_status=run_status,
                captured_at=str(result.get("finished_at") or datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()),
                sha256=sha256(path),
                perceptual_hash=perceptual,
                width=width,
                height=height,
                mean_luminance=luminance,
            ))
    return found, excluded


def hamming(left: int, right: int) -> int:
    return (left ^ right).bit_count()


def select_diverse(items: list[Candidate], limit: int) -> tuple[list[Candidate], list[Candidate]]:
    unique: list[Candidate] = []
    duplicate: list[Candidate] = []
    exact_seen: set[str] = set()
    for item in sorted(items, key=lambda candidate: candidate.captured_at, reverse=True):
        if item.sha256 in exact_seen:
            duplicate.append(item)
            continue
        exact_seen.add(item.sha256)
        unique.append(item)
    if len(unique) <= limit:
        return unique, duplicate

    # Seed different platforms/statuses first, then greedily maximize visual
    # distance. This avoids selecting a burst of near-identical final frames.
    selected: list[Candidate] = []
    strata: set[tuple[str, str]] = set()
    for item in unique:
        stratum = (item.platform, item.run_status)
        if stratum not in strata:
            selected.append(item)
            strata.add(stratum)
        if len(selected) >= limit:
            break
    while len(selected) < limit:
        remaining = [item for item in unique if item not in selected]
        chosen = max(
            remaining,
            key=lambda item: min(hamming(item.perceptual_hash, existing.perceptual_hash) for existing in selected),
        )
        selected.append(chosen)
    rejected = [item for item in unique if item not in selected]
    return selected, [*duplicate, *rejected]


def write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def write_contact_sheet(output: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    columns = 4
    card_width, card_height = 300, 205
    sheet = Image.new("RGB", (columns * card_width, ((len(rows) + columns - 1) // columns) * card_height), "#20242b")
    draw = ImageDraw.Draw(sheet)
    for index, row in enumerate(rows):
        left = (index % columns) * card_width
        top = (index // columns) * card_height
        with Image.open(output / row["relative_path"]) as opened:
            thumbnail = ImageOps.contain(opened.convert("RGB"), (288, 162), Image.Resampling.LANCZOS)
        sheet.paste(thumbnail, (left + 6 + (288 - thumbnail.width) // 2, top + 6))
        caption = f"{row['sample_id']}  {row['platform']}  {row['run_status_context_only']}"
        draw.text((left + 8, top + 173), caption, fill="white")
        draw.text((left + 8, top + 188), str(row["case_id"])[-24:], fill="#b7c0cc")
    sheet.save(output / "contact-sheet.jpg", "JPEG", quality=90)


def main() -> int:
    args = parse_args()
    workspace = args.workspace.resolve()
    output = (args.output or workspace / "data" / "visual_dataset" / "labeling_batch_20260907").resolve()
    maximum = max(1, min(int(args.max_per_case), 20))
    found, excluded = candidates(workspace, args.minimum_width, args.minimum_height)
    by_case: dict[str, list[Candidate]] = defaultdict(list)
    for item in found:
        by_case[item.case_id].append(item)

    selected: list[Candidate] = []
    for case_id, items in sorted(by_case.items()):
        chosen, rejected = select_diverse(items, maximum)
        selected.extend(chosen)
        excluded.extend({"source": str(item.source), "reason": "duplicate_or_case_limit"} for item in rejected)

    output.mkdir(parents=True, exist_ok=True)
    image_root = output / "images"
    image_root.mkdir(exist_ok=True)
    label_rows: list[dict[str, Any]] = []
    manifest_items: list[dict[str, Any]] = []
    for index, item in enumerate(sorted(selected, key=lambda value: (value.case_id, value.platform, value.captured_at)), start=1):
        case_directory = image_root / item.case_id
        case_directory.mkdir(exist_ok=True)
        filename = f"{index:04d}_{item.platform}_{item.checkpoint_id}_{item.run_id[:8]}.png"
        destination = case_directory / filename
        with Image.open(item.source) as opened:
            opened.convert("RGB").save(destination, "PNG")
        relative = destination.relative_to(output).as_posix()
        sample_id = f"visual-{index:04d}"
        common = {
            "sample_id": sample_id,
            "relative_path": relative,
            "case_id": item.case_id,
            "recording_id": item.recording_id,
            "recording_name": item.recording_name,
            "run_id": item.run_id,
            "checkpoint_id": item.checkpoint_id,
            "platform": item.platform,
            "device_id": item.device_id,
            "build_id": item.build_id,
            "map_name": item.map_name,
            "run_status_context_only": item.run_status,
            "captured_at": item.captured_at,
            "width": item.width,
            "height": item.height,
            "sha256": item.sha256,
            "mean_luminance": round(item.mean_luminance, 6),
            "source_path": str(item.source),
        }
        manifest_items.append(common)
        label_rows.append({
            **common,
            "capture_validity": "",
            "label": "",
            "defect_type": "",
            "severity": "",
            "roi_x": "",
            "roi_y": "",
            "roi_width": "",
            "roi_height": "",
            "reviewer": "",
            "notes": "",
        })

    fields = list(label_rows[0]) if label_rows else ["sample_id", "relative_path", "label"]
    write_csv(output / "labels.csv", label_rows, fields)
    write_csv(output / "excluded.csv", excluded, ["source", "reason"])
    write_contact_sheet(output, label_rows)
    manifest = {
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source": "existing replay evidence",
        "selection_policy": {
            "max_per_case": maximum,
            "exact_sha256_deduplication": True,
            "perceptual_diversity": "16x16 average-hash greedy selection",
            "continuous_stability_frames_included": False,
            "run_status_is_label": False,
        },
        "candidate_count": len(found),
        "selected_count": len(selected),
        "excluded_count": len(excluded),
        "case_count": len(by_case),
        "items": manifest_items,
    }
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "README.md").write_text(
        """# 视觉样本待标注批次

优先打开 `视觉样本标注表.xlsx`，也可以直接编辑 `labels.csv`。`run_status_context_only` 只是执行状态，不能当作画面标签。

- `capture_validity`：`valid_game`、`wrong_app_or_desktop`、`loading_or_transition` 或 `uncertain`
- `label`：只对有效游戏画面填写 `normal`、`anomaly` 或 `uncertain`
- `defect_type`：如 `black_screen`、`hud_missing`、`hud_misaligned`、`unexpected_popup`、`material_error`、`other`
- `severity`：`blocker`、`major`、`minor`
- ROI：异常区域的归一化坐标，左上角为 0,0；没有明确区域可以留空
- `notes`：说明正常变化、加载态、遮挡或争议点

不要因为功能测试通过就标为 normal；请只看画面本身。桌面、浏览器、其他游戏和启动加载页先在 capture_validity 标出，不要作为 PatchCore 正常样本。拿不准时标 uncertain。
""",
        encoding="utf-8",
    )
    print(json.dumps({key: manifest[key] for key in ("candidate_count", "selected_count", "excluded_count", "case_count")}, ensure_ascii=False))
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
