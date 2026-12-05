"""Abyss intro handling, stable home screen detection, and bounded overlay recovery."""
from contextlib import contextmanager, nullcontext
import re
import unicodedata
from module.base.button import ClickButton
from module.logger import logger
from tasks.base.assets.assets_base_page import CLOSE, BACK
from tasks.base.page import page_main, page_guide
from tasks.abyss.reader import ScreenReader, NavigationError, compact_text, stage_digits
from tasks.abyss.limits import Clock, Deadline, AbyssBudgetReached
from tasks.apocalyptic_shadow.stages import slot_numbers
import numpy as np
from tasks.abyss.assets.assets_abyss_prep import PREP_CHECK
from tasks.abyss.guide import ALIASES
from tasks.apocalyptic_shadow.assets.assets_apocalyptic_shadow_prep import AS_BOSS_INFO_CHECK
from tasks.apocalyptic_shadow.entry import read_boss_info, read_boss_strategy, read_node_detail, read_rechallenge
from tasks.forgotten_hall.assets.assets_forgotten_hall_ui import TELEPORT
from tasks.apocalyptic_shadow.entry import entry_ocr_areas

INTRO_TEXT = (280, 200, 1240, 315)
INTRO_ACTION = (500, 540, 1240, 660)
MODE_HEADER = (50, 15, 350, 80)
AS_STAGE_BAR = (140, 605, 1110, 680)
AS_CHALLENGE = (450, 510, 830, 600)
# Quick Unlock is only a top-right notice, outside the header and stage bar detection areas.
AS_QUICK_UNLOCK = (890, 80, 1280, 210)
AS_QUICK_UNLOCK_TITLE = (1100, 88, 1210, 126)
STAGE_CHECK = {'ApocalypticShadow':AS_STAGE_BAR,
               'MemoryOfChaos':(140, 300, 1240, 510), 'PureFiction':(280, 175, 1240, 630)}
BLANK_TEXT = (250, 470, 1100, 680)
BLANK = ClickButton((150, 580, 350, 660), name='ABYSS_TAP_BLANK_CLOSE')
GAMEPLAY_TITLE = (560, 78, 720, 122)
GAMEPLAY_CLOSE = (480, 625, 800, 678)


class AbyssUnknownPage(NavigationError):
    pass


class AbyssKnownPage(NavigationError):
    """A known secondary page could not close; leave it open without restarting."""


class AbyssNavigationTimeout(AbyssUnknownPage):
    def __init__(self, reason='Navigation timed out or the mode home screen was not recognized'):
        super().__init__(reason)


def stage_indices(boxes, mode):
    if mode == 'ApocalypticShadow':
        return sorted({index for index, _, _, _ in slot_numbers(boxes)})
    indices = []
    for box in boxes:
        text = stage_digits(unicodedata.normalize('NFKC', box.source).strip())
        match = re.fullmatch(r'(0?[1-9]|1[0-2])', text)
        if match and (mode == 'MemoryOfChaos' or int(match[1]) <= 4):
            indices.append(int(match[1]))
    return indices


class AbyssScreens:
    def __init__(self, game, reader=None, clock=None):
        self.game = game
        self.clock = clock or Clock()
        self.reader = reader or ScreenReader(game, self.clock)
        self._recover_known_page = None

    def gameplay_controls(self, *, confirming=False):
        """Check for cyan title pixels first, then batch the two gameplay intro text regions."""
        image = self.game.device.image
        if not confirming:
            x1, y1, x2, y2 = GAMEPLAY_TITLE
            rgb = image[y1:y2, x1:x2].astype('int16')
            # The full-screen intro has a cyan title; skip this OCR during team prep or battle.
            if np.count_nonzero((rgb[:, :, 1] > rgb[:, :, 0] + 15)
                                & (rgb[:, :, 2] > rgb[:, :, 0] + 10)
                                & (rgb[:, :, 1] > 90)) < 20:
                return None, None
        with self.reader.batch((GAMEPLAY_TITLE, GAMEPLAY_CLOSE)):
            title = self.reader.text('玩法介绍', GAMEPLAY_TITLE, exact=True)
            close = self.reader.text('关闭', GAMEPLAY_CLOSE, exact=True)
        return title, close

    def close_gameplay_intro(self):
        """Try closing up to three times in 40s; require both labels absent for two frames before retrying."""
        title, close = self.gameplay_controls()
        if title is None or close is None:
            return False
        # Even if the outer cleanup deadline comes first, treat this as a known page and do not restart.
        self._recover_known_page = 'gameplay intro'
        deadline = self.clock.monotonic() + 40
        clicks, clear, next_click = 0, 0, 0
        logger.info('Abyss gameplay intro: click Close, confirm it disappears, then retry the action')
        try:
            with Deadline(self.game.device, deadline, self.clock,
                                timeout_error=AbyssKnownPage):
                for _ in range(41):
                    if self.clock.monotonic() >= deadline:
                        break
                    if title is None and close is None:
                        clear += 1
                        if clear >= 2:
                            logger.info('Abyss gameplay intro closed')
                            return True
                    else:
                        clear = 0
                        if (title is not None and close is not None and clicks < 3
                                and self.clock.monotonic() >= next_click):
                            self.reader.click(close)
                            clicks += 1
                            next_click = self.clock.monotonic() + 5
                    self.game.device.sleep(1)
                    self.reader.snapshot()
                    # Confirm without the color filter so fades or a lingering Close button do not trigger clicks.
                    title, close = self.gameplay_controls(confirming=True)
        except AbyssKnownPage:
            pass
        raise AbyssKnownPage('Abyss gameplay intro did not close; close it manually. The game was not restarted')

    def home_check(self, mode, template):
        if self.game.appear(PREP_CHECK):
            return False
        if self.game.appear(template):
            return True
        header = self.reader.read(MODE_HEADER)
        if mode == 'ApocalypticShadow' and any(
                title in b.source for b in header for title in ('首领攻略', '重新挑战', '首领信息')):
            return False
        if not any(alias in b.source for b in header for alias in ALIASES[mode]):
            return False
        if len(set(stage_indices(self.reader.read(STAGE_CHECK[mode]), mode))) >= 2:
            return True
        return mode == 'ApocalypticShadow' and self.reader.text('前往挑战', AS_CHALLENGE, exact=True) is not None

    @contextmanager
    def navigation(self, timeout):
        with Deadline(self.game.device, self.clock.monotonic() + timeout, self.clock,
                      timeout_error=AbyssNavigationTimeout):
            yield

    def navigation_fail(self, reason):
        raise AbyssNavigationTimeout('Navigation timed out or unrecognized mode home screen: '+reason)

    def click(self, button):
        """Wait only when Quick Unlock overlaps a click target, not for scans or unobscured clicks."""
        left, top, right, bottom = button.button
        x1, y1, x2, y2 = AS_QUICK_UNLOCK
        if max(left, x1) < min(right, x2) and max(top, y1) < min(bottom, y2):
            if self.reader.text('快速解锁', AS_QUICK_UNLOCK_TITLE, exact=True):
                logger.info('Quick Unlock covers the target; wait up to 8 seconds for it to clear')
                clear = 0
                with self.navigation(8):
                    for _ in range(12):
                        self.game.device.sleep(0.5)
                        self.reader.snapshot()
                        clear = 0 if self.reader.text('快速解锁', AS_QUICK_UNLOCK_TITLE, exact=True) else clear + 1
                        if clear >= 2:
                            break
                    else:
                        self.navigation_fail('Quick Unlock did not clear; the obscured area was not clicked')
        if hasattr(button, 'source'):
            self.reader.click(button)
        else:
            self.game.device.click(button)

    def click_and_wait(self, button, templates=()):
        """Capture once per second after the click; end early on a template or local pixel change, without OCR."""

        def pixels():
            image = self.game.device.image
            # Check the header and action area, ignoring animated artwork in the center.
            return np.concatenate((image[20:80:4, 60:350:4].reshape(-1, 3),
                                   image[620:678:4, 160:1245:4].reshape(-1, 3))).astype('int16')

        before = pixels()
        matched = tuple(self.game.appear(b) for b in templates)
        self.click(button)
        deadline = self.clock.monotonic() + 10
        for _ in range(10):
            remaining = deadline - self.clock.monotonic()
            if remaining <= 0:
                break
            self.game.device.sleep(min(1, remaining))
            self.game.device.screenshot()
            if tuple(self.game.appear(b) for b in templates) != matched:
                return
            after = pixels()
            if np.mean(np.max(np.abs(after - before), axis=1) > 25) > .12:
                return

    def as_overlay(self):
        """Detect known Apocalyptic Shadow subpages during cleanup without relying on CLOSE."""
        if self.game.abyss_mode != 'ApocalypticShadow':
            return None
        if self.game.appear(AS_BOSS_INFO_CHECK) or read_boss_info(self.reader):
            return 'boss information'
        if read_boss_strategy(self.reader):
            return 'boss strategy'
        if read_rechallenge(self.reader)[0] or read_node_detail(self.reader):
            return 'node details'
        return None

    def intro_button(self):
        boxes = self.reader.read(INTRO_TEXT)
        if not any(compact_text(b.source) == '已更新' for b in boxes):
            return None
        return next((box for box in self.reader.read(INTRO_ACTION)
                     if compact_text(box.source) in ('前往挑战', '开启故事')), None)

    def fail(self, reason):
        raise AbyssUnknownPage('Abyss stopped on an unrecognized page: '+reason)

    def wait_home(self, teleport=False, timeout=60):
        """Require two home-screen frames over three seconds; intro overlays reset the check."""
        since, frames, clicks = None, 0, 0
        with self.navigation(timeout):
            for _ in range(20):
                self.reader.snapshot()
                if self.game.handle_abyss_popup():
                    since, frames = None, 0
                    continue
                button = self.intro_button()
                if button:
                    since, frames = None, 0
                    if clicks >= 3:
                        break
                    logger.info('New abyss season detected; click Go to Challenge on the intro')
                    self.click(button)
                    clicks += 1
                elif self.game.abyss_home_check():
                    frames += 1
                    if since is None:
                        since = self.clock.monotonic()
                    if frames >= 2 and self.clock.monotonic() - since >= 3:
                        logger.info('Abyss home screen confirmed stable')
                        return
                else:
                    since, frames = None, 0
                    if teleport:
                        if not self.game.appear_then_click(TELEPORT, interval=3):
                            if not self.game.handle_tutorial() and self.reader.text('点击空白处关闭', BLANK_TEXT):
                                self.click(BLANK)
                self.game.device.sleep(1)
        self.navigation_fail('Intro or home screen did not stabilize; no scan or challenge started')

    def recover(self, timeout=45):
        self._recover_known_page = None
        try:
            batch = (self.reader.batch(entry_ocr_areas() + (INTRO_TEXT, INTRO_ACTION, BLANK_TEXT))
                     if self.game.abyss_mode == 'ApocalypticShadow' else nullcontext())
            with batch:
                return self._recover(timeout)
        except (AbyssBudgetReached, AbyssNavigationTimeout) as error:
            if self._recover_known_page:
                raise AbyssKnownPage(f'Closing {self._recover_known_page} timed out; return manually. '
                                     'The game was not restarted') from error
            if isinstance(error, AbyssNavigationTimeout):
                raise
            self.fail('Cleanup time budget reached without confirming a safe page')

    def _recover(self, timeout):
        """Click only confirmed intro, Close, Back, or tap-to-close targets, up to six times."""
        previous, frames, since, clicks = None, 0, None, 0
        used = {}
        with self.navigation(timeout):
            for _ in range(14):
                self.reader.snapshot()
                if self.close_gameplay_intro():
                    previous, frames, since = None, 0, None
                    continue
                overlay = self.as_overlay()
                self._recover_known_page = overlay
                intro = None if overlay else self.intro_button()
                page = None
                if not intro and not overlay:
                    if self.game.abyss_home_check():
                        page = 'home'
                    elif self.game.ui_page_appear(page_main):
                        page = 'main'
                    elif self.game.ui_page_appear(page_guide):
                        page = 'guide'
                if page:
                    if page != previous:
                        previous, frames, since = page, 0, self.clock.monotonic()
                    frames += 1
                    if frames >= 2 and self.clock.monotonic() - since >= 3:
                        return page
                else:
                    previous, frames, since = None, 0, None
                    if clicks >= 6:
                        break
                    if overlay:
                        key = 'as_'+overlay
                        if used.get(key, 0) >= 3:
                            break
                        button = BACK if self.game.appear(BACK) else CLOSE
                        logger.info(f'Apocalyptic Shadow {overlay}: click {button.name} to return to the mode home')
                        self.click_and_wait(button)
                    elif intro and used.get('intro', 0) < 2:
                        self.click(intro)
                        key = 'intro'
                    else:
                        key = None
                        for button in (CLOSE, BACK):
                            if used.get(button.name, 0) < 2 and self.game.appear(button):
                                self.click(button)
                                key = button.name
                                break
                        if key is None and used.get('blank', 0) < 2 and self.reader.text(
                                '点击空白处关闭', BLANK_TEXT):
                            self.click(BLANK)
                            key = 'blank'
                    if key:
                        used[key] = used.get(key, 0) + 1
                        clicks += 1
                        label = {'intro':'intro Go to Challenge', 'blank':'tap blank to close',
                                 CLOSE.name:'Close button', BACK.name:'Back button'}.get(key, key)
                        logger.info(f'Abyss overlay cleanup: {label}')
                self.game.device.sleep(1)
        if self._recover_known_page:
            raise AbyssKnownPage(f'Could not close {self._recover_known_page}; return manually. '
                                 'The game was not restarted')
        self.fail('Did not return to the abyss or game home screen after bounded close attempts')
