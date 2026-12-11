"""Recognize and leave an interrupted Abyss challenge without playing it."""
import re

import module.config.server as server
from module.base.button import ClickButton
from module.base.utils import rgb2luma
from module.exception import GameStuckError
from module.logger import logger
from tasks.abyss import arbitration_screen as arbitration
from tasks.abyss.assets.assets_abyss_battle import WAVE_FLAG
from tasks.abyss.assets.assets_abyss_map import BLANK_CLOSE, MAP_CHECK
from tasks.abyss.limits import Clock, Deadline
from tasks.abyss.nav import arena_exit_button
from tasks.abyss.reader import NavigationError, ScreenReader, normalize, point
from tasks.abyss.settlement import (
    NODE_SETTLEMENT_ACTIONS, NODE_SETTLEMENT_TITLE, NodeSettlementInput, node_pills, read_node_settlement,
    ARBITRATION_ACTIONS, ARBITRATION_TITLE, action_pills, arbitration_pills, read_arbitration_settlement,
)
from tasks.apocalyptic_shadow.assets.assets_apocalyptic_shadow_battle import (
    AS_GOTO_NODE2, AS_SETTLE_BACK, AS_SETTLE_EXIT,
)
from tasks.base.assets.assets_base_page import CLOSE, GUIDE_CLOSE, MAP_EXIT
from tasks.base.page import page_apocalyptic_shadow, page_forgotten_hall, page_guide, page_main, page_pure_fiction
from tasks.combat.assets.assets_combat_state import COMBAT_PAUSE
from tasks.memory_of_chaos.assets.assets_memory_of_chaos_battle import MOC_SETTLE_BACK
from tasks.pure_fiction.assets.assets_pure_fiction_battle import SETTLE_BACK


POPUP_TITLE = (670, 125, 1190, 185)
POPUP_MARKERS = (690, 183, 1080, 260)
POPUP_HINT = (475, 607, 805, 661)
RESUME_BLANK = ClickButton((640, 592, 641, 593), name='ABYSS_RESUME_BLANK')
AS_INTRO_BLANK = ClickButton((640, 635, 641, 636), name='AS_ARENA_INTRO_BLANK')
AS_INTRO_NODE = (675, 172, 1120, 234)
AS_INTRO_MECHANIC = (585, 280, 773, 325)
AS_INTRO_HINT = (500, 557, 800, 607)
ARENA_LABEL = (25, 7, 335, 44)
ARENA_SCORE = (17, 274, 315, 316)
ARENA_STATUS = (1130, 90, 1260, 133)
PF_TITLE = re.compile(r'虚事成理其[一二三四五六七八九十0-9]+')
MODE_PAGES = (('PureFiction', page_pure_fiction), ('MemoryOfChaos', page_forgotten_hall),
              ('ApocalypticShadow', page_apocalyptic_shadow))
STABLE_SECONDS = 2.5
RECOVERY_SECONDS = 160
RETRY_SECONDS = 4
POLL_SECONDS = .6
TAP_PHASES = ('popup', 'map', 'map confirmation', 'node settlement', 'settlement', 'mode home', 'guide')
RESUME_AREAS = (POPUP_HINT, POPUP_MARKERS, POPUP_TITLE)
AS_INTRO_AREAS = (AS_INTRO_NODE, AS_INTRO_MECHANIC, AS_INTRO_HINT)
PF_MAP_AREAS = (ARENA_LABEL, ARENA_SCORE, ARENA_STATUS)
ABORT_PILLS = (280, 444, 1000, 500)


def resume_border(image):
    if image is None or image.shape[:2] != (720, 1280):
        return False

    def border(top, bottom):
        red, green, blue = image[top:bottom, 480:800].transpose(2, 0, 1)
        cyan = (red < 115) & (green >= 135) & (green <= 190) & (blue >= 195)
        return bool((cyan.mean(axis=1) >= .9).any())

    return border(109, 125) and border(555, 581)


def resume_popup(reader, image):
    """Verify a disconnect resume popup by its borders and OCR labels."""
    if not resume_border(image):
        return False

    def text(area):
        return {normalize(box.source) for box in reader.read(area) if box.score >= .80}

    with reader.batch(RESUME_AREAS):
        return ('点击空白处关闭' in text(POPUP_HINT)
                and bool({'星启模式', '战意机制'} & text(POPUP_MARKERS))
                and any(PF_TITLE.fullmatch(label) or label in ('混沌回忆', '末日幻影')
                        for label in text(POPUP_TITLE)))


def arena_dimming(image):
    """The resume animation overlays a dark strip with two screen-wide edges."""
    if image is None or image.shape[0] < 614:
        return False
    edges = rgb2luma(image[542:614]).astype('int16')
    upper = edges[2] - edges[6]
    lower = edges[70] - edges[64]
    return (upper >= 8).mean() >= .70 and (lower >= 8).mean() >= .70


class AbyssRecovery:
    """Identify interrupted stages and return to the main world without retrying."""

    def __init__(self, ui, *, clock=None):
        self.ui = ui
        self.device = ui.device
        self.clock = clock or Clock()
        self.reader = ScreenReader(ui, self.clock)
        self.games = {}

    def game(self, mode):
        if mode not in self.games:
            from tasks.apocalyptic_shadow.apocalyptic_shadow import ApocalypticShadow
            from tasks.memory_of_chaos.memory_of_chaos import MemoryOfChaos
            from tasks.pure_fiction.pure_fiction import PureFiction

            game_type = {'PureFiction': PureFiction, 'MemoryOfChaos': MemoryOfChaos,
                         'ApocalypticShadow': ApocalypticShadow}[mode]
            game = game_type(self.ui.config, device=self.device)
            game.abyss_screens.clock = self.clock
            game.abyss_screens.reader = self.reader
            self.games[mode] = game
        return self.games[mode]

    def pf_map_hud(self):
        with self.reader.batch(PF_MAP_AREAS):
            return (any(box.score >= .80 and PF_TITLE.fullmatch(normalize(box.source))
                        for box in self.reader.read(ARENA_LABEL))
                    and any(box.score >= .80 and re.fullmatch(r'当前积分\d+', normalize(box.source))
                            for box in self.reader.read(ARENA_SCORE))
                    and self.reader.text('状态效果', ARENA_STATUS, exact=True) is not None)

    def inside(self, *, active=False, exit_requested=False, include_home=False):
        """Batch OCR only for screens whose pixels or templates match known layouts."""
        image = self.device.image
        resume = resume_border(image)
        intro = self.ui.match_template_luma(BLANK_CLOSE)
        game_map = self.ui.is_in_map_exit()
        aa_map = self.ui.match_template_luma(MAP_EXIT)
        aa_settlement = arbitration_pills(self.reader)
        node_settlement = node_pills(self.reader)
        paused = self.ui.match_template_luma(COMBAT_PAUSE)
        abort = len(action_pills(self.reader, ABORT_PILLS, 240, 320)) == 2
        home = include_home and self.ui.match_template_luma(CLOSE)
        areas = [area for enabled, regions in (
            (resume, RESUME_AREAS),
            (intro, AS_INTRO_AREAS),
            (intro, arbitration.INTRO_AREAS),
            (game_map, PF_MAP_AREAS),
            (aa_map, arbitration.MAP_AREAS),
            (aa_settlement, (ARBITRATION_TITLE, ARBITRATION_ACTIONS)),
            (node_settlement, (NODE_SETTLEMENT_TITLE, NODE_SETTLEMENT_ACTIONS)),
            (paused, (arbitration.BATTLE_HUD,)), (abort, arbitration.ABORT_AREAS),
            (home, arbitration.HOME_AREAS),
        ) if enabled for area in regions]
        with self.reader.batch(areas):
            if resume and resume_popup(self.reader, self.device.image):
                return 'popup', RESUME_BLANK
            if intro:
                with self.reader.batch(AS_INTRO_AREAS):
                    if (self.reader.text('节点', AS_INTRO_NODE)
                            and self.reader.text('首领特性', AS_INTRO_MECHANIC, exact=True)
                            and self.reader.text('点击空白处关闭', AS_INTRO_HINT, exact=True)):
                        return 'popup', AS_INTRO_BLANK
            if exit_requested and (confirm := arena_exit_button(self.ui, confirm=True)) is not None:
                return 'map confirmation', confirm
            if game_map and self.map_hud():
                if arena_dimming(self.device.image):
                    return 'transition', None
                return 'map', arena_exit_button(self.ui)
            if aa_map and arbitration.read_map(self.reader):
                return 'map', point(30, 60, 'Arbitration arena exit')
            if aa_settlement and (result := read_arbitration_settlement(self.reader)):
                _, exit_box = result
                return 'node settlement', ClickButton(exit_box.button, name=exit_box.source)
            if node_settlement:
                _, exit_box = read_node_settlement(self.reader, leaving=True)
                if exit_box is not None:
                    return 'node settlement', ClickButton(exit_box.button, name=exit_box.source)
            for button in (AS_SETTLE_EXIT, AS_SETTLE_BACK, MOC_SETTLE_BACK, SETTLE_BACK):
                if self.ui.match_template_luma(button):
                    return 'settlement', button
            if self.ui.match_template_luma(AS_GOTO_NODE2):
                return 'settlement without verified exit', None
            if paused and (active or self.ui.match_template_luma(WAVE_FLAG)):
                return 'battle', None
            if abort and (confirm := arbitration.read_abort(self.reader)):
                return 'map confirmation', confirm
            if intro and (button := arbitration.read_intro(self.reader)):
                return 'popup', button
            if paused and arbitration.read_battle_hud(self.reader):
                return 'battle', None
            if home and not game_map and arbitration.read_home(self.reader):
                return 'mode home', arbitration.BACK
            return None, None

    def map_hud(self):
        return self.ui.match_template_luma(MAP_CHECK) or self.pf_map_hud()

    def destination(self):
        """Identify where to go next once an interrupted stage screen has cleared."""
        if self.ui.is_in_map_exit():
            return None, None
        for mode, page in MODE_PAGES:
            if self.ui.appear(page.check_button) or self.game(mode).abyss_home_check():
                return 'mode home', CLOSE if self.ui.appear(CLOSE) else None
        if self.ui.ui_page_appear(page_main):
            return 'main', None
        if self.ui.ui_page_appear(page_guide):
            return 'guide', GUIDE_CLOSE if self.ui.appear(GUIDE_CLOSE) else None
        if self.ui.match_template_luma(CLOSE) and arbitration.read_home(self.reader):
            return 'mode home', arbitration.BACK
        return None, None

    def run_if_stranded(self):
        """Pages: interrupted Abyss stage -> main; unrelated screens are untouched."""
        if server.lang != 'cn':
            return False
        phase, button = self.inside(include_home=True)
        if phase is None:
            return False
        logger.warning(f'Abyss recovery: stranded in {phase}; leaving without restarting a node')
        try:
            self.leave((phase, button))
        except (NavigationError, GameStuckError) as error:
            logger.warning(f'Abyss recovery stopped: {error}')
            raise GameStuckError(f'Abyss recovery stopped: {error}') from error
        return True

    def leave(self, initial):
        """Pages: verified stage or mode home -> main."""
        until = self.clock.monotonic() + RECOVERY_SECONDS
        previous, since, anchor, stable_since = None, None, None, None
        exit_requested = False
        taps, retried_at = {}, {}
        def exhausted():
            return GameStuckError('total recovery budget exhausted')
        with Deadline(self.device, until, self.clock, timeout_error=exhausted):
            phase, button = initial
            while self.clock.monotonic() < until:
                now = self.clock.monotonic()
                changed = phase != previous or since is None
                target = (button.name, tuple(button.button)) if button is not None else None
                if changed:
                    previous, since = phase, now
                    if phase not in ('map', 'map confirmation', 'transition', None):
                        exit_requested = False
                if changed or not same_target(target, anchor):
                    anchor, stable_since = target, now
                stable = now - stable_since >= STABLE_SECONDS
                if phase == 'main' and stable:
                    logger.info('Abyss recovery: verified main world')
                    return
                if phase in TAP_PHASES:
                    count = taps.get(phase, 0)
                    limit = NodeSettlementInput.max_taps if phase == 'node settlement' else 3
                    timeout = NodeSettlementInput.timeout if phase == 'node settlement' else 18
                    if now - since >= timeout:
                        raise GameStuckError(f'{phase} did not clear after {count} verified taps')
                    if stable and button is not None and count < limit and now >= retried_at.get(phase, 0):
                        logger.info(f'Abyss recovery: {phase}: {button.name} ({count + 1}/{limit})')
                        self.device.click(button)
                        if phase == 'map':
                            exit_requested = True
                        taps[phase], retried_at[phase] = count + 1, now + RETRY_SECONDS
                elif phase == 'battle':
                    if now - since >= 75:
                        raise GameStuckError('battle did not reach a safe screen within 75 seconds; no input sent')
                elif phase != 'main' and now - since >= 8:
                    texts = [box.source for box in self.reader.read((0, 0, 1280, 720))]
                    raise GameStuckError(f'unrecognized screen or transition; no input sent: {texts}')
                self.device.sleep(POLL_SECONDS)
                self.reader.snapshot()
                phase, button = self.inside(active=True, exit_requested=exit_requested)
                if phase is None:
                    phase, button = self.destination()
        raise exhausted()


def same_target(target, anchor):
    """Allow small shifts in OCR bounding boxes while identifying a stable target."""
    return target == anchor or (target is not None and anchor is not None and target[0] == anchor[0]
                               and max(abs(current - before) for current, before in zip(target[1], anchor[1])) <= 5)
