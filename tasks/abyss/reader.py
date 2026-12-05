"""Recognize OCR regions with per-frame caching and batched crops."""
from contextlib import contextmanager
from dataclasses import dataclass
from math import hypot
import re
import unicodedata

import numpy as np

from module.base.button import ClickButton
from module.logger import logger
from module.ocr.models import OCR_MODEL
from tasks.abyss.assets.assets_abyss_map import BLANK_CLOSE
from tasks.abyss.limits import Clock


class NavigationError(RuntimeError):
    """A screen or control could not be verified."""


@dataclass
class Box:
    """An OCR result with screenshot coordinates."""
    left: int
    top: int
    width: int
    height: int
    source: str = ''
    score: float = 1.0

    @property
    def center(self):
        return self.left + self.width // 2, self.top + self.height // 2

    @property
    def button(self):
        return self.left, self.top, self.left + self.width, self.top + self.height

    def distance(self, other):
        return hypot(self.center[0] - other.center[0], self.center[1] - other.center[1])


def normalize(text):
    """Keep Chinese characters, ASCII letters, numbers and selected punctuation."""
    return re.sub(r'[^\u4e00-\u9fffA-Za-z0-9.+/\-]', '', text)


def compact_text(text):
    """Apply Unicode compatibility normalization and remove whitespace."""
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text))


def stage_digits(text):
    return text.replace('O', '0').replace('o', '0')


def inside(box, area):
    column, row = box.center
    return area[0] <= column < area[2] and area[1] <= row < area[3]


def label(box):
    return normalize(box.source)


def unique(rows, labels, area, confidence=.75):
    matches = [box for box in rows if inside(box, area) and box.score >= confidence and label(box) in labels]
    return matches[0] if len(matches) == 1 else None


def point(x, y, name):
    return ClickButton((x - 2, y - 2, x + 2, y + 2), name=name)


def control(reader, area, *labels, confidence=.75):
    return unique(reader.read(area), labels, area, confidence)


def texts(reader, area):
    return [label(box) for box in reader.read(area) if box.score >= .75]


def screen(reader):
    image = reader.device.image
    return isinstance(image, np.ndarray) and image.shape == (720, 1280, 3)


def wait_consecutive(reader, read, agrees, seconds, *, clock=None):
    clock = reader.clock if clock is None else clock
    until = clock.monotonic() + seconds
    previous = None
    for _ in range(1 + int(seconds * 2)):
        if clock.monotonic() >= until:
            break
        reader.snapshot()
        value = read()
        if agrees(value, previous):
            return value
        previous = value
        reader.device.sleep(.5)
    return None


def handle_blank_close(task, *, interval, log=False):
    if not task.match_template_luma(BLANK_CLOSE, interval=interval):
        return False
    if log:
        logger.info(f'{BLANK_CLOSE} -> click blank')
    task.device.click(BLANK_CLOSE)
    return True


class ScreenReader:
    """Read selected OCR regions and cache results per frame."""
    def __init__(self, task, clock=None):
        self.device = task.device
        self.clock = clock or Clock()
        self.cache = {}
        self._image = None
        self._batch_areas = ()

    @contextmanager
    def batch(self, areas):
        """Pack regions into one image and run OCR on the first read of the frame."""
        previous = self._batch_areas
        areas = tuple(dict.fromkeys(areas))
        self._batch_areas = previous if set(areas).issubset(previous) else areas
        try:
            yield
        finally:
            self._batch_areas = previous

    def _read_batch(self):
        areas = [a for a in self._batch_areas if a not in self.cache]
        if not areas:
            return
        # Separate regions with black padding and map bounds back to the screenshot.
        width = max(1000, max(area[2] - area[0] for area in areas))
        x = y = row_height = 0
        placements = []
        for area in areas:
            w, h = area[2] - area[0], area[3] - area[1]
            if x + w > width:
                x, y, row_height = 0, y + row_height + 16, 0
            placements.append((area, x, y, w, h))
            x += w + 16
            row_height = max(row_height, h)
            self.cache[area] = []
        canvas = np.zeros((y + row_height, width, 3), dtype=np.uint8)
        for (left, top, right, bottom), x, y, w, h in placements:
            canvas[y:y + h, x:x + w] = self.device.image[top:bottom, left:right]
        for item in OCR_MODEL.get_by_lang('cn').detect_and_ocr(canvas):
            box = self._box(item, 0, 0)
            for area, x, y, w, h in placements:
                if x <= box.center[0] < x + w and y <= box.center[1] < y + h:
                    box.left += area[0] - x
                    box.top += area[1] - y
                    self.cache[area].append(box)
                    break

    @staticmethod
    def _box(item, dx, dy):
        points = np.asarray(item.box)
        left, top = points.min(axis=0).astype(int)
        right, bottom = points.max(axis=0).astype(int)
        return Box(int(left + dx), int(top + dy), int(right - left), int(bottom - top),
                   item.ocr_text, float(item.score))

    def snapshot(self):
        # A capture can reuse the same buffer; clear the cache regardless of frame identity.
        self.device.screenshot()
        self.cache.clear()

    def read(self, area):
        # Invalidate cached OCR when a caller captures a new frame directly.
        if self._image is not self.device.image:
            self.cache.clear()
            self._image = self.device.image
        if area in self._batch_areas and area not in self.cache:
            self._read_batch()
        if area not in self.cache:
            left, top, right, bottom = area
            items = OCR_MODEL.get_by_lang('cn').detect_and_ocr(self.device.image[top:bottom, left:right])
            self.cache[area] = [self._box(item, left, top) for item in items]
        return self.cache[area]

    def reread_line(self, box):
        """Read a tight crop around an existing OCR result as one line."""
        left, top, right, bottom = box.button
        patch = self.device.image[max(0, top - 7):min(720, bottom + 6), max(0, left - 7):min(1280, right + 15)]
        return OCR_MODEL.get_by_lang('cn').ocr_single_line(patch)

    def text(self, labels, area, exact=False):
        labels = (labels,) if isinstance(labels, str) else labels
        return next((b for b in self.read(area) if any(
            normalize(t) == normalize(b.source) if exact else normalize(t) in normalize(b.source) for t in labels)),
            None)

    def click(self, box):
        self.device.click(ClickButton(box.button, name=box.source))
