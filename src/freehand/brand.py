"""The two editions share the same ringed-planet startup artwork as the Rust CLI."""
from __future__ import annotations

from rich.style import Style
from rich.text import Text

from freehand import meter

MARK = ["   ⢰⠋⢳",
        "   ⢸ ⡼",
        "   ⣼⠞⠁",
        "⣠⠴⠚⣇⣠⠤⠖⠒⠂",
        " ⡴⢋⡇",
        " ⢧⡼"]
# how far along the stroke each cell is: 0 the left tip, z the right one
ALONG = ["   eca",
         "   g 7",
         "   i55",
         "123wwxyzz",
         " tvv",
         " ro"]
# Keep this literal in sync with rust/core/assets/ringed-planet.txt; it must also ship in wheels.
PLANET = """⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠈⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀
⠀⠀⠀⠀⠀⠀⠀⠀⡀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠳⠃⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀
⠀⠀⠀⠀⠀⠀⣀⡴⢧⣀⠀⠀⣀⣠⠤⠤⠤⠤⣄⣀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀
⠀⠀⠀⠀⠀⠀⠀⠘⠏⢀⡴⠊⠁⠀⠀⠀⠀⠀⠀⠈⠙⠦⡀⠀⠀⠀⠀⠀⠀⠀⠀⠀
⠀⠀⠀⠀⠀⠀⠀⠀⣰⠋⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠘⢶⣶⣒⣶⠦⣤⣀⠀⠀
⠀⠀⠀⠀⠀⠀⢀⣰⠃⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠈⣟⠲⡌⠙⢦⠈⢧⠀
⠀⠀⠀⣠⢴⡾⢟⣿⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⣸⡴⢃⡠⠋⣠⠋⠀
⠐⠀⠞⣱⠋⢰⠁⢿⠀⠀⠀⠀⠀⠀⠀⠀⠀⣀⣠⠤⢖⣋⡥⢖⣫⠔⠋⠀⠀⠀
⠈⠠⡀⠹⢤⣈⣙⠚⠶⠤⠤⠤⠴⠶⣒⣒⣚⣩⠭⢵⣒⣻⠭⢖⠏⠁⢀⣀⠀⠀⠀⠀
⠠⠀⠈⠓⠒⠦⠭⠭⠭⣭⠭⠭⠭⠭⠿⠓⠒⠛⠉⠉⠀⠀⣠⠏⠀⠀⠘⠞⠀⠀⠀⠀
⠀⠀⠀⠀⠀⠀⠀⠀⠀⠈⠓⢤⣀⠀⠀⠀⠀⠀⠀⣀⡤⠞⠁⠀⣰⣆⠀⠀⠀⠀⠀⠀
⠀⠀⠀⠀⠀⠘⠿⠀⠀⠀⠀⠀⠈⠉⠙⠒⠒⠛⠉⠁⠀⠀⠀⠉⢳⡞⠉⠀⠀⠀⠀⠀""".splitlines()
WIDTH = max(map(len, PLANET))
HEIGHT = len(PLANET) + 6
_LEGACY_WIDTH = max(map(len, MARK))
NAME = "Freehand"
SLOGAN = "Give the model a freehand!"
_SCALE = "0123456789abcdefghijklmnopqrstuvwxyz"


def mark(p: dict[str, str]) -> list[Text]:
    """The f, a row of the terminal per entry, each padded to its original width."""
    stops = meter.spectrum(p)
    rows = []
    for cells, along in zip(MARK, ALONG):
        row = Text()
        for ch, at in zip(cells, along):
            row.append(ch, Style(color=meter.ramp(stops, _SCALE.index(at) / (len(_SCALE) - 1))) if ch != " " else None)
        row.append(" " * (_LEGACY_WIDTH - len(cells)))
        rows.append(row)
    return rows


def slogan(p: dict[str, str]) -> Text:
    """The slogan, slanted as the logo sets it and in grey: the mark beside it is the one place the spectrum is."""
    return Text(SLOGAN, style=Style(color=p["dim"], italic=True))


def banner(p: dict[str, str], version: str, lines: list[Text], drawn: bool = True) -> list[Text]:
    """The exact artwork comes before the label; compact terminals keep the words only."""
    head = Text(NAME, style="bold")
    head.append(f"  v{version}", style="dim")
    info = [Text(), head, slogan(p), Text(), *lines]
    art = [Text(row, style=p["accent"]) for row in PLANET] if drawn else []
    return art + [Text("  ") + row for row in (info if drawn else info[1:])]
