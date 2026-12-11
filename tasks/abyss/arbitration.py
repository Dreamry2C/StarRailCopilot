"""Play unrecorded Anomaly Arbitration challenges without editing recorded teams."""
from dataclasses import fields, is_dataclass

from module.logger import logger
from tasks.abyss import arbitration_screen as ui
from tasks.abyss.arbitration_screen import BACK
from tasks.abyss.assets.assets_abyss_prep import TAB_PRESET_CHECK
from tasks.abyss.combat import AbyssCombatLoop
from tasks.abyss.guide import AbyssGuide, LIST_AREA, valid
from tasks.abyss.limits import AbyssBudgetReached, AbyssInsufficientBudget, Deadline
from tasks.abyss.origin import member_empty, team_intact
from tasks.abyss.reader import NavigationError, label, point, wait_consecutive
from tasks.abyss.rewards import RewardLimitHandler, RewardPopup, TicketPopup, reward_popup
from tasks.abyss.recovery import AbyssRecovery
from tasks.abyss.settlement import read_arbitration_settlement
from tasks.base.assets.assets_base_page import MAP_EXIT
from tasks.combat.assets.assets_combat_state import COMBAT_PAUSE


GIFT = point(82, 620, 'Arbitration gifts')
GIFT_CLOSE = point(1091, 133, 'Arbitration gifts close')


def stable_key(value):
    if hasattr(value, 'source') and hasattr(value, 'center'):
        return label(value), tuple(coordinate // 12 for coordinate in value.center)
    if hasattr(value, 'button'):
        return value.name, tuple(coordinate // 12 for coordinate in value.button)
    if is_dataclass(value):
        return tuple(stable_key(getattr(value, field.name)) for field in fields(value))
    if isinstance(value, (list, tuple)):
        return tuple(stable_key(item) for item in value)
    return value


def wait_stable(reader, read, seconds=8):
    def keyed():
        value = read()
        return stable_key(value) if value else None, value

    result = wait_consecutive(reader, keyed, lambda value, previous: (
        value[0] is not None and previous is not None and value[0] == previous[0]), seconds)
    return None if result is None else result[1]


class ArbitrationCombat(AbyssCombatLoop):
    abyss_mode = ui.MODE
    TEAM_PRESET_STRICT = True

    def abyss_home_check(self):
        return ui.read_home(self.abyss_screens.reader)

    def abyss_node_settle_action(self, *, leaving=False):
        return None, None

    def abyss_final_settle_visible(self):
        return read_arbitration_settlement(self.abyss_screens.reader) is not None

    def abyss_battle_visible(self):
        return super().abyss_battle_visible() or self.match_template_luma(COMBAT_PAUSE)

    def abyss_arena_visible(self):
        return super().abyss_arena_visible() or (
            self.match_template_luma(MAP_EXIT) and ui.read_map(self.abyss_screens.reader))

    def abyss_dungeon_overlay(self):
        reader = self.abyss_screens.reader
        if button := ui.read_intro(reader):
            self.device.click(button)
            return True
        return False

    def abyss_settle_exit(self):
        reader = self.abyss_screens.reader
        def wait(read, seconds=8):
            return wait_stable(reader, read, seconds)
        if not (result := wait(lambda: read_arbitration_settlement(reader))):
            raise NavigationError('Arbitration settlement controls did not stabilize')
        self._arbitration_victory, leave = result
        reader.click(leave)
        if not wait(self.abyss_home_check, seconds=25):
            raise NavigationError('Could not verify the return to Arbitration home')


class ArbitrationActions:
    def __init__(self, game, deadline, clock):
        self.game = game
        self.device, self.clock, self.deadline = game.device, clock, deadline
        self.reader = self.game.abyss_screens.reader
        self.game._abyss_attempts = {}
        self.panel = None

    def wait(self, read, seconds=8):
        return wait_stable(self.reader, read, seconds)

    def require(self, read, error, seconds=8):
        result = self.wait(read, seconds=seconds)
        if not result:
            raise NavigationError(error)
        return result

    def scan(self, cleanup=False):
        until = max(self.deadline, self.clock.monotonic()+60) if cleanup else self.deadline
        with Deadline(self.device, until, self.clock):
            if self.wait(lambda: ui.read_home(self.reader), seconds=4):
                self.device.click(BACK)
                self.device.sleep(.7)
            guide = AbyssGuide(self.game, self.reader)
            guide.open()
            previous = None
            direction = 'up'
            for step in range(12):
                self.reader.snapshot()
                row = ui.control(self.reader, LIST_AREA, ui.TITLE)
                if row is not None:
                    self.reader.click(row)
                    break
                signature = tuple(ui.texts(self.reader, LIST_AREA))
                if direction == 'up' and (step >= 3 or signature == previous):
                    direction, previous = 'down', None
                elif direction == 'down' and signature == previous:
                    raise NavigationError('Arbitration guide row not found')
                previous = signature
                start, end = ((270, 255), (270, 596)) if direction == 'up' else ((270, 596), (270, 255))
                self.device.swipe(start, end, name='Arbitration guide scroll')
                self.device.sleep(.6)
            else:
                raise NavigationError('Arbitration guide row not found')
            self.device.sleep(.65)
            panel = self.require(lambda: ui.read_guide(self.reader), 'Arbitration guide panel could not be verified')
            if not valid(panel.progress):
                raise NavigationError('Arbitration guide star count unreadable')
            self.panel = panel
            logger.info(f'Anomaly Arbitration guide progress: {panel.progress}')
            return panel.progress

    def enter_home(self):
        if not self.wait(lambda: ui.read_home(self.reader), seconds=4):
            panel = self.require(lambda: ui.read_guide(self.reader), 'Arbitration guide not available')
            if panel.locked:
                raise NavigationError('Arbitration is locked')
            self.reader.click(panel.enter)
            self.require(lambda: ui.read_home(self.reader), 'Arbitration home did not open', seconds=25)

    def open_challenge(self, index, read):
        self.require(lambda: ui.read_home(self.reader), 'Arbitration home not confirmed')
        self.device.click(point(*ui.HOME_CARDS[index-1], f'Arbitration challenge {index}'))
        return self.require(read, f'Arbitration challenge {index} page not confirmed')

    def close_challenge(self):
        self.device.click(BACK)
        self.require(lambda: ui.read_home(self.reader), 'Could not close Arbitration challenge page')

    def select_preset(self, preset, picker):
        def ready():
            return ui.picker_tabs(self.reader) if picker() else None

        tabs = self.require(ready, 'Arbitration team picker not verified')
        if not self.game.match_template_color(TAB_PRESET_CHECK):
            self.reader.click(tabs[1])
        self.require(lambda: ready() and self.game.match_template_color(TAB_PRESET_CHECK),
                     'Arbitration preset tab not verified')
        return self.game._abyss_click_preset(preset)

    def knight_page(self, index):
        page = ui.read_knight(self.reader)
        return page if page and page.index == index else None

    def edit_knight(self, page, preset, protected):
        index = page.index
        self.reader.click(page.edit)

        def editor():
            return ui.read_editor(self.reader)

        self.require(editor, 'Arbitration knight editor not verified')
        before = {other: ui.portraits(self.device.image, other) for other in protected}

        def focused():
            return editor() if ui.focused_row(self.device.image) == index else None

        def edited():
            confirm = editor()
            if not confirm:
                return None
            if any(not team_intact(team, ui.portraits(self.device.image, other))
                   for other, team in before.items()):
                return 'overlap', None
            if not focused():
                return None
            team = ui.portraits(self.device.image, index)
            filled = all(not member_empty(patch) and patch.std() > 16 for patch in team)
            return ('filled', confirm) if filled else None

        result = None
        try:
            if not focused():
                self.device.click(point(755, ui.ROW_Y[index-1]-75, f'Arbitration team {index}'))
            self.require(focused, f'Arbitration editor did not focus knight {index}')
            if self.select_preset(preset, focused):
                self.device.sleep(.65)
                result = self.wait(edited)
        except NavigationError as error:
            logger.warning(f'Arbitration knight {index}: {error}')
        if not result or result[0] != 'filled':
            if result and result[0] == 'overlap':
                logger.warning('preset overlaps a cleared knight team; skip')
            else:
                logger.warning(f'Arbitration knight {index}: could not verify preset; skip')
            self.require(editor, 'Arbitration editor no longer verified for back navigation')
            # Back without confirming is expected to discard edits; this is not live-verified.
            self.device.click(BACK)
            self.require(lambda: self.knight_page(index), 'Arbitration editor back did not return to knight')
            return False
        self.reader.click(result[1])
        self.require(lambda: self.knight_page(index), 'Arbitration team confirmation did not return to knight')
        return True

    def edit_king(self, preset):
        self.device.click(point(730, 575, 'Arbitration king team'))

        def picker():
            return ui.read_king(self.reader) and ui.picker_tabs(self.reader)

        self.require(picker, 'Arbitration king team picker not verified')
        selected = self.select_preset(preset, picker)

        def filled():
            if not picker():
                return None
            team = [self.device.image[560:588, xpos-14:xpos+14].mean(axis=2).astype('uint8')
                    for xpos in (635, 699, 763, 827)]
            return all(not member_empty(patch) and patch.std() > 16 for patch in team)

        verified = selected and self.wait(filled)
        self.require(picker, 'Could not verify the king team picker before closing it')
        self.device.click(BACK)
        self.require(lambda: ui.read_king(self.reader) if not ui.picker_tabs(self.reader) else None,
                     'Arbitration king picker did not close')
        return bool(verified)

    def equip_king_effect(self):
        self.device.click(point(1195, 575, 'Arbitration empty quadrant'))
        name, _ = self.require(lambda: ui.first_effect(self.reader), 'Arbitration quadrant selector not verified')
        self.device.click(point(900, 193, 'Arbitration first quadrant effect'))
        self.device.sleep(.5)
        _, equip = self.require(lambda: ui.first_effect(self.reader), 'Arbitration effect equip not verified')
        self.reader.click(equip)

        def equipped():
            page = ui.read_king(self.reader)
            return page if page and page.effect == name else None

        return self.require(equipped, 'Arbitration quadrant effect was not equipped')

    def run_attempt(self, index, enter):
        self.game._abyss_blocked = index
        self.game.abyss_check_attempt_budget()
        self.game._arbitration_victory = None
        counts = self.game._abyss_attempts
        counts[index] = counts.get(index, 0) + 1
        self.reader.click(enter)
        self.game.abyss_dungeon_loop()
        return self.game._arbitration_victory

    def fight_knight(self, index, preset, protected, retries):
        """Return whether this uncleared knight used every attempt without succeeding."""
        def read():
            return self.knight_page(index)

        for trial in range(retries):
            page = self.open_challenge(index, read)
            if page.cleared is not False:
                self.close_challenge()
                return False
            if not trial and not self.edit_knight(page, preset, protected):
                self.close_challenge()
                return False
            page = self.require(read, 'Arbitration knight challenge button no longer verified')
            if page.cleared is not False:
                self.close_challenge()
                return False
            result = self.run_attempt(index, page.enter)
            if result is not False:
                return False
        return True

    def fight_king(self, preset, card):
        if not preset or card.cleared is not False or card.stars != 0:
            return

        def read():
            return ui.read_king(self.reader)

        page = self.open_challenge(4, read)
        if page.extreme:
            self.reader.click(page.difficulty)

            def normal():
                current = read()
                return current if current and not current.extreme else None

            page = self.require(normal, 'Arbitration king normal difficulty not verified')
        if page.record is not False or page.effect is None or not self.edit_king(preset):
            self.close_challenge()
            return
        page = self.require(read, 'Arbitration king page not verified after team edit')
        if not page.extreme and page.record is False and page.effect == '':
            page = self.equip_king_effect()
        if not page.extreme and page.record is False and page.effect:
            self.run_attempt(4, page.enter)
        else:
            self.close_challenge()

    def fight(self):
        settings = self.game.config
        retries = max(1, int(settings.Abyss_MaxRetry))
        presets = [int(getattr(settings, f'AbyssTeam_Team{index}Preset') or 0) for index in (1, 2, 3)]
        protected = {index for index, card in enumerate(self.panel.cards[:3], 1) if card.cleared is not False}
        exhausted = False
        try:
            with self.game.abyss_guard:
                self.enter_home()
                for index, preset in enumerate(presets, 1):
                    if index in protected or not preset:
                        continue
                    self.game.abyss_check_attempt_budget()
                    exhausted |= self.fight_knight(index, preset, frozenset(protected), retries)
                    protected.add(index)
                self.fight_king(int(settings.AbyssTeam_KingPreset or 0), self.panel.cards[3])
        except AbyssInsufficientBudget:
            return dict(status='insufficient', attempts=self.game._abyss_attempts.copy())
        return dict(status='exhausted' if exhausted else 'completed', attempts=self.game._abyss_attempts.copy())

    def claim_and_leave(self):
        now = self.clock.monotonic()
        until = min(self.deadline, now + 75)
        if until - now < 15:
            logger.info('Arbitration gifts skipped: not enough time')
            return None
        result = None
        try:
            with Deadline(self.device, until, self.clock):
                self.enter_home()
                self.device.click(GIFT)
                self.require(lambda: ui.read_gift_tabs(self.reader), 'Arbitration gifts not verified')
                result = self.claim_gifts()
        except (NavigationError, AbyssBudgetReached) as error:
            logger.warning(f'Arbitration gifts: {error}')
        with Deadline(self.device, self.clock.monotonic()+20, self.clock):
            if self.wait(lambda: ui.read_gift_tabs(self.reader), seconds=4):
                self.device.click(GIFT_CLOSE)
            self.require(lambda: ui.read_home(self.reader), 'Arbitration gift exit not verified')
        return result

    def claim_gifts(self):
        limit = RewardLimitHandler(self.game, self.reader, self.clock)
        for index in range(2):
            tabs, active = self.require(lambda: ui.read_gift_tabs(self.reader), 'Arbitration gift tabs not verified')
            if active != index:
                self.reader.click(tabs[index])
            previous = None
            for _ in range(7):
                def rows():
                    state = ui.read_gift_tabs(self.reader)
                    return ui.read_gift_rows(self.reader, index) if state and state[1] == index else None

                visible = self.require(rows, 'Arbitration gift rows not verified')
                claim = next((button for state, button in visible if state == 'claimable'), None)
                signature = tuple((state, button.button) for state, button in visible)
                if signature == previous:
                    if claim:
                        raise NavigationError('Arbitration gift claim did not update its row')
                    break
                previous = signature
                if claim:
                    self.device.click(claim)
                    if result := self.after_gift_claim(limit, rows, claim):
                        return result
                else:
                    self.device.swipe((895, 509), (895, 263), name='Arbitration gift scroll')
                self.device.sleep(.65)
        return None

    def after_gift_claim(self, limit, read_rows, target):
        confirmed, changed = False, 0
        target_y = target.button[1]
        for _ in range(10):
            self.device.sleep(.55)
            self.reader.snapshot()
            outcome = reward_popup(self.game, limit)
            if limit.blocked is not None:
                return limit.blocked
            if outcome is TicketPopup.STILL_VISIBLE:
                raise NavigationError('Arbitration gift limit prompt did not clear')
            if outcome is not None:
                if outcome is RewardPopup.REWARD:
                    confirmed = True
                continue
            rows = read_rows()
            if not rows:
                continue
            missing = all(state != 'claimable' or abs(button.button[1]-target_y) > 15 for state, button in rows)
            changed = changed + 1 if missing else 0
            if confirmed or changed >= 2:
                return None
        raise NavigationError('Arbitration gift claim did not produce a verified reward or row change')

    def leave_guide(self):
        with Deadline(self.device, self.clock.monotonic()+45, self.clock):
            self.game.ui_goto_main()

    def cancel_unstarted(self):
        self.stop_at_safe_page()

    def stop_at_safe_page(self):
        recovery = AbyssRecovery(self.game, clock=self.clock)
        self.reader.snapshot()
        initial = recovery.inside() if not ui.read_home(self.reader) else None
        if initial and initial[0]:
            recovery.leave(initial)
            return
        with Deadline(self.device, self.clock.monotonic()+50, self.clock):
            if ui.read_gift_tabs(self.reader):
                self.device.click(GIFT_CLOSE)
                self.require(lambda: ui.read_home(self.reader), 'Arbitration gift panel did not close')
            if ui.read_editor(self.reader):
                self.device.click(BACK)
                self.require(lambda: ui.read_knight(self.reader), 'Arbitration knight editor did not close')
            if ui.read_knight(self.reader) or ui.read_king(self.reader):
                if ui.picker_tabs(self.reader):
                    self.device.click(BACK)
                    self.require(lambda: ui.read_king(self.reader) if not ui.picker_tabs(self.reader) else None,
                                 'Arbitration king picker did not close')
                self.close_challenge()
            if ui.read_home(self.reader):
                recovery.leave(recovery.destination())
            else:
                self.game.ui_goto_main()
