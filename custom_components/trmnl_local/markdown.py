"""The parts of Markdown that make sense on paper: headings, bold, lists, tables."""

from __future__ import annotations

from html import unescape
import re

from .widgets import Block

SIZES = {1: 28, 2: 24, 3: 20, 4: 18, 5: 17, 6: 17}

_HEADING = re.compile(r"(#{1,6})\s+(.*?)\s*#*$")
_BULLET = re.compile(r"(\s*)([-*+]|\d+[.)])\s+(.*)")
_RULE = re.compile(r"\s*([-*_])(\s*\1){2,}\s*$")
_TABLE_RULE = re.compile(r"\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
_BOLD = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", re.DOTALL)


def parse(text: str) -> list[Block]:
    text = re.sub(r"<!--.*?-->|<(style|script)\b.*?</\1>", "", text, flags=re.DOTALL)
    text = re.sub(r"<br\s*/?>", "\n", text)
    text = re.sub(r"<(/?)(b|strong)>", "**", text)
    text = re.sub(r"</?[a-zA-Z][^>]*>", "", text)
    blocks: list[Block] = []
    paragraph: list[str] = []

    def finish() -> None:
        if paragraph:
            blocks.append(Block(_spans("\n".join(paragraph))))
            paragraph.clear()

    lines = text.split("\n")
    fenced = False
    for number, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            finish()
            fenced = not fenced
        elif fenced:
            paragraph.append(line)
        elif not line.strip():
            finish()
        elif match := _HEADING.match(line):
            finish()
            size = SIZES[len(match[1])]
            blocks.append(Block([(_plain(match[2]), True)], size))
        elif _RULE.match(line):
            finish()
            blocks.append(Block([], rule=True))
        elif match := _BULLET.match(line):
            finish()
            bullet = "•" if match[2] in "-*+" else match[2]
            item, bullet = _checkbox(match[3], bullet)
            blocks.append(Block(_spans(item), bullet=bullet, indent=min(len(match[1]) // 2, 3)))
        elif "|" in line and _TABLE_RULE.match(line):
            finish()
        elif line.lstrip().startswith("|"):
            finish()
            cells = [_plain(cell.strip()) for cell in line.strip().strip("|").split("|")]
            header = number + 1 < len(lines) and bool(_TABLE_RULE.match(lines[number + 1]))
            if not blocks or not blocks[-1].table or header:
                blocks.append(Block([]))
            blocks[-1].table.append((cells, header))
        else:
            paragraph.append(line.lstrip("> ") if line.startswith(">") else line)
    finish()
    return [
        block
        for block in blocks
        if block.rule or block.table or any(text.strip() for text, _ in block.spans)
    ]


def _checkbox(item: str, bullet: str) -> tuple[str, str]:
    if item[:3] in ("[ ]", "[x]", "[X]"):
        return item[3:].strip(), "–" if item[1] == " " else "×"
    return item, bullet


def _spans(text: str) -> list[tuple[str, bool]]:
    spans: list[tuple[str, bool]] = []
    end = 0
    for match in _BOLD.finditer(text):
        spans.append((_plain(text[end : match.start()]), False))
        spans.append((_plain(match[2]), True))
        end = match.end()
    spans.append((_plain(text[end:]), False))
    return [span for span in spans if span[0]]


def _plain(text: str) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\*\*|__|~~|`", "", text)
    text = re.sub(r"(?<![\w*])\*(?=\S)(.+?)(?<=\S)\*(?![\w*])", r"\1", text)
    text = re.sub(r"(?<![\w_])_(?=\S)(.+?)(?<=\S)_(?![\w_])", r"\1", text)
    return unescape(text)
