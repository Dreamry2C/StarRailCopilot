"""Resume or start one abyss challenge without retries or reward claims."""
from module.base.button import ButtonWrapper
from module.config.config import TaskEnd
from module.exception import GameNotRunningError, GameStuckError
from module.logger import logger
from tasks.abyss.combat import AbyssCombatLoop
from tasks.abyss.limits import AbyssBudgetReached, Clock, Deadline
from tasks.abyss.reader import normalize
from tasks.abyss.screens import MODE_HEADER, AbyssScreens
from tasks.abyss.settlement import FINAL_SETTLEMENT_MODES
from tasks.abyss.stage import abyss_select_target
from tasks.abyss.walking import AbyssWalkStuck
from tasks.apocalyptic_shadow.apocalyptic_shadow import ApocalypticShadow
from tasks.apocalyptic_shadow.entry import read_boss_info, read_boss_strategy, read_node_detail, read_rechallenge
from tasks.memory_of_chaos.memory_of_chaos import MemoryOfChaos
from tasks.pure_fiction.pure_fiction import PureFiction

MAX_MINUTES = 60
MODES = (MemoryOfChaos, PureFiction, ApocalypticShadow)
MODE_HEADERS = {'MemoryOfChaos': '混沌回忆', 'PureFiction': '虚构叙事', 'ApocalypticShadow': '末日幻影'}
NOT_FOUND = 'No abyss stage detected; no challenge completed'


class AssistDeadline(Deadline):
    """Check the assist deadline after screenshots and before clicks."""
    check_after_capture = True

    def __enter__(self):
        super().__enter__()
        self.original_click = self.device.click

        def click(*args, **kwargs):
            self.check()
            return self.original_click(*args, **kwargs)

        self.device.click = click
        return self

    def __exit__(self, *args):
        self.device.click = self.original_click
        return super().__exit__(*args)


class AbyssAssist(AbyssCombatLoop):
    # Use each original button's template and click area.
    SETTLE_BUTTON = ButtonWrapper(name='ABYSS_ASSIST_SETTLE', share=[
        button for mode in MODES for button in mode.SETTLE_BUTTON.iter_buttons()])
    HAS_NODE_SETTLEMENT = PureFiction.HAS_NODE_SETTLEMENT
    # Detect blocking at 23 px even when the arena does not identify the mode.
    WALK_BLOCK_DISTANCE = PureFiction.WALK_BLOCK_DISTANCE
    abyss_mid_settle_handler = ApocalypticShadow.abyss_mid_settle_handler
    abyss_mid_settle_visible = ApocalypticShadow.abyss_mid_settle_visible

    def abyss_home_check(self):
        for mode in MODES:
            if self.abyss_screens.home_check(mode.abyss_mode, mode.abyss_page.check_button):
                self.assist_mode = mode.abyss_mode
                return True
        return False

    def entry_mode(self):
        for mode in MODES:
            if self.appear(mode.SETTLE_BUTTON):
                return mode
        _, settle_button = self.abyss_node_settle_action()
        if settle_button is not None:
            name = FINAL_SETTLEMENT_MODES.get(normalize(settle_button.source), 'PureFiction')
            return next((mode for mode in MODES if mode.abyss_mode == name), None)
        if self.abyss_mid_settle_visible():
            return ApocalypticShadow
        reader = self.abyss_screens.reader
        if (read_boss_info(reader) or read_boss_strategy(reader)
                or read_node_detail(reader) or read_rechallenge(reader)[0]):
            return ApocalypticShadow
        if self.abyss_home_check():
            return next(mode for mode in MODES if mode.abyss_mode == self.assist_mode)
        for mode in MODES:
            label = MODE_HEADERS[mode.abyss_mode]
            names = ('忘却之庭', label) if mode is MemoryOfChaos else label
            if reader.text(names, MODE_HEADER):
                return mode
        return None

    def begin_challenge(self, mode):
        """Use the bound settings for one stage of the detected or default mode."""
        name = mode.abyss_mode
        config = self.config
        game = mode(config, device=self.device)
        self.assist_mode = name
        team1 = int(config.AbyssTeam_Team1Preset)
        team2 = int(config.AbyssTeam_Team2Preset)
        if game.abyss_entry_phase() in ('prep', 'detail'):
            return game.abyss_resume_entry(team1, team2)
        game.abyss_goto()
        game.device.screenshot()
        target = abyss_select_target(game.abyss_scan_stages())
        if target is None or not game.abyss_prep_stage(target, team1_preset=team1, team2_preset=team2):
            return False
        game.abyss_dungeon_loop()
        return True

    def run(self):
        clock = Clock()
        start = clock.monotonic()
        result = dict(mode=None, stage=None, nodes=None, result='not run', reason=NOT_FOUND)
        entered = False
        self.assist_mode = None
        self.abyss_screens = AbyssScreens(self, clock=clock)
        try:
            with AssistDeadline(self.device, start + MAX_MINUTES * 60, clock) as guard:
                guard.check()
                phase = self.abyss_entry_phase()
                if phase in ('settlement', 'battle', 'arena'):
                    entered = True
                    logger.info('Abyss Assist: resume the current challenge')
                    self.abyss_dungeon_loop()
                else:
                    entered = self.begin_challenge(self.entry_mode() or MemoryOfChaos)
                guard.check()
                if entered:
                    result.update(result='finished', reason='Challenge ended; no stage selection, rewards, or retries')
        except (TaskEnd, SystemExit):
            result.update(result='stopped', reason='User stopped Abyss Assist')
            raise
        except GameNotRunningError as error:
            result.update(result='disconnected', reason=f'Game disconnected: {error}; stop without restarting')
            logger.warning(result['reason'])
        except AbyssBudgetReached:
            result.update(result='timed out', reason='Time limit reached; stop without leaving battle or restarting')
            logger.warning(result['reason'])
        except (AbyssWalkStuck, GameStuckError) as error:
            result.update(result='stopped', reason=f'{error}; stop without exiting or restarting')
            logger.warning(result['reason'])
        except Exception as error:
            logger.exception(error)
            result.update(result='failed' if entered else 'not run', reason=f'{type(error).__name__}: {error}')
        finally:
            result.update(mode=self.assist_mode, seconds=round(clock.monotonic() - start, 1))
            # The shared dungeon loop does not report the stage or node count.
            logger.info(f'Abyss Assist: mode {result["mode"] or "unread"}; result {result["result"]}; '
                        f'{result["seconds"] / 60:.1f} min; {result["reason"]}')
        return result
