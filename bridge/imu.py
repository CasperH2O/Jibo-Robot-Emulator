"""What the robot's inertial sensor measures, given the pose of the body.

The sensor sits in the head. Each of the three axes is tilted against the one below it, so the
sensor's orientation changes whenever the body moves, and the robot's software checks that
"up" stays up after undoing that motion. A sensor that reported a fixed value would look like
a robot being tipped over as soon as the head turns.

The geometry comes from the robot's own configuration (see robotemu/disk.py: body_model):
the tilt of each link in its kinematic model, and each axis's offset and direction. The
orientation of the sensor frame in the base frame is

    Rz(pelvis) Ry(tilt_pelvis) Rz(torso) Ry(tilt_torso) Rz(neck) Ry(tilt_head) Ry(tilt_face) S

where S swaps the x and z axes. This was fitted to the body service's own output at eight
poses, to within 0.0002.

The base itself can be moved too (Base): tilted, turned, lifted, dropped. The sensor then
measures what a sensor in that head would: gravity and the base's acceleration along its own
axes, and how fast it is turning, whether the body turns it or the hand that carries the robot.
"""
import math


def _multiply(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _rz(angle):
    c, s = math.cos(angle), math.sin(angle)
    return [[c, -s, 0], [s, c, 0], [0, 0, 1]]


def _ry(angle):
    c, s = math.cos(angle), math.sin(angle)
    return [[c, 0, s], [0, 1, 0], [-s, 0, c]]


def _rx(angle):
    c, s = math.cos(angle), math.sin(angle)
    return [[1, 0, 0], [0, c, -s], [0, s, c]]


_SWAP_XZ = [[0, 0, 1], [0, 1, 0], [1, 0, 0]]


def joint_angle(axis, turns):
    """The angle the body service derives from a board's shaft position, in radians."""
    angle = turns * 2 * math.pi
    return (-angle if axis['flipped'] else angle) - axis['offset']


def wrapped(angle):
    """An angle brought into -pi..pi."""
    return (angle + math.pi) % (2 * math.pi) - math.pi


def orientation(model, turns):
    """Rotation of the sensor frame in the base frame; turns maps axis name to shaft turns."""
    tilts, axes = model['tilts'], model['axes']
    rotation = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    for axis, link in (('pelvis', 'pelvis'), ('torso', 'torso'), ('neck', 'head')):
        rotation = _multiply(rotation, _rz(joint_angle(axes[axis], turns[axis])))
        rotation = _multiply(rotation, _ry(tilts[link]))
    return _multiply(_multiply(rotation, _ry(tilts['center_face'])), _SWAP_XZ)


def board_turns(boards):
    return {board.name: board.motor.turns for board in boards}


class Base:
    """Where the robot's base is in the world, and how it is being moved.

    Angles are in radians: roll about the axis pointing forward, pitch about the one pointing
    left, yaw about the one pointing up. A new pose is reached at a steady pace over a time, as
    a hand would tip or turn the robot; a push is an acceleration of the whole robot, in g
    along the world's axes (up is +z), for a time. Times are on the robot's clock.
    """

    def __init__(self):
        self.pose = [0.0, 0.0, 0.0]  # roll, pitch, yaw now
        self.target, self.arrival, self.moved = list(self.pose), 0.0, 0.0
        self.push, self.push_end = [0.0, 0.0, 0.0], 0.0

    def move(self, now, roll, pitch, yaw, seconds=0.0):
        self.advance(now)
        self.target, self.arrival = [roll, pitch, yaw], now + max(0.0, seconds)

    def accelerate(self, now, x, y, z, seconds):
        self.push, self.push_end = [x, y, z], now + max(0.0, seconds)

    def advance(self, now):
        """Bring the pose up to `now`."""
        left = self.arrival - self.moved
        share = 1.0 if left <= 0 or now >= self.arrival else (now - self.moved) / left
        self.pose = [value + (goal - value) * share for value, goal in zip(self.pose, self.target)]
        self.moved = now

    def rotation(self):
        """The base's axes in the world's."""
        roll, pitch, yaw = self.pose
        return _multiply(_multiply(_rz(yaw), _ry(pitch)), _rx(roll))

    def force(self, now):
        """What an accelerometer at rest in the world's axes would read, in g: one g upward,
        plus the push while it lasts."""
        x, y, z = self.push if now < self.push_end else (0.0, 0.0, 0.0)
        return [x, y, 1.0 + z]

    def state(self, now):
        self.advance(now)
        degrees = [round(math.degrees(value), 2) for value in self.pose]
        return {'roll': degrees[0], 'pitch': degrees[1], 'yaw': degrees[2],
                'push': self.push if now < self.push_end else [0.0, 0.0, 0.0]}


class Sensor:
    """The inertial sensor's readings for a body pose and a base."""

    def __init__(self, model, base):
        self.model, self.base = model, base
        self.before = None  # (time, the sensor frame in the world) at the last reading

    def read(self, turns, now):
        """(acceleration in milli-g, turning rate in milli-degrees per second), each along the
        sensor's three axes. The frame fitted above is the chip's with every axis reversed, so
        a chip that reads +1 g along "up" reads minus the fitted frame's."""
        self.base.advance(now)
        frame = _multiply(self.base.rotation(), orientation(self.model, turns))
        force = self.base.force(now)
        accel = [round(-1000 * sum(frame[row][axis] * force[row] for row in range(3)))
                 for axis in range(3)]
        gyro = [0, 0, 0]
        if self.before and now > self.before[0]:
            then, old = self.before
            # The rotation since the last reading, seen from the sensor: old^T * frame.
            turn = [[sum(old[k][i] * frame[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
            half = [(turn[2][1] - turn[1][2]) / 2, (turn[0][2] - turn[2][0]) / 2,
                    (turn[1][0] - turn[0][1]) / 2]
            sine = math.sqrt(sum(value * value for value in half))
            angle = math.atan2(sine, (turn[0][0] + turn[1][1] + turn[2][2] - 1) / 2)
            scale = angle / sine if sine > 1e-9 else 1.0
            gyro = [round(1000 * math.degrees(value * scale) / (now - then)) for value in half]
        self.before = (now, frame)
        return accel, gyro
