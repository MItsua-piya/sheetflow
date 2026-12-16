"""Draw fake handwritten answer sheets, so no real student paper is ever needed.

python scripts/make_sheets.py --count 120 --out sample-sheets
"""

import argparse
import random
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT = Path(__file__).parent / "fonts" / "kalam-latin-400-normal.woff"
INK = [(24, 38, 92), (20, 20, 30), (30, 60, 130)]

# Best to worst. These match the example questions in the dashboard.
ANSWERS = [
    [
        "A process is a program in execution. It has its own address space, files and resources. "
        "A thread is a small unit inside a process. Threads share memory of the process but have "
        "own stack and registers. Switching threads is faster than switching processes.",
        "Process is heavy and thread is light weight. Many threads can be inside one process and "
        "they share the memory.",
        "Process means program which is running. Thread is also running.",
        "A process is a file stored on the hard disk and thread is the wire of CPU.",
    ],
    [
        "1) Mutual exclusion 2) Hold and wait 3) No preemption 4) Circular wait",
        "Mutual exclusion, circular wait and hold and wait. I forgot the fourth one.",
        "Deadlock happens when two processes wait for each other in a circle.",
        "Deadlock is when the computer hangs and we have to restart.",
    ],
    [
        "Page fault occurs when the page needed is not in main memory. OS gets a trap, finds the "
        "page on disk, loads it in a free frame, or replaces an old page, updates the page table "
        "and then runs the instruction again.",
        "When the page is not in RAM it is called page fault. OS brings it from the disk.",
        "It is an error when page is not found.",
        "",
    ],
]


def draw_sheet(number):
    dice = random.Random(number)  # the same number always draws the same sheet
    image = Image.new("RGB", (1000, 1400), (252, 252, 248))
    draw = ImageDraw.Draw(image)
    for y in range(150, 1380, 50):
        draw.line((0, y, 1000, y), fill=(190, 208, 226), width=2)
    draw.line((110, 0, 110, 1400), fill=(222, 130, 140), width=2)

    ink = dice.choice(INK)
    font = ImageFont.truetype(str(FONT), dice.randint(29, 34))
    draw.text((130, 50), f"Roll no. {number:03d}", font=font, fill=ink)

    ability = dice.random() * 3
    y = 106
    for index, choices in enumerate(ANSWERS, 1):
        pick = min(3, max(0, round(dice.gauss(ability, 0.8))))
        lines = textwrap.wrap(choices[pick], 52) or [""]
        draw.text((50, y), f"{index}.", font=font, fill=ink)
        for line in lines:
            x = 130 + dice.randint(-6, 10)
            draw.text((x, y + dice.randint(-3, 3)), line, font=font, fill=ink)
            y += 50
        y += 50

    paper = image.getpixel((5, 5))
    return image.rotate(dice.uniform(-1.2, 1.2), resample=Image.Resampling.BICUBIC, fillcolor=paper)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=120)
    parser.add_argument("--out", type=Path, default=Path("sample-sheets"))
    options = parser.parse_args()
    options.out.mkdir(parents=True, exist_ok=True)
    for number in range(1, options.count + 1):
        draw_sheet(number).save(options.out / f"roll-{number:03d}.jpg", quality=80)
    print(f"Drew {options.count} sheets in {options.out}/")


if __name__ == "__main__":
    main()
