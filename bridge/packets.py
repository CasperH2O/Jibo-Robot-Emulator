"""The serial protocol between the robot's body service and its motor boards.

Everything here was read from the body service library in a robot image (it carries debug
information) and checked against what that service sends; see docs/PROVENANCE.md.

A frame on the wire:

    FE  id  address  payload...  crc-low  crc-high  FF

- ``address`` holds the destination in its high four bits and the source in its low four.
  The main board is 0; the boards are NECK, TORSO and PELVIS below.
- The checksum is CRC-16/ARC over id, address and payload.
- In payload and checksum, the bytes FD, FE and FF are sent as FD 11, FD 22 and FD 33.
- All payload fields are little-endian and packed; every payload starts with a millisecond
  timestamp of its sender.
"""
import struct

SOF, EOF, ESCAPE = 0xFE, 0xFF, 0xFD
ESCAPED = {0xFD: 0x11, 0xFE: 0x22, 0xFF: 0x33}
UNESCAPED = {code: byte for byte, code in ESCAPED.items()}
MAX_FRAME = 1024

HOST, NECK, TORSO, PELVIS = 0, 1, 2, 3

# Packet ids.
GET_INFO, INFO, STREAM_CMD, MOTOR_STATE, LED_STATE, TOUCH_STATE, MISC_STATE = range(7)
MOTOR_VEL_CMD, MOTOR_TRQ_CMD, MOTOR_PWM_CMD, MOTOR_TRAJ_CMD, LED_CMD, TOUCH_CMD = range(7, 13)
GET_MOTOR_CFG, MOTOR_CFG, SET_MOTOR_CFG, LOG_DATA, GET_LIMITS, LIMITS = range(13, 19)
ENTER_BOOTLOADER, GET_BATTERY_STATE, SET_BATTERY_STATE, MOTOR_POS_VEL_CMD = range(19, 23)
GET_MOTOR_SAFETY_FAULTS, MOTOR_SAFETY_FAULTS, BATTERY_STATE = range(23, 26)
GET_CRASH_STATUS, CRASH_STATUS, INHIBIT_CHARGING, FLASH_MODE = range(26, 30)

NAMES = {value: name for name, value in list(globals().items())
         if name.isupper() and isinstance(value, int) and name not in
         ('SOF', 'EOF', 'ESCAPE', 'MAX_FRAME', 'HOST', 'NECK', 'TORSO', 'PELVIS')}


class Layout:
    """A packed little-endian payload: field names and a struct format."""

    def __init__(self, fmt, fields):
        self.struct = struct.Struct('<' + fmt)
        self.fields = fields.split()

    def pack(self, **values):
        return self.struct.pack(*(values.get(name, b'' if code in 'sp' else 0)
                                  for name, code in zip(self.fields, self._codes())))

    def unpack(self, payload):
        if len(payload) != self.struct.size:
            raise ValueError(f'payload is {len(payload)} bytes, expected {self.struct.size}')
        return dict(zip(self.fields, self.struct.unpack(payload)))

    def _codes(self):
        codes, count = [], ''
        for char in self.struct.format[1:]:
            if char.isdigit():
                count += char
            elif char == 's':
                codes.append('s')
                count = ''
            else:
                codes += [char] * int(count or 1)
                count = ''
        return codes


TIMESTAMP_ONLY = Layout('I', 'timestamp')
LAYOUTS = {
    GET_INFO: TIMESTAMP_ONLY,
    INFO: Layout('IiBB81s30s41s81s41s', 'timestamp boardRev pc4 pc5 fwVersion fwDate fwHash '
                                         'protocolVersion protocolHash'),
    STREAM_CMD: Layout('IBBBB', 'timestamp motorRate ledRate touchRate miscRate'),
    MOTOR_STATE: Layout('IBIIiHhBIiifBB', 'timestamp commandMode motorPos motorAbsPos motorVel '
                                          'motorCurrent motorPWM motorFlags motorRefPos motorRefVel '
                                          'motorRefAcc integrator safetyFaultFlags indexCount'),
    LED_STATE: Layout('IHHH', 'timestamp red green blue'),
    TOUCH_STATE: Layout('I6B6H', 'timestamp key0 key1 key2 key3 key4 key5 '
                                 'count0 count1 count2 count3 count4 count5'),
    MISC_STATE: Layout('IHHhhhhhhh', 'timestamp vSys vReg vIndex vHatch tMotor tBattery tBoard iOut '
                                     'chargingInhibited'),
    MOTOR_VEL_CMD: Layout('IBiihI', 'timestamp controlFlags desiredVel accelLimit currentLimit timeout'),
    MOTOR_TRQ_CMD: Layout('IBiiiiI', 'timestamp controlFlags desiredTrq velLimit accelLimit '
                                     'currentLimit timeout'),
    MOTOR_PWM_CMD: Layout('IBhI', 'timestamp controlFlags desiredPWM timeout'),
    MOTOR_TRAJ_CMD: Layout('IBiiiIbI', 'timestamp controlFlags pTarget vTarget accelLimit '
                                       'interceptTime wrapDir timeout'),
    LED_CMD: Layout('I3H3HI', 'timestamp red green blue redRate greenRate blueRate timeout'),
    GET_MOTOR_CFG: TIMESTAMP_ONLY,
    MOTOR_CFG: Layout('IfffffffffIf', 'timestamp kp ki kd kfv kfa iLimit outLimit kv rMotor '
                                      'ticksPerRev velFilter'),
    LOG_DATA: Layout('I64s', 'timestamp message'),
    GET_LIMITS: TIMESTAMP_ONLY,
    LIMITS: Layout('IiihhhI', 'timestamp maxVelocity maxAccel maxMotorPwm maxLedPwm maxCurrent '
                              'ticksPerRotation'),
    ENTER_BOOTLOADER: Layout('I16s', 'timestamp key'),
    GET_BATTERY_STATE: TIMESTAMP_ONLY,
    MOTOR_POS_VEL_CMD: Layout('IBiiihiI', 'timestamp controlFlags pTarget vTarget accelLimit '
                                          'currentLimit velLimit timeout'),
    GET_MOTOR_SAFETY_FAULTS: TIMESTAMP_ONLY,
    MOTOR_SAFETY_FAULTS: Layout('I5B5I', 'timestamp state0 state1 state2 state3 state4 '
                                         'count0 count1 count2 count3 count4'),
    BATTERY_STATE: Layout('IBHHHHHH', 'timestamp isValid chargeOption chargeCurrent chargeVoltage '
                                      'inputCurrent mfrId devId'),
    INHIBIT_CHARGING: TIMESTAMP_ONLY,
}
LAYOUTS[SET_MOTOR_CFG] = LAYOUTS[MOTOR_CFG]

_CRC_TABLE = (0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
              0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400)


def crc16(data):
    crc = 0
    for byte in data:
        crc ^= byte
        crc = _CRC_TABLE[crc & 15] ^ (crc >> 4)
        crc = _CRC_TABLE[crc & 15] ^ (crc >> 4)
    return crc


def encode(packet_id, destination, source, payload=b''):
    """One frame, ready for the wire."""
    head = bytes((packet_id, destination << 4 | source))
    body = payload + struct.pack('<H', crc16(head + payload))
    stuffed = bytearray((SOF,)) + head
    for byte in body:
        if byte in ESCAPED:
            stuffed += bytes((ESCAPE, ESCAPED[byte]))
        else:
            stuffed.append(byte)
    stuffed.append(EOF)
    return bytes(stuffed)


class Decoder:
    """Turns a byte stream into (id, destination, source, payload) frames.

    Bytes outside a frame and frames with a bad checksum are dropped and counted."""

    def __init__(self):
        self.buffer = bytearray()
        self.dropped = 0

    def feed(self, data):
        self.buffer += data
        frames = []
        while True:
            start = self.buffer.find(SOF)
            if start < 0:
                self.buffer.clear()
                return frames
            end = self.buffer.find(EOF, start)
            if end < 0:
                del self.buffer[:start]
                if len(self.buffer) > 2 * MAX_FRAME:
                    self.buffer.clear()
                    self.dropped += 1
                return frames
            raw = bytes(self.buffer[start:end + 1])
            del self.buffer[:end + 1]
            frame = self._parse(raw)
            if frame is None:
                self.dropped += 1
            else:
                frames.append(frame)

    @staticmethod
    def _parse(raw):
        if len(raw) < 6:
            return None
        body, index = bytearray(), 3
        while index < len(raw) - 1:
            byte = raw[index]
            if byte == ESCAPE:
                index += 1
                byte = UNESCAPED.get(raw[index]) if index < len(raw) - 1 else None
                if byte is None:
                    return None
            body.append(byte)
            index += 1
        if len(body) < 2:
            return None
        payload, received = bytes(body[:-2]), body[-2] | body[-1] << 8
        if crc16(raw[1:3] + payload) != received:
            return None
        return raw[1], raw[2] >> 4, raw[2] & 15, payload
