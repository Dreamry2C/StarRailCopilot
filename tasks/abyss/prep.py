"""
Stage-prep helpers shared by the abyss modes.

The prep screen of all three modes shares the same structure: a left
character picker (with a preset-team tab at fixed position), two team
rows on the right (one per node/half), an optional per-node effect slot
(buff in Pure Fiction, axiom in Apocalyptic Shadow, none in Memory of
Chaos), and an enter button at the bottom right. Only coordinates and
the enter button differ, subclasses bind them via class attributes.
"""
import cv2
import numpy as np

from module.base.button import ClickButton
from module.base.timer import Timer
from module.base.utils import crop, rgb2luma
from module.exception import RequestHumanTakeover
from module.logger import logger
from tasks.abyss.assets.assets_abyss_prep import (
    EQUIP_EFFECT,
    PREP_CHECK,
    TAB_PRESET_CHECK,
    TAB_PRESET_CLICK
)
from tasks.abyss.nav import AbyssNav
from tasks.pure_fiction.assets.assets_pure_fiction_prep import ORIGIN_EMPTY_EFFECT
from tasks.abyss.reader import label, unique

# First effect card on the buff/axiom selection screen, same in PF and AS
EFFECT_CARD_1 = ClickButton((760, 150, 1140, 225), name='EFFECT_CARD_1')
# Preset blocks in the preset team tab, top to bottom.
# Click the portrait strip of the block, the title row is not reliable
PRESET_BLOCK = {
    1: ClickButton((60, 175, 460, 265), name='PRESET_1'),
    2: ClickButton((60, 348, 460, 438), name='PRESET_2'),
    3: ClickButton((60, 520, 460, 610), name='PRESET_3'),
}
# Preset rows repeat at a fixed pitch, three rows fit the panel viewport
PRESET_ROW_PITCH = 172
PRESET_PANEL = (30, 140, 460, 690)


# Strip of the panel used to measure scroll distance. Taken low enough
# that after a one-row drag it still lands inside the panel viewport
PRESET_SHIFT_STRIP = (30, 380, 460, 500)


def abyss_panel_shift(before_strip, after_image) -> int:
    """
    How many pixels the preset panel content moved up between two frames.

    Args:
        before_strip: crop of the panel at PRESET_SHIFT_STRIP before the drag
        after_image: the full frame after the drag

    Returns:
        int: upward shift in pixels, 0 when the strip cannot be located
    """
    panel = crop(after_image, PRESET_PANEL, copy=False)
    res = cv2.matchTemplate(panel, before_strip, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)
    if max_val < 0.60:
        return 0
    found_y = PRESET_PANEL[1] + max_loc[1]
    return PRESET_SHIFT_STRIP[1] - found_y


def empty_effect_center(image, area):
    """Locate the bright centered cross without depending on the slot background."""
    left, top, right, bottom = area
    offset_x, offset_y = left - 5, top - 5
    frame = rgb2luma(crop(image, (offset_x, offset_y, right + 14, bottom + 14), copy=False))
    cross = np.zeros((25, 25), dtype=np.uint8)
    cross[11:14, 1:-1] = cross[1:-1, 11:14] = 255
    _, similarity, _, (column, row) = cv2.minMaxLoc(cv2.matchTemplate(frame, cross, cv2.TM_CCOEFF_NORMED))
    column, row = column + 12, row + 12
    if (similarity >= .70 and abs(column + offset_x - (left + right) / 2) <= 15
            and abs(row + offset_y - (top + bottom) / 2) <= 18 and frame[row, column] >= 175):
        return column + offset_x, row + offset_y
    return None


def effect_slot_state(image, area):
    left, top, right, bottom = area
    frame = rgb2luma(crop(image, (left - 7, top - 7, right + 16, bottom + 19), copy=False))
    _, _, components, centers = cv2.connectedComponentsWithStats(cv2.inRange(frame, 185, 255))
    if any(40 <= width <= 71 and 38 <= height <= 71 and pixels >= 900
           and abs(center_x - frame.shape[1] / 2) <= 14 and abs(center_y - frame.shape[0] / 2) <= 14
           for (_, _, width, height, pixels), (center_x, center_y) in zip(components[1:], centers[1:])):
        return 'equipped'
    if empty_effect_center(image, area) or pf_origin_empty_effect(crop(image, area)):
        return 'empty'
    return None


def pf_origin_empty_effect(slot):
    template = next(ORIGIN_EMPTY_EFFECT.iter_buttons()).image_luma
    return cv2.matchTemplate(rgb2luma(slot), template, cv2.TM_CCOEFF_NORMED).max() > .87


def read_first_effect(reader, mode, index):

    title = {'PureFiction': '荒腔走板', 'ApocalypticShadow': '终焉公理'}.get(mode)
    help_area = (540, 70, 835, 118)
    node_area = (140, 74, 470, 128)
    equip_area = (945, 632, 1248, 678)
    if title is None or not any(title in label(box) and '选择增益效果' in label(box) and box.score >= .75
                                for box in reader.read(help_area)):
        return None
    ordinal = '一二三'[index - 1]
    if not any(label(box).startswith((f'节点{index}', f'节点{ordinal}')) and box.score >= .72
               for box in reader.read(node_area)):
        return None
    equip = unique(reader.read(equip_area), ('装配效果',), equip_area)
    first_area = (650, 122, 790, 179)
    cards = [box for box in reader.read(first_area) if box.score >= .75 and 2 <= len(label(box)) <= 8]
    if equip is None or len(cards) != 1:
        return None
    return cards[0], equip


class AbyssPrep(AbyssNav):
    # {node_index: ClickButton}, the first member slot of each team row
    TEAM_SLOT = {}
    # {node_index: ClickButton}, a row point without slot semantics (the
    # node number badge / block header). Clicking it focuses the row
    # without selecting a member, member slot clicks select the character
    TEAM_ROW_FOCUS = {}
    # {node_index: (x1, y1, x2, y2)}, strip over the 4 member slots.
    # Bright portraits when filled (luma std 60-90), dark placeholder
    # circles when empty (std ~21), dimmed unfocused filled rows ~44
    TEAM_ROW_SLOTS = {}
    TEAM_FILLED_STD = 33
    TEAM_PRESET_STRICT = False
    # {node_index: ClickButton} or empty dict when the mode has no effect slot
    EFFECT_SLOT = {}
    # ButtonWrapper, the enter button at the bottom right of the prep screen
    ENTER_BUTTON = None

    # Which node row our clicks last focused, None when unknown. Clicking a
    # team slot of an unfocused row only focuses the row, but clicking the
    # slot of an already-focused row acts on the member itself
    _abyss_focused_node = None
    _pf_origin_active = False

    def abyss_before_enter(self):
        pass

    def _abyss_preset_scroll_top(self):
        for _ in range(2):
            self.device.swipe((240, 240), (240, 620), name='PRESET_SCROLL_TOP')
            self.wait_until_stable(PRESET_PANEL)

    def _abyss_click_preset(self, preset: int) -> bool:
        """
        Click a preset block in the preset tab. The top 3 rows are visible
        after scrolling to the top, lower presets are reached by dragging
        row by row, measuring the actual scroll distance from the frames
        (the list scrolls freely, nominal drag distances drift).

        Pages:
            in: PREP_CHECK with the preset tab open
        """
        if not 1 <= preset <= 12:
            if self.TEAM_PRESET_STRICT:
                return False
            logger.warning(f'Invalid preset {preset}, fallback to 1')
            preset = 1
        self._abyss_preset_scroll_top()
        if preset in PRESET_BLOCK:
            return self._abyss_click_prep_button(PRESET_BLOCK[preset])

        offset = 0
        left, first_top, right, first_bottom = PRESET_BLOCK[1].button
        last_top = PRESET_BLOCK[3].button[1]
        height = first_bottom - first_top
        for _ in range(14):
            target_top = first_top + (preset - 1) * PRESET_ROW_PITCH - offset
            if target_top <= last_top:
                if target_top < PRESET_PANEL[1]:
                    logger.warning(f'Preset {preset} scrolled past, list shorter than expected')
                    break
                button = ClickButton((left, target_top, right, target_top + height), name=f'PRESET_{preset}')
                return self._abyss_click_prep_button(button)
            self.device.screenshot()
            before = crop(self.device.image, PRESET_SHIFT_STRIP, copy=True)
            self.device.swipe((240, 520), (240, 520 - PRESET_ROW_PITCH), name='PRESET_SCROLL')
            self.wait_until_stable(PRESET_PANEL)
            self.device.screenshot()
            shift = abyss_panel_shift(before, self.device.image)
            if shift < 8:
                logger.warning(f'Preset list bottom reached before preset {preset}')
                break
            offset += shift
        if not self.TEAM_PRESET_STRICT:
            logger.warning(f'Cannot reach preset {preset}, fallback to the last visible row')
            self.device.click(PRESET_BLOCK[3])
        return False

    def abyss_team_filled(self, node_index: int) -> bool:
        """
        Whether the 4 member slots of a team row show character portraits.
        Call after device.screenshot().
        """
        luma = rgb2luma(crop(self.device.image, self.TEAM_ROW_SLOTS[node_index], copy=False))
        return float(luma.std()) > self.TEAM_FILLED_STD

    def abyss_set_team(self, node_index: int, preset: int) -> bool:
        # Overlays can interrupt a wait but cannot reset the overall team selection deadline.
        with self.abyss_screens.navigation(120):
            return self._abyss_set_team(node_index, preset)

    def _abyss_prep_button_ready(self, button):
        return True

    def _abyss_click_prep_button(self, button):
        if not self._abyss_prep_button_ready(button):
            return False
        self.device.click(button)
        return True

    def _abyss_set_team(self, node_index: int, preset: int) -> bool:
        """
        Apply an in-game preset team to the given node, verify the slots
        actually got filled and retry, clicks during the node-focus animation
        can be swallowed by the game.

        Pages:
            in: PREP_CHECK
            out: PREP_CHECK, with character picker panel open, team applied
        """
        logger.info(f'Set team for node {node_index} with preset {preset}')
        slot = self.TEAM_SLOT[node_index]

        for trial in range(3):
            # Focus the row via its header badge, which has no slot
            # semantics. If the header click did not take (the preset then
            # lands on the wrong node and the team stays empty), later
            # trials fall back to the proven member-slot click
            if trial == 0:
                focus = self.TEAM_ROW_FOCUS.get(node_index, slot)
            else:
                focus = slot

            # Open character picker
            clock = self.abyss_screens.clock
            timeout_at = clock.monotonic()+(4 if focus is not slot else 15)
            picker_open = False
            while 1:
                self.device.screenshot()
                if self.handle_abyss_popup():
                    self._abyss_focused_node = None
                    timeout_at = clock.monotonic()+(4 if focus is not slot else 15)
                    continue
                # Preset tab visible in either state means picker is open
                if self.match_template_luma(TAB_PRESET_CLICK) or self.match_template_color(TAB_PRESET_CHECK):
                    picker_open = True
                    break
                if clock.monotonic() >= timeout_at:
                    logger.warning('Team selection did not open; click a member slot instead')
                    break
                if self.appear(PREP_CHECK, interval=2):
                    self.device.click(focus)
                    self._abyss_focused_node = node_index
                    continue

            if not picker_open:
                continue  # Do not wait for or click presets before the selection panel opens.

            # Focus this node only when another row is focused,
            # wait out the focus animation
            if self._abyss_focused_node != node_index or trial > 0:
                self.device.click(focus)
                self._abyss_focused_node = node_index
                self.device.sleep((0.6, 0.8))

            # Switch to preset tab
            preset_open = False
            timeout = Timer(15, count=5).start()
            while 1:
                self.device.screenshot()
                if self.handle_abyss_popup():
                    # Focusing a row can open the mechanics intro; refocus after closing it.
                    self._abyss_focused_node = None
                    self.device.click(focus)
                    self._abyss_focused_node = node_index
                    self.device.sleep((0.6, 0.8))
                    timeout.reset()
                    continue
                if self.match_template_color(TAB_PRESET_CHECK):
                    preset_open = True
                    break
                if timeout.reached():
                    logger.warning('abyss_set_team preset tab timeout')
                    break
                if self.match_template_luma(TAB_PRESET_CLICK, interval=2):
                    self._abyss_click_prep_button(TAB_PRESET_CLICK)
                    continue

            if not preset_open:
                continue

            # Apply preset and verify
            self._abyss_click_preset(preset)
            self.device.sleep((0.8, 1.0))
            self.device.screenshot()
            if self.handle_abyss_popup():
                self._abyss_focused_node = None
                continue
            if self.abyss_team_filled(node_index):
                logger.info(f'Team of node {node_index} filled')
                return True
            logger.warning(f'Team of node {node_index} not filled after applying preset, trial {trial + 1}')

        logger.warning(f'Failed to fill team of node {node_index}')
        return False

    def _abyss_effect_slot(self, node_index):
        return self.EFFECT_SLOT[node_index]

    def _abyss_effect_badge(self, node_index: int):
        return crop(self.device.image, self._abyss_effect_slot(node_index).area)

    def _abyss_prepare_effect_slot(self):
        pass

    def _abyss_wait_effect_screen(self, node_index):
        return True

    def _abyss_after_effect_slot_click(self, node_index):
        return None

    def _abyss_effect_finished(self, node_index):
        return any(effect_slot_state(image, self._abyss_effect_slot(node_index).area) == 'equipped'
                   for image in self._abyss_effect_verification_frames())

    def _abyss_effect_verification_frames(self):
        for _ in range(7):
            self.device.sleep(.5)
            self.device.screenshot()
            if self.appear(PREP_CHECK) and not self.appear(EQUIP_EFFECT):
                yield self.device.image

    def _abyss_verify_on_equip_click(self, node_index):
        return None

    def abyss_set_effect(self, node_index: int, skip_first_screenshot=True) -> bool:
        with self.abyss_screens.navigation(90):
            return self._abyss_set_effect(node_index, skip_first_screenshot)

    def _abyss_set_effect(self, node_index: int, skip_first_screenshot=True) -> bool:
        """
        Keep a verified effect or equip the first buff/axiom for the given node.

        Pages:
            in: PREP_CHECK
            out: PREP_CHECK, effect equipped
        """
        if not self.EFFECT_SLOT:
            return True
        logger.info(f'Set effect for node {node_index}')
        slot_clicked = False
        selector_ready = False
        interval = Timer(2)
        timeout = Timer(20, count=10).start()
        # Enter effect selection screen
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if self.handle_abyss_popup():
                timeout.reset()
                interval.clear()
                continue
            if self.appear(EQUIP_EFFECT):
                if not slot_clicked:
                    return False
                logger.info('Effect selection screen entered')
                break
            if timeout.reached():
                logger.warning('abyss_set_effect enter timeout')
                return False
            if self.appear(PREP_CHECK) and interval.reached():
                self._abyss_prepare_effect_slot()
                if not self._pf_origin_active:
                    state = effect_slot_state(self.device.image, self._abyss_effect_slot(node_index).area)
                    if state == 'equipped':
                        return True
                    if state != 'empty':
                        logger.warning(f'Abyss: effect slot {node_index} not recognized; leave it unchanged')
                        return False
                slot = self._abyss_effect_slot(node_index)
                if center := empty_effect_center(self.device.image, slot.area):
                    column, row = center
                    slot = ClickButton((column - 5, row - 5, column + 5, row + 5), name=slot.name)
                self.device.click(slot)
                slot_clicked = True
                ready = self._abyss_after_effect_slot_click(node_index)
                if ready is not None:
                    if not ready:
                        logger.warning(f'Could not verify the effect selector for node {node_index}')
                        return False
                    selector_ready = True
                    logger.info('Effect selection screen entered')
                    break
                interval.reset()

        # Select first card then equip
        selected = False
        equip_clicked = False
        interval.clear()
        timeout = Timer(20, count=10).start()
        while 1:
            if not selector_ready:
                self.device.screenshot()
            selector_ready = False

            if self.handle_abyss_popup():
                selected = False
                interval.clear()
                timeout.reset()
                continue
            if self.appear(PREP_CHECK) and not self.appear(EQUIP_EFFECT):
                if not equip_clicked:
                    logger.warning(f'Effect selection closed before equipping node {node_index}')
                    return False
                if not self._abyss_effect_finished(node_index):
                    return False
                logger.info(f'Effect equipped for node {node_index}')
                return True
            if timeout.reached():
                logger.warning('abyss_set_effect equip timeout')
                return False
            if self.appear(EQUIP_EFFECT) and interval.reached():
                if not self._abyss_wait_effect_screen(node_index):
                    return False
                reader = self.abyss_screens.reader
                verify_selector = not self._pf_origin_active
                effect = read_first_effect(reader, self.abyss_mode, node_index) if verify_selector else None
                if verify_selector and effect is None:
                    return False
                if not selected:
                    if verify_selector:
                        reader.click(effect[0])
                    else:
                        self.device.click(EFFECT_CARD_1)
                    selected = True
                    self.device.sleep((0.3, 0.5))
                    self.device.screenshot()
                    if self.handle_abyss_popup():
                        selected = False
                        timeout.reset()
                        continue
                    if not self._abyss_wait_effect_screen(node_index):
                        return False
                    if verify_selector and (effect := read_first_effect(reader, self.abyss_mode, node_index)) is None:
                        return False
                if verify_selector:
                    reader.click(effect[1])
                else:
                    self.device.click(EQUIP_EFFECT)
                verified = self._abyss_verify_on_equip_click(node_index)
                if verified is not None:
                    if verified:
                        logger.info(f'Effect equipped for node {node_index}')
                    return verified
                equip_clicked = True
                interval.reset()

    def abyss_enter_dungeon(self, skip_first_screenshot=True):
        with self.abyss_screens.navigation(60):
            return self._abyss_enter_dungeon(skip_first_screenshot)

    def _abyss_enter_dungeon(self, skip_first_screenshot=True):
        """
        Click the enter button and wait until leaving the prep screen.

        Pages:
            in: PREP_CHECK
            out: loading screen towards in-dungeon map

        Raises:
            RequestHumanTakeover: If blocked by invalid teams
        """
        logger.info('Abyss enter dungeon')
        interval = Timer(3)
        attempts = 0
        timeout = Timer(25, count=10).start()
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if self.handle_abyss_popup():
                timeout.reset()
                interval.clear()
                continue
            if attempts and self.handle_popup_confirm():
                continue
            on_prep = self.appear(PREP_CHECK)
            if attempts and not on_prep:
                logger.info('Left stage prep screen')
                break
            if timeout.reached() or attempts >= 5:
                raise RequestHumanTakeover(
                    'Cannot enter abyss stage, team or effect may be invalid. '
                    'Please check in-game team presets: two presets must exist and must not share characters'
                )
            if not on_prep or (not attempts and self.handle_popup_confirm()):
                continue
            if interval.reached() and self._abyss_prep_button_ready(self.ENTER_BUTTON):
                self.abyss_before_enter()
                self.device.click(self.ENTER_BUTTON)
                attempts += 1
                interval.reset()

    def abyss_prep_teams_and_enter(self, team1_preset=1, team2_preset=2):
        """
        Set teams and effects for both nodes, verify, then enter.

        Pages:
            in: PREP_CHECK
            out: loading screen towards in-dungeon map
        """
        for node_index, preset in [(1, team1_preset), (2, team2_preset)]:
            self.abyss_set_team(node_index, preset)
            if not self.abyss_set_effect(node_index):
                raise RequestHumanTakeover(f'Could not verify an equipped effect for node {node_index}')

        # Final check before entering
        self.device.screenshot()
        self.handle_abyss_popup()
        for node_index in (1, 2):
            if not self.abyss_team_filled(node_index):
                raise RequestHumanTakeover(
                    f'Team of node {node_index} is still empty after applying presets. '
                    f'Check in-game presets: they must exist and must not share characters with each other'
                )
        self.abyss_enter_dungeon()
