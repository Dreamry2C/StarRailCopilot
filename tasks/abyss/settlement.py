"""Identify settlement controls before sending input."""
import cv2

from module.base.utils import crop, rgb2luma
from tasks.abyss.reader import control, normalize, screen


NODE_SETTLEMENT_TITLE = (510, 91, 770, 198)
NODE_SETTLEMENT_ACTIONS = (180, 590, 1100, 680)
NODE_SETTLEMENT_SCORE = (545, 149, 760, 241)
NEXT_NODES = {'前往节点二': 2, '前往节点2': 2, '前往节点三': 3, '前往节点3': 3}
FINAL_SETTLEMENT_TITLES = ('挑战成功', '挑战失败', '挑战结束')
FINAL_SETTLEMENT_MODES = {
    '返回虚构叙事': 'PureFiction',
    '返回混沌回忆': 'MemoryOfChaos',
    '返回末日幻影': 'ApocalypticShadow',
    '返回异相仲裁': 'AnomalyArbitration',
}
ARBITRATION_ACTIONS = (228, 597, 1256, 696)
ARBITRATION_TITLE = (482, 125, 836, 196)


def action_pills(reader, area, min_width, max_width):
    """Find bright button backgrounds before trying to read their text."""
    if not screen(reader):
        return []
    luma = rgb2luma(crop(reader.device.image, area, copy=False))
    _, _, stats, _ = cv2.connectedComponentsWithStats(cv2.inRange(luma, 160, 255))
    return [(left, top, width, height) for left, top, width, height, count in stats[1:]
            if min_width <= width <= max_width and 32 <= height <= 65 and count >= width * height * .6]


def arbitration_pills(reader):
    pills = action_pills(reader, ARBITRATION_ACTIONS, 160, 360)
    if len(pills) != 2 or abs(pills[0][1] - pills[1][1]) > 12:
        return []
    return pills


def read_arbitration_settlement(reader):
    """Return (victory, leave button) after verifying both action pills."""
    if not (pills := arbitration_pills(reader)):
        return None
    area = ARBITRATION_ACTIONS
    with reader.batch((ARBITRATION_TITLE, area)):
        title = control(reader, ARBITRATION_TITLE, '挑战成功', '挑战失败')
        retry, leave = control(reader, area, '重新挑战'), control(reader, area, '返回异相仲裁')
    if not (title and retry and leave and retry.center[0] < leave.center[0]):
        return None
    locations = [(left + area[0], top + area[1], width, height) for left, top, width, height in pills]
    if not all(any(left <= box.center[0] < left + width and top <= box.center[1] < top + height
                   for left, top, width, height in locations) for box in (retry, leave)):
        return None
    return normalize(title.source) == '挑战成功', leave


class NodeSettlementInput:
    """Throttle input until a settlement control has stabilized."""
    timeout = 30
    max_taps = 5
    settle_delay = 1.5
    read_interval = .5
    max_movement = 10
    retry_interval = 3.5

    def __init__(self, now):
        self.deadline = now + self.timeout
        self.settled_at = now + self.settle_delay
        self.read_at = now
        self._previous = None
        self._next_node = None
        self._retry_at = now
        self.taps = 0

    @property
    def exiting(self):
        return self.taps > 0 and self._next_node is None

    def hide(self):
        self._previous = None

    def ready(self, action, now):
        """Require two agreeing reads before tapping or retrying the same control."""
        if now < self.read_at or self.taps >= self.max_taps:
            return None, None
        self.read_at = now + self.read_interval
        previous = self._previous
        next_node, button = action
        self._previous = action
        if previous is None:
            return None, None
        if previous[0] != next_node or button.distance(previous[1]) > self.max_movement:
            return None, None
        if now < self.settled_at or now < self._retry_at or (self.taps and next_node != self._next_node):
            return None, None
        return next_node, button

    def tapped(self, next_node, now):
        self.taps += 1
        self._next_node = next_node
        self._retry_at = now + self.retry_interval


def node_pills(reader, final_only=False):
    pills = action_pills(reader, NODE_SETTLEMENT_ACTIONS, 90, 340)
    if len(pills) not in ((2,) if final_only else (2, 3)):
        return []
    centers = [ypos + height / 2 for _, ypos, _, height in pills]
    return pills if max(centers) - min(centers) <= 12 else []


def read_node_settlement(reader, *, leaving=False, final_only=False):
    """Return (next node, button), with no node for exit and no button on an unverified frame."""
    if not (pills := node_pills(reader, final_only)):
        return None, None
    left, top, _, _ = NODE_SETTLEMENT_ACTIONS

    with reader.batch((NODE_SETTLEMENT_TITLE, NODE_SETTLEMENT_ACTIONS)):
        title = reader.text(FINAL_SETTLEMENT_TITLES, NODE_SETTLEMENT_TITLE, exact=True)
        if title is None:
            return None, None
        boxes = reader.read(NODE_SETTLEMENT_ACTIONS)
    controls = {}
    for xpos, ypos, width, height in pills:
        labels = [box for box in boxes if box.score >= .75
                  and left + xpos <= box.center[0] < left + xpos + width
                  and top + ypos <= box.center[1] < top + ypos + height]
        if len(labels) != 1:
            return None, None
        controls[normalize(labels[0].source)] = labels[0]
    if len(controls) != len(pills) or '重新挑战' not in controls:
        return None, None
    if len(pills) == 2:
        returns = controls.keys() & FINAL_SETTLEMENT_MODES.keys()
        if returns:
            button = controls[next(iter(returns))]
            if (controls['重新挑战'].center[0] < button.center[0]
                    and not any(normalize(box.source) in NEXT_NODES for box in boxes)):
                return None, button
            return None, None

    if final_only or normalize(title.source) != '挑战结束' or '退出' not in controls:
        return None, None
    if len(pills) == 3:
        label = next(iter(controls.keys() - {'退出', '重新挑战'}))
        if label not in NEXT_NODES:
            return None, None
        if not leaving:
            return NEXT_NODES[label], controls[label]
    else:
        if any(normalize(box.source) in NEXT_NODES for box in boxes):
            return None, None
    return None, controls['退出']
