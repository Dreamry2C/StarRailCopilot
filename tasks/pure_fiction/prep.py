from contextlib import contextmanager
from dataclasses import dataclass

from module.base.button import ClickButton
from module.base.timer import Timer
from module.base.utils import crop, rgb2luma
from module.logger import logger
from tasks.abyss.assets.assets_abyss_prep import EQUIP_EFFECT, PREP_CHECK, TAB_PRESET_CHECK, TAB_PRESET_CLICK
from tasks.abyss.origin import PRESET_CONFLICT, team_intact
from tasks.abyss.prep import pf_origin_empty_effect
from tasks.abyss.reader import NavigationError, normalize
from tasks.abyss.stage import AbyssStageNode
from tasks.pure_fiction.assets.assets_pure_fiction_prep import ENTER_STORY, ORIGIN_PICKER_CLOSE
from tasks.pure_fiction.ui import PureFictionUI


ORIGIN_LABELS = (600, 166, 900, 555)
ORIGIN_HEADING = (490, 50, 825, 100)
ORIGIN_PICKER = (0, 82, 480, 178)
ORIGIN_ROWS = {1: ('节点一', 203), 2: ('节点二', 365), 3: ('节点三', 527)}
ORIGIN_CIRCLES = (197, 265, 332, 400)
ORIGIN_EFFECT_X = 479
ORIGIN_EFFECT_NODE = (220, 77, 330, 129)
ORIGIN_EQUIPPED_TOAST = (545, 140, 730, 179)
PREP_TITLE = (63, 28, 151, 70)
PREP_POLL_INTERVAL = .5
PREP_ENTER_TIMEOUT = 10
PREP_ACTION_TIMEOUT = 5


def pf_prep_visible(image):
    """A luma match alone also detects the translucent prep title during a fade."""
    return (PREP_CHECK.match_template_luma(image)
            and (rgb2luma(crop(image, PREP_TITLE, copy=False)) >= 150).mean() >= .05)


def pf_origin_labels(reader):
    boxes = reader.read(ORIGIN_LABELS)
    return [[box for box in boxes if normalize(box.source) == label and box.score >= .80
             and abs(box.center[1] - expected_y) <= 24] for label, expected_y in ORIGIN_ROWS.values()]


@dataclass(frozen=True)
class OriginPrepLayout:
    picker: bool
    anchors: tuple

    def row(self, node):
        return self.anchors[node - 1]

    def agrees_with(self, other):
        return self.picker == other.picker and all(
            abs(left - next_left) <= 2 and abs(row - next_row) <= 2
            for (left, row), (next_left, next_row) in zip(self.anchors, other.anchors))


def pf_origin_layout(reader, labels=None):
    """Measure every row from its label; determine picker visibility independently."""
    if not PREP_CHECK.match_template_luma(reader.device.image):
        return None
    if labels is None:
        labels = pf_origin_labels(reader)
    if not all(len(matches) == 1 for matches in labels):
        return None
    anchors = tuple((label.left, label.center[1] + 41) for (label,) in labels)
    columns, rows = zip(*anchors)
    if (max(columns) - min(columns) > 10 or max(columns) + ORIGIN_EFFECT_X + 23 > 1280
            or not all(145 <= lower - upper <= 180 for upper, lower in zip(rows, rows[1:]))):
        return None
    panel = {normalize(box.source) for box in reader.read(ORIGIN_PICKER) if box.score >= .75}
    tabs = panel & {'角色列表', '预设编队'}
    if len(tabs) == 2 and '战意机制' not in panel:
        return OriginPrepLayout(True, anchors)
    if not tabs and '战意机制' in panel:
        return OriginPrepLayout(False, anchors)
    return None



def pf_origin_effect_icon(slot):
    """Return the center of a non-empty effect slot, independent of the card chosen."""
    badge = slot[8:-8, 8:-8]
    if not pf_origin_empty_effect(slot) and rgb2luma(badge).std() >= 12:
        return badge
    return None


class PureFictionPrep(PureFictionUI):
    # Stage prep screen, two team rows (node 1 / node 2)
    # Each row: trial character + 4 member slots + 1 buff slot
    TEAM_SLOT = {
        1: ClickButton((867, 452, 915, 488), name='TEAM_1_SLOT'),
        2: ClickButton((867, 547, 915, 583), name='TEAM_2_SLOT'),
    }
    # Node number badges left of the rows, clicking focuses without
    # selecting a member
    TEAM_ROW_FOCUS = {
        1: ClickButton((534, 452, 568, 505), name='TEAM_1_FOCUS'),
        2: ClickButton((534, 547, 568, 600), name='TEAM_2_FOCUS'),
    }
    TEAM_ROW_SLOTS = {
        1: (920, 448, 1160, 492),
        2: (920, 543, 1160, 587),
    }
    EFFECT_SLOT = {
        1: ClickButton((1174, 448, 1218, 492), name='BUFF_1_SLOT'),
        2: ClickButton((1174, 543, 1218, 587), name='BUFF_2_SLOT'),
    }
    ENTER_BUTTON = ENTER_STORY
    _pf_origin_active = False

    @contextmanager
    def pf_origin_controls(self):
        previous = self.TEAM_PRESET_STRICT, self._abyss_focused_node
        self.TEAM_PRESET_STRICT, self._abyss_focused_node = True, None
        self._pf_origin_active = True
        try:
            yield
        finally:
            self.TEAM_PRESET_STRICT, self._abyss_focused_node = previous
            self._pf_origin_active = False

    def pf_origin_portraits(self, node, layout=None):
        layout = layout or self.pf_origin_layout()
        if layout is None:
            return []
        left, row = layout.row(node)
        return [rgb2luma(crop(self.device.image, (column - 16, row - 16, column + 16, row + 16)))
                for column in (left + offset for offset in ORIGIN_CIRCLES)]

    def pf_origin_layout(self):
        return pf_origin_layout(self.abyss_screens.reader)

    def _pf_prep_frames(self, timeout):
        clock = self.abyss_screens.clock
        until = clock.monotonic() + timeout
        while True:
            yield
            if clock.monotonic() + PREP_POLL_INTERVAL > until:
                return
            self.device.sleep(PREP_POLL_INTERVAL)
            self.device.screenshot()
            if clock.monotonic() > until:
                return

    def _pf_prep_visible(self):
        return pf_prep_visible(self.device.image) and not self.appear(EQUIP_EFFECT)

    def pf_origin_stable_layouts(self, picker=None):
        """Yield only opaque prep layouts with the same anchors on consecutive frames."""
        previous = None
        for _ in self._pf_prep_frames(PREP_ACTION_TIMEOUT):
            layout = self.pf_origin_layout() if self._pf_prep_visible() else None
            if layout and self.abyss_screens.reader.text('已装配', ORIGIN_EQUIPPED_TOAST):
                layout = None
            if previous and layout and (picker is None or layout.picker == picker) and previous.agrees_with(layout):
                yield layout
            previous = layout

    def pf_wait_prep_layout(self):
        reader = self.abyss_screens.reader
        saw_origin = False
        previous = None
        for _ in self._pf_prep_frames(PREP_ENTER_TIMEOUT):
            layout = None
            if self._pf_prep_visible():
                labels = pf_origin_labels(reader)
                saw_origin = saw_origin or any(labels) or any('星启' in box.source for box in reader.read(ORIGIN_HEADING))
                if saw_origin:
                    if not reader.text('已装配', ORIGIN_EQUIPPED_TOAST):
                        layout = pf_origin_layout(reader, labels)
                elif self.appear(ENTER_STORY):
                    layout = 2
            if layout == 2 and previous == 2:
                return 2
            if (isinstance(layout, OriginPrepLayout) and isinstance(previous, OriginPrepLayout)
                    and previous.agrees_with(layout)):
                return 3
            previous = layout
        raise NavigationError('Pure Fiction prep rows could not be verified on two stable frames')

    def pf_origin_wait_layout(self, picker=None):
        layout = next(self.pf_origin_stable_layouts(picker), None)
        if layout is None:
            raise NavigationError('Pure Fiction prep layout could not be verified on two stable frames')
        return layout

    def abyss_team_filled(self, node_index):
        if self._pf_origin_active:
            portraits = self.pf_origin_portraits(node_index)
            return bool(portraits) and all(portrait.std() > 33 for portrait in portraits)
        return super().abyss_team_filled(node_index)

    def pf_origin_team_button(self, node_index):
        layout = self.pf_origin_layout()
        if layout is None:
            raise NavigationError('Pure Fiction team picker layout could not be verified')
        left, row = layout.row(node_index)
        portraits = self.pf_origin_portraits(node_index, layout)
        column = next((left + offset for portrait, offset in zip(portraits, ORIGIN_CIRCLES)
                       if portrait.std() <= 33), left + ORIGIN_CIRCLES[0] + 34)
        return ClickButton((column - 3, row - 6, column + 3, row + 6), name=f'PF_ORIGIN_TEAM_{node_index}')

    def _abyss_focus_team(self, node_index):
        self.pf_origin_wait_layout()
        self.device.click(self.pf_origin_team_button(node_index))

    def _abyss_team_focus_ready(self, node_index):
        image = self.device.image
        layout = self.pf_origin_layout()
        if not layout or not layout.picker:
            return False
        left, row = layout.row(node_index)
        top = row - 102
        brightness = rgb2luma(image[top - 2:top + 4, left + 80:left + 445]).mean(axis=1).max()
        return brightness > 190

    def _abyss_prepare_preset(self, node_index):
        return any(self._abyss_team_focus_ready(node_index) and self.match_template_color(TAB_PRESET_CHECK)
                   for _ in self.pf_origin_stable_layouts(picker=True))

    def _abyss_prep_button_ready(self, button):
        if self._pf_origin_active:
            if button is self.ENTER_BUTTON:
                self.pf_origin_verify_entry()
            else:
                return self._abyss_prepare_preset(self._abyss_focused_node)
        return super()._abyss_prep_button_ready(button)

    def _abyss_set_team(self, node_index, preset):
        if not self._pf_origin_active:
            return super()._abyss_set_team(node_index, preset)
        logger.info(f'Set team for node {node_index} with preset {preset}')
        self._abyss_focus_team(node_index)
        self._abyss_focused_node = node_index
        for _ in self.pf_origin_stable_layouts(picker=True):
            if not self._abyss_team_focus_ready(node_index):
                continue
            if self.match_template_color(TAB_PRESET_CHECK):
                break
            if self.match_template_luma(TAB_PRESET_CLICK):
                self.device.click(TAB_PRESET_CLICK)
                if not self._abyss_prepare_preset(node_index):
                    return False
                break
        else:
            logger.warning(f'Could not verify the Pure Fiction team picker for node {node_index}')
            return False
        if not self._abyss_click_preset(preset):
            return False
        for _ in self.pf_origin_stable_layouts():
            if self.abyss_team_filled(node_index):
                logger.info(f'Team of node {node_index} verified full after selecting preset {preset}')
                return True
        return False

    def _abyss_prepare_effect_slot(self):
        if self._pf_origin_active:
            self.pf_origin_wait_layout()

    def _abyss_set_effect(self, node_index, skip_first_screenshot=True):
        if self._pf_origin_active:
            self.pf_origin_wait_layout()
            if self.pf_origin_effect_verified(node_index):
                logger.info(f'Effect already equipped for Pure Fiction node {node_index}')
                return True
            if not pf_origin_empty_effect(self._abyss_effect_badge(node_index)):
                return False
        return super()._abyss_set_effect(node_index, skip_first_screenshot)

    def _abyss_effect_slot(self, node_index):
        if not self._pf_origin_active:
            return super()._abyss_effect_slot(node_index)
        layout = self.pf_origin_layout()
        if layout is None:
            raise NavigationError('Pure Fiction effect slot layout could not be verified')
        left, row = layout.row(node_index)
        column = left + ORIGIN_EFFECT_X
        area = (column - 23, row - 23, column + 23, row + 23)
        return ClickButton(area, button=(column - 7, row - 7, column + 7, row + 7),
                           name=f'PF_ORIGIN_EFFECT_{node_index}')

    def _abyss_effect_screen_ready(self, node_index):
        return self.appear(EQUIP_EFFECT) and any(
            normalize(box.source) in (f'节点{node_index}', f'节点{"一二三"[node_index - 1]}')
            for box in self.abyss_screens.reader.read(ORIGIN_EFFECT_NODE))

    def _abyss_wait_effect_screen(self, node_index):
        if not self._pf_origin_active:
            return super()._abyss_wait_effect_screen(node_index)
        previous = False
        for _ in self._pf_prep_frames(PREP_ACTION_TIMEOUT):
            ready = not pf_prep_visible(self.device.image) and self._abyss_effect_screen_ready(node_index)
            if previous and ready:
                return True
            previous = ready
        return False

    def _abyss_after_effect_slot_click(self, node_index):
        if self._pf_origin_active:
            return self._abyss_wait_effect_screen(node_index)
        return super()._abyss_after_effect_slot_click(node_index)

    def _abyss_effect_finished(self, node_index):
        if not self._pf_origin_active:
            return super()._abyss_effect_finished(node_index)
        for _ in self.pf_origin_stable_layouts():
            if self.pf_origin_effect_verified(node_index):
                return True
        logger.warning(f'abyss_set_effect verification timeout for Pure Fiction node {node_index}')
        return False

    def _abyss_verify_on_equip_click(self, node_index):
        if self._pf_origin_active:
            return self._abyss_effect_finished(node_index)
        return super()._abyss_verify_on_equip_click(node_index)

    def pf_origin_effect_verified(self, node_index):
        return pf_origin_effect_icon(self._abyss_effect_badge(node_index)) is not None

    def pf_origin_close_picker(self):
        for layout in self.pf_origin_stable_layouts():
            if not layout.picker:
                return
            if self.match_template_luma(ORIGIN_PICKER_CLOSE):
                self.device.click(ORIGIN_PICKER_CLOSE)
                self.pf_origin_wait_layout(picker=False)
                return
        raise NavigationError('Could not verify the Pure Fiction picker collapse control')

    def pf_origin_verify_entry(self):
        for _ in self.pf_origin_stable_layouts(picker=False):
            if (all(self.abyss_team_filled(node) and self.pf_origin_effect_verified(node) for node in ORIGIN_ROWS)
                    and self.abyss_screens.reader.text('进入故事', ENTER_STORY.button, exact=True)):
                return
        raise NavigationError('Could not verify all Pure Fiction teams, effects, and Enter Story')

    def pf_prepare_origin_teams(self, team1, team2, team3, *, enter=False, editor=False):
        try:
            presets = (int(team1), int(team2), int(team3))
        except (TypeError, ValueError) as exc:
            raise NavigationError('Pure Fiction preset numbers could not be read') from exc
        if len(set(presets)) != len(ORIGIN_ROWS) or not all(1 <= preset <= 12 for preset in presets):
            raise NavigationError('Select three distinct Pure Fiction presets between 1 and 12 '
                                       'with no shared characters')
        logger.info('Pure Fiction Star Origin: prepare three teams and three effects')

        with self.pf_origin_controls():
            verified = {}
            for node, preset in zip(ORIGIN_ROWS, presets):
                if not self.abyss_set_team(node, preset) or not self.abyss_team_filled(node):
                    raise NavigationError(PRESET_CONFLICT)
                layout = self.pf_origin_wait_layout()
                if any(not self.abyss_team_filled(index)
                       or not team_intact(team, self.pf_origin_portraits(index, layout))
                       for index, team in verified.items()):
                    raise NavigationError(PRESET_CONFLICT)
                verified[node] = self.pf_origin_portraits(node, layout)
            if not editor:
                self.pf_origin_close_picker()
            for node in ORIGIN_ROWS:
                if not self.abyss_set_effect(node):
                    raise NavigationError(f'Could not verify an equipped effect for Pure Fiction node {node}')
            if not editor:
                self.pf_origin_close_picker()
            if enter:
                self.pf_origin_verify_entry()
                self.abyss_enter_dungeon()

    def pf_prep_origin(self, team1, team2):
        self.pf_prepare_origin_teams(team1, team2, self.config.AbyssTeam_Team3Preset, enter=True)

    def abyss_resume_prep(self, team1, team2):
        if self.pf_wait_prep_layout() == 3:
            self.pf_prep_origin(team1, team2)
        else:
            super().abyss_resume_prep(team1, team2)

    def pf_stage_enter(self, node: AbyssStageNode, skip_first_screenshot=True):
        """Open and identify the stage prep layout."""
        logger.hr(f'Pure fiction stage enter: {node}', level=2)
        interval = Timer(3)
        timeout = Timer(20, count=10).start()
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if self.handle_abyss_popup():
                continue
            if self.appear(PREP_CHECK):
                logger.info('Stage prep detected; waiting for a stable layout before using controls')
                self._abyss_focused_node = None
                break
            if timeout.reached():
                logger.warning('pf_stage_enter timeout, rescan stages')
                nodes = self.abyss_scan_stages()
                match = [n for n in nodes if n.index == node.index]
                if not match:
                    raise NavigationError(f'Stage {node.index} not found on stage map')
                node = match[0]
                timeout.reset()
            if interval.reached():
                self.device.click(node.button)
                interval.reset()

        return self.pf_wait_prep_layout()

    def abyss_prep_stage(self, node, team1_preset=1, team2_preset=2) -> bool:
        """
        Set up teams using the detected prep layout before entering the story.

        Pages:
            in: page_pure_fiction
            out: loading screen towards in-dungeon map
        """
        if self.pf_stage_enter(node) == 3:
            if getattr(self, '_abyss_normal_only', False):
                raise NavigationError('Abyss: expected normal Pure Fiction prep, not Star Origin')
            self.pf_prep_origin(team1_preset, team2_preset)
        else:
            self.abyss_prep_teams_and_enter(team1_preset=team1_preset, team2_preset=team2_preset)
        return True
