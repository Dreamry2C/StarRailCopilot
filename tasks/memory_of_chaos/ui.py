import re

from tasks.abyss.reader import stage_digits
from module.base.button import ClickButton
from module.ocr.ocr import Ocr
from tasks.abyss.combat import AbyssCombatLoop
from tasks.abyss.stage import AbyssStageNode, abyss_count_stars
from tasks.base.page import page_forgotten_hall
from tasks.abyss.scanning import scan_for_challenge
from tasks.abyss.stage_ocr import split_stage_rows


class MemoryOfChaosUI(AbyssCombatLoop):
    abyss_mode = 'MemoryOfChaos'
    abyss_page = page_forgotten_hall

    def _moc_stage_stars(self, box) -> int:
        """
        At 1280x720, read three slots below the number, 28 px apart, without star OCR.
        """
        area = (box[0]+4, box[3]-2, box[0]+88, box[3]+34)
        return abyss_count_stars(self.device.image, area, compensate_background=True)

    def abyss_scan_stages(self):
        self.abyss_screens.wait_home()
        return scan_for_challenge(self, self._abyss_scan_frame)

    def _abyss_scan_frame(self):
        # Read the current frame only; do not mix coordinates across animations.
        ocr = Ocr(ClickButton((140, 240, 1280, 600), name='OCR_MOC_STAGE'), lang='cn')
        nodes = []
        results = ocr.detect_and_ocr(self.device.image)
        self._abyss_raw_ocr = [row.ocr_text for row in results]
        results = split_stage_rows(self.device.image, results, maximum=12,
                                   number_height=64, raw=self._abyss_raw_ocr)
        for row in results:
            text = stage_digits(row.ocr_text.strip())
            if not re.fullmatch(r'0?\d{1,2}', text):
                continue
            index = int(text)
            if not 1 <= index <= 12:
                continue
            box = tuple(row.box)
            # Filter out small text such as round counts in the Star Origin panel.
            if box[3]-box[1] < 28:
                continue
            node = AbyssStageNode(index, ClickButton(box, name=f'STAGE_{index:02d}'))
            node.stars = self._moc_stage_stars(box)
            node.color_stars = node.stars
            if node.stars is not None:
                node.status = 'cleared' if node.stars else 'open'
            nodes.append(node)
        return sorted(nodes, key=lambda n:n.index)
