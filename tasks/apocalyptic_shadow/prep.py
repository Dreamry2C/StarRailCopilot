from typing import Optional

from module.base.button import ClickButton
from module.logger import logger
from module.ocr.ocr import Ocr
from tasks.abyss.assets.assets_abyss_battle import WAVE_FLAG
from tasks.abyss.assets.assets_abyss_map import BLANK_CLOSE, MAP_CHECK
from tasks.abyss.assets.assets_abyss_prep import PREP_CHECK
from tasks.abyss.reader import NavigationError
from tasks.abyss.screens import AS_CHALLENGE
from tasks.abyss.stage import AbyssStageNode
from tasks.apocalyptic_shadow.assets.assets_apocalyptic_shadow_prep import (
    AS_BOSS_INFO_CHECK,
    AS_PREP_GO,
)
from tasks.apocalyptic_shadow.entry import (
    CONTINUE_DIALOG, NODE_CARDS, EntryTiming, NodeCardsUnavailable, entry_ocr_areas, first_unbeaten,
    read_arena_intro, read_boss_info, read_boss_strategy, read_node_cards, read_node_detail, read_rechallenge,
    selected_stage,
)
from tasks.apocalyptic_shadow.ui import ApocalypticShadowUI
from tasks.base.assets.assets_base_page import BACK

# The top-left boss info template marks normal prep; confirm Rechallenge separately with OCR.
AS_BOSS_INFO_NEXT = ClickButton((1008, 632, 1110, 672), name='AS_BOSS_INFO_NEXT')
AS_STRATEGY_BACK = ClickButton((1215,20,1250,55), name='AS_STRATEGY_BACK')
# Title area on the prep screen right panel, reads Star Origin on
# star-origin stages (3 nodes, level 90 bosses)
OCR_PREP_TITLE = ClickButton((500, 60, 1280, 240), name='OCR_AS_PREP_TITLE')


class ApocalypticShadowPrep(ApocalypticShadowUI):
    # AS prep screen: each node block shows boss preview and traits,
    # 4 member slots and an axiom (effect) slot
    TEAM_SLOT = {
        1: ClickButton((735, 285, 785, 330), name='AS_TEAM_1_SLOT'),
        2: ClickButton((735, 520, 785, 565), name='AS_TEAM_2_SLOT'),
    }
    # Click member slots directly; row titles do not open the selection panel.
    TEAM_ROW_SLOTS = {
        1: (725, 275, 1020, 340),
        2: (725, 510, 1020, 575),
    }
    EFFECT_SLOT = {
        1: ClickButton((1172, 283, 1218, 330), name='AS_AXIOM_1_SLOT'),
        2: ClickButton((1172, 518, 1218, 565), name='AS_AXIOM_2_SLOT'),
    }
    ENTER_BUTTON = AS_PREP_GO

    def as_allow_attempt(self, card_node=None):
        budget = getattr(self, '_abyss_attempt_budget', None)
        stage = getattr(self, '_as_enter_stage', None)
        if budget is not None and stage is not None and not budget.allow(stage, card_node):
            self._abyss_entry_blocked = True
            logger.info(f'Stage {stage} has no attempts left and the node did not advance; skip the challenge')
            return False
        return True

    def as_selected_stage(self):
        return selected_stage(self.device.image)

    def as_start_node_card(self):
        reader = self.abyss_screens.reader
        boxes = reader.read(NODE_CARDS)
        logger.info(f'Apocalyptic Shadow node cards raw OCR: {[b.source for b in boxes]}')
        cards = read_node_cards(boxes)
        if len(cards) == 3 and getattr(self, '_abyss_normal_only', False):
            raise NodeCardsUnavailable('Abyss: expected normal mode, not Star Origin node cards')
        target = first_unbeaten(cards, allow_rechallenge=getattr(self, '_abyss_normal_only', False))
        if not self.as_allow_attempt(target.index):
            return None
        self._as_card_node = target.index
        self._as_node_count = len(cards)
        action = 'Rechallenge' if target.defeated else 'Start Challenge'
        logger.info(f'Apocalyptic Shadow node {target.index} is ready; click {action}')
        templates = (PREP_CHECK, AS_BOSS_INFO_CHECK, MAP_CHECK, WAVE_FLAG)
        self.abyss_screens.click_and_wait(target.start, templates=templates)
        return target.index

    def as_stage_enter(self, node: Optional[AbyssStageNode], skip_first_screenshot=True) -> bool:
        timing = EntryTiming(self.abyss_screens)
        try:
            with self.abyss_screens.navigation(120):
                return self._as_stage_enter(node, skip_first_screenshot, timing)
        finally:
            timing.flush()

    def as_arena_intro(self):
        """The intro confirms entry; let the dungeon loop close it instead of waiting for the map."""
        return self.match_template_luma(BLANK_CLOSE) or read_arena_intro(self.abyss_screens.reader)

    def _as_stage_enter(self, node: Optional[AbyssStageNode], skip_first_screenshot, timing) -> bool:
        """Select a stage for team prep, or resume via a node card or Rechallenge details.

        Go from page_apocalyptic_shadow to PREP_CHECK or, on direct resume, to MAP_CHECK,
        WAVE_FLAG, or the node intro and set _as_resume_direct. Return False if prep cannot open.
        """

        if node is not None and not node.enterable:
            logger.info(f'Stage {node.index} is locked; do not click')
            return False
        logger.hr(f'Apocalyptic shadow stage enter: {node}', level=2)
        self._as_resume_direct = False
        self._as_enter_stage = node.index if node is not None else self.as_selected_stage()
        self._as_card_node = None
        self._as_node_count = None
        resume = getattr(node, 'in_progress', False)
        card_node = None
        continue_clicks = 0
        rechallenge_seen = False
        rechallenge_clicks = 0
        rechallenge_clicked_at = None
        detail_seen = False
        screens = self.abyss_screens
        reader = screens.reader
        selected_once = False
        stage_clicks = central_clicks = detail_clicks = strategy_clicks = 0
        next_home_action = 0
        next_detail_action = next_strategy_action = next_stage_action = next_continue_action = 0
        deadline = timing.started+120

        def click_wait(button):
            if screens.clock.monotonic() >= deadline:
                screens.navigation_fail('Stage entry reached its 120s limit; stop clicking')
            screens.click_and_wait(button, templates=(PREP_CHECK, AS_BOSS_INFO_CHECK, MAP_CHECK, WAVE_FLAG))

        while 1:
            preserve = resume or card_node is not None or rechallenge_seen or detail_seen
            with timing.round(), reader.batch(entry_ocr_areas(preserve)):
                if skip_first_screenshot:
                    skip_first_screenshot = False
                else:
                    self.device.screenshot()

                if self.handle_abyss_popup():
                    continue
                # Check templates before OCR on prep and node intros; still guard Rechallenge popups.
                if self.appear(PREP_CHECK):
                    logger.info('Stage prep screen entered')
                    self._abyss_focused_node = None
                    return True
                if preserve and self.match_template_luma(BLANK_CLOSE):
                    logger.info('Apocalyptic Shadow node intro confirms entry; '
                                'let the battle loop close it without prep')
                    self._as_resume_direct = True
                    return True
                boss_info = self.appear(AS_BOSS_INFO_CHECK)
                # Click Next on new-stage boss info; rule out Rechallenge before resuming an active stage.
                if boss_info and not (resume or card_node is not None or rechallenge_seen):
                    detail_seen = True
                    if screens.clock.monotonic() >= next_detail_action:
                        if detail_clicks >= 3:
                            screens.navigation_fail('Next on boss info did not open prep after three clicks')
                        logger.info(f'Apocalyptic Shadow boss info: click Next ({detail_clicks+1}/3)')
                        next_detail_action = screens.clock.monotonic()+10
                        click_wait(AS_BOSS_INFO_NEXT)
                        detail_clicks += 1
                    continue
                rechallenge, go = read_rechallenge(reader)
                rechallenge_seen = rechallenge_seen or rechallenge
                if not rechallenge and read_boss_strategy(reader):
                    if screens.clock.monotonic() >= next_strategy_action:
                        if strategy_clicks >= 3:
                            screens.navigation_fail('Back did not close boss strategy after three clicks')
                        logger.info('Apocalyptic Shadow boss strategy: go back and proceed '
                                    'without reselecting the stage')
                        next_strategy_action = screens.clock.monotonic()+10
                        click_wait(BACK if self.appear(BACK) else AS_STRATEGY_BACK)
                        strategy_clicks += 1
                    continue
                preserve = resume or card_node is not None or rechallenge_seen or detail_seen
                arena_intro = preserve and not rechallenge and self.as_arena_intro()
                if preserve and not rechallenge and not arena_intro:
                    # Handle the Abandon/Continue popup first; the arena may match behind it.
                    area = CONTINUE_DIALOG
                    button = reader.text(('继续','继续挑战'),area,exact=True)
                    abandon = reader.text(('放弃','放弃挑战'),area,exact=True) if button else None
                    if button and abandon:
                        if screens.clock.monotonic() < next_continue_action:
                            continue
                        if continue_clicks >= 2:
                            screens.navigation_fail('Continue did not resume the active stage; did not select Abandon')
                        logger.info('Abyss stage in progress: click Continue to preserve the challenge')
                        next_continue_action = screens.clock.monotonic()+10
                        click_wait(button)
                        continue_clicks += 1
                        self.device.sleep(0.5)
                        continue
                if preserve:
                    if arena_intro or self.appear(MAP_CHECK) or self.appear(WAVE_FLAG):
                        if arena_intro:
                            logger.info('Apocalyptic Shadow node intro confirms entry; let the battle loop close it')
                        elif card_node is not None:
                            logger.info(f'Apocalyptic Shadow node {card_node}: resume the arena or battle without prep')
                        else:
                            logger.info('Abyss stage in progress: resume the arena or battle without prep')
                        self._as_resume_direct = True
                        return True
                if rechallenge:
                    # Do not use the fixed boss info click; it would bypass click limits and intervals.
                    if rechallenge_clicked_at is None or screens.clock.monotonic()-rechallenge_clicked_at >= 10:
                        if rechallenge_clicks >= 3:
                            screens.navigation_fail('Go to Challenge on Rechallenge did not enter '
                                                    'the arena after three clicks')
                        if go:
                            rechallenge_clicked_at = screens.clock.monotonic()
                            rechallenge_clicks += 1
                            logger.info('Apocalyptic Shadow Rechallenge: click lower-right Go to Challenge '
                                        f'({rechallenge_clicks}/3)')
                            click_wait(go)
                    continue
                if self.handle_tutorial():
                    continue
                if not rechallenge_seen:
                    next_button = AS_BOSS_INFO_NEXT if boss_info else read_boss_info(reader)
                    detail_go = None if next_button else read_node_detail(reader)
                    if next_button or detail_go:
                        detail_seen = True
                        if screens.clock.monotonic() >= next_detail_action:
                            if detail_clicks >= 3:
                                action = 'Next on boss info' if next_button else 'Go to Challenge on node details'
                                screens.navigation_fail(action + ' did not open prep or the arena after three clicks')
                            action = ('boss info: click Next' if next_button
                                      else 'node details: click lower-right Go to Challenge')
                            logger.info(f'Apocalyptic Shadow {action} ({detail_clicks + 1}/3)')
                            next_detail_action = screens.clock.monotonic()+10
                            if detail_go:
                                click_wait(detail_go)
                            else:
                                click_wait(next_button)
                            detail_clicks += 1
                        continue
                if card_node is None and self.abyss_home_check() and screens.clock.monotonic() >= next_home_action:
                    if node is None:
                        return False
                    selected = self.as_selected_stage()
                    if selected == node.index:
                        selected_once = True
                    if not selected_once or (selected is not None and selected != node.index):
                        if screens.clock.monotonic() < next_stage_action:
                            continue
                        if stage_clicks >= 3:
                            screens.navigation_fail('Target stage did not highlight; stop selecting the stage')
                        next_stage_action = screens.clock.monotonic()+10
                        click_wait(node.button)
                        selected_once = True
                        stage_clicks += 1
                    if self.abyss_home_check():
                        selected = self.as_selected_stage()
                        if selected is not None and selected != node.index:
                            continue  # Wait for the next bounded selection attempt; do not start the wrong stage.
                        go = reader.text('前往挑战', AS_CHALLENGE, exact=True)
                        if go:
                            if not self.as_allow_attempt():
                                return False
                            if central_clicks >= 3:
                                screens.navigation_fail('Center Go to Challenge did not leave '
                                                        'the home screen after three clicks')
                            logger.info(f'Stage {node.index} selected; click center Go to Challenge '
                                        f'({central_clicks + 1}/3) '
                                        'without reselecting the stage')
                            next_home_action = screens.clock.monotonic()+10
                            click_wait(go)
                            central_clicks += 1
                        elif central_clicks == 0:
                            card_node = self.as_start_node_card()
                            if card_node is None:
                                return False
                    continue
                if not preserve and self.handle_popup_confirm():
                    continue

    def as_prep_is_star_origin(self) -> bool:
        """
        Whether the current prep screen is a Star Origin stage,
        which has 3 nodes and needs 3 teams, unsupported yet.

        Pages:
            in: PREP_CHECK
        """
        ocr = Ocr(OCR_PREP_TITLE, lang='cn')
        for row in ocr.detect_and_ocr(self.device.image):
            if '星启' in row.ocr_text:
                return True
        return False

    def abyss_resume_prep(self, team1, team2):
        if self.as_prep_is_star_origin():
            raise NavigationError('This Apocalyptic Shadow stage requires three teams; not changing teams or starting')
        return super().abyss_resume_prep(team1, team2)

    def abyss_prep_stage(self, node, team1_preset=1, team2_preset=2) -> bool:
        """
        Returns:
            bool: False if the stage could not be entered or is unsupported

        Pages:
            in: page_apocalyptic_shadow
            out: loading screen towards in-dungeon map if True,
                page_apocalyptic_shadow if False
        """
        if not self.as_stage_enter(node):
            return False
        if self._as_resume_direct:
            return True
        self.device.screenshot()
        if self.as_prep_is_star_origin():
            if hasattr(self, "_abyss_unsupported"):
                self._abyss_unsupported.append(node.index)
            logger.warning(f'{node} is a star-origin stage that needs 3 teams, '
                           f'cannot use normal prep, skip')
            self.abyss_exit_prep(self.abyss_home_check, skip_first_screenshot=True)
            return False
        self.abyss_prep_teams_and_enter(team1_preset=team1_preset, team2_preset=team2_preset)
        return True
