from __future__ import annotations

import hashlib

from app.services.test_design.schemas import BlockRange, RequirementBlock
from app.services.test_design.validators import validate_block_ranges


def normalize_requirement(content: str) -> str:
    """Normalize transport noise without rewriting any product fact."""
    normalized = content.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    lines = [line.rstrip() for line in normalized.split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        raise ValueError("需求内容为空。")
    return "\n".join(lines)


def content_digest(content: str) -> str:
    return "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()


def materialize_blocks(
    *,
    document_version_id: str,
    content: str,
    ranges: list[BlockRange],
) -> list[RequirementBlock]:
    lines = content.splitlines()
    report = validate_block_ranges(ranges, len(lines))
    if not report.valid:
        raise ValueError("BLOCK 校验失败：" + "；".join(report.errors))
    blocks: list[RequirementBlock] = []
    for index, value in enumerate(sorted(ranges, key=lambda item: (item.start_line, item.end_line)), start=1):
        text = "\n".join(lines[value.start_line - 1 : value.end_line])
        blocks.append(
            RequirementBlock(
                block_id=f"B-{index:03d}",
                document_version_id=document_version_id,
                type=value.type,
                title=value.title,
                start_line=value.start_line,
                end_line=value.end_line,
                text=text,
                text_digest=content_digest(text),
                fact_ids=value.fact_ids,
            )
        )
    return blocks


def numbered_content(content: str) -> str:
    return "\n".join(f"{index:04d}: {line}" for index, line in enumerate(content.splitlines(), start=1))
