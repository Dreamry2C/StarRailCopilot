"""Re-read small regions of merged stage number boxes without guessing stars or numbers."""
import re
import unicodedata

from module.base.button import ClickButton
from module.ocr.ocr import Ocr
from tasks.abyss.reader import stage_digits

DECORATION = r'[\s*★☆米染|丨·•]'
STAGE_STATUS = ('尚未挑战', '尚末挑战', '未解锁', '进行中', '积分', '快速通关')


def split_stage_rows(image, rows, *, maximum, number_height, raw):
    """Split merged stage labels and append every OCR reread to raw."""
    rows = list(rows)
    result = list(rows)
    bare = r'(?:0?[1-9]|1[0-2])' if maximum == 12 else r'0[1-4]'
    following = '|'.join(('$', DECORATION, *STAGE_STATUS))
    merged = re.compile(rf'{DECORATION}*({bare})(?={following})')
    existing = {int(row.ocr_text) for row in rows if re.fullmatch(bare, row.ocr_text)}
    for row in rows:
        text = stage_digits(unicodedata.normalize('NFKC', row.ocr_text).strip())
        if re.fullmatch(bare, text):
            continue
        match = merged.match(text)
        if not match:
            continue
        index = int(match[1])
        left, top, right, bottom = row.box
        if bottom - top > number_height + 4:
            # Read number and status rows separately; use the actual number box for star colors.
            areas = [(left - 5, top - 3, right + 5, top + number_height),
                     (left - 5, bottom - number_height, right + 5, bottom + 3)]
        else:
            # Narrow merged number and star boxes to the two digits, excluding adjacent stars.
            start, end = match.span(1)
            width = (right - left) / len(text)
            padding = number_height * .4
            areas = [(left + start * width - padding, top - 3, left + end * width + padding, bottom + 3)]
        for x1, y1, x2, y2 in areas:
            area = (max(0, int(x1)), max(0, int(y1)), min(image.shape[1], int(x2)), min(image.shape[0], int(y2)))
            if area[0] >= area[2] or area[1] >= area[3]:
                continue
            local = Ocr(ClickButton(area, name='OCR_STAGE_SPLIT'), lang='cn').detect_and_ocr(image)
            raw.extend(item.ocr_text for item in local)
            for item in local:
                value = stage_digits(item.ocr_text.strip())
                if re.fullmatch(bare, value):
                    if int(value) == index and index not in existing:
                        result.append(item)
                        existing.add(index)
                elif any(word in value for word in STAGE_STATUS):
                    result.append(item)
    return result
