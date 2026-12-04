"""Gradient pixel-art ReScene wordmark for the TUI welcome screen."""

from __future__ import annotations

from rich.style import Style
from rich.text import Text

_GLYPHS: dict[str, tuple[str, ...]] = {
    "R": ("####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#", "....."),
    "e": (".....", ".....", ".###.", "#...#", "#####", "#....", ".####", "....."),
    "S": (".####", "#....", "#....", ".###.", "....#", "....#", "####.", "....."),
    "c": (".....", ".....", ".####", "#....", "#....", "#....", ".####", "....."),
    "n": (".....", ".....", "####.", "#...#", "#...#", "#...#", "#...#", "....."),
}
_WORD = "ReScene"
_GRADIENT = ((0x5B, 0x7C, 0xFA), (0x93, 0xB4, 0xFF), (0x5E, 0xEA, 0xD4))
_GLYPH_WIDTH = 5
LOGO_WIDTH = len(_WORD) * (_GLYPH_WIDTH + 1) - 1


def _bitmap() -> list[list[bool]]:
    rows: list[list[bool]] = []
    for y in range(len(next(iter(_GLYPHS.values())))):
        row: list[bool] = []
        for index, letter in enumerate(_WORD):
            if index:
                row.append(False)
            row.extend(char == "#" for char in _GLYPHS[letter][y])
        rows.append(row)
    return rows


def _color(position: float) -> str:
    scaled = min(1.0, max(0.0, position)) * (len(_GRADIENT) - 1)
    index = min(int(scaled), len(_GRADIENT) - 2)
    fraction = scaled - index
    start, end = _GRADIENT[index], _GRADIENT[index + 1]
    r, g, b = (round(a + (c - a) * fraction) for a, c in zip(start, end, strict=True))
    return f"#{r:02X}{g:02X}{b:02X}"


def logo_lines() -> list[Text]:
    """Return the wordmark as styled lines of equal cell width.

    Two pixel rows share one terminal row through half blocks, which keeps pixels square.
    """
    bitmap = _bitmap()
    rows = len(bitmap) // 2
    lines: list[Text] = []
    for row in range(rows):
        line = Text(no_wrap=True)
        for x in range(LOGO_WIDTH):
            top, bottom = bitmap[2 * row][x], bitmap[2 * row + 1][x]
            char = "█" if top and bottom else "▀" if top else "▄" if bottom else " "
            position = (x / (LOGO_WIDTH - 1)) * 0.85 + (row / (rows - 1)) * 0.15
            line.append(char, Style(color=_color(position)))
        lines.append(line)
    return lines
