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


def resting_accel(model, turns):
    """Sensor reading in milli-g for a robot standing upright and still."""
    down_row = orientation(model, turns)[2]
    return [round(-1000 * value) for value in down_row]


def board_turns(boards):
    return {board.name: board.motor.turns for board in boards}
