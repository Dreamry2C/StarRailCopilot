"""
In-dungeon state machine shared by the abyss modes.

All three share the same structure once a stage is entered:
loading -> (mechanic intro overlay) -> in-dungeon map walking and battles
for as many nodes as the stage has -> settlement screen.

Verified facts these helpers rely on:
- Auto and 2x speed are driven by the upstream combat state machine
  (handle_combat_state) exactly like normal combat: it is gated on the
  pause button being visible and reads the real active-state of each
  button, so it never toggles something that is already on.
- The abyss battle HUD auto-hides when idle (the gate then blocks all
  state handling), but its touch areas persist: when the HUD is hidden
  and auto/2x are not verified yet, one click on the auto button both
  wakes the HUD and flips auto on (abyss battles always start with auto
  off; in the rare case auto was already on, the state machine detects
  the mis-toggle and corrects it).
- The state machine only acts after the gate passes two consecutive
  frames, the fade-in animation of the waking HUD misreads button
  borders otherwise.
- Ult cutscenes hide the wave flag for a few seconds mid-battle, the
  battle-left debounce keeps the battle state stable across them.
- The wave flag at top-left is the only reliable battle HUD element,
  shared by all three modes.
- Device-level stuck/click records must be cleared during the long
  battle and walking phases, same as upstream combat.
"""
import cv2

from module.base.timer import Timer
from module.base.utils import rgb2luma
from module.exception import GameStuckError
from module.logger import logger
from tasks.abyss.assets.assets_abyss_battle import QUICK_CLEAR_CONFIRM, WAVE_FLAG
from tasks.abyss.assets.assets_abyss_map import BLANK_CLOSE, MAP_CHECK
from tasks.abyss.assets.assets_abyss_prep import PREP_CHECK
from tasks.abyss.prep import AbyssPrep
from tasks.abyss.settlement import NODE_SETTLEMENT_SCORE, NodeSettlementInput, read_node_settlement
from tasks.abyss.stage import ChallengeAttempts, abyss_has_exhausted, abyss_select_target
from tasks.abyss.walking import ArenaWalker, AbyssWalkStuck
from tasks.combat.assets.assets_combat_state import COMBAT_AUTO
from tasks.combat.state import CombatState
from tasks.map.control.joystick import JoystickContact, MapControlJoystick
from tasks.base.page import page_main
from tasks.abyss.nav import arena_exit_button
from tasks.abyss.reader import handle_blank_close


class AbyssCombatLoop(AbyssPrep, MapControlJoystick, CombatState):
    # ButtonWrapper that detects the settlement screen and is clicked to leave it.
    # Override in subclasses.
    SETTLE_BUTTON = None
    HAS_NODE_SETTLEMENT = False
    WALK_BLOCK_DISTANCE = 25

    _abyss_prev_frame = None
    _abyss_battle_guard = None

    def abyss_before_scan(self):
        pass

    def abyss_try_origin(self, target, nodes, max_retry, team1, team2):
        return None

    def abyss_scan_stages(self) -> list:
        """Scan stage nodes. Override in subclasses."""
        raise NotImplementedError

    def abyss_prep_stage(self, node, team1_preset=1, team2_preset=2) -> bool:
        """Enter a stage and prepare teams. Override in subclasses."""
        raise NotImplementedError

    def abyss_mid_settle_handler(self) -> bool:
        """
        Mode-specific handler that runs before the settlement check each loop,
        e.g. Apocalyptic Shadow shows a mid-run settlement after node 1 where
        both "exit" and "go to node 2" are present, "go to node 2" must win.

        Returns:
            bool: If handled
        """
        return False

    def abyss_mid_settle_visible(self):
        return False

    def abyss_final_settle_visible(self):
        return self.appear(self.SETTLE_BUTTON)

    def abyss_battle_visible(self):
        return self.appear(WAVE_FLAG)

    def abyss_arena_visible(self):
        return self.appear(MAP_CHECK)

    def abyss_dungeon_overlay(self):
        return False

    def abyss_node_settle_visible(self):
        return self.abyss_node_settle_action()[1] is not None

    def abyss_node_settle_action(self, *, leaving=False):
        self.device.stuck_record_add('ABYSS_NODE_SETTLEMENT')
        origin = getattr(self, '_abyss_origin_single_node', False)
        return read_node_settlement(self.abyss_screens.reader, leaving=leaving or origin,
                                    final_only=not (self.HAS_NODE_SETTLEMENT or origin))

    def abyss_abort_node_settlement(self, *, skip_first_screenshot=False):
        """Exit a verified settlement without resuming battle or entering another node."""

        screens = self.abyss_screens
        clock = screens.clock
        clear_frames = 0
        if not skip_first_screenshot:
            self.device.screenshot()
        action = self.abyss_node_settle_action(leaving=True)
        if action[1] is None:
            return False
        with screens.navigation(NodeSettlementInput.timeout):
            retry = NodeSettlementInput(clock.monotonic())
            while clock.monotonic() < retry.deadline:
                if action[1] is not None:
                    clear_frames = 0
                    _, button = retry.ready(action, clock.monotonic())
                    if button is not None:
                        now = clock.monotonic()
                        if now >= retry.deadline:
                            break
                        screens.reader.click(button)
                        retry.tapped(None, now)
                        logger.info(f'Abyss abort: settlement exit ({retry.taps}/{retry.max_taps})')
                else:
                    retry.hide()
                    safe = retry.exiting and (self.abyss_home_check() or self.ui_page_appear(page_main))
                    clear_frames = clear_frames + 1 if safe else 0
                    if clear_frames >= 2:
                        logger.info('Abyss abort: confirmed departure from node settlement')
                        return True
                self.device.sleep(.5)
                self.device.screenshot()
                action = self.abyss_node_settle_action(leaving=True)
        screens.navigation_fail('Node settlement exit did not reach the stage page or main screen')

    def abyss_entry_phase(self):
        """Classify the current frame without clicking or selecting a stage."""
        if self.abyss_final_settle_visible() or self.abyss_node_settle_visible() or self.abyss_mid_settle_visible():
            return 'settlement'
        if self.abyss_arena_visible() or self.match_template_luma(BLANK_CLOSE):
            return 'arena'
        if self.abyss_battle_visible():
            return 'battle'
        if self.appear(PREP_CHECK):
            return 'prep'
        return None

    def abyss_advance_detail(self):
        return False

    def abyss_resume_prep(self, team1, team2):
        if all(self.abyss_team_filled(node) for node in (1, 2)):
            self.abyss_enter_dungeon()
        else:
            self.abyss_prep_teams_and_enter(team1_preset=team1, team2_preset=team2)

    def abyss_resume_entry(self, team1, team2):
        """Finish an existing stage before scanning or choosing another."""
        self.handle_abyss_popup()
        phase = self.abyss_entry_phase()
        if phase is None:
            return False
        logger.info(f'Abyss entry phase: {phase}, resuming current stage')
        if phase == 'detail':
            if not self.abyss_advance_detail():
                return False
            phase = self.abyss_entry_phase()
        if phase == 'prep':
            self.abyss_resume_prep(team1, team2)
        self.abyss_dungeon_loop()
        return True

    def abyss_run_challenges(self, *, team1_preset, team2_preset, max_retry, should_stop) -> tuple:
        """
        The main challenge loop shared by all modes: scan, select a target
        by star progress and per-stage attempt counts, prep, fight, repeat.

        Returns:
            tuple: (battles_fought, exhausted)
                exhausted: the relevant stage ran out of rounds, callers
                decide between deferring the task and finishing the week
        """
        budget = ChallengeAttempts(max_retry)
        self._abyss_attempt_budget = budget
        attempts = budget.counts
        self._abyss_attempts = attempts
        self._abyss_budget_stopped = False
        self._abyss_blocked = None
        self._abyss_unsupported = []
        fought = 0
        # Bounded by: 12 stages * retries plus rescans, far above any real run
        for _ in range(50):
            if should_stop():
                self._abyss_budget_stopped = True
                return fought, False
            self.abyss_goto()
            self.abyss_before_scan()
            # Let screen transition fades finish, dimmed gold stars
            # during a fade undercount otherwise
            self.device.sleep((0.8, 1.0))
            self.device.screenshot()
            nodes = self.abyss_scan_stages()
            target = abyss_select_target(
                nodes, attempts=budget.selection_counts(), max_retry=max_retry)
            if target is None:
                exhausted = abyss_has_exhausted(nodes, attempts=attempts, max_retry=max_retry)
                logger.info(f'Abyss challenges finished, fought={fought}, exhausted={exhausted}')
                return fought, exhausted
            if should_stop():
                self._abyss_budget_stopped = True
                return fought, False
            self._abyss_blocked = target.index
            result = self.abyss_try_origin(target, nodes, max_retry, team1_preset, team2_preset)
            if result is not None:
                origin_fought, _ = result
                fought += origin_fought
                continue
            logger.hr(f'Challenge {target}', level=1)
            self._abyss_entry_blocked = False
            self._as_card_node = None
            prepared = self.abyss_prep_stage(target, team1_preset=team1_preset, team2_preset=team2_preset)
            if not prepared:
                # Locked or unsupported, never retry this run
                if not self._abyss_entry_blocked:
                    attempts[target.index] = 999
                    budget.blocked.add(target.index)
                continue
            if budget.record(target.index, self._as_card_node):
                logger.info(f'Stage {target.index}: resuming node {self._as_card_node} without counting a retry')
            else:
                logger.info(f'Stage {target.index}: attempt {attempts[target.index]}/{max_retry}')
            self.abyss_dungeon_loop()
            fought += 1
        logger.warning('abyss_run_challenges hit the loop bound')
        return fought, False

    def _abyss_battle_progressing(self) -> bool:
        """
        Whether the battle screen has changed since the last call.
        Used to detect a stalled battle (auto battle off, game waiting for input).
        """
        image = cv2.resize(rgb2luma(self.device.image), (160, 90))
        prev = self._abyss_prev_frame
        self._abyss_prev_frame = image
        if prev is None:
            return True
        diff = cv2.absdiff(prev, image).mean()
        # Stalled battle (idle background animation only) measures ~6 even at
        # 20s intervals, any real combat action measures 70+
        return diff > 12.0

    def _abyss_log_unknown_screen(self):
        try:
            rows = self.abyss_screens.reader.read((0, 0, 1280, 720))
            text = [box.source[:100] for box in rows[:20]]
        except Exception as error:
            text = f'OCR unavailable ({type(error).__name__})'
        logger.warning(f'Abyss unrecognized dungeon screen: {text}')

    def abyss_dungeon_loop(self, stop_on_map=False):
        """
        State machine inside an abyss stage, see module docstring.

        Pages:
            in: loading screen towards in-dungeon map
            out: the mode's stage screen, or the arena when stop_on_map is set
        """
        logger.hr('Abyss dungeon', level=2)
        contact = None
        walker = ArenaWalker(clock=self.abyss_screens.clock, blocked_distance=self.WALK_BLOCK_DISTANCE)
        self._abyss_walk_failed = False
        # Apply the entry deadline only until the map or battle first appears.
        # Walking and battle retain their own timers.
        entry_deadline = self.abyss_screens.clock.monotonic()+90
        entry_pending = True
        # Walking this long without reaching any battle means stuck
        map_stuck = Timer(150, count=10)
        # Battle screen frozen this long means auto battle is off
        battle_stall = Timer(55, count=10)
        # Wake clicks without any screen change, see below
        stall_clicks = 0
        was_in_battle = False
        # The hidden HUD is woken at most this often, see module docstring
        hud_wake = Timer(3, count=3)
        hud_wake_clicks = 0
        # Consecutive frames with the pause button visible, the state
        # machine acts only on a stable HUD
        gate_streak = 0
        # Ult cutscenes hide the wave flag for a few seconds mid-battle,
        # only consider the battle left after a sustained absence
        battle_left = Timer(8, count=3)
        intro_check = Timer(5).start()
        self._abyss_prev_frame = None
        clock = self.abyss_screens.clock
        node_settlement = last_advanced_node = None
        unknown_log_at = None

        def log_if_unknown(now):
            nonlocal unknown_log_at
            if unknown_log_at is None:
                unknown_log_at = now + 20
            elif now >= unknown_log_at:
                unknown_log_at = now + 60
                self._abyss_log_unknown_screen()

        try:
            while 1:
                self.device.screenshot()
                battle_guard = self._abyss_battle_guard

                settlement_action = self.abyss_node_settle_action(leaving=stop_on_map)
                if settlement_action[1] is not None:
                    if contact is not None:
                        contact.up()
                        contact = None
                    now = clock.monotonic()
                    if node_settlement is None:
                        node_settlement = NodeSettlementInput(now)
                    if now >= node_settlement.deadline:
                        raise GameStuckError('Abyss node settlement did not resolve after 30 seconds')
                    reader = self.abyss_screens.reader
                    next_node, button = node_settlement.ready(settlement_action, now)
                    if button is None:
                        log_if_unknown(now)
                        continue
                    if (not node_settlement.taps and next_node is not None
                            and last_advanced_node is not None and next_node <= last_advanced_node):
                        log_if_unknown(now)
                        continue
                    if node_settlement.taps:
                        logger.info(f'Abyss node settlement: retry {button.source} '
                                    f'(tap {node_settlement.taps + 1}/{node_settlement.max_taps})')
                    elif next_node is None:
                        score = reader.text('积分', NODE_SETTLEMENT_SCORE)
                        logger.info(f'Abyss node settlement: exit; score {score.source if score else "unread"}; '
                                    'stars will be refreshed on the stage page')
                    else:
                        logger.info(f'Abyss node settlement: continue to node {next_node}')
                    now = clock.monotonic()
                    if now >= node_settlement.deadline:
                        raise GameStuckError('Abyss node settlement did not resolve after 30 seconds')
                    reader.click(button)
                    node_settlement.tapped(next_node, now)
                    if node_settlement.taps == 1:
                        unknown_log_at = None
                    if next_node is not None and node_settlement.taps == 1:
                        last_advanced_node = next_node
                        entry_pending, entry_deadline = True, now + 90
                        was_in_battle = False
                        stall_clicks = 0
                        battle_left.clear()
                        battle_stall.clear()
                        map_stuck.clear()
                        self._abyss_prev_frame = None
                        walker.reset_search()
                    continue
                if node_settlement is not None:
                    node_settlement.hide()
                if self.abyss_mid_settle_handler():
                    unknown_log_at = None
                    continue
                if self.abyss_final_settle_visible():
                    if battle_guard is not None:
                        battle_guard.finish_battle()
                    if contact is not None:
                        contact.up()
                        contact = None
                    logger.info('Abyss settlement appeared')
                    break
                # Check map and battle templates before OCR so detours can update every frame.
                in_battle = self.abyss_battle_visible()
                in_map = not in_battle and self.abyss_arena_visible()
                if in_battle or in_map:
                    node_settlement = unknown_log_at = None
                if in_battle and battle_guard is not None:
                    battle_guard.start_battle()
                # Defensive: some exit paths (e.g. failed node 1 in apocalyptic
                # shadow) land back on the stage screen without a settlement
                if not in_map and not in_battle and self.abyss_home_check():
                    if battle_guard is not None:
                        battle_guard.finish_battle()
                    if contact is not None:
                        contact.up()
                        contact = None
                    if node_settlement is not None and node_settlement.exiting:
                        self.abyss_screens.wait_home(timeout=30)
                    else:
                        self.abyss_screens.wait_home()
                        logger.info('Back at abyss stage screen without settlement')
                    return
                if (node_settlement is not None and node_settlement.exiting
                        and clock.monotonic() >= node_settlement.deadline):
                    raise GameStuckError('Abyss node settlement exit did not return to the stage page')
                # A lost battle returns to the stage prep screen after its
                # fail dialog. Back out, the run loop rescans and retries
                if self.appear(PREP_CHECK):
                    if battle_guard is not None:
                        battle_guard.finish_battle()
                    if contact is not None:
                        contact.up()
                        contact = None
                    logger.info('Returned to prep screen, battle probably failed')
                    self.abyss_exit_prep_if_stuck()
                    return

                if entry_pending:
                    if in_map or in_battle:
                        entry_pending = False
                    elif self.abyss_screens.clock.monotonic() >= entry_deadline:
                        raise AbyssWalkStuck('Abyss entry timed out: no map or battle after 90 seconds; start cleanup')
                if not in_map and not in_battle and map_stuck.started() and map_stuck.reached():
                    raise AbyssWalkStuck('Abyss walking timed out: brief map detection loss '
                                         'does not reset the 150s limit')
                if not in_battle and not in_map and intro_check.reached():
                    # Skip large-region OCR during cutscenes that hide the battle HUD.
                    intro_check.reset()
                    if self.abyss_screens.intro_button():
                        if contact is not None:
                            contact.up()
                            contact = None
                        self.abyss_screens.wait_home()
                        return
                if in_battle:
                    battle_left.clear()
                else:
                    # Cutscenes hide the wave flag, that counts as progress.
                    # Auto battle does not persist between halves, re-arm the
                    # entry click only after a sustained absence
                    battle_stall.clear()
                    self._abyss_prev_frame = None
                    if was_in_battle:
                        if not battle_left.started():
                            battle_left.start()
                        if battle_left.reached():
                            was_in_battle = False
                if in_battle:
                    map_stuck.clear()
                    walker.reset_search()
                elif not in_map and contact is not None:
                    contact.up()
                    contact = None
                    walker.pause_tracking()

                if in_battle:
                    # Battle legitimately runs for minutes without clicks
                    self.device.stuck_record_clear()
                    self.device.click_record_clear()
                    if contact is not None:
                        contact.up()
                        contact = None
                    if not was_in_battle:
                        logger.info('Abyss battle entered')
                        was_in_battle = True
                        self.combat_state_reset()
                        hud_wake.reset()
                        hud_wake_clicks = 0
                        gate_streak = 0
                    # Auto and 2x are driven by the upstream state machine,
                    # it reads real button states and never mis-toggles.
                    # Only act on a stable HUD, the fade-in of a waking HUD
                    # misreads button borders
                    if self.is_combat_executing():
                        gate_streak += 1
                        if gate_streak >= 2 and self.handle_combat_state():
                            continue
                    else:
                        gate_streak = 0
                        # HUD hidden with auto/2x not verified yet: one click
                        # on auto wakes the HUD (and flips auto on, abyss
                        # battles start with auto off; a mis-toggle would be
                        # corrected by the state machine)
                        if not (self._combat_auto_checked and self._combat_2x_checked) \
                                and hud_wake_clicks < 3 and hud_wake.reached():
                            logger.info('Battle HUD hidden, wake it via the auto button')
                            self.device.click(COMBAT_AUTO)
                            hud_wake.reset()
                            hud_wake_clicks += 1
                            continue
                    if not battle_stall.started():
                        battle_stall.start()
                    if self._abyss_battle_progressing():
                        battle_stall.reset()
                        stall_clicks = 0
                    if battle_stall.reached():
                        # A stray click may have opened a modal (e.g. ult target
                        # selection) that hides the battle controls, waking
                        # would then do nothing forever. Escalate to a
                        # task-level restart after repeated dead wakes.
                        if stall_clicks >= 3:
                            raise GameStuckError(
                                'Battle stalled even after repeated wake clicks')
                        logger.info('Battle stalled, re-verify auto/2x')
                        if not self.is_combat_executing():
                            self.device.click(COMBAT_AUTO)
                        self.combat_state_reset()
                        gate_streak = 0
                        battle_stall.reset()
                        stall_clicks += 1
                    continue

                if in_map:
                    if stop_on_map:
                        return  # Cleanup exits directly via MAP_EXIT without walking.
                    self.device.stuck_record_clear()
                    self.device.click_record_clear()
                    if not map_stuck.started():
                        map_stuck.start()
                    if map_stuck.reached():
                        raise AbyssWalkStuck('Abyss walking timed out: no battle after 150 seconds; exit the map')
                    if contact is None:
                        contact = JoystickContact(self)
                    walker.update(self,contact)
                    walker.sprint(self)
                    walker.attack(self)
                    continue

                # Overlays and popups (loading screens fall through harmlessly)
                if (self.abyss_dungeon_overlay() or handle_blank_close(self, interval=2, log=True)
                        or self.handle_tutorial() or self.handle_forgotten_hall_buff()
                        or self.handle_popup_confirm() or self.handle_popup_single()):
                    unknown_log_at = None
                    continue
                log_if_unknown(clock.monotonic())
        except AbyssWalkStuck:
            self._abyss_walk_failed = True
            raise
        finally:
            if contact is not None:
                contact.up()

        self.abyss_settle_exit()

    def abyss_settle_exit(self, skip_first_screenshot=True):
        """
        Leave the settlement screen, handle quick-clear popup and reward popups.

        Pages:
            in: settlement screen, SETTLE_BUTTON
            out: the mode's stage screen
        """
        logger.info('Abyss settle exit')
        timeout = Timer(60, count=20).start()
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if self.abyss_home_check():
                self.abyss_screens.wait_home()
                logger.info('Back at abyss stage screen')
                break
            if timeout.reached():
                logger.warning('abyss_settle_exit timeout')
                break
            if self.abyss_screens.intro_button():
                self.abyss_screens.wait_home()
                return
            if self.appear_then_click(self.SETTLE_BUTTON, interval=3):
                continue
            if self.appear_then_click(QUICK_CLEAR_CONFIRM, interval=2):
                continue
            if handle_blank_close(self, interval=2, log=True):
                continue
            if self.handle_reward():
                continue
            if self.handle_battle_pass_notification():
                continue
            if self.handle_popup_confirm():
                continue
            if self.handle_popup_single():
                continue

    def abyss_leave_arena(self):
        """Like ui_leave_special, exit only from a confirmed map without resuming walking."""
        screens = self.abyss_screens
        requested = False
        logger.info('Exit abyss map directly: MAP_EXIT -> POPUP_CONFIRM')
        with screens.navigation(45):
            for _ in range(30):
                screens.reader.snapshot()
                in_map = self.abyss_arena_visible() or self.is_in_map_exit()
                if not in_map and (self.abyss_home_check() or self.ui_page_appear(page_main)):
                    screens.recover()
                    logger.info('Exited abyss map directly')
                    return
                button = arena_exit_button(self, confirm=True, interval=2) if requested else None
                if button is None:
                    button = arena_exit_button(self, interval=2, strict=False)
                if button is not None:
                    self.device.click(button)
                    requested = True
                self.device.sleep(0.5)
        screens.navigation_fail('MAP_EXIT did not close the map')

    def abyss_cleanup_dungeon(self):
        self.device.screenshot()
        if self.abyss_abort_node_settlement(skip_first_screenshot=True):
            return
        if self.abyss_arena_visible() or (getattr(self, '_abyss_walk_failed', False) and self.is_in_map_exit()):
            self.abyss_leave_arena()
            return
        if self.abyss_battle_visible() or self.abyss_final_settle_visible():
            # If already in battle, wait for a safe screen without resuming walking on the map.
            self.abyss_dungeon_loop(stop_on_map=True)
            self.device.screenshot()
            if self.abyss_arena_visible() or self.is_in_map_exit():
                self.abyss_leave_arena()
        else:
            self.abyss_exit_prep_if_stuck()
