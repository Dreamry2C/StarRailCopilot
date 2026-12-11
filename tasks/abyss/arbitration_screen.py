"""Verified Anomaly Arbitration screens and controls (1280×720)."""
from dataclasses import dataclass
from typing import Optional
import re

import cv2
import numpy as np

from module.base.button import ClickButton
from module.base.utils import rgb2luma
from tasks.abyss.reader import control, label, point, texts


MODE = 'AnomalyArbitration'
TITLE = '异相仲裁'
SEASON = '隐藏关卡'
KING = '将杀王棋'
NAMES = tuple(f'骑士{number}' for number in '一二三')
LOCK = (659, 404, 970, 445)
GUIDE_SEASON = (945, 207, 1170, 260)
GUIDE_KING = (776, 326, 1020, 369)
GUIDE_ACTION = (828, 585, 1155, 650)
CARD_TEXT = ((772, 428, 889, 582), (902, 428, 1020, 582), (1028, 428, 1150, 582),
             (772, 367, 1000, 393))
STAR_POINTS = (((799, 497), (824, 497), (849, 497)),
               ((931, 497), (956, 497), (982, 497)),
               ((1058, 497), (1083, 497), (1108, 497)),
               ((802, 402), (827, 402), (852, 402)))
HOME_HEADER = (105, 13, 365, 112)
HOME_REVIEW = (1055, 84, 1244, 130)
HOME_KING = (616, 389, 839, 446)
HOME_AREAS = (HOME_HEADER, HOME_REVIEW, HOME_KING)
BACK = point(1231, 38, 'Arbitration back')
INTRO_AREAS = ((688, 167, 1050, 220), (673, 219, 878, 261), (495, 609, 802, 656))
MAP_AREAS = ((16, 3, 235, 44), (1125, 89, 1265, 136), (18, 274, 310, 390))
ABORT_AREAS = ((567, 230, 711, 280), (422, 313, 856, 378), (389, 444, 907, 500))
BATTLE_HUD = (1095, 225, 1260, 395)
HOME_CARDS = ((200, 500), (470, 590), (1030, 560), (700, 410))
PAGE_HEADER = (63, 8, 264, 68)
KNIGHT_TITLE = (456, 80, 675, 121)
GOAL = (477, 218, 770, 296)
CHANGE = (1073, 534, 1245, 601)
GO = (911, 627, 1246, 695)
KING_TITLE = (624, 79, 1008, 124)
KING_LEVEL = (623, 124, 985, 169)
KING_RECORD = (85, 528, 321, 614)
KING_LABELS = (550, 500, 1045, 542)
KING_EFFECT = (914, 546, 1171, 601)
DIFFICULTY = (132, 627, 385, 692)
EDITOR_ROWS = ((685, 90, 850, 129), (685, 275, 850, 313), (685, 460, 850, 499))
EDITOR_TABS = (0, 75, 475, 131)
ROW_Y = (191, 377, 563)
ROW_X = (974, 1049, 1124, 1199)
GIFT_TABS = (192, 115, 515, 151)
GIFT_TEXT = (169, 177, 512, 590)
GIFT_STATUS = (966, 176, 1060, 593)
GIFT_LABELS = ('天秤馈赠', '衡镜馈赠')


def gold(pixels):
    red, green, blue = pixels.astype('int16').transpose(2, 0, 1)
    return (red >= 150) & (red - blue >= 48) & (green - blue >= 19)


def card_stars(image, index):
    counts = []
    for xpos, ypos in STAR_POINTS[index]:
        pixels = image[ypos-5:ypos+6, xpos-5:xpos+6]
        if gold(pixels).sum() >= 19:
            counts.append(True)
        elif (pixels.max(axis=2) >= 118).sum() >= 30 and gold(pixels).sum() < 6:
            counts.append(False)
        else:
            return None
    return sum(counts) if counts == sorted(counts, reverse=True) else None


@dataclass(frozen=True)
class GuideCard:
    stars: Optional[int]
    cleared: Optional[bool]


@dataclass(frozen=True)
class GuidePanel:
    locked: bool
    cards: tuple = ()
    enter: object = None

    @property
    def progress(self):
        if self.locked:
            return dict(current=0, total=12, knight=0, king=0, locked=True)
        if any(card.stars is None for card in self.cards):
            return None
        knight, king = sum(card.stars for card in self.cards[:3]), self.cards[3].stars
        return dict(current=knight + king, total=12, knight=knight, king=king)


def read_guide(reader):
    with reader.batch((LOCK, GUIDE_SEASON, GUIDE_KING, GUIDE_ACTION, *CARD_TEXT)):
        if control(reader, LOCK, '完成以下条件解锁'):
            return GuidePanel(True)
        enter = control(reader, GUIDE_ACTION, '前往挑战')
        if not (enter and control(reader, GUIDE_SEASON, SEASON) and control(reader, GUIDE_KING, KING)):
            return None
        cards = []
        for index, area in enumerate(CARD_TEXT):
            lines = texts(reader, area)
            stars = card_stars(reader.device.image, index)
            if stars or any(re.fullmatch(r'\d+轮', line) for line in lines):
                cleared = True
            elif any(mark in line for line in lines for mark in ('尚未挑战', '未挑战', '未通关')):
                cleared = False
                if stars is None:
                    stars = 0
            elif stars == 0 and not reader.read((area[0], 540 if index < 3 else 369, area[2], area[3])):
                cleared = False
            else:
                cleared = None
            cards.append(GuideCard(stars, cleared))
        return GuidePanel(False, tuple(cards), enter)


def read_home(reader):
    with reader.batch(HOME_AREAS):
        return bool(control(reader, HOME_HEADER, TITLE, '+'+TITLE) and control(reader, HOME_HEADER, SEASON)
                    and control(reader, HOME_REVIEW, '战绩回顾') and control(reader, HOME_KING, KING))


def knight_index(text):
    return NAMES.index(text) + 1 if text in NAMES else None


@dataclass(frozen=True)
class KnightPage:
    index: int
    cleared: Optional[bool]
    edit: object
    enter: object


def read_knight(reader):
    with reader.batch((PAGE_HEADER, KNIGHT_TITLE, GOAL, CHANGE, GO)):
        if not (control(reader, PAGE_HEADER, TITLE) and control(reader, PAGE_HEADER, '编队')):
            return None
        title = control(reader, KNIGHT_TITLE, *NAMES, confidence=.70)
        goal = texts(reader, GOAL)
        edit, enter = control(reader, CHANGE, '更换编队'), control(reader, GO, '前往挑战')
        if not (title and edit and enter and '通关目标' in goal and '不超过6轮战斗胜利' in goal):
            return None
        icon = reader.device.image[258:291, 480:517]
        if gold(icon).sum() >= 155:
            cleared = True
        elif any(line in goal for line in ('尚未挑战', '未通关', '未完成')):
            cleared = False
        elif gold(icon).sum() < 12 and neutral_goal_marker(icon):
            cleared = False
        else:
            cleared = None
        return KnightPage(knight_index(label(title)), cleared, edit, enter)


def neutral_goal_marker(icon):
    """A visible neutral marker, not merely the absence of yellow pixels."""
    luma = rgb2luma(icon)
    _, _, stats, _ = cv2.connectedComponentsWithStats(cv2.inRange(luma, 100, 255))
    return any(16 <= width <= 32 and 16 <= height <= 32 and area >= 45
               for _, _, width, height, area in stats[1:]) and not checkmark(luma)


@dataclass(frozen=True)
class KingPage:
    extreme: bool
    record: Optional[bool]
    effect: Optional[str]
    difficulty: object
    enter: object


def cross(image, xpos, ypos):
    pixels = rgb2luma(image[ypos-12:ypos+13, xpos-12:xpos+13])
    return (pixels[9:16].max(axis=0) >= 165).sum() >= 17 and (
        pixels[:, 9:16].max(axis=1) >= 165).sum() >= 17 and (pixels >= 165).sum() < 125


def read_king(reader):
    with reader.batch((PAGE_HEADER, KING_TITLE, KING_LEVEL, KING_LABELS, KING_RECORD,
                       KING_EFFECT, DIFFICULTY, GO)):
        title = control(reader, KING_TITLE, KING, KING+'绝境', KING+'.绝境')
        level = texts(reader, KING_LEVEL)
        difficulty, enter = control(reader, DIFFICULTY, '切换难度'), control(reader, GO, '前往挑战')
        if not (title and control(reader, PAGE_HEADER, TITLE, '异相仲羲')
                and control(reader, PAGE_HEADER, '编队') and difficulty and enter
                and {'当前队伍', '裁决象限'} <= set(texts(reader, KING_LABELS))):
            return None
        extreme = label(title) != KING
        if not any(('等级120' if extreme else '等级100') in line for line in level):
            return None
        record_area = texts(reader, KING_RECORD)
        if any(mark in line for line in record_area for mark in ('暂无', '尚未挑战', '未通关')):
            record = False
        elif '最佳战绩' in record_area:
            record = True
        elif not extreme and not record_area and gold(reader.device.image[554:610, 100:310]).sum() < 20:
            record = False
        else:
            record = None
        if cross(reader.device.image, 1195, 575):
            effect = ''
        else:
            effects = [line for line in texts(reader, KING_EFFECT) if re.fullmatch(r'[\u4e00-\u9fff]{2,12}', line)]
            effect = effects[0] if len(effects) == 1 else None
        return KingPage(extreme, record, effect, difficulty, enter)


def picker_tabs(reader):
    boxes = tuple(control(reader, EDITOR_TABS, name) for name in ('角色列表', '预设编队'))
    return boxes if all(boxes) else None


def read_editor(reader):
    with reader.batch((PAGE_HEADER, EDITOR_TABS, *EDITOR_ROWS, GO)):
        if not (control(reader, PAGE_HEADER, TITLE) and picker_tabs(reader)
                and all(control(reader, area, name) for area, name in zip(EDITOR_ROWS, NAMES))):
            return None
        return control(reader, GO, '确认', 'O确认')


def focused_row(image):
    rows = [index for index, top in enumerate((77, 263, 449), 1)
            if rgb2luma(image[top:top+9, 872:1160]).mean(axis=1).max() >= 187]
    return rows[0] if len(rows) == 1 else None


def portraits(image, index):
    ypos = ROW_Y[index - 1]
    return tuple(rgb2luma(image[ypos-15:ypos+16, xpos-15:xpos+16]) for xpos in ROW_X)


def first_effect(reader):
    instruction, option, action = (425, 71, 930, 119), (650, 129, 905, 176), GO
    with reader.batch((instruction, option, action)):
        names = texts(reader, option)
        if (any('选择增益效果装配进裁决象限' in text for text in texts(reader, instruction))
                and len(names) == 1 and (equip := control(reader, action, '装配效果'))):
            return names[0], equip
    return None


def read_intro(reader):
    title, trait, hint = INTRO_AREAS
    with reader.batch(INTRO_AREAS):
        if (control(reader, title, *NAMES, KING) and control(reader, trait, '敌人特性')
                and control(reader, hint, '点击空白处关闭')):
            return point(640, 630, 'Arbitration intro dismiss')
    return None


def read_map(reader):
    title, status, goal = MAP_AREAS
    with reader.batch(MAP_AREAS):
        return (any(line in (*NAMES, KING) or line.startswith(KING+'绝境') for line in texts(reader, title))
                and control(reader, status, '状态效果')
                and any(re.fullmatch(r'不超过[246]轮战斗胜利', line) for line in texts(reader, goal)))


def read_abort(reader):
    title, question, actions = ABORT_AREAS
    with reader.batch(ABORT_AREAS):
        if (control(reader, title, '提示') and control(reader, question, '是否终止挑战返回异相仲裁')
                and control(reader, actions, '取消')):
            confirm = control(reader, actions, '确认', 'O确认', '0确认')
            if confirm is not None and confirm.center[0] > 640:
                return ClickButton(confirm.button, name='Arbitration abort confirm')
    return None


def read_battle_hud(reader):
    labels = texts(reader, BATTLE_HUD)
    return any('消耗轮次' in line for line in labels) and '棋局进度' in labels


def read_gift_tabs(reader):
    tabs = tuple(control(reader, GIFT_TABS, name) for name in GIFT_LABELS)
    if not all(tabs):
        return None
    luma = rgb2luma(reader.device.image)
    active = [index for index, tab in enumerate(tabs)
              if np.count_nonzero(luma[151:159, tab.center[0]-36:tab.center[0]+36] >= 175) >= 65]
    return tabs, active[0] if len(active) == 1 else None


def checkmark(patch):
    template = np.zeros((26, 26), np.uint8)
    cv2.polylines(template, [np.array(((4, 12), (10, 18), (22, 5)), np.int32)], False, 255, 4)
    correlation = cv2.matchTemplate(patch, template, cv2.TM_CCOEFF_NORMED)
    return abs(correlation).max() >= .53


def read_gift_rows(reader, active):
    """Only consider complete, identified rows whose right-hand state is visible."""
    with reader.batch((GIFT_TEXT, GIFT_STATUS)):
        anchors = reader.read(GIFT_TEXT)
        states = reader.read(GIFT_STATUS)
    luma = rgb2luma(reader.device.image)
    rows = []
    for box in anchors:
        if box.score < .68:
            continue
        text = label(box)
        if (active == 0 and text == '通关星级'
                and not any(label(other) == '王棋关卡星级奖励' and 0 < box.center[1]-other.center[1] <= 42
                            for other in anchors)):
            ypos = box.center[1] + 12
        elif active == 0 and text == '累计获得':
            ypos = box.center[1] + 24
        elif active == 1 and re.fullmatch(r'通关[123一二三]个骑士关卡', text):
            ypos = box.center[1] + 1
        else:
            continue
        if not 209 <= ypos <= 568:
            continue
        if any(label(state) == '进行中' and abs(state.center[1]-ypos) <= 19 for state in states):
            state = 'in_progress'
        else:
            patch = luma[ypos-23:ypos+24, 984:1039]
            state = 'claimed' if checkmark(patch) else 'claimable'
        rows.append((state, point(1011, ypos, 'Arbitration gift row')))
    return sorted(rows, key=lambda row: row[1].button[1])
