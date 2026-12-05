"""
Navigation into the three abyss-like weekly modes, all entered from the
Treasures Lightward tab of the interastral guide, plus recovery helpers
for screens outside the page system (stage prep, stray dialogs).
"""
from module.base.button import ClickButton
from module.base.decorator import cached_property
from module.base.timer import Timer
from module.logger import logger
from tasks.abyss.assets.assets_abyss_nav import TAB_TREASURES_LIGHTWARD_CHECK
from tasks.abyss.assets.assets_abyss_prep import PREP_CHECK
from tasks.abyss.guide import AbyssGuide
from tasks.abyss.screens import AbyssScreens, AbyssUnknownPage
from tasks.base.assets.assets_base_page import BACK, CLOSE, MAP_EXIT
from tasks.base.assets.assets_base_popup import POPUP_CONFIRM
from tasks.base.page import page_guide, page_main
from tasks.base.ui import UI
from tasks.combat.combat import Combat
from tasks.combat.state import CombatState

# Guide tabs are icon-only; this position selects Treasures Lightward.
TAB_TREASURES_LIGHTWARD_CLICK = ClickButton((424, 88, 494, 136), name='TAB_TREASURES_LIGHTWARD_CLICK')


def arena_exit_button(ui, *, confirm=False, interval=0, strict=True):
    if confirm:
        return POPUP_CONFIRM if ui.appear(POPUP_CONFIRM, interval=interval) else None
    if (not strict or ui.match_template_luma(MAP_EXIT)) and ui.is_in_map_exit(interval=interval):
        return MAP_EXIT
    return None


class AbyssNav(UI):
    abyss_mode = None
    abyss_page = None
    _abyss_guide_progress = None
    _abyss_full_stages = frozenset()
    _abyss_raw_ocr = ()

    def handle_abyss_popup(self):
        return self.abyss_screens.close_gameplay_intro()

    def handle_popup_confirm(self, interval=2):
        return self.handle_abyss_popup() or super().handle_popup_confirm(interval=interval)

    def handle_popup_single(self, interval=2):
        return self.handle_abyss_popup() or super().handle_popup_single(interval=interval)

    def handle_tutorial(self, interval=0.2):
        return self.handle_abyss_popup() or super().handle_tutorial(interval=interval)

    def ui_page_appear(self, page, interval=0):
        # Only mode home pages need the OCR fallback.
        if page is not self.abyss_page:
            return super().ui_page_appear(page, interval=interval)
        if interval and not self.interval_is_reached(page.check_button, interval=interval):
            return False
        present = self.abyss_home_check() and self.abyss_screens.intro_button() is None
        if present and interval:
            self.interval_reset(page.check_button, interval=interval)
        return present

    def abyss_home_check(self) -> bool:
        return self.abyss_screens.home_check(self.abyss_mode, self.abyss_page.check_button)

    @cached_property
    def abyss_guide(self):
        return AbyssGuide(self, self.abyss_screens.reader)

    @cached_property
    def abyss_screens(self):
        return AbyssScreens(self)

    def abyss_goto(self):
        """Handle intro overlays before falling back to standard navigation."""
        logger.hr(f'Abyss goto: {self.abyss_mode}', level=2)
        screens = self.abyss_screens
        screens.reader.snapshot()
        if self.abyss_home_check() or screens.intro_button():
            screens.wait_home()
            return
        self.abyss_exit_prep_if_stuck()
        if not (self.ui_page_appear(page_guide) or self.ui_page_appear(page_main)):
            try:
                if screens.recover() == 'home':
                    return
            except AbyssUnknownPage:
                with screens.navigation(90):
                    self.abyss_return_to_main()
        with screens.navigation(90):
            self.abyss_guide.open()
            self.abyss_guide.select(self.abyss_mode)
            self.abyss_guide.reader.click(self.abyss_guide.teleport)
            self.abyss_screens.wait_home(teleport=True)

    def abyss_return_to_main(self):
        """Pages: unknown page or active battle -> main."""
        if CombatState(self.config, device=self.device).is_combat_executing():
            Combat(self.config, device=self.device).combat_execute()
        self.ui_ensure(page_main, skip_first_screenshot=False)

    def abyss_guide_tab_goto(self, skip_first_screenshot=True):
        """
        Pages:
            in: page_guide
            out: page_guide, Treasures Lightward tab
        """
        timeout = Timer(10, count=10).start()
        click_interval = Timer(2)
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()

            if timeout.reached():
                logger.warning('abyss_guide_tab_goto timeout, continue anyway')
                break
            if self.match_template_color(TAB_TREASURES_LIGHTWARD_CHECK):
                logger.info('Treasures_Lightward tab selected')
                break
            if click_interval.reached():
                self.device.click(TAB_TREASURES_LIGHTWARD_CLICK)
                click_interval.reset()
                continue

    def abyss_exit_prep_if_stuck(self):
        """
        Back out if a failed or interrupted challenge leaves the unregistered prep screen open.
        """
        self.handle_abyss_popup()
        if not self.appear(PREP_CHECK):
            return
        logger.info('Stuck on a stage prep screen, back out first')
        self.abyss_exit_prep(lambda: not self.appear(PREP_CHECK), skip_first_screenshot=False)

    def abyss_exit_prep(self, finished, *, skip_first_screenshot):
        """Back out from prep until the caller's destination check succeeds."""
        timeout = Timer(20, count=10).start()
        while 1:
            if skip_first_screenshot:
                skip_first_screenshot = False
            else:
                self.device.screenshot()
            if self.handle_abyss_popup():
                continue
            if finished():
                logger.info('Left the stage prep screen')
                break
            if timeout.reached():
                logger.warning('Abyss prep exit timed out')
                break
            if self.appear_then_click(BACK, interval=2):
                continue
            if self.appear_then_click(CLOSE, interval=2):
                continue
            if self.handle_popup_confirm():
                continue
