"""Claim abyss rewards and dismiss item-limit prompts without using inventory items."""
from dataclasses import dataclass
from enum import Enum, auto
import re

import cv2
import numpy as np

from module.base.button import ClickButton
from module.base.utils import rgb2luma
from module.config.config import TaskEnd
from module.exception import RequestHumanTakeover
from module.logger import logger
from tasks.abyss.assets.assets_abyss_rewards import (
    AS_REWARD_ENTRY, MOC_REWARD_ENTRY, PF_REWARD_ENTRY, REWARD_CLAIMED, REWARD_PANEL_CLOSE,
)
from tasks.abyss.guide import MODE_LABELS
from tasks.abyss.limits import Deadline
from tasks.abyss.reader import NavigationError, handle_blank_close, normalize

LIMIT_TITLE = (195, 200, 300, 250)
LIMIT_TEXT = (360, 365, 920, 425)
# Top-right close button at 1280x720; confirm both OCR regions first.
LIMIT_CLOSE = ClickButton((1044, 210, 1072, 240), name='ITEM_LIMIT_CLOSE')
REWARD_MODES = {
    'MemoryOfChaos': (MODE_LABELS['MemoryOfChaos'], MOC_REWARD_ENTRY, ('印记馈赠', '回忆馈赠')),
    'PureFiction': (MODE_LABELS['PureFiction'], PF_REWARD_ENTRY, ('故事馈赠', '虚言馈赠')),
    'ApocalypticShadow': (MODE_LABELS['ApocalypticShadow'], AS_REWARD_ENTRY, ('永劫祭礼', '终局祭礼')),
}
REWARD_HEADER = (171, 109, 543, 154)
REWARD_PANEL = (141, 104, 1139, 618)
REWARD_LIST = (429, 175, 1102, 595)
REWARD_STATUS = (920, 178, 1102, 596)
MAX_REWARD_DRAGS = 8
REWARD_EXIT_RESERVE = 15
PANEL_POLL_SECONDS = .45
CLAIM_POLL_SECONDS = .55


@dataclass(frozen=True)
class RewardBlocked:
    """Inventory limit that prevents claiming more rewards."""
    item: str = 'an item'

    @property
    def message(self):
        return f'Reward blocked: inventory limit reached for {self.item}; use or clear it first'


class TicketPopup(Enum):
    DISMISSED = auto()
    LAST_DISMISSED = auto()
    STILL_VISIBLE = auto()


class RewardPopup(Enum):
    REWARD = auto()
    BLANK = auto()


def reward_popup(task, limit):
    if (outcome := limit.handle()) is not None:
        return outcome
    if task.handle_reward(interval=0):
        return RewardPopup.REWARD
    if handle_blank_close(task, interval=1):
        return RewardPopup.BLANK
    return None


class _CloseTimeout(Exception):
    pass


def read_item_limit(reader):
    if not reader.text('提示', LIMIT_TITLE, exact=True):
        return None
    text = normalize(''.join(box.source for box in reader.read(LIMIT_TEXT)))
    if '已达上限' not in text:
        return None
    match = re.search(r'背包内(.+?)(?:持有数量)?已达上限', text)
    item = match[1] if match else 'an item'
    return item if item not in ('持有数量', '数量') else 'an item'


class RewardLimitHandler:
    """Close item-limit prompts without accepting or consuming anything."""

    def __init__(self, task, reader, clock):
        self.task = task
        self.clock = clock
        self.reader = reader
        self.blocked = None
        self.close_clicks = 0
        self.ticket_clicks = 0

    def handle(self):
        """Dismiss the prompt within a deadline and confirm its absence twice; callers verify the reward panel."""
        current = read_item_limit(self.reader)
        if current is None:
            return None
        ticket = current == '助燃券'
        if ticket:
            if self.ticket_clicks == 0:
                logger.info('Fuel voucher limit reached; dismiss the prompt and continue')
        elif self.blocked is None:
            self.blocked = RewardBlocked(current)
            logger.info(self.blocked.message)
        absent, next_click = 0, 0
        try:
            with Deadline(self.task.device, self.clock.monotonic() + 15, self.clock,
                                timeout_error=_CloseTimeout):
                for _ in range(24):
                    if current is not None:
                        if ticket and current != '助燃券':
                            return TicketPopup.DISMISSED  # The item changed; let the caller check the screen again.
                        absent = 0
                        if self.clock.monotonic() >= next_click:
                            if (self.ticket_clicks if ticket else self.close_clicks) >= 3:
                                break
                            self.task.device.click(LIMIT_CLOSE)
                            if ticket:
                                self.ticket_clicks += 1
                            else:
                                self.close_clicks += 1
                            next_click = self.clock.monotonic() + 2
                    elif (not self.reader.text('提示', LIMIT_TITLE, exact=True)
                          and not self.reader.text('已达上限', LIMIT_TEXT)):
                        absent += 1
                        if absent >= 2:
                            if ticket:
                                return TicketPopup.LAST_DISMISSED if self.ticket_clicks >= 3 else TicketPopup.DISMISSED
                            logger.info('Item-limit prompt closed; stop claiming and close the reward panel')
                            return self.blocked
                    else:
                        absent = 0  # Either remaining text region means the prompt is still visible.
                    self.task.device.sleep(0.4)
                    self.reader.snapshot()
                    current = read_item_limit(self.reader)
        except _CloseTimeout:
            pass
        if ticket:
            return TicketPopup.STILL_VISIBLE
        raise NavigationError('Could not confirm the item-limit prompt closed; '
                              'stop claiming and leave the screen as-is')


def reward_tabs(rows, labels):
    matched = [[row for row in rows if row.score >= .75 and normalize(row.source) == label
                and (175 + index*180 <= row.center[0] <= 345 + index*180)
                and 113 <= row.center[1] <= 150] for index, label in enumerate(labels)]
    if all(len(items) == 1 for items in matched):
        return tuple(items[0] for items in matched)
    return ()


def reward_claims(rows, checks):
    bulk, individual = [], []
    for row in rows:
        text = normalize(row.source)
        x_pos, y_pos = row.center
        if row.score < .79 or not (REWARD_PANEL[0] <= row.left < row.button[2] <= REWARD_PANEL[2]
                                  and REWARD_PANEL[1] <= row.top < row.button[3] <= REWARD_PANEL[3]):
            continue
        if text == '一键领取':
            bulk.append(row)
        elif (REWARD_STATUS[0] <= x_pos < REWARD_STATUS[2] and REWARD_STATUS[1] <= y_pos < REWARD_STATUS[3]
              and '领取' in text and '一键' not in text
              and not any(cue in text for cue in ('已领取', '领取完', '进行中', '不能', '不可', '无法', '未领取',
                                                  '未解锁', '条件', '上限', '次数', '规则'))
              and not any(abs(y_pos-check) <= 19 for check in checks)):
            individual.append(row)
    return bulk if len(bulk) == 1 else ([] if bulk else sorted(individual, key=lambda row: row.top))


def reward_checks(image):
    area = REWARD_CLAIMED.area
    template = REWARD_CLAIMED.buttons[0].image_luma
    left, top, right, bottom = REWARD_STATUS
    strip = rgb2luma(image[top:bottom, left:right])
    scores = cv2.matchTemplate(strip, template, cv2.TM_CCOEFF_NORMED)
    height = area[3] - area[1]
    rows = []
    while len(rows) < 8:
        _, score, _, (_, offset) = cv2.minMaxLoc(scores)
        if score < .86:
            break
        rows.append(top + offset + height//2)
        scores[max(0, offset-18):offset+19] = -1
    return rows


def away_from(row, previous_rows):
    return all(abs(row.center[1] - ypos) > 16 for ypos in previous_rows)


class AbyssRewards:
    """Claim recognized star rewards and restore a verified mode home."""
    def __init__(self, task, mode, until):
        self.task, self.device = task, task.device
        self.reader, self.clock = task.abyss_screens.reader, task.abyss_screens.clock
        self.label, self.entry, self.labels = REWARD_MODES[mode]
        self.limit = RewardLimitHandler(task, self.reader, self.clock)
        self.until = until
        self.claim_until = until - REWARD_EXIT_RESERVE
        self.claimed = self.batches = 0

    def close_visible(self):
        return self.task.match_template_luma(REWARD_PANEL_CLOSE, similarity=.84)

    def tabs(self):
        return reward_tabs(self.reader.read(REWARD_HEADER), self.labels) if self.close_visible() else ()

    def active(self, tabs):
        # The active tab has a bright underline below its label.
        image = self.device.image
        return next((index for index, tab in enumerate(tabs)
                     if np.count_nonzero(np.mean(image[154:160, tab.center[0]-28:tab.center[0]+28], axis=2) > 175)
                     >= 42), None)

    def popup(self):
        return reward_popup(self.task, self.limit)

    def enter(self):
        self.reader.snapshot()
        if not self.task.abyss_home_check() or not self.task.match_template_luma(self.entry, similarity=.86):
            raise NavigationError('gift icon was not verified')
        self.device.click(self.entry)

    def select(self, index):
        clicked = False
        for _ in range(7):
            self.device.sleep(PANEL_POLL_SECONDS)
            self.reader.snapshot()
            tabs = self.tabs()
            if not tabs:
                continue
            if self.active(tabs) == index:
                return
            if not clicked:
                self.device.click(ClickButton(tabs[index].button, name=self.labels[index]))
                clicked = True
        raise NavigationError(f'could not verify the {self.labels[index]} tab')

    def claim_tab(self, index):
        attempted, blocked_rows, drags = [], [], 0
        for _ in range(52):
            rows = self.reader.read(REWARD_PANEL)
            checks = reward_checks(self.device.image)
            candidates = [row for row in reward_claims(rows, checks) if away_from(row, blocked_rows)]
            target = next((row for row in candidates if away_from(row, attempted)), None)
            if target:
                attempted.append(target.center[1])
                self.device.click(ClickButton(target.button, name='ABYSS_CLAIM'))
                outcome = self.after_claim(target)
                if outcome is TicketPopup.DISMISSED:
                    blocked_rows.append(target.center[1])
                    continue
                if outcome is not True:
                    return outcome
                if normalize(target.source) == '一键领取':
                    self.batches += 1
                else:
                    self.claimed += 1
                continue
            if candidates:
                raise NavigationError('claim control persisted without a new reward state')
            pending = [row for row in rows if normalize(row.source) == '进行中'
                       and REWARD_STATUS[0] <= row.center[0] < REWARD_STATUS[2]
                       and REWARD_STATUS[1] <= row.center[1] < REWARD_STATUS[3]]
            conditions = [row for row in rows if row.left >= REWARD_LIST[0] and '累计获得' in normalize(row.source)
                          and REWARD_LIST[1] <= row.center[1] < REWARD_LIST[3]-25]
            if index == 0 and pending and conditions and not (checks or blocked_rows) and all(
                    any(8 <= status.center[1]-row.center[1] <= 47 for status in pending) for row in conditions):
                return
            if not checks and not pending and not blocked_rows:
                raise NavigationError('reward list status was not recognized')
            left, top, right, bottom = REWARD_LIST
            view = self.device.image[top:bottom, left:right].copy()
            if drags >= MAX_REWARD_DRAGS:
                return
            drags += 1
            self.device.swipe((695, 555), (695, 253), duration=(.32, .42), name='ABYSS_REWARD_SCROLL')
            self.device.sleep(.85)
            self.reader.snapshot()
            if self.active(self.tabs()) != index:
                raise NavigationError('reward list did not remain on the verified tab')
            new_view = self.device.image[top:bottom, left:right]
            if np.mean(np.max(cv2.absdiff(view, new_view), axis=2) > 22) < .008:
                return
            attempted.clear()
            blocked_rows.clear()
        raise NavigationError('reward list exceeded its action limit')

    def after_claim(self, target):
        confirmed, missing = False, 0
        for _ in range(10):
            self.device.sleep(CLAIM_POLL_SECONDS)
            self.reader.snapshot()
            outcome = self.popup()
            if outcome is RewardPopup.REWARD:
                confirmed = True
                continue
            if outcome is RewardPopup.BLANK:
                continue
            if outcome is not None:
                if outcome is TicketPopup.DISMISSED:
                    self.device.sleep(PANEL_POLL_SECONDS)
                    self.reader.snapshot()
                    if not self.tabs():
                        raise NavigationError('item-limit prompt did not return to the reward panel')
                return outcome
            if not self.tabs():
                continue
            remaining = reward_claims(self.reader.read(REWARD_PANEL), reward_checks(self.device.image))
            missing = missing + 1 if all(abs(row.center[1]-target.center[1]) > 16 for row in remaining) else 0
            if confirmed or missing >= 2:
                return True
        raise NavigationError('claim did not produce a verified reward or row change')

    def close(self):
        clicked, home = False, 0
        with Deadline(self.device, self.until, self.clock):
            for _ in range(20):
                self.device.sleep(PANEL_POLL_SECONDS)
                self.reader.snapshot()
                outcome = self.popup()
                if outcome is TicketPopup.STILL_VISIBLE:
                    return False
                if outcome is not None:
                    continue
                if self.close_visible():
                    home = 0
                    if not clicked:
                        self.device.click(REWARD_PANEL_CLOSE)
                        clicked = True
                elif self.task.abyss_home_check():
                    home += 1
                    if home >= 2:
                        return True
                else:
                    home = 0
        return False

    def run(self):
        """Pages: mode home -> reward panel -> mode home."""
        result, opened, safe, complete = None, False, True, False
        try:
            with Deadline(self.device, self.claim_until, self.clock):
                self.enter()
                opened = True
                for index in range(len(self.labels)):
                    self.select(index)
                    result = self.claim_tab(index)
                    if result is not None:
                        break
                else:
                    complete = True
        except (TaskEnd, RequestHumanTakeover):
            raise
        except Exception as error:
            logger.warning(f'Abyss rewards: {self.label}: {error}')
        if opened:
            try:
                safe = self.close()
            except (TaskEnd, RequestHumanTakeover):
                raise
            except Exception as error:
                safe = False
                logger.warning(f'Abyss rewards: {self.label}: {error}')
            if not safe:
                logger.warning(f'Abyss rewards: could not confirm the mode page after closing {self.label}')
        if self.claimed:
            logger.info(f'Abyss rewards: claimed {self.claimed} in {self.label}')
        if self.batches:
            logger.info(f'Abyss rewards: confirmed {self.batches} bulk claim(s) in {self.label}')
        if complete and not (self.claimed or self.batches):
            logger.info(f'Abyss rewards: no claimable rewards in {self.label}')
        return self.limit.blocked or result, safe
