from module.base.button import ClickButton
from module.logger import logger
from tasks.abyss.combat import AbyssCombatLoop
from tasks.abyss.stage import AbyssStageNode, abyss_count_stars
from tasks.base.page import page_apocalyptic_shadow
from tasks.abyss.screens import AS_STAGE_BAR, stage_indices
from tasks.abyss.scanning import scan_for_challenge
from tasks.apocalyptic_shadow.stages import read_slots, NUMBER_AREAS, STAR_AREAS, TEXT_AREAS


class ApocalypticShadowUI(AbyssCombatLoop):
    abyss_mode = 'ApocalypticShadow'
    abyss_page = page_apocalyptic_shadow

    def as_ensure_stage_list(self):
        """Wait for the stage bar without clicking the center button that opens team prep."""
        screens = self.abyss_screens
        screens.wait_home()
        stable = 0
        with screens.navigation(60):
            for _ in range(12):
                screens.reader.snapshot()
                if screens.intro_button():
                    screens.wait_home()
                    stable = 0
                    continue
                indices = stage_indices(screens.reader.read(AS_STAGE_BAR), 'ApocalypticShadow')
                # With guide progress, a single visible number lets the two-frame scan verify missing stars.
                minimum = 1 if isinstance(getattr(self, '_abyss_guide_progress', None), dict) else 2
                if len(indices) >= minimum and self.abyss_home_check():
                    stable += 1
                    if stable >= 2:
                        return
                else:
                    stable = 0
                self.device.sleep(1)
        screens.navigation_fail('Apocalyptic Shadow stage bar unconfirmed; did not click Go to Challenge')

    def abyss_scan_stages(self):
        self.as_ensure_stage_list()
        return scan_for_challenge(self, self._abyss_scan_frame, required=range(1,5))

    def _abyss_scan_frame(self):
        reader = self.abyss_screens.reader
        results = reader.read(AS_STAGE_BAR)
        self._abyss_raw_ocr = [row.source for row in results]
        readings = read_slots(results)
        # Split merged boxes at the number on the left; re-read only ambiguous or missing slot text.
        missing = [r.index for r in readings if not r.seen or r.status == 'unknown']
        if missing:
            with reader.batch([TEXT_AREAS[i-1] for i in missing]):
                for index in missing:
                    local = reader.read(TEXT_AREAS[index-1])
                    self._abyss_raw_ocr.extend(row.source for row in local)
                    readings[index-1] = read_slots(local)[index-1]
        logger.info(f'Abyss stage raw OCR: {self._abyss_raw_ocr}')
        nodes = []
        for reading in readings:
            if not reading.seen:
                continue  # Do not infer unread stage numbers from fixed slot positions.
            node = AbyssStageNode(reading.index,
                ClickButton(NUMBER_AREAS[reading.index-1], name=f'STAGE_{reading.index:02d}'))
            node.status = reading.status
            if node.status == 'in_progress':
                node.status, node.in_progress = 'open', True
            count = abyss_count_stars(self.device.image, STAR_AREAS[reading.index-1], bright_core=True)
            node.color_stars = count
            node.stars = 0 if node.status in ('open','locked') else count
            nodes.append(node)
        return nodes
