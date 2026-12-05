from copy import copy

from module.config import server
from module.config.config import TaskEnd
from module.config.utils import get_server_next_monday_update
from module.exception import (
    GameNotRunningError, GamePageUnknownError, GameStuckError, GameTooManyClickError, RequestHumanTakeover,
)
from module.logger import logger
from tasks.abyss import limits
from tasks.abyss.arbitration import ArbitrationActions, ArbitrationCombat
from tasks.abyss.arbitration_screen import MODE as ARBITRATION
from tasks.abyss.guide import MODE_LABELS as LABELS, full, unchanged_exhausted, valid
from tasks.abyss.limits import (
    AbyssBattleTimeout, AbyssBudgetReached, AbyssInsufficientBudget, BattleDeadline, Clock, Deadline,
)
from tasks.abyss.origin import NORMAL, ORIGIN, OriginHome
from tasks.abyss.reader import NavigationError
from tasks.abyss.recovery import AbyssRecovery
from tasks.abyss.rewards import AbyssRewards, REWARD_EXIT_RESERVE, RewardBlocked
from tasks.abyss.scanning import STAGES, UnstableStageScan, complete_from_guide, merge_page, relocate_target
from tasks.abyss.screens import AbyssKnownPage, AbyssNavigationTimeout, AbyssScreens
from tasks.apocalyptic_shadow.apocalyptic_shadow import ApocalypticShadow
from tasks.base.ui import UI
from tasks.memory_of_chaos.memory_of_chaos import MemoryOfChaos
from tasks.pure_fiction.pure_fiction import PureFiction

MODES = ('MemoryOfChaos', 'PureFiction', 'ApocalypticShadow')
REWARD_EXIT_UNCONFIRMED = object()


def snapshot(nodes, mode):
    values = {str(node.index): dict(stars=node.stars, status=node.status) for node in nodes}
    complete = (len(values) == len(nodes) and set(values) == {str(i) for i in range(1, STAGES[mode] + 1)}
                and all(value['stars'] in (0, 1, 2, 3) and value['status'] != 'unknown' for value in values.values()))
    return dict(stages=values, complete=complete)


def star_text(progress):
    if not valid(progress):
        return 'unread'
    return 'unattempted (0 stars)' if progress.get('unattempted') else f'{progress["current"]}/{progress["total"]}'


def outcome_text(row, label):
    attempts = row.get('attempts') or {}
    fought = row.get('fought', 0)
    if not attempts and not fought:
        return label
    attempts_text = ', '.join(f'stage {stage:02d} ({count} attempts)' for stage, count in sorted(attempts.items()))
    played = 'Fought ' + (attempts_text if attempts else f'{fought} battles')
    if row['status'] not in ('budget', 'insufficient'):
        return f'{played}; {label}'
    before, after = row.get('before'), row.get('after')
    if (valid(before) and valid(after) and before['total'] == after['total']
            and before.get('season') == after.get('season')):
        delta = after['current'] - before['current']
        result = ('no improvement' if delta == 0 else f'gained {delta} stars' if delta > 0
                  else 'star count fell; verify manually')
        result += f' ({star_text(after)})'
    else:
        result = f'post-battle stars {star_text(after)}' if valid(after) else 'post-battle progress unconfirmed'
    return f'{played}, {result}; not enough time for more challenges'


class AbyssPrepFailure(RuntimeError):
    """Weekly-only failure before a confirmed stage entry."""


class AbyssWeeklyMode:
    """Add Memory of Chaos paging and a shared deadline to the scene classes."""

    def abyss_check_attempt_budget(self):
        deadline = getattr(self, '_abyss_task_deadline', None)
        if deadline is not None:
            remaining = deadline - self.abyss_guard.clock.monotonic()
            if remaining < limits.MIN_ATTEMPT_SECONDS:
                action = 'stop starting challenges' if limits.attempt_counts(self) else 'did not start'
                raise AbyssInsufficientBudget(
                    f'Insufficient time, {action}: {max(0, remaining) / 60:.1f} min left; '
                    f'a challenge needs at least {limits.MIN_ATTEMPT_SECONDS / 60:g} min')
        self.abyss_guard.check()

    def abyss_before_enter(self):
        self.abyss_check_attempt_budget()

    def abyss_before_scan(self):
        self._abyss_normal_only = True
        OriginHome(self).switch(NORMAL)

    def abyss_try_origin(self, target, nodes, max_retry, team1, team2):
        if target.index != STAGES[self.abyss_mode] or getattr(self, '_abyss_tried_origin', False):
            return None
        team3 = int(self.config.AbyssTeam_Team3Preset or 0)
        self._abyss_tried_origin = True
        presets = (team1, team2, team3)
        if not team3:
            return None
        if len(set(presets)) != 3 or not 1 <= team3 <= 12:
            logger.warning('Abyss: Star Origin needs three distinct presets; use normal mode')
            return None
        earlier_stars = sum(node.stars for node in nodes if node.index != target.index)
        home = OriginHome(self)
        fought, cleared = 0, False
        counts = dict.fromkeys((1, 2, 3), 0)
        if not valid(progress := getattr(self, '_abyss_guide_progress', None)):
            raise NavigationError('Abyss: missing guide progress before Star Origin')
        season = progress.get('season')
        try:
            if not home.switch(ORIGIN):
                return None
            for _ in range(3 * max_retry):
                self.abyss_check_attempt_budget()
                used = {index for index, count in counts.items() if count >= max_retry}
                card = home.choose(used)
                configured = getattr(self, '_abyss_origin_teams_saved', False)
                try:
                    entry = home.enter(card, presets, edit=not configured)
                except (NavigationError, RequestHumanTakeover) as error:
                    logger.warning(f'Abyss: Star Origin prep not verified ({error}); use normal mode')
                    self.abyss_screens.recover()
                    break
                self._abyss_origin_teams_saved = True
                for index in counts if entry == 'full' else (card.index,):
                    counts[index] += 1
                self._abyss_origin_single_node = entry != 'full'
                try:
                    self.abyss_dungeon_loop()
                finally:
                    self._abyss_origin_single_node = False
                fought += 1
                progress = self.abyss_guide.observe(self.abyss_mode)
                if not valid(progress) or (season and progress.get('season') not in (None, '', season)):
                    raise NavigationError('Abyss: guide progress changed unexpectedly after Star Origin')
                self._abyss_guide_progress = progress
                if progress['current'] == earlier_stars + 3:
                    self._abyss_origin_full = target.index
                    cleared = True
                    break
                self.abyss_goto()
                if not home.switch(ORIGIN):
                    break
        except (NavigationError, RequestHumanTakeover) as error:
            logger.warning(f'Abyss: Star Origin incomplete ({error})')
            self.abyss_screens.recover()
        if not cleared:
            self.abyss_goto()
            if not home.switch(NORMAL):
                raise NavigationError('Abyss: cannot verify normal mode after Star Origin')
        return fought, cleared

    def as_allow_attempt(self, card_node=None):
        self.abyss_check_attempt_budget()
        return super().as_allow_attempt(card_node)

    def _complete_scan(self, nodes):

        if any(node.stars is None or node.status == 'unknown' for node in nodes):
            raise UnstableStageScan('Conflicting stage readings; cannot infer missing stars')
        origin_full = getattr(self, '_abyss_origin_full', None)
        if origin_full is not None:
            nodes = [copy(node) if node.index == origin_full else node for node in nodes]
            for node in nodes:
                if node.index == origin_full:
                    node.stars, node.status = 3, 'cleared'
        full_stages = getattr(self, '_abyss_full_stages', set())
        if any(node.index in full_stages and node.stars != 3 for node in nodes):
            raise UnstableStageScan('A confirmed full-star stage changed; stop using earlier guide progress')
        complete = complete_from_guide(
            nodes, self.abyss_mode, getattr(self, '_abyss_guide_progress', None), full_stages)
        if complete is None and snapshot(nodes, self.abyss_mode)['complete']:
            complete = nodes
        if complete is not None:
            self._abyss_full_stages = full_stages | {node.index for node in complete if node.stars == 3}
        return complete

    def abyss_scan_stages(self):
        if self.abyss_mode != 'MemoryOfChaos':
            nodes = super().abyss_scan_stages()
            complete = self._complete_scan(nodes)
            if complete is None:
                raise RuntimeError('Missing stages or unknown stars; stop this mode')
            return complete
        # Start on the current page in case it contains all missing stars.
        nodes = self._moc_page()
        found = {}
        merge_page(found, nodes)
        complete = self._complete_scan(list(found.values()))
        if complete is not None:
            return sorted(complete, key=lambda node: node.index)
        for left, limit in ((True, 6), (False, 8)):
            for _ in range(limit):
                if (1 if left else 12) in {node.index for node in nodes}:
                    break
                nodes, moved = self._moc_turn(left, nodes)
                merge_page(found, nodes)
                complete = self._complete_scan(list(found.values()))
                if complete is not None:
                    return sorted(complete, key=lambda node: node.index)
                if not moved:
                    break
        raise RuntimeError('Incomplete Memory of Chaos scan: paging failed or some missing stars were not found')

    def _moc_page(self):
        self.device.screenshot()
        return super().abyss_scan_stages()

    def _moc_swipe(self, left):
        points = ((300, 480), (1100, 480)) if left else ((1100, 480), (300, 480))
        self.device.swipe(*points, name='MOC_STAGE_PAGE')
        self.device.sleep(0.7)

    def _moc_turn(self, left, before, *, relocating=False):
        read_page = self._relocation_page if relocating else self._moc_page
        signature = {node.index for node in before}
        self._moc_swipe(left)
        after = read_page()
        for retry in range(2):
            if {node.index for node in after} != signature:
                return after, True
            if (not relocating
                    and {node.index: node.stars for node in after} != {node.index: node.stars for node in before}):
                raise UnstableStageScan('Star colors changed without paging; cannot infer missing stars')
            logger.info(f'Memory of Chaos stage numbers did not change; retry with a slow drag ({retry + 1}/2)')
            points = ((260, 480), (1060, 480)) if left else ((1060, 480), (260, 480))
            self.device.drag(*points, swipe_duration=0.7 + retry * 0.1, name='MOC_STAGE_PAGE_SLOW')
            self.device.sleep(1)
            after = read_page()
        return after, {node.index for node in after} != signature

    def _relocation_page(self):
        # Read only visible stage numbers, without rescanning or inferring stars.
        self.device.screenshot()
        return [node for node in self._abyss_scan_frame() if not node.inferred_full and node.button is not None]

    def abyss_prep_stage(self, node, **kwargs):
        try:
            return self._weekly_prep_stage(node, **kwargs)
        except (AbyssBudgetReached, UnstableStageScan):
            raise
        except (RequestHumanTakeover, RuntimeError, GamePageUnknownError,
                GameStuckError, GameTooManyClickError) as error:
            raise AbyssPrepFailure(str(error)) from error

    def _weekly_prep_stage(self, node, **kwargs):
        self.abyss_check_attempt_budget()
        if node is not None:
            visited = set()
            for _ in range(8):
                target, visible = relocate_target(self, node, self._abyss_scan_frame)
                if target is not None:
                    node = target
                    break
                if self.abyss_mode != 'MemoryOfChaos':
                    raise UnstableStageScan(f'Could not relocate stage {node.index}; do not click stale coordinates')
                signature = frozenset(stage.index for stage in visible)
                if not signature or signature in visited:
                    raise RuntimeError('Could not relocate Memory of Chaos stage; do not click stale coordinates')
                visited.add(signature)
                visible, moved = self._moc_turn(node.index < min(signature), visible, relocating=True)
                if not moved:
                    raise RuntimeError('Could not relocate Memory of Chaos stage: paging failed')
            else:
                raise RuntimeError('Could not relocate Memory of Chaos stage; do not click stale coordinates')
        self.abyss_check_attempt_budget()
        return super().abyss_prep_stage(node, **kwargs)

    def abyss_enter_dungeon(self, *args, **kwargs):
        self.abyss_check_attempt_budget()
        return super().abyss_enter_dungeon(*args, **kwargs)

    def abyss_dungeon_loop(self, *args, **kwargs):
        # Cleanup time does not extend the deadline for an active challenge.
        deadline = getattr(self, '_abyss_task_deadline', self.abyss_guard.deadline)
        guard = BattleDeadline(self.device, deadline, self.abyss_guard.clock)
        previous = getattr(self, '_abyss_battle_guard', None)
        self._abyss_battle_guard = guard
        try:
            with guard:
                guard.check()
                return super().abyss_dungeon_loop(*args, **kwargs)
        finally:
            self._abyss_battle_guard = previous


class WeeklyMemoryOfChaos(AbyssWeeklyMode, MemoryOfChaos):
    pass


class WeeklyPureFiction(AbyssWeeklyMode, PureFiction):
    pass


class WeeklyApocalypticShadow(AbyssWeeklyMode, ApocalypticShadow):
    pass


class WeeklyArbitration(AbyssWeeklyMode, ArbitrationCombat):
    pass


WEEKLY_MODES = {scene.abyss_mode: scene for scene in (
    WeeklyMemoryOfChaos,
    WeeklyPureFiction,
    WeeklyApocalypticShadow,
    WeeklyArbitration,
)}


def weekly_scene(owner, mode, deadline, clock):
    game = WEEKLY_MODES[mode](owner.config, device=owner.device)
    game.abyss_guard = Deadline(owner.device, deadline, clock)
    game._abyss_task_deadline = deadline
    game.abyss_screens = AbyssScreens(game, clock=clock)
    return game


class AbyssModeActions:
    def __init__(self, owner, mode, deadline, clock):
        self.game = weekly_scene(owner, mode, deadline, clock)
        self.clock, self.deadline, self.mode = clock, deadline, mode
        self.cleanup_until = None

    def cleanup_budget(self):
        if self.cleanup_until is None:
            self.cleanup_until = max(self.deadline, self.clock.monotonic() + 90)
        self.game.abyss_guard.deadline = self.cleanup_until

    def scan(self, cleanup=False):
        game = self.game
        if cleanup:
            self.cleanup_budget()
        with game.abyss_guard:
            progress = game.abyss_guide.observe(self.mode)
            game._abyss_guide_progress = progress.copy()
            game._abyss_full_stages = set()
            if progress.get('season'):
                self.guide_season = progress['season']
            elif getattr(self, 'guide_season', None):
                progress['season'] = self.guide_season
                logger.info(f'Reuse the season name read earlier in this run: {self.guide_season}')
            # Enter only an unfinished mode whose season name is missing.
            if not full(progress) and not progress.get('season'):
                game.abyss_goto()
                progress['season'] = game.abyss_guide.stage_season(self.mode)
                if progress['season']:
                    self.guide_season = progress['season']
            game._abyss_guide_progress = progress.copy()
            return progress

    def fight(self):
        game, config = self.game, self.game.config
        presets = [int(getattr(config, f'AbyssTeam_Team{index}Preset')) for index in (1, 2)]
        if len(set(presets)) != 2 or any(not 1 <= preset <= 12 for preset in presets):
            raise ValueError('Select two different in-game team presets between 1 and 12')
        game.abyss_guard.deadline = self.deadline
        try:
            with game.abyss_guard:
                fought, exhausted = game.abyss_run_challenges(
                    max_retry=max(1, min(5, int(config.Abyss_MaxRetry))),
                    team1_preset=presets[0], team2_preset=presets[1],
                    should_stop=lambda: self.deadline - self.clock.monotonic() < limits.MIN_ATTEMPT_SECONDS)
        except Exception as error:
            try:
                game.abyss_abort_node_settlement()
            except Exception as cleanup_error:
                logger.warning(f'Abyss abort: could not verify settlement departure: {cleanup_error}')
            if isinstance(error, (AbyssBattleTimeout, AbyssInsufficientBudget, GameNotRunningError)):
                error.stage = getattr(game, '_abyss_blocked', None)
            raise
        game.abyss_abort_node_settlement()
        status = ('insufficient' if game._abyss_budget_stopped else 'unsupported' if game._abyss_unsupported
                  else 'exhausted' if exhausted else 'completed')
        return dict(status=status, blocked=game._abyss_blocked if status != 'completed' else None,
                    unsupported=game._abyss_unsupported, fought=fought, attempts=limits.attempt_counts(game))

    def stop_at_safe_page(self):
        self.cleanup_budget()
        with self.game.abyss_guard:
            self.game.abyss_cleanup_dungeon()
        with self.game.abyss_guard:
            self.return_main()

    def cancel_unstarted(self):
        """Leave prep or the mode page without waiting for battle again."""
        self.cleanup_budget()
        with self.game.abyss_guard:
            self.return_main()

    def return_main(self):
        # Close overlays before standard navigation; retry a late intro once.
        for attempt in range(2):
            try:
                self.game.abyss_screens.recover()
                self.game.ui_goto_main()
                return
            except GamePageUnknownError:
                if attempt:
                    self.game.abyss_screens.fail('Overlay reappeared while returning to the main screen')

    def claim_and_leave(self):
        result = None
        now = self.clock.monotonic()
        until = min(self.deadline, now + 75)
        try:
            if until - now < 35:
                logger.info(f'Abyss rewards: skipped {LABELS[self.mode]} (not enough time)')
            else:
                with Deadline(self.game.device, until - REWARD_EXIT_RESERVE, self.clock):
                    self.game.abyss_goto()
                result, safe = AbyssRewards(self.game, self.mode, until).run()
                if not safe:
                    return REWARD_EXIT_UNCONFIRMED
        except (TaskEnd, RequestHumanTakeover):
            raise
        except Exception as error:
            logger.warning(f'Abyss rewards: {LABELS[self.mode]}: {error}')
        try:
            self.cleanup_budget()
            with self.game.abyss_guard:
                self.return_main()
        except (TaskEnd, RequestHumanTakeover):
            raise
        except Exception as error:
            logger.warning(f'Abyss rewards: could not return from {LABELS[self.mode]}: {error}')
            return REWARD_EXIT_UNCONFIRMED
        return result

    def leave_guide(self):
        with self.game.abyss_guard:
            self.game.ui_goto_main()


class Abyss(UI):
    def run(self):
        try:
            next_week = get_server_next_monday_update(self.config.Scheduler_ServerUpdate)
            if server.lang != 'cn':
                logger.warning('Abyss supports the Simplified Chinese client only')
                self.config.task_delay(target=next_week)
                return

            # Let the framework start the game first; the upfront delay below is only for runs that really began
            if not self.device.app_is_running():
                raise GameNotRunningError('Game not running')

            self.device.screenshot()
            AbyssRecovery(self).run_if_stranded()

            # A run interrupted by a crash is not retried until next week.
            self.config.task_delay(target=next_week)
            results = self._run_modes()
            if any(row.get('unsafe') and not row.get('known_page') for row in results.values()):
                raise GameStuckError('Abyss stopped on an unknown page')
            if any(row.get('status') == 'timeout' for row in results.values()):
                logger.warning('An abyss battle is still running after its time limit, restart the game')
                raise GameStuckError('Abyss battle exceeded its time limit')
            self.config.task_delay(target=next_week)
            return results
        except (TaskEnd, GameNotRunningError, GameStuckError, RequestHumanTakeover):
            raise
        except Exception as error:
            logger.exception(error)
            logger.warning('Abyss stopped, other tasks continue')

    def _run_modes(self):
        config = self.config
        clock = Clock()
        deadline = clock.monotonic() + max(1, float(config.Abyss_MaxMinutes)) * 60
        results = {}
        unsafe = False
        exit_pending = None
        halt = None
        order = MODES
        if getattr(config, f'Abyss_{ARBITRATION}', False):
            order = (*order, ARBITRATION)
        for mode in order:
            if not getattr(config, f'Abyss_{mode}'):
                results[mode] = dict(status='disabled', before=None, after=None, blocked=None, manual=False)
                continue
            if unsafe:
                results[mode] = dict(status='unsafe', before=None, after=None, blocked=None, manual=True)
                continue
            if halt:
                results[mode] = dict(status=halt[0], error=halt[1], before=None, after=None, blocked=None, manual=True)
                continue
            if deadline - clock.monotonic() < limits.MIN_ATTEMPT_SECONDS:
                results[mode] = dict(status='insufficient', before=None, after=None, blocked=None, manual=True)
                continue

            row = dict(status='error', before=None, after=None, blocked=None, manual=True, unsupported=[])
            action = None
            try:
                if mode == ARBITRATION:
                    action = ArbitrationActions(weekly_scene(self, mode, deadline, clock), deadline, clock)
                else:
                    action = AbyssModeActions(self, mode, deadline, clock)
                try:
                    row['before'] = action.scan()
                except (NavigationError, AbyssBudgetReached, GamePageUnknownError,
                        GameStuckError, GameTooManyClickError):
                    if exit_pending is None:
                        raise
                    logger.warning(f'Abyss: could not safely navigate to {LABELS[mode]}: {exit_pending}')
                    row.update(status='navigation', error=exit_pending)
                    results[mode] = row
                    continue
                exit_pending = None
                if not valid(row['before']):
                    raise RuntimeError('Guide star count unreadable; do not guess progress')
                if mode == ARBITRATION and row['before'].get('locked'):
                    row.update(status='locked', after=row['before'], manual=False)
                    self._save_progress(mode, row['after'], row['status'])
                    action.leave_guide()
                    results[mode] = row
                    continue
                challenged = False
                if full(row['before']):
                    row.update(status='full', after=row['before'], manual=False)
                elif mode != ARBITRATION and unchanged_exhausted(config.Abyss_Exhausted.get(mode), row['before']):
                    row.update(status='unchanged', after=row['before'], manual=True)
                else:
                    challenged = True
                    try:
                        row.update(action.fight())
                    except (AbyssPrepFailure, UnstableStageScan) as error:
                        exit_pending = self._recover_prep_failure(mode, action, row, error)
                        results[mode] = row
                        continue
                claim = action.claim_and_leave()
                if isinstance(claim, RewardBlocked):
                    row['claim_result'] = claim.message
                if claim is REWARD_EXIT_UNCONFIRMED:
                    exit_pending = 'Previous reward panel exit was not confirmed'
                    if challenged and row['status'] != 'insufficient':
                        row['status'] = 'incomplete'
                elif challenged or mode == ARBITRATION:
                    try:
                        row['after'] = action.scan(cleanup=True)
                    except (NavigationError, AbyssBudgetReached) as error:
                        if mode != ARBITRATION:
                            raise
                        row.update(after=row['before'], error=str(error))
                        if row['status'] != 'insufficient':
                            row['status'] = 'incomplete'
                    if row['status'] == 'insufficient':
                        pass  # Keep the budget warning even if the post-battle scan succeeds.
                    elif not valid(row['after']):
                        row['status'] = 'incomplete'
                    elif full(row['after']) and row['status'] != 'incomplete':
                        row['status'] = 'full'
                        row['blocked'] = None
                    row['manual'] = not full(row['after'])
                if claim is not REWARD_EXIT_UNCONFIRMED and (challenged or mode == ARBITRATION):
                    action.leave_guide()
                self._save_progress(mode, row['after'], row['status'])
            except (TaskEnd, RequestHumanTakeover):
                raise
            except Exception as error:
                row['attempts'] = limits.attempt_counts(getattr(action, 'game', None)) or row.get('attempts', {})
                terminal = self._attempt_failure(error, action, mode, row)
                if terminal is not None:
                    halt = terminal
                else:
                    row['error'] = f'{type(error).__name__}: {error}'
                    if isinstance(error, (AbyssBudgetReached, AbyssNavigationTimeout)):
                        row['status'] = 'budget' if clock.monotonic() >= deadline else 'navigation'
                        if row['status'] == 'navigation' and isinstance(error, AbyssBudgetReached):
                            row['error'] = 'Navigation timed out before recognizing the mode home screen'
                    else:
                        row['status'] = 'error'
                    logger.warning(f'{LABELS[mode]} stopped: {row["error"]}')
                    if action is not None:
                        try:
                            action.stop_at_safe_page()
                        except (TaskEnd, RequestHumanTakeover):
                            raise
                        except Exception as cleanup_error:
                            terminal = self._attempt_failure(cleanup_error, action, mode, row)
                            if terminal is not None:
                                halt = terminal
                            else:
                                logger.warning(f'Abyss cleanup unconfirmed: {type(cleanup_error).__name__}')
                                row['unsafe'] = unsafe = True
                                if isinstance(cleanup_error, AbyssKnownPage):
                                    row['known_page'] = True
                                    row['error'] += f'; {cleanup_error}'
                                else:
                                    row['error'] += f'; Abyss stopped on an unknown page: {cleanup_error}'
            results[mode] = row

        labels = dict(full='Full stars', completed='Challenge strategy complete', exhausted='Retries exhausted',
                      unchanged='Season progress unchanged', disabled='Disabled', budget='Time budget reached',
                      insufficient='Not enough time to start', timeout='Timed out', stopped='Remaining modes stopped',
                      navigation='Navigation timed out or mode home not recognized', error='Failed',
                      incomplete='Final scan incomplete', unsafe='Previous mode did not reach a safe page',
                      unsupported='Unsupported stage type', prep_failed='Stage preparation failed', locked='Locked')
        for mode, row in results.items():
            season = (row['after'] or row['before'] or {}).get('season') or 'unread'
            follow_up = 'manual team setup and retries needed' if row['manual'] else 'no manual follow-up'
            text = (f'{LABELS[mode]}: {outcome_text(row, labels[row["status"]])}; '
                    f'stars {star_text(row["before"])} → {star_text(row["after"])}; season {season}; '
                    f'blocked stage {row.get("blocked") or "none or unconfirmed"}; {follow_up}')
            if row.get('unsupported'):
                text += f'; skipped unsupported stages {row["unsupported"]}, such as three-team Star Origin'
            if row.get('error'):
                text += f'; error: {row["error"]}'
            if row.get('claim_result'):
                text += f'; claim: {row["claim_result"]}'
            logger.info(text)
        return results

    def _recover_prep_failure(self, mode, action, row, error):
        label = LABELS[mode]
        row.update(status='prep_failed', attempted=True, error=str(error), after=row['before'],
                   blocked=getattr(action.game, '_abyss_blocked', None), attempts=limits.attempt_counts(action.game))
        logger.warning(f'{label} stage {row["blocked"]} preparation stopped: {error}')
        try:
            action.cancel_unstarted()
        except (TaskEnd, GameNotRunningError):
            raise
        except Exception as cleanup_error:
            logger.warning(f'{label}: prep exit unconfirmed; skipping reward navigation: {cleanup_error}')
            self._save_progress(mode, row['after'], row['status'])
            return 'Previous stage prep exit was not confirmed'

        try:
            progress = action.scan(cleanup=True)
            if not valid(progress):
                raise ValueError('Guide star count unreadable')
            row['after'] = progress
        except (TaskEnd, GameNotRunningError):
            raise
        except Exception as scan_error:
            logger.warning(f'{label}: using last verified stars after prep failure: {scan_error}')
        self._save_progress(mode, row['after'], row['status'])

        try:
            claim = action.claim_and_leave()
        except RequestHumanTakeover as claim_error:
            logger.warning(f'{label}: could not return safely from reward navigation: {claim_error}')
            claim = REWARD_EXIT_UNCONFIRMED
        if isinstance(claim, RewardBlocked):
            row['claim_result'] = claim.message
        if claim is REWARD_EXIT_UNCONFIRMED:
            return 'Previous reward panel exit was not confirmed'
        return None

    def _save_progress(self, mode, progress, status):
        if not valid(progress):
            return
        if mode == ARBITRATION:
            self.config.stored.AnomalyArbitration.value = f'{progress["knight"]}/9, {progress["king"]}/3'
            return
        total = progress['total'] or 0
        exhausted = self.config.Abyss_Exhausted.copy()
        if status in ('exhausted', 'unchanged'):
            exhausted[mode] = dict(current=progress['current'], total=total, season=progress.get('season') or '')
        else:
            exhausted.pop(mode, None)
        with self.config.multi_set():
            getattr(self.config.stored, mode).set(progress['current'], total)
            if exhausted != self.config.Abyss_Exhausted:
                self.config.Abyss_Exhausted = exhausted

    def _attempt_failure(self, error, action, mode, row):
        """Return the halt reason for time failures, or None for ordinary errors."""
        if isinstance(error, GameNotRunningError):
            raise error
        if not isinstance(error, (AbyssBattleTimeout, AbyssInsufficientBudget)):
            return None
        row.update(status='timeout' if isinstance(error, AbyssBattleTimeout) else 'insufficient',
                   error=str(error), manual=True)
        stage = getattr(error, 'stage', None)
        if type(stage) is not int and action is not None:
            stage = getattr(getattr(action, 'game', None), '_abyss_blocked', None)
        if type(stage) is int:
            row['blocked'] = stage
        halt = ('stopped', 'Previous mode timed out; remaining modes stopped')
        if isinstance(error, AbyssInsufficientBudget):
            halt = ('insufficient', 'Not enough time to start the remaining modes')
            if action is not None:
                try:
                    action.cancel_unstarted()
                except (TaskEnd, GameNotRunningError, RequestHumanTakeover):
                    raise
                except Exception as cleanup_error:
                    row['error'] += f'; no new challenge started, return page unconfirmed: {cleanup_error}'
        self._save_progress(mode, row['after'] or row['before'], row['status'])
        logger.warning(f'{LABELS[mode]} stopped: {row["error"]}; {halt[1]}')
        return halt
