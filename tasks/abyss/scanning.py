"""Require two matching star color readings per stage; missing reads do not conflict."""
from copy import copy

from module.logger import logger

STAGES = {'MemoryOfChaos': 12, 'PureFiction': 4, 'ApocalypticShadow': 4}
SCAN_ATTEMPTS = 5
STAGE_SETTLE_SECONDS = .7


class UnstableStageScan(RuntimeError):
    """No consistent stage position, star count, or status could be verified."""


def complete_from_guide(nodes, mode, progress, full_stages=()):
    """Infer full stars for unseen stages, without coordinates, if all missing guide stars are accounted for."""
    from tasks.abyss.stage import AbyssStageNode
    count = STAGES.get(mode)
    if not count or not isinstance(progress, dict):
        return None
    total, current = progress.get('total'), progress.get('current')
    if (type(total) is not int or total != count*3 or type(current) is not int
            or not 0 <= current <= total or not unique(nodes)):
        return None
    expected = set(range(1, count + 1))
    if any(n.index not in expected or type(n.stars) is not int or not 0 <= n.stars <= 3
           or n.status not in ('open', 'cleared', 'locked') for n in nodes):
        return None
    missing = expected-{n.index for n in nodes}
    if not missing:
        return nodes
    deficit = sum(3-n.stars for n in nodes)
    if deficit != total-current and not missing.issubset(full_stages):
        return None
    if deficit > total-current:
        return None  # The guide conflicts with the current screen; do not reuse earlier full-star readings.
    inferred = []
    for index in sorted(missing):
        node = AbyssStageNode(index, None)
        node.stars, node.status, node.inferred_full = 3, 'cleared', True
        inferred.append(node)
    logger.info(f'All {deficit} missing stars found (guide {current}/{total}); '
                f'skip paging and mark unseen stages {sorted(missing)} full-starred')
    return sorted([*nodes, *inferred], key=lambda node: node.index)


def unique(nodes):
    return bool(nodes) and len({n.index for n in nodes}) == len(nodes)


def unknown(node):
    node = copy(node)
    node.stars, node.status = None, 'unknown'
    return node


def merge_page(found, nodes):
    for node in nodes:
        old = found.get(node.index)
        if old is not None and (old.stars is None or old.stars != node.stars):
            found[node.index] = unknown(node)
        else:
            if old is not None and node.status == 'unknown':
                node = copy(node)
                node.status, node.in_progress = old.status, old.in_progress
            found[node.index] = node


def stable_scan(game, scan_frame, required=None):
    history, confirmations, conflicts = {}, {}, set()
    required = set(required) if required is not None else None
    raw_frames = []
    for _ in range(SCAN_ATTEMPTS):
        game.device.sleep(STAGE_SETTLE_SECONDS)
        game.device.screenshot()
        nodes = scan_frame()
        raw_frames.append(list(game._abyss_raw_ocr))
        if not unique(nodes):
            logger.warning(f'Duplicate or missing stage numbers; discard frame and rescan. Raw OCR={raw_frames}')
            continue
        for node in nodes:
            old = history.get(node.index)
            if old is not None and old.stars != node.stars:
                conflicts.add(node.index)
                confirmations[node.index] = 0
                logger.warning(f'Conflicting stage {node.index} readings; raw OCR by frame={raw_frames}')
            # Missing status text does not conflict with stars; use the last detected number box.
            if old is not None and node.status == 'unknown' and old.stars == node.stars:
                node = copy(node)
                node.status, node.in_progress = old.status, old.in_progress
            history[node.index] = node
            confirmations[node.index] = confirmations.get(node.index, 0)+1
        if all(n >= 2 for n in confirmations.values()):
            nodes = [unknown(history[i]) if i in conflicts else history[i] for i in sorted(history)]
            if required is None or set(history) == required:
                return nodes
            complete = complete_from_guide(nodes, game.abyss_mode, game._abyss_guide_progress, game._abyss_full_stages)
            if complete is not None and {n.index for n in complete} == required:
                return complete
    logger.warning(f'Abyss scan did not stabilize; raw OCR by frame={raw_frames}')
    raise UnstableStageScan('Stage list incomplete or star colors unconfirmed across two frames; stop selection')


def scan_for_challenge(game, scan_frame, required=None):
    """Scan the current stage list and allow one rescan of conflicting data."""
    for _ in range(2):
        try:
            nodes = stable_scan(game, scan_frame, required)
        except UnstableStageScan:
            continue
        if all(n.stars is not None and n.status != 'unknown' for n in nodes):
            return nodes
        logger.warning('Abyss readings conflict across frames; mark unknown and run one bounded rescan')
    raise UnstableStageScan('Unknown or conflicting readings remain; skip the challenge '
                            'to avoid replaying a full-star stage')


def relocate_target(game, selected, scan_frame):
    """Use two current color readings and the latest coordinates; return None if the target is off-page."""
    expected = None if selected.inferred_full else getattr(selected, 'color_stars', selected.stars)
    previous, confirmations = None, 0
    absent_signature, saw_target = None, False
    for _ in range(SCAN_ATTEMPTS):
        game.device.sleep(STAGE_SETTLE_SECONDS)
        game.device.screenshot()
        visible = [node for node in scan_frame() if not node.inferred_full and node.button is not None]
        targets = [n for n in visible if n.index == selected.index]
        if targets:
            saw_target = True
        if len(targets) != 1:
            previous, confirmations = None, 0
            signature = frozenset(n.index for n in visible)
            if not saw_target and signature and signature == absent_signature:
                return None, visible
            absent_signature = signature
            continue
        target = targets[0]
        color = getattr(target, 'color_stars', target.stars)
        if type(color) is not int or color not in range(4):
            previous, confirmations = None, 0
            continue  # A missing reading does not conflict with the previous star count.
        confirmations = confirmations+1 if color == previous else 1
        previous = color
        if confirmations < 2:
            continue
        position = getattr(target.button, 'button', target.button)
        logger.info(f'Relocated stage {selected.index}: expected stars {expected}, '
                    f'observed {color} across two frames at {position}')
        if expected is not None and color != expected:
            raise UnstableStageScan(f'Relocated stage {selected.index} has conflicting star colors: '
                                    f'{expected} -> {color}; stop selection')
        if target.status == 'locked':
            raise UnstableStageScan(f'Relocated stage {selected.index} is locked; stop selection')
        target = copy(target)
        target.stars = color
        if target.status == 'unknown':
            target.status = selected.status
            target.in_progress = selected.in_progress
        return target, visible
    raise UnstableStageScan(f'Could not confirm one position and two star color readings for stage {selected.index}')
