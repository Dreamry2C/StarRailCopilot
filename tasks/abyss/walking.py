"""Track enemies in abyss arenas using minimap rotation without loading the full map."""
import math

import cv2
import numpy as np

from module.base.utils import Points, color_mask
from module.exception import GameStuckError
from module.logger import logger
from tasks.abyss.limits import Clock
from tasks.map.assets.assets_map_control import A_BUTTON, RUN_BUTTON
from tasks.map.minimap.minimap import Minimap
from tasks.map.resource.const import ResourceConst, diff_to_180_180


class AbyssWalkStuck(GameStuckError):
    pass


class EnemyRadar:
    """Locate nearby enemy dots without running minimap position matching."""

    CENTER = ResourceConst.MINIMAP_CENTER
    RADIUS = ResourceConst.MINIMAP_RADIUS

    def __init__(self, minimap=None):
        if minimap is None:
            minimap = Minimap()
        self.minimap = minimap

    def predict(self, image):
        column, row = self.CENTER
        radius = self.RADIUS
        crop = image[row - radius:row + radius, column - radius:column + radius]
        rows, columns = np.indices(crop.shape[:2])
        distance = (columns - radius) ** 2 + (rows - radius) ** 2
        # JPEG can darken red dots to (183,61,58); relax only the color threshold if none match.
        for threshold in (40, 60, 80):
            mask = color_mask(crop, color=(230, 47, 67), threshold=threshold)
            mask[(distance < 8 ** 2) | (distance > (radius - 6) ** 2)] = 0
            pixels = cv2.findNonZero(mask)
            if pixels is None:
                continue
            pixels = pixels[:, 0, :]
            groups = Points(pixels).group(8)
            # Reject small red specks; the translucent view cone fails the bright red mask.
            groups = [point for point in groups
                      if np.count_nonzero(np.linalg.norm(pixels - point, axis=1) <= 8) >= 3]
            if groups:
                point = min(groups, key=lambda point: np.linalg.norm(point - radius)) - radius
                return float(point[0]), float(point[1])
        return None


class WalkBlockDetector:
    """Detect a stationary character while the joystick is held."""

    SECONDS = 4
    POSITION_DELTA = 3
    MINIMAP_AREA = (39, 48, 195, 204)
    SCENE_AREA = (400, 220, 900, 580)
    # Mean grayscale difference: about 0.2–0.4 when stuck, about 6 with normal movement.
    MINIMAP_DIFF = 2
    SCENE_DIFF = 3

    def __init__(self):
        self.reset()

    def reset(self):
        self.since = self.point = self.frames = None

    def observe(self, image, point, now, moving):
        if not moving or point is None or image is None:
            self.reset()
            return False
        frames = []
        for (x1, y1, x2, y2), size in ((self.MINIMAP_AREA, (78, 78)), (self.SCENE_AREA, (100, 72))):
            crop = image[y1:y2, x1:x2]
            if crop.size == 0:
                self.reset()
                return False
            frames.append(cv2.resize(cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY), size, interpolation=cv2.INTER_AREA))
        if self.since is not None:
            delta = math.dist(point, self.point)
            changes = [float(cv2.absdiff(a, b).mean()) for a, b in zip(frames, self.frames)]
            if delta < self.POSITION_DELTA and (changes[0] < self.MINIMAP_DIFF or changes[1] < self.SCENE_DIFF):
                return now - self.since >= self.SECONDS
        # Compare with the start of the window so even slow movement can reach 3 px.
        self.since, self.point, self.frames = now, point, frames
        return False


class ArenaWalker:
    """Approach the nearest visible enemy and recover from blocked movement."""

    SCAN = (0, 60, -60, 120, -120, 180)
    SCAN_SECONDS = 3
    HOLD_SECONDS = 3
    FORWARD_SECONDS = 10
    WALK_DISTANCE = 14
    ATTACK_DISTANCE = 20
    CONTACT_DISTANCE = 25
    CONTACT_ATTACK_SECONDS = 4
    CONTACT_STEP_SECONDS = 1
    CONTACT_ROUNDS = 3
    DETOUR_LIMIT = 6
    DETOUR_BACK_SECONDS = 0.6
    DETOUR_SIDE_SECONDS = 1.5
    DETOUR_LONG_SECONDS = 2.5
    DETOUR_ANGLE = 80

    def __init__(self, clock=None, radar=None, blocked_distance=None):
        self.clock = clock or Clock()
        self.radar = radar or EnemyRadar()
        self.blocked_distance = self.CONTACT_DISTANCE if blocked_distance is None else blocked_distance
        self.next_update = 0
        self.last_seen = None
        self.last_direction = None
        self.last_run = True
        self.enemy_distance = None
        self.last_distance = None
        self.contact_phase = None
        self.contact_round = 0
        self.contact_until = 0
        self.next_contact_attack = 0
        self.forward_since = None
        self.scan_start = None
        self.run_attempts = 0
        self.run_disabled = False
        self.next_run_check = 0
        self.block_detector = WalkBlockDetector()
        self.detour_count = 0
        self.detour_phase = None
        self.detour_until = 0
        self.detour_direction = None
        self.detour_command = None
        self.detour_side = 0
        self.detour_failures = [0, 0]
        self.detour_pending = None
        self.detour_return_point = None
        self.blocked_scan_point = None

    def pause_tracking(self):
        """Pause when the map disappears without counting blocked time or resetting detour attempts."""
        self.block_detector.reset()
        self.detour_phase = self.detour_command = None
        self.next_update = 0

    def reset_search(self):
        self.pause_tracking()
        self.detour_count = 0
        self.detour_failures = [0, 0]
        self.detour_pending = self.detour_return_point = self.blocked_scan_point = None
        self._leave_contact('left the map or entered battle')
        self.last_seen = self.last_direction = self.scan_start = None
        self.forward_since = self.enemy_distance = self.last_distance = None
        self.contact_round = 0
        self.last_run = True
        self.next_update = 0

    @property
    def should_attack(self):
        """Approach distant targets; use the A button timer for nearby or undetected enemies."""
        if self.detour_phase is not None or self.contact_phase == 'step':
            return False
        return self.enemy_distance is None or self.enemy_distance < self.ATTACK_DISTANCE

    def _leave_contact(self, reason):
        if self.contact_phase is not None:
            logger.info(f'Exit close-range attack mode: {reason}')
            self.contact_phase = None

    def attack(self, game):
        if self.contact_phase == 'attack':
            now = self.clock.monotonic()
            if now >= self.next_contact_attack:
                game.device.click(A_BUTTON)
                self.next_contact_attack = self.clock.monotonic() + 0.5
        elif self.should_attack:
            game.handle_map_A()

    def _contact_search(self, now, contact, rotation):
        """Allow three rounds of attacking in place and short steps until the enemy reappears."""
        if self.contact_phase is None and self.contact_round == 0:
            if self.last_distance is None or self.last_distance >= self.CONTACT_DISTANCE:
                return False
            self.contact_phase = 'attack'
            self.contact_round = 1
            self.contact_until = now + self.CONTACT_ATTACK_SECONDS
            self.next_contact_attack = now
            logger.info('Lost nearby enemy; release joystick and attack in place (1/3)')
        if self.contact_phase is None:
            return False
        if now >= self.contact_until:
            if self.contact_phase == 'attack':
                self.contact_phase = 'step'
                self.contact_until = now + self.CONTACT_STEP_SECONDS
                logger.info(f'Close-range attack: walk in the last direction for 1s ({self.contact_round}/3)')
            elif self.contact_round < self.CONTACT_ROUNDS:
                self.contact_round += 1
                self.contact_phase = 'attack'
                self.contact_until = now + self.CONTACT_ATTACK_SECONDS
                self.next_contact_attack = now
                logger.info(f'Close-range attack: release joystick and attack in place ({self.contact_round}/3)')
            else:
                self._leave_contact('no battle after three rounds; resume scanning directions')
                self.scan_start = now
                return False
        if self.contact_phase == 'attack':
            contact.up()
        else:
            contact.set(direction=diff_to_180_180(self.last_direction - rotation), run=self.last_run)
        return True

    def _detour(self, now, contact, rotation):
        if now >= self.detour_until:
            if self.detour_phase == 'back':
                self.detour_phase = 'side'
                seconds = (self.DETOUR_LONG_SECONDS if self.detour_failures[self.detour_side] >= 2
                           else self.DETOUR_SIDE_SECONDS)
                self.detour_until = now + seconds
                self.detour_command = None
            else:
                self.detour_phase = self.detour_command = None
                self.block_detector.reset()
                self.detour_return_point = None
                logger.info('Detour complete; resume radar tracking')
                return False
        offset = (180 if self.detour_phase == 'back'
                  else -self.DETOUR_ANGLE if self.detour_side == 0 else self.DETOUR_ANGLE)
        direction = diff_to_180_180(self.detour_direction + offset - rotation)
        if self.detour_command is None or abs(diff_to_180_180(direction - self.detour_command)) >= 3:
            contact.set(direction=direction, run=True)
            self.detour_command = direction
        return True

    def _blocked(self, game, contact, point, now, rotation):
        """Detect blocking only while tracking a visible distant enemy, not during close attacks or detours."""
        tracking = point is not None and self.enemy_distance >= self.blocked_distance and self.contact_phase is None
        if self.detour_pending is not None and tracking:
            if self.detour_return_point is None:
                self.detour_return_point = point
            elif math.dist(point, self.detour_return_point) >= WalkBlockDetector.POSITION_DELTA:
                self.detour_pending = None  # Movement resumed; the detour worked.
        if not self.block_detector.observe(game.device.image, point, now, moving=tracking):
            return False
        if self.detour_pending is not None:
            self.detour_failures[self.detour_pending] += 1
            self.detour_pending = None
        self.block_detector.reset()
        if self.detour_count >= self.DETOUR_LIMIT:
            self.blocked_scan_point = point
            # Stop pursuing a stationary dot into an obstacle; hold for 3s, then resume scanning.
            self.last_seen = now
            self.scan_start = now + self.HOLD_SECONDS
            logger.info('Six detours attempted; hold direction then scan without resetting the map deadline')
            return False
        self.detour_side = self.detour_count % 2
        self.detour_count += 1
        self.detour_pending = self.detour_side
        self.detour_phase = 'back'
        self.detour_until = now + self.DETOUR_BACK_SECONDS
        self.detour_direction = math.degrees(math.atan2(point[0], -point[1]))
        self.detour_command = None
        logger.info(f'Path blocked: detour {self.detour_count} ({"left" if self.detour_side == 0 else "right"})')
        return self._detour(now, contact, rotation)

    def update(self, game, contact):
        now = self.clock.monotonic()
        # Check every frame at close range; resume tracking when the boss leaves the player arrow.
        if now < self.next_update and self.contact_phase is None and self.detour_phase is None:
            return
        self.next_update = now + 1
        point = self.radar.predict(game.device.image)
        self.enemy_distance = math.hypot(*point) if point is not None else None
        self.radar.minimap.update_rotation(game.device.image)
        rotation = self.radar.minimap.rotation
        if point is not None and self.enemy_distance < self.blocked_distance:
            self.block_detector.reset()
            self.detour_phase = self.detour_command = None
            self.detour_pending = self.blocked_scan_point = None
        if self.detour_phase is not None and self._detour(now, contact, rotation):
            return
        if self.blocked_scan_point is not None and point is not None:
            if math.dist(point, self.blocked_scan_point) >= WalkBlockDetector.POSITION_DELTA:
                self.blocked_scan_point = None
            else:
                point = None
        if self._blocked(game, contact, point, now, rotation):
            return
        if self.blocked_scan_point is not None:
            point = None
        run = True
        if point is not None:
            self._leave_contact('enemy detected again; resume tracking')
            self.contact_round = 0
            self.last_distance = self.enemy_distance
            self.last_direction = math.degrees(math.atan2(point[0], -point[1]))
            self.last_seen = now
            self.last_run = run = self.enemy_distance > self.WALK_DISTANCE
            self.scan_start = None
            direction = diff_to_180_180(self.last_direction - rotation)
            source = 'enemy' if run else 'nearby enemy; approach slowly'
        elif self.blocked_scan_point is None and self._contact_search(now, contact, rotation):
            return
        elif self.last_seen is not None and now - self.last_seen < self.HOLD_SECONDS:
            direction = diff_to_180_180(self.last_direction - rotation)
            run = self.last_run
            source = 'enemy lost; hold direction and attack'
        else:
            if self.scan_start is None:
                if self.last_seen is None:
                    if self.forward_since is None:
                        self.forward_since = now
                    self.scan_start = self.forward_since + self.FORWARD_SECONDS
                else:
                    self.scan_start = self.last_seen + self.HOLD_SECONDS
            if now < self.scan_start:
                direction = 0
                source = 'no enemy detected yet; walk forward for 10s'
            else:
                index = int((now - self.scan_start)//self.SCAN_SECONDS) % len(self.SCAN)
                direction = self.SCAN[index]
                source = 'scan directions until the map deadline'
        absolute = tuple(round(v + c, 1) for v, c in zip(point, self.radar.CENTER)) if point is not None else None
        logger.info(f'Abyss radar: enemy={absolute} distance={self.enemy_distance} rotation={rotation} '
                    f'direction={direction:.1f} attack={self.should_attack} source={source}')
        contact.set(direction=direction, run=run)

    def sprint(self, game):
        if self.contact_phase is not None or self.detour_phase is not None:
            return  # Stay close without sprinting during attacks or short steps.
        if self.enemy_distance is not None and self.enemy_distance <= self.WALK_DISTANCE:
            return  # Do not sprint while approaching slowly.
        if self.run_disabled or self.clock.monotonic() < self.next_run_check:
            return
        self.next_run_check = self.clock.monotonic() + 2
        if game.image_color_count(RUN_BUTTON, color=(208, 183, 138), threshold=30, count=100):
            self.run_attempts = 0
            return
        if self.run_attempts >= 2:
            self.run_disabled = True
            logger.info('Sprint unconfirmed after two clicks; use only joystick and attack for this stage')
            return
        game.device.click(RUN_BUTTON)
        self.run_attempts += 1
