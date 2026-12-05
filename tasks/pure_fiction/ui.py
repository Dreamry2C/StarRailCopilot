import re

from tasks.abyss.reader import stage_digits
from module.base.button import ClickButton
from module.ocr.ocr import Ocr
from tasks.abyss.combat import AbyssCombatLoop
from tasks.abyss.stage import AbyssStageNode, abyss_count_stars
from tasks.base.page import page_pure_fiction
from tasks.abyss.scanning import scan_for_challenge
from tasks.abyss.stage_ocr import split_stage_rows

# Stage node status texts below stage numbers
STATUS_LOCKED = '未解锁'
STATUS_OPEN = '尚未挑战'
STATUS_QUICK_CLEAR = '快速通关'
STATUS_SCORE = '积分'
class PureFictionUI(AbyssCombatLoop):
    abyss_mode = 'PureFiction'
    abyss_page = page_pure_fiction

    OCR_STAGE_REGION = (280, 175, 1240, 630)

    def abyss_scan_stages(self):
        self.abyss_screens.wait_home()
        return scan_for_challenge(self, self._abyss_scan_frame, required=range(1, 5))

    def _abyss_scan_frame(self):
        ocr = Ocr(ClickButton(self.OCR_STAGE_REGION, name='OCR_PF_STAGE'), lang='cn')
        results = ocr.detect_and_ocr(self.device.image)
        self._abyss_raw_ocr = [row.ocr_text for row in results]
        results = split_stage_rows(self.device.image, results, maximum=4,
                                   number_height=32, raw=self._abyss_raw_ocr)
        sidebar = any(row.box[0] >= 890 and any(word in row.ocr_text for word in
                      ('节点', '已击败', '重新挑战')) for row in results)
        right = 885 if sidebar else 1240
        digits, statuses = [], []

        def digit(row):
            text = stage_digits(row.ocr_text.strip())
            box = tuple(row.box)
            # Stage numbers are 01–04; reject single digits misread from flags and scores.
            if re.fullmatch(r'0[1-4]', text) and box[2] <= right and box[3]-box[1] >= 18:
                return int(text), box

        for row in results:
            text = stage_digits(row.ocr_text.strip())
            box = tuple(row.box)
            if box[2] > right:
                continue
            number = digit(row)
            if number:
                digits.append(number)
            elif STATUS_LOCKED in text:
                statuses.append((box, 'locked'))
            elif STATUS_OPEN in text:
                statuses.append((box, 'open'))
            elif STATUS_QUICK_CLEAR in text or STATUS_SCORE in text:
                statuses.append((box, 'cleared'))

        def below(sbox, box, status):
            gap = -6 if status == 'locked' else 15
            return abs(sbox[0]-box[0]) < 18 and gap <= sbox[1]-box[3] < 65

        # Wide OCR can miss 01; use status text to locate it, then confirm the number in a tight crop.
        for sbox, status in statuses:
            if any(below(sbox, box, status) for _, box in digits):
                continue
            area = (sbox[0]-8, sbox[1]-70, sbox[0]+55, sbox[1]-22)
            local = Ocr(ClickButton(area, name='OCR_PF_MISSING_STAGE'), lang='cn')
            for row in local.detect_and_ocr(self.device.image):
                self._abyss_raw_ocr.append(row.ocr_text)
                number = digit(row)
                if number and below(sbox, number[1], status):
                    digits.append(number)
        nodes = []
        for index, box in digits:
            node = AbyssStageNode(index, ClickButton(box, name=f'STAGE_{index:02d}'))
            matches = [(sbox[1]-box[3], status) for sbox, status in statuses
                       if below(sbox, box, status)]
            if matches:
                node.status = min(matches)[1]
            # Three slots 24 px apart below-right of the number, excluding score and quick-clear text.
            area = (box[0]-2, box[3], box[0]+70, box[3]+31)
            node.color_stars = abyss_count_stars(self.device.image, area)
            node.stars = 0 if node.status in ('open', 'locked') else node.color_stars
            if node.stars is None:
                node.status = 'unknown'
            elif node.stars > 0:
                node.status = 'cleared'
            elif node.status == 'unknown':
                node.status = 'open'
            nodes.append(node)
        return sorted(nodes, key=lambda n:n.index)
