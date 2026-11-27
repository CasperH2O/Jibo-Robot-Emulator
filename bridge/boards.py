"""Emulated motor boards: what answers on the robot's two board serial ports.

Each of the robot's three boards (neck, torso, pelvis) drives one motor. The pelvis board also
has the light ring and the battery charger; the neck board has the head touch pads. A board
answers requests, and after a stream command it reports its state periodically.
"""
from . import packets as P

# Command modes as a board reports them, and the command packet that selects each.
IDLE, PWM, TRQ, VEL, TRAJ, POS_VEL = range(6)
MODE_OF = {P.MOTOR_PWM_CMD: PWM, P.MOTOR_VEL_CMD: VEL, P.MOTOR_TRAJ_CMD: TRAJ,
           P.MOTOR_TRQ_CMD: TRQ, P.MOTOR_POS_VEL_CMD: POS_VEL}
# Motor status flags in a motor state report.
INDEXED, ENABLED, BRAKED, MOVING, STALLED, TIMEOUT, FAULT = (1 << bit for bit in range(7))
# Control flags in a motor command.
DRIVE, FIND_INDEX = 0x01, 0x80

MAX_PWM = 1999  # a robot's boards report 471 where its body service shows 0.2356 of full
MAX_LED = 1000
MAX_CURRENT = 3102  # in the board's current-sense counts; the body service shows it as 2.35 A
MOTOR_TICKS = 1336  # encoder ticks per turn of the motor itself, before its gears
# What the boards of a robot report of themselves (docs/PROVENANCE.md): the board's revision,
# the control settings of its motor (this model does not use them), its temperatures in
# degrees Celsius, and the neck board's voltage on the sensor of a closed hatch in millivolts.
BOARDS = {
    'neck': dict(revision=7, kp=0.001, ki=0.0006, kd=0.0004, iLimit=1500.0, tMotor=42, tBoard=33, vHatch=237),
    'torso': dict(revision=5, kp=0.0013, ki=0.0028, kd=0.0002, iLimit=892.857177734375, tMotor=30, tBoard=30),
    'pelvis': dict(revision=1, kp=0.001, ki=0.0, kd=0.00018, iLimit=1500.0, tMotor=30, tBoard=30),
}
# An untouched head pad's count, by the body service's numbering of the pads.
PAD_COUNTS = (374, 388, 436, 212, 270, 350)
CATCH_UP = 4.0  # 1/s: how briskly the position loop closes a position error
FRICTION = 20.0  # 1/s: how quickly an undriven axis coasts to a stop


class Motor:
    """One axis: a plain kinematic model, with no load or current.

    Positions are encoder ticks and velocities ticks per second. Like the real encoder, the
    board does not know the shaft's angle after power-on. Its counter starts at zero; once the
    shaft passes its index mark while a command asks for indexing, the absolute position is
    counted from that mark.
    """

    def __init__(self, ticks_per_rev, start_turns=-0.125):
        self.ticks_per_rev = ticks_per_rev
        self.start = start_turns * ticks_per_rev  # true shaft angle at power-on
        self.angle = self.start  # true shaft angle; the index mark is at every full turn
        self.zero = self.start  # true angle that the board reports as absolute position 0
        self.velocity = 0.0
        self.mode = IDLE
        self.command = {}
        self.deadline = None  # monotonic time after which the last command no longer holds
        self.timed_out = False
        self.index_count = 0

    def set(self, mode, command, now):
        """Take a motor command; returns False when the board ignores it."""
        if mode in (POS_VEL, TRAJ) and not self.index_count:
            self.mode, self.command, self.deadline = IDLE, {}, None  # needs a known position
            return False
        self.mode, self.command, self.timed_out = mode, command, False
        timeout = command.get('timeout', 0)
        self.deadline = now + timeout / 1000 if timeout else None
        return True

    @property
    def turns(self):
        """The true shaft angle within one turn, 0..1."""
        return self.angle / self.ticks_per_rev % 1

    @property
    def absolute(self):
        """The absolute position as the board reports it."""
        return (self.angle - self.zero) % self.ticks_per_rev

    def _target(self):
        """(velocity to head for, acceleration limit) under the current command."""
        c = self.command
        driven = c.get('controlFlags', 0) & DRIVE
        accel = abs(c.get('accelLimit') or 0) or float('inf')
        if self.mode == VEL and driven:
            return c['desiredVel'], accel
        if self.mode in (POS_VEL, TRAJ) and driven:
            # Go the shorter way round to the target, arriving with the target velocity.
            half = self.ticks_per_rev / 2
            error = (c['pTarget'] - self.absolute + half) % self.ticks_per_rev - half
            limit = abs(c.get('velLimit') or 0) or float('inf')
            return max(-limit, min(limit, c['vTarget'] + CATCH_UP * error)), accel
        if self.mode == PWM and driven:
            return c['desiredPWM'] / MAX_PWM * 2 * self.ticks_per_rev, float('inf')
        return 0.0, abs(self.velocity) * FRICTION + self.ticks_per_rev  # undriven: coast to rest

    def step(self, dt, now):
        if self.deadline is not None and now > self.deadline:
            self.mode, self.command, self.deadline, self.timed_out = IDLE, {}, None, True
        target, accel = self._target()
        change = target - self.velocity
        self.velocity += max(-accel * dt, min(accel * dt, change))
        before = self.angle
        self.angle += self.velocity * dt
        passed_mark = self.angle // self.ticks_per_rev - before // self.ticks_per_rev
        if passed_mark > 0 and self.command.get('controlFlags', 0) & FIND_INDEX:
            # The index sensor is read while counting up and while a command asks for it.
            self.index_count = (self.index_count + 1) & 0xFF
            self.zero = self.angle // self.ticks_per_rev * self.ticks_per_rev

    @property
    def flags(self):
        flags = INDEXED if self.index_count else 0
        if self.mode != IDLE:
            flags |= ENABLED
        if abs(self.velocity) > self.ticks_per_rev / 1000:
            flags |= MOVING
        if self.timed_out:
            flags |= TIMEOUT
        return flags


class Battery:
    """The battery and its charger: a charge level that runs down off the charger and fills
    on it. A model with values of its own, not a cell's chemistry.

    Off the charger the system voltage is the battery's: for a level, the voltage at which
    the robot's body service reports that share of its capacity (measured: its estimate for
    each voltage from 13.0 to 16.4 V), so the robot's own estimate follows the level, down to
    the empty battery at which it switches itself off. A full battery lasts as long as the
    robot says its own does: about half an hour. On the charger the system runs from the
    adapter, whatever the battery holds, as the charger chip's data sheet describes.
    """
    CURVE = ((0.0, 13000), (0.008, 13200), (0.028, 13400), (0.077, 13600), (0.154, 13800),
             (0.231, 14000), (0.423, 14400), (0.808, 15600), (1.0, 16400))  # level, millivolts
    ADAPTER = 18000  # millivolts: a robot's system voltage on its charger
    CHARGE_CURRENT = 2000  # milliamperes, while filling
    RUN_DOWN = 30 * 60.0  # seconds from full to empty
    FILL = 90 * 60.0  # seconds from empty to full

    def __init__(self):
        self.docked, self.level, self.present = True, 1.0, True

    def step(self, dt):
        change = dt / self.FILL if self.docked else -dt / self.RUN_DOWN
        self.level = max(0.0, min(1.0, self.level + change))

    @property
    def charging(self):
        return self.docked and self.level < 1.0

    @property
    def millivolts(self):
        if self.docked:
            return self.ADAPTER
        for (low, low_mv), (high, high_mv) in zip(self.CURVE, self.CURVE[1:]):
            if self.level <= high:
                return round(low_mv + (high_mv - low_mv) * (self.level - low) / (high - low))
        return self.CURVE[-1][1]

    def state(self):
        return {'docked': self.docked, 'level': round(self.level, 4), 'present': self.present,
                'volts': self.millivolts / 1000}


class Board:
    """One motor board. `extras` names what else the board carries: 'led', 'battery', 'touch'."""

    def __init__(self, address, name, ticks_per_rev, extras=(), now=0.0):
        self.address, self.name, self.extras = address, name, extras
        self.started = now  # all times are the caller's clock, in seconds
        self.motor = Motor(ticks_per_rev)
        self.led = [0, 0, 0]
        self.touch = [False] * 6
        self.pads = list(range(6))  # for each touch key, the head pad it is to the body service
        self.facts = BOARDS[name]
        self.battery = Battery() if 'battery' in extras else None
        # Control settings a client may read back and change; this model does not use them.
        self.config = dict(kfv=0.0, kfa=0.0, outLimit=2.5, kv=0.0000759, rMotor=7.0,
                           ticksPerRev=MOTOR_TICKS, velFilter=0.1,
                           **{key: self.facts[key] for key in ('kp', 'ki', 'kd', 'iLimit')})
        self.periods = {}  # packet id -> seconds between reports
        self.due = {}
        self.last_step = self.started
        self.received = {}  # packet id -> count, for diagnostics
        self.overrides = {}  # packet id -> {field: value} forced into reports, for experiments

    def timestamp(self, now):
        return int((now - self.started) * 1000) & 0xFFFFFFFF

    def reply(self, packet_id, now, **fields):
        fields.update(self.overrides.get(packet_id, {}))
        payload = P.LAYOUTS[packet_id].pack(timestamp=self.timestamp(now), **fields)
        return P.encode(packet_id, P.HOST, self.address, payload)

    # -- requests ------------------------------------------------------------------------
    def handle(self, packet_id, payload, now):
        """Frames to send in answer to one received packet."""
        self.received[packet_id] = self.received.get(packet_id, 0) + 1
        layout = P.LAYOUTS.get(packet_id)
        try:
            fields = layout.unpack(payload) if layout else {}
        except ValueError:
            return []
        if packet_id == P.GET_INFO:
            return [self.reply(P.INFO, now, boardRev=self.facts['revision'], fwVersion=b'robot-emulator emulated board',
                               fwDate=b'2026-11-16', fwHash=b'0' * 40,
                               protocolVersion=b'robot-emulator', protocolHash=b'0' * 40)]
        if packet_id == P.GET_MOTOR_CFG:
            return [self.reply(P.MOTOR_CFG, now, **self.config)]
        if packet_id == P.SET_MOTOR_CFG:
            fields.pop('timestamp')
            self.config.update(fields)
            return [self.reply(P.MOTOR_CFG, now, **self.config)]
        if packet_id == P.GET_LIMITS:
            turn = self.motor.ticks_per_rev
            return [self.reply(P.LIMITS, now, maxVelocity=4 * turn, maxAccel=8 * turn,
                               maxMotorPwm=MAX_PWM, maxLedPwm=MAX_LED, maxCurrent=MAX_CURRENT,
                               ticksPerRotation=turn)]
        if packet_id == P.GET_MOTOR_SAFETY_FAULTS:
            return [self.reply(P.MOTOR_SAFETY_FAULTS, now)]
        if packet_id == P.GET_BATTERY_STATE and 'battery' in self.extras:
            # The charger chip's registers (BQ24725A data sheet): option word with bit 4 set
            # while an adapter is present, charge current and voltage, input current, and ids.
            return [self.reply(P.BATTERY_STATE, now, isValid=1,
                               chargeOption=0xF912 if self.battery.docked else 0xF902,
                               chargeCurrent=0, chargeVoltage=16800, inputCurrent=4096,
                               mfrId=0x0040, devId=0x000B)]
        if packet_id == P.STREAM_CMD:
            rates = {P.MOTOR_STATE: fields['motorRate'], P.LED_STATE: fields['ledRate'],
                     P.TOUCH_STATE: fields['touchRate'], P.MISC_STATE: fields['miscRate']}
            self.periods = {kind: rate / 1000 for kind, rate in rates.items() if rate}
            self.due = {kind: now for kind in self.periods}
            return []
        if packet_id in MODE_OF:
            self.motor.set(MODE_OF[packet_id], fields, now)
            return []
        if packet_id == P.LED_CMD and 'led' in self.extras:
            self.led = [fields['red'], fields['green'], fields['blue']]
            return []
        return []

    # -- periodic reports ----------------------------------------------------------------
    def tick(self, now):
        """Advance the motor and return the state reports that are due."""
        self.motor.step(now - self.last_step, now)
        if self.battery:
            self.battery.step(now - self.last_step)
        self.last_step = now
        frames = []
        for kind, period in self.periods.items():
            if now < self.due[kind]:
                continue
            self.due[kind] = max(self.due[kind] + period, now)
            frames.append(self.report(kind, now))
        return frames

    def report(self, kind, now):
        if kind == P.MOTOR_STATE:
            motor = self.motor
            # The position counted from power-on, and from the index mark. The reference is
            # where the board's controller wants the motor, counted like the first; here the
            # motor is always there.
            velocity, counted = int(round(motor.velocity)), int(round(motor.angle - motor.start)) & 0xFFFFFFFF
            return self.reply(kind, now, commandMode=motor.mode, motorFlags=motor.flags,
                              motorPos=counted, motorAbsPos=int(motor.absolute), motorVel=velocity,
                              motorRefPos=counted, motorRefVel=velocity, indexCount=motor.index_count)
        if kind == P.LED_STATE:
            return self.reply(kind, now, red=self.led[0], green=self.led[1], blue=self.led[2])
        if kind == P.TOUCH_STATE:
            # A pad's count drops when it is touched; by how much is this model's own choice.
            fields = {f'key{i}': int(touched) for i, touched in enumerate(self.touch)}
            fields.update({f'count{i}': PAD_COUNTS[self.pads[i]] * (3 if touched else 7) // 7
                           for i, touched in enumerate(self.touch)})
            return self.reply(kind, now, **fields)
        # Voltages in millivolts, temperatures in degrees Celsius; 999 is a sensor a board lacks.
        battery = self.battery
        return self.reply(P.MISC_STATE, now, vSys=battery.millivolts if battery else 0, vReg=3,
                          vHatch=self.facts.get('vHatch', 0), tMotor=self.facts['tMotor'],
                          tBoard=self.facts['tBoard'], tBattery=25 if battery and battery.present else 999,
                          iOut=battery.CHARGE_CURRENT if battery and battery.charging else 0)

    def state(self):
        motor = self.motor
        return {'address': self.address, 'turns': motor.angle / motor.ticks_per_rev,
                'velocity': motor.velocity / motor.ticks_per_rev, 'mode': motor.mode,
                'flags': motor.flags, 'indexed': bool(motor.index_count), 'command': motor.command,
                'led': [value / MAX_LED for value in self.led], 'streaming': bool(self.periods),
                **({'battery': self.battery.state()} if self.battery else {}),
                **({'keys': list(self.touch)} if 'touch' in self.extras else {}),
                'received': {P.NAMES.get(k, str(k)): v for k, v in sorted(self.received.items())}}


class Port:
    """One serial line with the boards that share it."""

    def __init__(self, name, boards):
        self.name = name
        self.boards = {board.address: board for board in boards}
        self.decoder = P.Decoder()
        self.unknown = 0

    def receive(self, data, now):
        out = []
        for packet_id, destination, source, payload in self.decoder.feed(data):
            board = self.boards.get(destination)
            if board is None or source != P.HOST:
                self.unknown += 1
                continue
            out += board.handle(packet_id, payload, now)
        return b''.join(out)

    def tick(self, now):
        return b''.join(frame for board in self.boards.values() for frame in board.tick(now))


def robot(now=0.0):
    """The robot's wiring: which boards sit on which serial port, and each axis's encoder
    ticks per turn of the body. `now` is the time the boards are switched on."""
    return [Port('ttyTHS0', [Board(P.NECK, 'neck', 11133, ('touch',), now)]),
            Port('ttyTHS1', [Board(P.TORSO, 'torso', 33400, (), now),
                             Board(P.PELVIS, 'pelvis', 30060, ('led', 'battery'), now)])]
