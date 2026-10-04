"""Throw model: where a player stands, aims and moves -> where the grenade starts and how fast.

The numbers are measured from real throws on the server: grenadelab/measure_throws.py --write saves
them to throw_model.json. Only a left click is modelled; at the moment the attack button is released
the player stands, jumps, runs forward along the view direction, or both - or jump-throws while walking
(Shift + W held, at steady walking speed), or after a quick W tap (no longer searched: a tap's speed varies
far more than any lineup allows).

A player's throw is taken the moment the button goes up (the game stashes where they are, how they aim and
move): the grenade starts from there, however far they move until it leaves the hand.
"""

import json
import math
from dataclasses import dataclass
from functools import cache
from pathlib import Path

Vec3 = tuple[float, float, float]

MODEL_FILE = Path(__file__).with_name("throw_model.json")
MOVEMENTS = ("stand", "jump", "run", "runjump", "walkjump", "wjump")
# Movements where the player moves forward at release; "wjump" needs an explicit Throw.speed.
FORWARD = ("run", "runjump", "walkjump", "wjump")
JUMPING = ("jump", "runjump", "walkjump", "wjump")
THROW_SPEED_LEFT_CLICK = 675.0
TICK = 1 / 64


def lobbed_direction(pitch: float, yaw: float) -> Vec3:
    """Launch direction: the view direction lifted by the game's lob, 10 degrees at level aim,
    shrinking to nothing when looking straight up or down. Pitch is negative looking up."""
    p = math.radians(pitch - (90 - abs(pitch)) / 90 * 10)
    y = math.radians(yaw)
    return math.cos(p) * math.cos(y), math.cos(p) * math.sin(y), -math.sin(p)


@dataclass(frozen=True)
class ThrowModel:
    # Ticks from releasing the button until the grenade leaves the hand.
    emit_ticks: float
    # Share of the player's velocity the grenade gets on top of its own launch speed.
    player_velocity_share: float
    run_speed: float
    jump_speed: float
    player_gravity: float
    # A player's jump-throw is taken in one fixed state however the jump and release are timed (the game stashes it):
    # this far above the take-off, rising this fast. A bot's isn't (see bot_jump).
    jump_throw_rise: float
    jump_throw_speed: float
    # (pitch, forward, up): where the grenade leaves the hand relative to the feet of a standing
    # player; the throwing arm follows the aim, so it depends on the pitch.
    hand_offset: tuple[tuple[float, float, float], ...]
    # Steady walking speed (Shift + W) with a smoke in hand, measured from a player's walk-jump-throws; None until then.
    walk_speed: float | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "ThrowModel":
        return cls(
            emit_ticks=d["emit_ticks"],
            player_velocity_share=d["player_velocity_share"],
            run_speed=d["run_speed"],
            jump_speed=d["jump_speed"],
            player_gravity=d["player_gravity"],
            jump_throw_rise=d["jump_throw_rise"],
            jump_throw_speed=d["jump_throw_speed"],
            hand_offset=tuple(sorted(tuple(row) for row in d["hand_offset"])),
            walk_speed=d.get("walk_speed"),
        )

    def forward_speed(self, throw: "Throw") -> float:
        """How fast the player moves forward at the release."""
        if throw.movement not in FORWARD:
            return 0.0
        if throw.speed is not None:
            return throw.speed
        if throw.movement == "walkjump":
            if self.walk_speed is None:
                raise ValueError("walk-jumps need the walking speed measured first (walk_speed in throw_model.json): "
                                 "throw a few on the server holding Shift + W, see docs/findings.md")
            return self.walk_speed
        return self.run_speed

    def bot_lead(self, throw: "Throw") -> float:
        """How far behind the spot a moving bot must be at the release: the game takes a bot's throw when the grenade
        leaves its hand, emit_ticks later, and a player's at the release (stashed). Started this far back, the bot is on
        the spot - where the player's grenade starts from - when its own leaves its hand."""
        return self.forward_speed(throw) * self.emit_ticks * TICK

    def bot_jump(self) -> tuple[float, float]:
        """(upward speed, lift) to give a bot at the release so it throws like a player: the game has nothing stashed
        for a bot and takes its state when the smoke leaves the hand, emit_ticks later - it must be in the player's
        jump-throw state then. A bot simply jumping at the release rises at 226.98 there, 1.13u lower."""
        t = self.emit_ticks * TICK
        speed = self.jump_throw_speed + self.player_gravity * t
        return speed, self.jump_throw_rise - (speed * t - self.player_gravity * t * t / 2)

    def hand(self, pitch: float) -> tuple[float, float]:
        """Hand offset (forward, up) at this pitch, interpolated between the measured pitches."""
        rows = self.hand_offset
        if pitch <= rows[0][0]:
            return rows[0][1], rows[0][2]
        for (p0, f0, u0), (p1, f1, u1) in zip(rows, rows[1:]):
            if pitch <= p1:
                k = (pitch - p0) / (p1 - p0)
                return f0 + (f1 - f0) * k, u0 + (u1 - u0) * k
        return rows[-1][1], rows[-1][2]

    def launch(self, throw: "Throw") -> tuple[Vec3, Vec3]:
        """Release position and velocity of the grenade, from where the player is at the release (see the module
        docstring: measured on a player's W-tap jump-throws, the grenade starts exactly there, not speed x emit_ticks
        further on as a bot's does)."""
        jumping = throw.movement in JUMPING
        forward_speed = self.forward_speed(throw)
        up_speed = self.jump_throw_speed if jumping else 0.0
        moved_up = self.jump_throw_rise if jumping else 0.0

        hand_forward, hand_up = self.hand(throw.pitch)
        y = math.radians(throw.yaw)
        cos_y, sin_y = math.cos(y), math.sin(y)
        x, yy, z = throw.feet
        pos = (x + hand_forward * cos_y, yy + hand_forward * sin_y, z + hand_up + moved_up)

        d = lobbed_direction(throw.pitch, throw.yaw)
        share = self.player_velocity_share
        vel = (
            d[0] * THROW_SPEED_LEFT_CLICK + share * forward_speed * cos_y,
            d[1] * THROW_SPEED_LEFT_CLICK + share * forward_speed * sin_y,
            d[2] * THROW_SPEED_LEFT_CLICK + share * up_speed,
        )
        return pos, vel


@cache
def default_model() -> ThrowModel:
    if not MODEL_FILE.exists():
        raise FileNotFoundError(f"{MODEL_FILE.name} is missing - run: uv run python -m grenadelab.measure_throws --write")
    return ThrowModel.from_dict(json.loads(MODEL_FILE.read_text()))


@dataclass(frozen=True)
class Throw:
    # Where the player stands when releasing the attack button.
    feet: Vec3
    # View angles in degrees, Source convention: negative pitch looks up.
    pitch: float
    yaw: float
    # What the player does when releasing the button (see MOVEMENTS):
    # stand still, jump, run forward along yaw, run and jump, walk and jump, or jump after a W tap.
    movement: str = "stand"
    # Forward speed at release for "run"/"runjump"/"walkjump" (default: full running / steady walking speed) and
    # "wjump" (required).
    speed: float | None = None

    def __post_init__(self):
        if self.movement == "wjump" and self.speed is None:
            raise ValueError("a W-tap jump-throw needs a forward speed")

    def launch(self, model: ThrowModel | None = None) -> tuple[Vec3, Vec3]:
        """Release position and velocity of the grenade."""
        return (model or default_model()).launch(self)

    def console(self) -> str:
        """Commands that put a player at this lineup (in a server with sv_cheats 1)."""
        x, y, z = self.feet
        return f"setpos {x:.2f} {y:.2f} {z:.2f}; setang {self.pitch:.2f} {self.yaw:.2f} 0"


def yaw_towards(feet: Vec3, target: Vec3) -> float:
    return math.degrees(math.atan2(target[1] - feet[1], target[0] - feet[0]))
