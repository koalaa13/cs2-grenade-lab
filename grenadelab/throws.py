"""Throw model: where a player stands and aims -> where the grenade starts and how fast.

Constants are from cs2-smoke-solver's physics-sim.md, measured on CS2 servers from
per-tick grenade telemetry. Only a standing left-click throw is modelled for now.
"""

import math
from dataclasses import dataclass

Vec3 = tuple[float, float, float]

EYE_HEIGHT_STANDING = 64.06
THROW_SPEED_LEFT_CLICK = 675.0
# The grenade appears this far along the aim direction from the eye.
RELEASE_DISTANCE = 16.0


@dataclass(frozen=True)
class Throw:
    feet: Vec3
    # View angles in degrees, Source convention: negative pitch looks up.
    pitch: float
    yaw: float

    @property
    def eye(self) -> Vec3:
        x, y, z = self.feet
        return (x, y, z + EYE_HEIGHT_STANDING)

    def launch(self) -> tuple[Vec3, Vec3]:
        """Release position and velocity of the grenade."""
        # The game lobs grenades above the crosshair: 10 degrees at level aim,
        # shrinking to nothing when looking straight up or down.
        pitch = self.pitch - (90 - abs(self.pitch)) / 90 * 10
        p, y = math.radians(pitch), math.radians(self.yaw)
        forward = (math.cos(p) * math.cos(y), math.cos(p) * math.sin(y), -math.sin(p))
        ex, ey, ez = self.eye
        pos = (ex + forward[0] * RELEASE_DISTANCE, ey + forward[1] * RELEASE_DISTANCE, ez + forward[2] * RELEASE_DISTANCE)
        vel = tuple(c * THROW_SPEED_LEFT_CLICK for c in forward)
        return pos, vel

    def console(self) -> str:
        """Commands that put a player at this lineup (in a server with sv_cheats 1)."""
        x, y, z = self.feet
        return f"setpos {x:.2f} {y:.2f} {z:.2f}; setang {self.pitch:.2f} {self.yaw:.2f} 0"


def yaw_towards(feet: Vec3, target: Vec3) -> float:
    return math.degrees(math.atan2(target[1] - feet[1], target[0] - feet[0]))
