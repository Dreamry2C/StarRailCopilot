"""Fixed Apocalyptic Shadow stage bar at 1280x720, with separate number, status, and star regions."""
from dataclasses import dataclass
import re

from tasks.abyss.reader import compact_text, stage_digits

# Selected numbers enlarge within the same slot; star regions exclude the gold underline at y>=663.
NUMBER_AREAS = ((168, 626, 215, 662), (403, 626, 452, 662),
                (640, 626, 690, 662), (878, 626, 927, 662))
STAR_AREAS = ((337, 630, 391, 660), (575, 630, 629, 660),
              (810, 630, 864, 660), (1048, 630, 1102, 660))
TEXT_AREAS = tuple((left, 620, stars[0]-5, 663) for (left, _, _, _), stars in zip(NUMBER_AREAS, STAR_AREAS))


def normalized(text):
    return stage_digits(compact_text(text)).replace('尚末挑战', '尚未挑战')


def slot_numbers(rows):
    """Use projected text only to identify its slot; clicks and stars use fixed coordinates."""
    for row in rows:
        text = normalized(row.source)
        left, top, right, bottom = row.button
        if not text or not 620 <= (top+bottom)/2 < 663:
            continue
        for match in re.finditer(r'0[1-4]', text):
            index = int(match[0])
            area = NUMBER_AREAS[index-1]
            center = left+(right-left)*(match.start()+1)/len(text)
            if area[0] <= center < area[2]:
                yield index, row, text, match.end()


@dataclass(frozen=True)
class SlotReading:
    index: int
    seen: bool
    status: str = 'unknown'


def read_slots(rows):
    rows = list(rows)
    parts = {i:[] for i in range(1, 5)}
    seen = set()
    for index, row, text, end in slot_numbers(rows):
        seen.add(index)
        # Read only the text after this number and within this slot, not the next slot's status.
        left, _, right, _ = row.button
        tail = ''.join(c for k, c in enumerate(text) if k >= end
                       and left+(right-left)*(k+.5)/len(text) < TEXT_AREAS[index-1][2])
        parts[index].append(tail)
    for row in rows:
        text = normalized(row.source)
        x, y = row.center
        for index, (number, area) in enumerate(zip(NUMBER_AREAS, TEXT_AREAS), 1):
            if number[2]-8 <= x < area[2] and area[1] <= y < area[3]:
                # Read standalone status or scores; merged numbers and scores were handled above.
                if not any(n == index and r is row for n, r, _, _ in slot_numbers([row])):
                    parts[index].append(text)
    result = []
    for index in range(1, 5):
        states, scores = set(), set()
        for text in parts[index]:
            for word, state in (('尚未挑战', 'open'), ('未解锁', 'locked'), ('进行中', 'in_progress')):
                if word in text:
                    states.add(state)
            match = re.fullmatch(r'(?:积分)?(\d{3,6})[*★☆米染|丨·•]*', text)
            if match:
                states.add('cleared');scores.add(int(match[1]))
            elif text in ('快速通关', '积分'):
                states.add('cleared')
        status = next(iter(states)) if len(states)==1 and len(scores)<=1 else 'unknown'
        result.append(SlotReading(index, index in seen, status))
    return result
