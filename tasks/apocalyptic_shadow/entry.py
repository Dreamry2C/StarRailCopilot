"""Apocalyptic Shadow node and rechallenge entry; click only confirmed challenge buttons."""
from dataclasses import dataclass
from typing import Optional
from contextlib import contextmanager

from tasks.abyss.reader import NavigationError, compact_text
from module.logger import logger
import numpy as np

NODE_CARDS = (165, 520, 1116, 620)
CARD_AREAS = ((320, 520, 640, 620), (640, 520, 960, 620))
ORIGIN_CARD_AREAS = ((165, 520, 480, 620), (480, 520, 800, 620), (800, 520, 1116, 620))
CARD_TITLES = ('节点一', '节点二', '节点三')
START_ACTIONS = ('开始挑战', '前往挑战')
RECHALLENGE_ACTION = '重新挑战'
RECHALLENGE_TITLE = (75, 32, 205, 72)
RECHALLENGE_GO = (920, 620, 1245, 675)
ARENA_INTRO_HINT = (540, 550, 745, 610)
ARENA_INTRO_TITLE = (675, 185, 1040, 240)
DETAIL_ROLE = (700, 620, 850, 675)
DETAIL_TEAM = (490, 480, 620, 515)
CONTINUE_DIALOG = (350, 200, 1250, 680)


def entry_ocr_areas(preserve=False):
    from tasks.abyss.screens import MODE_HEADER, AS_STAGE_BAR, AS_CHALLENGE
    areas = (RECHALLENGE_TITLE, RECHALLENGE_GO, MODE_HEADER, AS_STAGE_BAR,
             AS_CHALLENGE, DETAIL_ROLE, DETAIL_TEAM, NODE_CARDS)
    if preserve:
        areas += (ARENA_INTRO_HINT, ARENA_INTRO_TITLE, CONTINUE_DIALOG)
    return areas


def read_boss_info(reader):
    """Require the subtitle and lower-right Next button; never click the dismiss checkbox."""
    if reader.text('首领信息', RECHALLENGE_TITLE, exact=True):
        return reader.text('下一步', RECHALLENGE_GO, exact=True)
    return None


class EntryTiming:
    """Pace entry rounds at one second minimum and log timings every ten seconds."""
    def __init__(self, screens):
        self.screens = screens
        self.started = self.last_log = screens.clock.monotonic()
        self.rounds = []
        self.index = 0

    @contextmanager
    def round(self):
        start = self.screens.clock.monotonic()
        try:
            yield
        finally:
            self.index += 1
            elapsed = self.screens.clock.monotonic()-start
            self.rounds.append(f'{self.index}:{elapsed:.1f}s')
            if self.screens.clock.monotonic()-self.last_log >= 10:
                self.flush()
            if elapsed < 1:
                self.screens.game.device.sleep(1-elapsed)

    def flush(self):
        if self.rounds:
            now = self.screens.clock.monotonic()
            rounds = ', '.join(self.rounds)
            logger.info(f'Apocalyptic Shadow entry rounds [{rounds}], total {now - self.started:.1f}/120s')
            self.rounds.clear()
            self.last_log = now


def read_boss_strategy(reader):
    return reader.text('首领攻略', RECHALLENGE_TITLE, exact=True) is not None


def read_node_detail(reader):
    """If the boss info template fails, confirm the mode title, lower-right button, and team text."""
    from tasks.abyss.screens import MODE_HEADER
    if not reader.text('末日幻影', MODE_HEADER):
        return None
    go = reader.text('前往挑战', RECHALLENGE_GO, exact=True)
    if go and (reader.text('角色详情', DETAIL_ROLE, exact=True)
               or reader.text('当前队伍', DETAIL_TEAM, exact=True)):
        return go
    return None


def selected_stage(image):
    """Return the unique gold-underlined stage number on the 1280x720 stage bar."""
    if image is None:
        return None
    strengths = []
    for left in (180, 420, 660, 900):
        band = image[663:673, left:left+190].astype(int)
        if band.shape != (10, 190, 3):
            return None
        mask = (band[:, :, 0]>150) & (band[:, :, 0]-band[:, :, 2]>35) & (band[:, :, 1]-band[:, :, 2]>20)
        strengths.append(float(np.mean(mask)))
    strong = [i+1 for i, s in enumerate(strengths) if s >= 0.12]
    if len(strong) == 1 and all(s < 0.05 for i, s in enumerate(strengths, 1) if i != strong[0]):
        return strong[0]
    return None


def read_rechallenge(reader):
    """Check two small regions using the frame cache without reading the left-hand character details."""
    if not reader.text('重新挑战', RECHALLENGE_TITLE, exact=True):
        return False, None
    return True, reader.text('前往挑战', RECHALLENGE_GO, exact=True)


def read_arena_intro(reader):
    """Confirm both the arena node title and close hint using the frame cache."""
    return bool(reader.text('点击空白处关闭', ARENA_INTRO_HINT, exact=True)
                and reader.text(CARD_TITLES, ARENA_INTRO_TITLE))


class NodeCardsUnavailable(NavigationError):
    pass


@dataclass(frozen=True)
class EntryNode:
    index: int
    defeated: Optional[bool]
    start: Optional[object]


def read_node_cards(boxes):
    headings = [box for box in boxes if NODE_CARDS[1] <= box.center[1] < 580]
    origin = any(compact_text(box.source) == CARD_TITLES[2] and ORIGIN_CARD_AREAS[2][0] <= box.center[0]
                 for box in headings)
    shifted = any(compact_text(box.source) in ('节点', CARD_TITLES[0]) and box.center[0] < CARD_AREAS[0][0]
                  for box in headings)
    if shifted and not origin:
        raise NodeCardsUnavailable('Apocalyptic Shadow three-node card layout is incomplete; stop the challenge')
    areas = ORIGIN_CARD_AREAS if origin else CARD_AREAS
    cards = []
    for index, (left, _, right, bottom) in enumerate(areas, 1):
        # Use only the bottom status, not the top-right Not Yet Challenged text or node title.
        lower = [b for b in boxes if left <= b.center[0] < right and 585 <= b.center[1] < bottom]
        states = set()
        starts = []
        retries = []
        middle = (left+right)/2
        for box in lower:
            text = compact_text(box.source)
            if box.center[0] < middle:
                if '未击败' in text:
                    states.add(False)
                if '已击败' in text:
                    states.add(True)
            else:
                action = text.rstrip('>›〉》»→')
                if action in START_ACTIONS:
                    starts.append(box)
                elif action == RECHALLENGE_ACTION:
                    retries.append(box)
        defeated = next(iter(states)) if len(states) == 1 else None
        controls = retries if defeated is True else starts if defeated is False else []
        cards.append(EntryNode(index, defeated, controls[0] if len(controls) == 1 else None))
    return cards


def first_unbeaten(cards, allow_rechallenge=False):
    # An unknown status is not unbeaten; do not skip it to click the other node.
    if len(cards) not in (2, 3) or any(card.defeated is None for card in cards):
        raise NodeCardsUnavailable('Apocalyptic Shadow node cards or defeat status unrecognized; stop the challenge')
    target = next((card for card in cards if not card.defeated), None)
    if target is None and allow_rechallenge:
        target = next((card for card in cards if card.start is not None), None)
    if target is None:
        reason = 'All Apocalyptic Shadow nodes are defeated; stop the challenge'
        raise NodeCardsUnavailable(reason)
    if target.start is None:
        raise NodeCardsUnavailable(f'Start Challenge button not recognized for node {target.index}; stop the challenge')
    return target
