"""Verify and enter the last stage of Star Origin mode."""
from dataclasses import dataclass
from functools import lru_cache
import re

import cv2

from module.base.button import ClickButton
from module.base.utils import load_image, rgb2luma
from module.logger import logger
from tasks.abyss.assets.assets_abyss_prep import TAB_PRESET_CHECK
from tasks.abyss.guide import MODE_TITLES
from tasks.abyss.prep import effect_slot_state, empty_effect_center, read_first_effect
from tasks.abyss.reader import NavigationError, control, inside, label, unique, wait_consecutive


TOGGLES = {
    'MemoryOfChaos': (870, 120, 1130, 205),
    'PureFiction': (870, 120, 1130, 205),
    'ApocalypticShadow': (525, 440, 755, 510),
}
SIDE_CARDS = ((895, 211, 1265, 321), (895, 321, 1265, 429), (895, 429, 1265, 538))
BOTTOM_CARDS = ((158, 510, 485, 624), (490, 510, 808, 624), (810, 510, 1125, 624))
NORMAL, ORIGIN = '常规模式', '星启模式'
EDITOR_HEADER = (510, 38, 760, 112)
EDITOR_ROWS = (680, 145, 885, 565)
EDITOR_TABS = (0, 72, 475, 135)
EDITOR_CONFIRM = (850, 628, 1245, 688)
DETAIL_HEADER = (464, 65, 840, 127)
DETAIL_MODE = (125, 72, 310, 148)
DETAIL_CHANGE = (1115, 581, 1255, 628)
DETAIL_GO = (910, 629, 1245, 693)
AS_CHANGE = (1050, 444, 1240, 504)
AS_FRESH_GO = (535, 529, 745, 586)
AS_FRESH_STAGE = (869, 618, 1034, 666)
PREP_MODE = (65, 10, 245, 70)
FULL_START = {'MemoryOfChaos': '混沌回忆', 'PureFiction': '进入故事', 'ApocalypticShadow': '前往挑战'}
PRESET_CONFLICT = 'Team presets must not share characters'


def read_toggle(reader, mode):
    area = TOGGLES[mode]
    return control(reader, area, NORMAL, ORIGIN)


@dataclass(frozen=True)
class OriginCard:
    """A verified Star Origin node and its action button."""
    index: int
    defeated: bool
    button: object
    fresh: bool = False


def editor_tabs(reader):
    tabs = reader.read(EDITOR_TABS)
    return all(unique(tabs, (text,), EDITOR_TABS) for text in ('角色列表', '预设编队'))


def read_team_rows(reader):
    rows = reader.read(EDITOR_ROWS)
    anchors = [unique(rows, (f'节点{ordinal}',), EDITOR_ROWS) for ordinal in '一二三']
    if not all(anchors):
        return None
    centers = tuple(box.center for box in anchors)
    if not all(145 <= lower[1] - upper[1] <= 177 and abs(lower[0] - upper[0]) <= 12
               for upper, lower in zip(centers, centers[1:])):
        return None
    return centers


def read_editor(reader):
    if control(reader, EDITOR_HEADER, ORIGIN) is None:
        return None
    return read_team_rows(reader) if editor_tabs(reader) else None


def read_full_prep(reader, mode):
    if control(reader, EDITOR_HEADER, ORIGIN) is None:
        return None
    header = reader.read(PREP_MODE)
    if not (unique(header, (MODE_TITLES[mode],), PREP_MODE) and unique(header, ('编队',), PREP_MODE)):
        return None
    start = control(reader, EDITOR_CONFIRM, FULL_START[mode])
    if start is None:
        return None
    if mode == 'ApocalypticShadow':
        areas = tuple((709, 226 + offset, 830, 267 + offset) for offset in (0, 162, 324))
        status = [control(reader, area, '尚未挑战') for area in areas]
        if not all(status):
            return None
        rows = tuple((box.center[0], box.center[1] - 2) for box in status)
    else:
        rows = read_team_rows(reader)
        if rows is None:
            return None
        rows = tuple((column, row + 41) for column, row in rows)
    return rows, start


def read_as_fresh_go(reader):
    status = control(reader, AS_FRESH_STAGE, '04尚未挑战')
    if status is None:
        stage = reader.read(AS_FRESH_STAGE)
        status = unique(stage, ('04',), AS_FRESH_STAGE) and unique(stage, ('尚未挑战',), AS_FRESH_STAGE)
    if status:
        return control(reader, AS_FRESH_GO, '前往挑战')
    return None


@lru_cache(maxsize=1)
def empty_member_template():
    return load_image('./assets/mask/MASK_ABYSS_EMPTY_MEMBER.png')


def member_columns(mode, column):
    offsets = (152, 220, 287, 355) if mode == 'ApocalypticShadow' else (230, 297, 365, 432)
    return tuple(column + offset for offset in offsets)


def member_patches(image, mode, anchor):
    column, row = anchor
    return tuple(rgb2luma(image[row - 13:row + 14, center - 13:center + 14])
                 for center in member_columns(mode, column))


def member_empty(patch):
    return cv2.matchTemplate(patch, empty_member_template(), cv2.TM_CCOEFF_NORMED).max() >= .86


def team_intact(previous, current):
    return len(previous) == len(current) == 4 and all(
        cv2.matchTemplate(new, old[3:-3, 3:-3], cv2.TM_CCOEFF_NORMED).max() >= .74
        for old, new in zip(previous, current))


def detail_control(reader, index, purpose):
    if control(reader, DETAIL_MODE, ORIGIN) is None:
        return None
    pattern = f'^节点[{"一二三"[index - 1]}{index}].+'
    if not any(box.score >= .75 and re.match(pattern, label(box)) for box in reader.read(DETAIL_HEADER)):
        return None
    area, text = (DETAIL_CHANGE, '更换编队') if purpose == 'edit' else (DETAIL_GO, '前往挑战')
    return control(reader, area, text)


def read_cards(reader, mode):
    areas = BOTTOM_CARDS if mode == 'ApocalypticShadow' else SIDE_CARDS
    rows = reader.read((areas[0][0], areas[0][1], areas[-1][2], areas[-1][3]))
    result = []
    for index, area in enumerate(areas, 1):
        local = [box for box in rows if inside(box, area) and box.score >= .65]
        title = {f'节点{"一二三"[index - 1]}', f'节点{index}'}
        if index == 1:
            title |= {'节点-', '节点'}
        if mode == 'ApocalypticShadow' and index == 2:
            title |= {'范点二', '克点二'}
        control = unique(local, ('开始挑战', '前往挑战', '重新挑战'), area)
        if control is None or ((index != 1 or label(control) == '前往挑战')
                               and not any(label(box) in title for box in local)):
            return ()
        defeated = label(control) == '重新挑战'
        states = {state for box in local for state in ('已击败', '未击败', '尚未挑战') if state in label(box)}
        if ('已击败' in states) != defeated or (not defeated and not states & {'未击败', '尚未挑战'}):
            return ()
        result.append(OriginCard(index, defeated, control, '尚未挑战' in states))
    return tuple(result)


class OriginHome:
    """Navigate Star Origin cards and prepare the required preset teams."""
    def __init__(self, game):
        self.game = game
        self.reader = game.abyss_screens.reader

    def wait(self, read, seconds=8):
        def agrees(value, previous):
            if value is None or previous is None:
                return False
            if hasattr(value, 'distance'):
                return label(value) == label(previous) and value.distance(previous) <= 8
            return value == previous

        return wait_consecutive(self.reader, read, agrees, seconds, clock=self.game.abyss_screens.clock)

    def toggle(self):
        if self.game.abyss_home_check():
            return read_toggle(self.reader, self.game.abyss_mode)
        return None

    def switch(self, target):
        toggle = self.wait(self.toggle, seconds=5)
        if toggle is None:
            return False
        if label(toggle) == target:
            return True
        self.reader.click(toggle)
        verified = self.wait(lambda: box if (box := self.toggle()) and label(box) == target else None)
        if verified is None:
            raise NavigationError(f'Abyss: could not verify the switch to {target}')
        return True

    def cards(self):
        if (toggle := self.toggle()) and label(toggle) == ORIGIN:
            return read_cards(self.reader, self.game.abyss_mode)
        return ()

    def choose(self, tried):
        def read():
            available = [card for card in self.cards() if card.index not in tried]
            if available:
                return min(available, key=lambda card: (card.defeated, card.index)).button
            if self.game.abyss_mode == 'ApocalypticShadow' and 1 not in tried and not self.cards():
                if (toggle := self.toggle()) and label(toggle) == ORIGIN:
                    return read_as_fresh_go(self.reader)
            return None

        control = self.wait(read)
        if control is None:
            raise NavigationError('Abyss: no verified Star Origin node card')
        current = [card for card in self.cards() if card.button.distance(control) <= 8]
        if not current and self.game.abyss_mode == 'ApocalypticShadow' and 1 not in tried:
            if (start := read_as_fresh_go(self.reader)) and start.distance(control) <= 8:
                current.append(OriginCard(1, False, start, fresh=True))
        if len(current) != 1:
            raise NavigationError('Abyss: Star Origin node card moved')
        logger.info(f'Abyss: Star Origin node {current[0].index} ({label(control)})')
        return current[0]

    def control(self, read, description):
        button = self.wait(read)
        if button is None:
            raise NavigationError(f'Abyss: could not verify {description}')
        return button

    def fill_editor(self, presets, full=False):
        """Fill one preset per node and verify that later presets leave earlier teams intact."""
        game, reader = self.game, self.reader

        def layout():
            if full:
                result = read_full_prep(reader, game.abyss_mode)
                return result[0] if result else None
            rows = read_editor(reader)
            return tuple((column, row + 41) for column, row in rows) if rows else None

        def focused(index):
            rows = layout()
            if rows is None or not editor_tabs(reader):
                return None
            _, row = rows[index - 1]
            edge = rgb2luma(game.device.image[row - 109:row - 97, 800:1150])
            return rows if edge.mean(axis=1).max() >= 190 else None

        def portraits(index):
            rows = focused(index)
            if rows is None:
                return None
            for past_index, previous_team in verified.items():
                current = member_patches(game.device.image, game.abyss_mode, rows[past_index - 1])
                if any(member_empty(patch) for patch in current) or not team_intact(previous_team, current):
                    return None
            current = member_patches(game.device.image, game.abyss_mode, rows[index - 1])
            return rows if all(not member_empty(patch) and patch.std() > 16 for patch in current) else None

        previous = game.TEAM_PRESET_STRICT
        verified = {}
        game.TEAM_PRESET_STRICT = True
        try:
            for index, preset in enumerate(presets, 1):
                rows = self.wait(layout)
                if rows is None:
                    raise NavigationError('Abyss: Star Origin three-team editor not recognized')
                if focused(index) is None:
                    column, row = rows[index - 1]
                    if full:
                        members = member_patches(game.device.image, game.abyss_mode, (column, row))
                        empty = next((center for center, patch in zip(member_columns(game.abyss_mode, column), members)
                                      if member_empty(patch)), None)
                        if empty is None and not editor_tabs(reader):
                            raise NavigationError('Abyss: could not verify an empty member slot to open the picker')
                        focus_x, focus_y = (empty, row) if empty is not None else (column - 223, row - 27)
                    else:
                        focus_x, focus_y = column - 223, row - 27
                    game.device.click(ClickButton((focus_x - 5, focus_y - 5, focus_x + 5, focus_y + 5),
                                                  name=f'Star Origin team {index}'))
                if self.wait(lambda: focused(index)) is None:
                    raise NavigationError(f'Abyss: Star Origin editor did not focus team {index}')
                if not game.match_template_color(TAB_PRESET_CHECK):
                    tab = self.control(lambda: control(reader, EDITOR_TABS, '预设编队')
                                       if focused(index) else None, 'preset tab')
                    reader.click(tab)
                ready = self.wait(lambda: focused(index) if game.match_template_color(TAB_PRESET_CHECK) else None)
                if ready is None or not game._abyss_click_preset(preset):
                    raise NavigationError(f'Abyss: could not verify preset {preset} on Star Origin team {index}')
                rows = self.wait(lambda: portraits(index))
                if rows is None:
                    raise NavigationError(PRESET_CONFLICT)
                verified[index] = member_patches(game.device.image, game.abyss_mode, rows[index - 1])
        finally:
            game.TEAM_PRESET_STRICT = previous
        return verified

    def equip_full_prep(self, index):

        game, reader = self.game, self.reader

        def slot():
            prep = read_full_prep(reader, game.abyss_mode)
            if prep is None:
                return None
            _, row = prep[0][index - 1]
            area = (1177, row - 25, 1229, row + 26)
            state = effect_slot_state(game.device.image, area)
            if state is None and equipped:
                badge = rgb2luma(game.device.image[row - 16:row + 17, 1187:1220])
                if badge.std() >= 20:
                    state = 'equipped'
            return state, empty_effect_center(game.device.image, area)

        equipped = False
        result = self.wait(lambda: info if (info := slot()) and info[0] is not None else None)
        if result is not None and result[0] == 'equipped':
            return
        if result is None or result[0] != 'empty' or result[1] is None:
            raise NavigationError(f'Abyss: effect slot {index} not recognized; leave it unchanged')
        column, row = result[1]
        game.device.click(ClickButton((column - 4, row - 4, column + 4, row + 4), name=f'Star Origin effect {index}'))

        def selector(part):
            result = read_first_effect(reader, game.abyss_mode, index)
            return result[part] if result else None

        reader.click(self.control(lambda: selector(0), 'first Star Origin effect card'))
        reader.click(self.control(lambda: selector(1), 'Star Origin Equip Effect'))
        equipped = True
        if self.wait(lambda: 'equipped' if (info := slot()) and info[0] == 'equipped' else None) is None:
            raise NavigationError(f'Abyss: could not verify effect equipped for Star Origin team {index}')

    def enter_full_prep(self, presets):
        """Pages: fresh three-node prep -> challenge."""
        game, reader = self.game, self.reader
        with game.abyss_screens.navigation(125):
            verified = self.fill_editor(presets, full=True)
            if game.abyss_mode == 'ApocalypticShadow':
                for index in verified:
                    self.equip_full_prep(index)

            def verified_start():
                prep = read_full_prep(reader, game.abyss_mode)
                if prep and all(team_intact(
                        team, member_patches(game.device.image, game.abyss_mode, prep[0][index - 1]))
                                for index, team in verified.items()):
                    return prep[1]
                return None

            self.control(verified_start, 'all three Star Origin teams and the prep start control')
            game.abyss_before_enter()
            if game.abyss_mode == 'ApocalypticShadow':
                game._as_node_count = 3
            game.abyss_enter_dungeon()

    def edit(self, presets):
        """Pages: team editor or three-node prep -> verified saved teams."""
        from tasks.pure_fiction.prep import pf_origin_layout

        game, reader = self.game, self.reader
        if game.abyss_mode == 'PureFiction' and self.wait(lambda: pf_origin_layout(reader), seconds=5):
            game.pf_prepare_origin_teams(*presets, editor=True)
        else:
            self.fill_editor(presets)
            if game.abyss_mode != 'MemoryOfChaos':
                def effects_present():
                    rows = read_editor(reader)
                    if rows is not None and all(effect_slot_state(game.device.image,
                            (1155, row + 8, 1208, row + 63)) == 'equipped' for _, row in rows):
                        return rows
                    return None

                if self.wait(effects_present) is None:
                    raise NavigationError('Abyss: Star Origin effects not verified in the shared editor')
        confirm = self.control(lambda: control(reader, EDITOR_CONFIRM, '确认')
                               if read_editor(reader) is not None else None, 'Star Origin team confirmation')
        reader.click(confirm)

    def enter(self, card, presets, edit):
        """Pages: node cards -> challenge; return 'full' when starting through full prep."""
        game, reader = self.game, self.reader
        mode = game.abyss_mode
        if card.fresh:
            game.abyss_before_enter()
            reader.click(card.button)
            self.control(lambda: result[1] if (result := read_full_prep(reader, mode)) else None,
                         'fresh three-node Star Origin prep')
            if mode == 'PureFiction':
                game.pf_prepare_origin_teams(*presets, enter=True)
            else:
                self.enter_full_prep(presets)
            return 'full'
        if mode == 'ApocalypticShadow' and edit:
            change = self.control(lambda: control(reader, AS_CHANGE, '更换编队')
                                  if self.cards() else None, 'Star Origin Change Team')
            reader.click(change)
            self.edit(presets)
            card = self.choose(set(range(1, 4)) - {card.index})
        game.abyss_before_enter()
        reader.click(card.button)
        if mode == 'ApocalypticShadow':
            phase = self.wait(lambda: game.abyss_entry_phase() or ('arena' if game.as_arena_intro() else None))
            if phase in ('arena', 'battle'):
                return
            if phase != 'detail':
                raise NavigationError('Abyss: unrecognized Apocalyptic Shadow Star Origin node destination')
        if edit:
            if mode != 'ApocalypticShadow':
                change = self.control(lambda: detail_control(reader, card.index, 'edit'), 'node detail Change Team')
                reader.click(change)
                self.edit(presets)
        go = self.control(lambda: detail_control(reader, card.index, 'go'), "this node's Go to Challenge")
        game.abyss_before_enter()
        reader.click(go)
