"""
Stage models and target selection shared by the three abyss-like weekly
modes: Pure Fiction / Memory of Chaos / Apocalyptic Shadow.
"""
import cv2
import numpy as np

from module.logger import logger


class ChallengeAttempts:
    """Count attempts per stage; allow one free node advance and a next-node check at the limit."""
    def __init__(self, limit):
        self.limit = limit
        self.counts = {}
        self.nodes = {}
        self.blocked = set()

    def progress(self, stage, node):
        previous = self.nodes.get(stage)
        return node is not None and previous is not None and node > previous

    def selection_counts(self):
        counts = self.counts.copy()
        for stage, node in self.nodes.items():
            if node == 1 and stage not in self.blocked and counts.get(stage, 0) >= self.limit:
                counts[stage] = self.limit-1  # Allow viewing cards; recheck before starting the challenge.
        return counts

    def allow(self, stage, node=None):
        if self.counts.get(stage, 0) < self.limit or self.progress(stage, node):
            return True
        self.blocked.add(stage)
        return False

    def record(self, stage, node=None):
        progress = self.progress(stage, node)
        if not progress:
            self.counts[stage] = self.counts.get(stage, 0)+1
        if node is not None:
            self.nodes[stage] = max(node, self.nodes.get(stage, 0))
        return progress


class AbyssStageNode:
    """
    A stage entry on an abyss stage-select screen.

    status: 'open' / 'cleared' / 'locked' / 'unknown'
    stars: 0-3 counted from gold star glyphs, None when unreadable
    """

    def __init__(self, index, button):
        self.index: int = index
        self.button = button
        self.status: str = 'unknown'
        self.stars = None
        self.in_progress = False
        self.inferred_full = False

    @property
    def enterable(self) -> bool:
        return self.status != 'locked'

    @property
    def full_starred(self) -> bool:
        return self.stars is not None and self.stars >= 3

    def __repr__(self):
        stars = '?' if self.stars is None else self.stars
        return f'Stage_{self.index:02d}({self.status}, {stars}*)'


def abyss_count_stars(image, area, *, compensate_background=False, bright_core=False):
    """
    Count one star per slot with at least 12 gold pixels, not by OCR or connected components.
    For the purple fade at the edges of the Memory of Chaos list, use the slot's top and
    bottom as background and require 20 additional yellow pixels (R > G > B).
    Return unknown for incomplete regions; the scanner handles color conflicts across frames.
    """
    left, top, right, bottom = map(int, area)
    if image is None or not (0 <= left < right <= image.shape[1]
                             and 0 <= top < bottom <= image.shape[0]):
        return None
    img = image[top:bottom, left:right]
    hsv = cv2.cvtColor(img, cv2.COLOR_RGB2HSV)
    mask = cv2.inRange(hsv, (8, 65, 50), (38, 255, 255))
    if bright_core:
        value = hsv[:, :, 2]
        background = np.median(np.concatenate((value[:5], value[-5:])), axis=0)
        mask[(value < 185) | (value < background + 25)] = 0
    count = 0
    for slot, gold in zip(np.array_split(img, 3, axis=1), np.array_split(mask, 3, axis=1)):
        if np.count_nonzero(gold) >= 12:
            count += 1
        elif compensate_background:
            background = np.median(np.concatenate((slot[:3], slot[-3:])), axis=(0, 1))
            delta = slot.astype(float) - background
            red, green, blue = delta.transpose(2, 0, 1)
            yellow = (red > 20) & (red-green > 5) & (green-blue > 8)
            count += int(np.count_nonzero(yellow) >= 20)
    return count


def abyss_select_target(nodes, attempts=None, max_retry=2):
    """Select the first stage that needs stars unless its attempts are exhausted."""
    # Do not treat unknown stages as incomplete or skip them after a bounded rescan.
    from tasks.abyss.scanning import UnstableStageScan, unique
    if not unique(nodes) or any(n.stars is None or n.status == 'unknown' for n in nodes):
        raise UnstableStageScan('Unknown stage data or duplicate numbers; stop the challenge')
    attempts = attempts or {}

    enterable = [n for n in nodes if n.enterable]
    if not enterable:
        logger.warning('No enterable stage found')
        return None

    first = min((node for node in enterable if not node.full_starred), key=lambda node: node.index, default=None)
    return first if first is not None and attempts.get(first.index, 0) < max_retry else None


def abyss_has_exhausted(nodes, attempts=None, max_retry=2) -> bool:
    """
    Whether the mode-relevant stage still needs work but ran out of rounds.
    Used to decide between deferring the task and finishing the week.
    """
    attempts = attempts or {}

    return any(node.enterable and node.stars is not None and not node.full_starred
               and attempts.get(node.index, 0) >= max_retry for node in nodes)
