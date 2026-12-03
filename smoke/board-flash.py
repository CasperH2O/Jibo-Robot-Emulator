#!/usr/bin/env python3
"""Check of the emulated motor boards' power lines and bootloader, without a robot.

    smoke/board-flash.py

Plays the main board's part as the robot's own firmware updater does: the boot line up, the
boards off and on, a firmware written to the head's and the torso's board through their
bootloader (ST's serial protocol, application note AN3155) and read back, the torso told to
pass the line through to the pelvis's board, that one written, and the torso switched off and
on. The firmware here is made-up bytes of a real one's size.
"""
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import board_bootloader as B, boards, packets as P  # noqa: E402

checks = []


def check(name, ok, detail=''):
    checks.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)


def xor(data):
    value = 0
    for byte in data:
        value ^= byte
    return value


class Client:
    """The host's side of AN3155, on a board emulator's serial line."""

    def __init__(self, port, clock):
        self.port, self.clock = port, clock

    def send(self, data):
        return self.port.receive(bytes(data), self.clock())

    def command(self, code):
        return self.send((code, code ^ 0xFF))

    def address(self, address):
        raw = struct.pack('>I', address)
        return self.send(raw + bytes((xor(raw),)))

    def erase(self, pages):
        body = struct.pack(f'>H{len(pages)}H', len(pages) - 1, *pages)
        return self.command(B.EXTENDED_ERASE) + self.send(body + bytes((xor(body),)))

    def write(self, address, data):
        answers = b''
        for offset in range(0, len(data), 256):
            block = data[offset:offset + 256]
            answers += self.command(B.WRITE) + self.address(address + offset)
            answers += self.send(bytes((len(block) - 1,)) + block + bytes((xor(block) ^ (len(block) - 1),)))
        return answers

    def read(self, address, length):
        data = b''
        for offset in range(0, length, 256):
            count = min(256, length - offset)
            if self.command(B.READ) + self.address(address + offset) != bytes((B.ACK, B.ACK)):
                return None
            answer = self.send((count - 1, (count - 1) ^ 0xFF))
            if answer[:1] != bytes((B.ACK,)):
                return None
            data += answer[1:]
        return data

    def go(self, address):
        return self.command(B.GO) + self.address(address)

    def flash(self, image):
        """What a flashing tool does with one board. Returns what went wrong, or ''."""
        acks = lambda answer: set(answer) == {B.ACK}  # noqa: E731
        if self.send((B.SYNC,)) != bytes((B.ACK,)):
            return 'no answer to the first byte'
        listed = self.command(B.GET)
        if listed[0] != B.ACK or listed[-1] != B.ACK or B.EXTENDED_ERASE not in listed[3:-1]:
            return f'commands {listed.hex()}'
        if self.command(B.GET_ID) != bytes((B.ACK, 1, B.PRODUCT >> 8, B.PRODUCT & 0xFF, B.ACK)):
            return 'product id'
        if not acks(self.erase(list(range(32)))):
            return 'erase'
        if not acks(self.write(B.FLASH, image)):
            return 'write'
        if self.read(B.FLASH, len(image)) != image:
            return 'what is read back differs'
        if not acks(self.go(B.FLASH)):
            return 'go'
        return ''


def frame(packet_id, board):
    return P.encode(packet_id, board, P.HOST, struct.pack('<I', 0))


def answers(port, packet_id, board, now):
    return [reply[0] for reply in P.Decoder().feed(port.receive(frame(packet_id, board), now))]


def main():
    now = [0.0]

    def clock():
        now[0] += 0.001
        return now[0]

    head, body = boards.robot(clock())
    lines = boards.Lines([head, body])
    neck, torso, pelvis = head.first, body.boards[P.TORSO], body.boards[P.PELVIS]
    image = bytes((7 * i + i // 251) & 0xFF for i in range(64236))  # the size of a real firmware

    check('before any report of the lines the boards are on and answer',
          answers(head, P.GET_INFO, P.NECK, clock()) == [P.INFO] and answers(body, P.GET_INFO, P.PELVIS, clock()) == [P.INFO])
    lines.update('84=1/0', clock())
    check('with their power lines low the boards are off and silent',
          not neck.powered and not torso.powered and not pelvis.powered
          and answers(head, P.GET_INFO, P.NECK, clock()) == [] and head.tick(clock()) == b'')
    lines.update('82=1/1 84=1/0 140=1/1', clock())
    check('powered on with the boot line low they run their firmware',
          neck.running and torso.running and pelvis.running and answers(body, P.GET_INFO, P.TORSO, clock()) == [P.INFO])
    head.receive(P.encode(P.STREAM_CMD, P.NECK, P.HOST, struct.pack('<IBBBB', 0, 10, 0, 0, 0)), clock())
    check('a running board reports when asked to', neck.periods and head.tick(clock() + 1) != b'')
    check('the first byte of the bootloader\'s protocol means nothing to a running board',
          head.receive(bytes((B.SYNC,)), clock()) == b'' and neck.running)

    # What the robot's updater does first: boot line up, both supplies off and on, boot line down.
    def into_bootloader(count):
        for report in ('81=1/{0} 82=1/{0} 84=1/0 140=1/{0}', '81=1/{0} 82=1/{0} 84=1/0 140=0/{1}',
                       '81=1/{0} 82=0/{1} 84=1/0 140=0/{1}', '81=1/{0} 82=0/{1} 84=1/0 140=1/{2}',
                       '81=1/{0} 82=1/{2} 84=1/0 140=1/{2}', '81=0/{1} 82=1/{2} 84=1/0 140=1/{2}'):
            lines.update(report.format(count, count + 1, count + 2), clock())

    into_bootloader(1)
    check('powered on with the boot line high, all three are in their bootloader',
          neck.loader and torso.loader and pelvis.loader and not neck.periods)
    check('a board in its bootloader answers no frame and reports nothing',
          answers(head, P.GET_INFO, P.NECK, clock()) == [] and head.tick(clock() + 1) == b'')
    check('nor is the board behind it reached', answers(body, P.GET_INFO, P.PELVIS, clock()) == [])
    into_bootloader(3)  # afresh: a bootloader that was sent frames has taken them for commands
    result = Client(head, clock).flash(image[:61144])
    check('the head\'s board takes a firmware: erased, written, read back the same, started', result == '', result)
    check('and then runs it', neck.running and neck.flashed == 1 and answers(head, P.GET_INFO, P.NECK, clock()) == [P.INFO])
    check('the same for the torso\'s board', Client(body, clock).flash(image[:60004]) == '' and torso.running)

    check('written flash cannot be written again without an erase',
          neck.memory.read(B.FLASH, 4) == image[:4] and not neck.memory.write(B.FLASH, b'\xFF\xFF\xFF\xFF')
          and neck.memory.read(B.FLASH, 4) == image[:4])

    check('the pelvis\'s board, behind the torso\'s, is still in its bootloader and out of reach',
          pelvis.loader and answers(body, P.GET_INFO, P.PELVIS, clock()) == [] and not pelvis.memory.written)
    body.receive(P.encode(P.FLASH_MODE, P.TORSO, P.HOST, struct.pack('<I', 0)), clock())
    check('told to, the torso\'s board passes the line through to it', torso.running and body.through is pelvis)
    check('the pelvis\'s board takes its firmware through it', Client(body, clock).flash(image) == '' and pelvis.flashed == 1)
    check('until its supply is switched the torso\'s board hears nothing itself', answers(body, P.GET_INFO, P.TORSO, clock()) == [])
    lines.update('81=0/4 82=0/6 84=1/0 140=1/5', clock())
    lines.update('81=0/4 82=1/7 84=1/0 140=1/5', clock())
    check('switched off and on, both answer again, with the firmware they were given still in their flash',
          answers(body, P.GET_INFO, P.TORSO, clock()) == [P.INFO] and answers(body, P.GET_INFO, P.PELVIS, clock()) == [P.INFO]
          and pelvis.memory.read(B.FLASH, len(image)) == image)
    before = neck.started
    lines.update('81=0/4 82=1/7 84=1/0 140=1/7', clock())
    check('a supply that went off and on between two reports is noticed by its count', neck.started > before and neck.running)

    loader = B.Bootloader(B.Memory())
    loader.feed(bytes((B.SYNC,)))
    check('a command without its complement, or one the chip lacks, is refused',
          loader.feed(bytes((B.GET, B.GET))) == bytes((B.NACK,)) and loader.feed(bytes((0x43, 0xBC))) == bytes((B.NACK,)))
    check('a read where there is no memory is refused after its address',
          loader.feed(bytes((B.READ, B.READ ^ 0xFF, 0x40, 0, 0, 0, 0x40))) == bytes((B.ACK, B.NACK)))
    print('GO' if all(checks) else 'NO-GO')
    raise SystemExit(0 if all(checks) else 1)


if __name__ == '__main__':
    main()
