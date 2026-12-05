"""Navigate Treasures Lightward by title and read star totals without relying on selection colors."""
from dataclasses import dataclass
import re

from module.logger import logger
from tasks.abyss.reader import NavigationError, compact_text
from tasks.base.page import page_guide
from tasks.dungeon.keywords import KEYWORDS_DUNGEON_NAV as NAV_NAMES

MODE_TITLES = {'MemoryOfChaos': NAV_NAMES.Forgotten_Hall.cn, 'PureFiction': NAV_NAMES.Pure_Fiction.cn,
               'ApocalypticShadow': NAV_NAMES.Apocalyptic_Shadow.cn}
ALIASES = {mode: (title,) for mode, title in MODE_TITLES.items()}
ALIASES['MemoryOfChaos'] = ('混沌回忆', MODE_TITLES['MemoryOfChaos'])
LATEST = NAV_NAMES.Latest_Update.cn
MODE_LABELS = {
    'MemoryOfChaos': 'Memory of Chaos',
    'PureFiction': 'Pure Fiction',
    'ApocalypticShadow': 'Apocalyptic Shadow',
    'AnomalyArbitration': 'Anomaly Arbitration',
}
LIST_AREA = (110, 165, 425, 675)
PANEL_TITLE = (450, 165, 1200, 275)
PANEL_ACTION = (850, 260, 1230, 550)
STAGE_TITLE = {'MemoryOfChaos': (115, 75, 500, 170), 'PureFiction': (100, 25, 550, 120),
               'ApocalypticShadow': (430, 310, 830, 460)}
SEASON_EXCLUDE = ('奇珍琳琅', '规则说明', '前往挑战', '剩余', '已更新', '查看详情', '传送', '当期信息')
POLL_SECONDS = .5
SCROLL_SETTLE_SECONDS = .7


def parse_total(text):
    """Read a single star total or an explicit unattempted state."""
    text = compact_text(text).replace('∕', '/')
    if '尚未挑战' in text:
        return dict(current=0, total=None, unattempted=True)
    pairs = re.findall(r'(?<![\d-])(\d{1,3})/(\d{1,3})(?!\d)', text)
    if len(pairs) != 1:
        return None
    current, total = map(int, pairs[0])
    if total > 0 and 0 <= current <= total:
        return dict(current=current, total=total, unattempted=False)
    return None


def parse_season(text, mode):
    """Read a season from a mode heading, tolerating an OCR error in the separator."""
    text = compact_text(text)
    if any(alias in text for other, aliases in ALIASES.items() if other != mode for alias in aliases):
        return None
    # Use the mode prefix so OCR errors in the separator do not prevent extracting the season name.
    prefix = next((a for a in ALIASES[mode] if text.startswith(a)), None)
    if prefix:
        value = text[len(prefix):]
    else:
        match = re.search(r'[·•・](.+)', text)
        if not match:
            return None
        value = match[1]
    value = re.split(r'查看详情|传送|规则说明', value)[0]
    value = value.lstrip('·•・:丨|')
    value = re.sub(r'^[^\u4e00-\u9fff]+', '', value).strip('·•・:')
    return clean_season(value)


def clean_season(value):
    value = compact_text(value)
    if (not value or any(c.isdigit() for c in value)
            or any(x in value for x in SEASON_EXCLUDE)
            or any(a in value for aliases in ALIASES.values() for a in aliases)):
        return None
    return value


def stage_season_from_boxes(boxes, mode):
    candidates = [(b, clean_season(b.source)) for b in boxes]
    candidates = [(b, text) for b, text in candidates if text]
    if mode == 'ApocalypticShadow':
        candidates = [(b, text) for b, text in candidates if b.score >= .8]
        timers = [b for b in boxes if re.search(r'\d+\s*(?:天|小时|分钟)', b.source)]
        for timer in timers:
            above = [(b, text) for b, text in candidates
                     if 0 <= timer.top - (b.top + b.height) < 80
                     and abs(timer.center[0] - b.center[0]) < 160]
            if above:
                return max(above, key=lambda item: item[0].top)[1]
        # Do not infer season names from shop, rules, or intro buff titles.
        return None
    return candidates[0][1] if len(candidates) == 1 else None


def full(progress):
    return bool(progress and progress.get('total') and progress.get('current') == progress['total'])


def valid(progress):
    if not isinstance(progress, dict):
        return False
    current, total = progress.get('current'), progress.get('total')
    # A bool is not a star count.
    return type(current) is int and (
        (progress.get('unattempted') is True and current == 0 and total is None)
        or (type(total) is int and total > 0 and 0 <= current <= total)
    )


def unchanged_exhausted(before, current):
    return (valid(current) and valid(before)
            and bool(current.get('season')) and current.get('season') == before.get('season')
            and (current['current'], current['total']) == (before['current'], before['total']))


@dataclass
class GuideRow:
    """A standalone guide entry and its progress subtitle."""
    title: object
    progress: dict


def guide_rows(boxes):
    """Require a standalone title with progress below it; ignore duplicate Recently Updated subtitles."""
    ordered = sorted(boxes, key=lambda box: (box.top, box.left))
    titles = (*MODE_TITLES.values(), LATEST, NAV_NAMES.Anomaly_Arbitration.cn)
    markers = [box for box in ordered if compact_text(box.source) in titles]
    rows = {}
    for i, title in enumerate(markers):
        label = compact_text(title.source)
        mode = next((mode for mode, text in MODE_TITLES.items() if text == label), None)
        if mode is None:
            continue
        previous = markers[i - 1] if i else None
        if (previous and compact_text(previous.source) == LATEST
                and title.top - (previous.top + previous.height) < max(55, previous.height * 2)):
            continue
        bottom = markers[i + 1].top if i + 1 < len(markers) else LIST_AREA[3]
        nearby = [b for b in ordered if title.top + title.height - 3 <= b.top < bottom
                  and b.top - title.top < 85]
        values = [v for b in nearby if (v := parse_total(b.source)) is not None]
        if not values:
            # Join OCR boxes on the same subtitle line, never across the next title.
            value = parse_total(''.join(b.source for b in sorted(nearby, key=lambda box: box.left)))
            values = [value] if value else []
        if values and all(value == values[0] for value in values):
            if mode in rows:
                raise NavigationError('Duplicate guide title rows; stop clicking')
            rows[mode] = GuideRow(title, values[0])
    return rows


class AbyssGuide:
    """Select and verify Treasures Lightward entries in the guide."""

    def __init__(self, game, reader):
        self.game = game
        self.reader = reader
        self.selected = None
        self.panel = None
        self.teleport = None

    def open(self):
        """Pages: current screen -> Treasures Lightward guide tab."""
        self.game.abyss_exit_prep_if_stuck()
        self.game.ui_ensure(page_guide)
        self.game.abyss_guide_tab_goto()

    def _row(self, mode):
        """Use bounded swipes in the left-hand list to return to the top and then search down."""
        previous = None
        direction = 'up'
        for step in range(12):
            self.reader.snapshot()
            boxes = self.reader.read(LIST_AREA)
            rows = guide_rows(boxes)
            if mode in rows:
                return rows[mode]
            signature = tuple(compact_text(b.source) for b in boxes)
            if not signature:
                self.game.device.sleep(POLL_SECONDS)
                continue
            if direction == 'up' and (signature == previous or step >= 3):
                direction, previous = 'down', None
            elif direction == 'down' and signature == previous:
                break
            previous = signature
            start,end = ((270,260),(270,600)) if direction=='up' else ((270,600),(270,260))
            self.game.device.swipe(start, end, name='ABYSS_GUIDE_SCROLL')
            self.game.device.sleep(SCROLL_SETTLE_SECONDS)
        raise NavigationError(f'No standalone guide title and progress for {mode}; stop scrolling')

    def _panel(self):
        boxes = [b for b in self.reader.read(PANEL_TITLE)
                 if not any(t in b.source for t in ('查看详情', '规则说明', '传送'))]
        lines = []
        for box in boxes:
            text = box.source
            # Re-read the title as a tight single line to avoid detection OCR errors.
            if self.game.device.image is not None and any(a in text for aliases in ALIASES.values() for a in aliases):
                line, score = self.reader.reread_line(box)
                if score >= .7 and any(a in line for aliases in ALIASES.values() for a in aliases):
                    text = line
            lines.append(text)
        return ''.join(lines)

    def select(self, mode, row=None):
        """Pages: guide list -> verified mode panel."""
        row = row or self._row(mode)
        before = self._panel()
        self.reader.click(row.title)
        for attempt in range(5):
            self.game.device.sleep(POLL_SECONDS)
            self.reader.snapshot()
            panel = self._panel()
            teleport = self.reader.text('传送', PANEL_ACTION, exact=True)
            matched = any(alias in compact_text(panel) for alias in ALIASES[mode])
            other_mode = any(alias in compact_text(panel) for other, aliases in ALIASES.items()
                             if other != mode for alias in aliases)
            # MoC and PF can show only the period title; require a panel change or a previously verified panel.
            changed = (mode != 'ApocalypticShadow' and panel and not other_mode
                       and (panel != before or (self.selected == mode and panel == self.panel)))
            if teleport and (matched or changed):
                self.selected, self.panel, self.teleport = mode, panel, teleport
                return parse_season(panel, mode)
            if attempt == 2:
                row = self._row(mode)  # Animation may swallow the first click; relocate and retry once.
                self.reader.click(row.title)
        raise NavigationError(f'Could not confirm the {mode} panel title and Teleport button; stop clicking')

    def observe(self, mode):
        """Pages: current screen -> guide with verified star progress for the mode."""
        self.open()
        row = self._row(mode)
        # Require matching totals across two frames to reject clipped digits during transitions.
        for _ in range(4):
            self.game.device.sleep(POLL_SECONDS)
            self.reader.snapshot()
            current = guide_rows(self.reader.read(LIST_AREA)).get(mode)
            if current and current.progress == row.progress:
                row = current
                break
            if current:
                row = current
        else:
            raise NavigationError('Guide star total did not stabilize; stop this mode')
        if full(row.progress):
            # Skip full stars from the guide without entering to check the Star Origin panel.
            season = parse_season(self._panel(), mode)
        else:
            season = self.select(mode, row)
        result = dict(row.progress, season=season)
        logger.info(f'{mode} guide progress: {result}')
        return result

    def stage_season(self, mode):
        """Read the period on the stage page, preferring the verified guide name."""
        self.reader.snapshot()
        boxes = self.reader.read(STAGE_TITLE[mode])
        stage = stage_season_from_boxes(boxes, mode)
        guide = parse_season(self.panel, mode) if self.selected == mode and self.panel else None
        if guide and stage and guide != stage:
            logger.warning(f'Season names differ: guide={guide}, stage={stage}; use the guide name')
        return guide or stage
