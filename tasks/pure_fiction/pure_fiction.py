from tasks.pure_fiction.assets.assets_pure_fiction_battle import SETTLE_BACK
from tasks.pure_fiction.prep import PureFictionPrep


class PureFiction(PureFictionPrep):
    # The planter blocks tracking at about 23 px; exclude only the attack range below 20 px.
    WALK_BLOCK_DISTANCE = 20
    SETTLE_BUTTON = SETTLE_BACK
    HAS_NODE_SETTLEMENT = True
