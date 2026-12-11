from module.logger import logger
from tasks.apocalyptic_shadow.assets.assets_apocalyptic_shadow_battle import (
    AS_GOTO_NODE2,
    AS_SETTLE_BACK,
    AS_SETTLE_EXIT
)
from tasks.apocalyptic_shadow.prep import ApocalypticShadowPrep


class ApocalypticShadow(ApocalypticShadowPrep):
    SETTLE_BUTTON = AS_SETTLE_BACK

    def abyss_mid_settle_visible(self):
        return self.match_template_luma(AS_GOTO_NODE2) or self.appear(AS_SETTLE_EXIT)

    def abyss_entry_phase(self):
        phase = super().abyss_entry_phase()
        return phase or ('detail' if self.abyss_screens.as_overlay() else None)

    def abyss_advance_detail(self):
        return self.as_stage_enter(None)

    def abyss_mid_settle_handler(self) -> bool:
        """
        Continue to the next node from a verified mid-run settlement.
        Without a next-node button, exit instead.
        """
        if getattr(self, '_abyss_origin_single_node', False):
            if self.appear(AS_SETTLE_EXIT, interval=3):
                logger.info('Abyss: exit Apocalyptic Shadow node settlement and refresh node progress')
                self.device.click(AS_SETTLE_EXIT)
                return True
            return False
        if self.match_template_color(AS_GOTO_NODE2, interval=3):
            logger.info(f'{AS_GOTO_NODE2} -> click')
            self.device.click(AS_GOTO_NODE2)
            return True
        if self.appear(AS_SETTLE_EXIT, interval=3) and not self.match_template_luma(AS_GOTO_NODE2):
            if getattr(self, '_as_node_count', None) == 3:
                reader = self.abyss_screens.reader
                next_node = reader.text('前往节点三', AS_GOTO_NODE2.button, exact=True)
                if next_node:
                    logger.info('Apocalyptic Shadow: continue to node 3')
                    reader.click(next_node)
                    return True
            logger.info(f'{AS_SETTLE_EXIT} -> click, the node may have failed')
            self.device.click(AS_SETTLE_EXIT)
            return True
        return False
