"""Abyss task deadlines: total budget, minimum time per attempt and per-battle limit."""
import time

from module.logger import logger

# Reserve time to start an attempt; cap the duration of any one battle separately.
MIN_ATTEMPT_SECONDS = 8 * 60
MAX_BATTLE_SECONDS = 60 * 60


def attempt_counts(game):
    """Count actual stage entries, excluding the locked or unsupported sentinel of 999."""
    counts = getattr(game, '_abyss_attempts', None)
    if not isinstance(counts, dict):
        return {}
    return {stage: count for stage, count in counts.items()
            if type(stage) is int and 1 <= stage <= 12 and type(count) is int and 0 < count < 999}


class Clock:
    """Monotonic time source shared by Abyss waits and their tests."""
    monotonic = staticmethod(time.monotonic)


class AbyssBudgetReached(RuntimeError):
    pass


class Deadline:
    """Raise from device.screenshot() at the deadline to stop existing wait loops.

    Entering clears click and stuck records. Instances are not reentrant.
    Restore the original screenshot method on exit, even on error.
    """
    check_after_capture = False

    def __init__(self, device, deadline, clock, timeout_error=None):
        self.device, self.deadline, self.clock = device, deadline, clock
        self.timeout_error = timeout_error

    def check(self):
        if self.clock.monotonic() >= self.deadline:
            if self.timeout_error is not None:
                raise self.timeout_error()
            raise AbyssBudgetReached('Abyss time budget reached')

    def __enter__(self):
        self.device.click_record_clear()
        self.device.stuck_record_clear()
        self.original = self.device.screenshot

        def screenshot(*args, **kwargs):
            self.check()
            result = self.original(*args, **kwargs)
            if self.check_after_capture:
                self.check()
            return result

        self.device.screenshot = screenshot
        return self

    def __exit__(self, *_):
        self.device.screenshot = self.original


class AbyssInsufficientBudget(AbyssBudgetReached):
    pass


class AbyssBattleTimeout(RuntimeError):
    pass


class BattleDeadline(Deadline):
    """Start at first battle detection and check after capture; cutscenes and node changes do not reset it."""
    check_after_capture = True

    def __init__(self, device, deadline, clock):
        super().__init__(device, deadline, clock)
        self.battle_until = None

    def start_battle(self):
        if self.battle_until is None:
            self.battle_until = self.clock.monotonic() + MAX_BATTLE_SECONDS
            logger.info(f'Abyss battle limit: {MAX_BATTLE_SECONDS / 60:g} min per battle, '
                        f'{max(0, self.deadline - self.clock.monotonic()) / 60:.1f} min left for task')
        self.check()

    def check(self):
        now = self.clock.monotonic()
        if now >= self.deadline:
            raise AbyssBattleTimeout('Abyss time budget reached while waiting for battle')
        if self.battle_until is not None and now >= self.battle_until:
            raise AbyssBattleTimeout(f'Battle reached its {MAX_BATTLE_SECONDS / 60:g} min limit')

    def finish_battle(self):
        self.check()
        self.battle_until = None  # Keep only the task deadline after settlement or return to prep.
