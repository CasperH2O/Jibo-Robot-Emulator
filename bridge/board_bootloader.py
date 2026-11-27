"""The bootloader in a motor board's microcontroller: what answers on a board's serial line
when the board was powered on with its boot line high, so that it can be given a firmware.

The boards' microcontroller is an STM32 (docs/PROVENANCE.md says which, and how that is known),
whose built-in bootloader speaks ST's serial protocol, application note AN3155: after one byte
7F to find the speed, each command is a byte and its complement, acknowledged with 79 or
refused with 1F. A model of that protocol and of the chip's memory as the bootloader shows it.
The firmware it is given is kept, and never run: the board is emulated (bridge/boards.py).
"""

ACK, NACK, SYNC = 0x79, 0x1F, 0x7F
# What the bootloader of this chip says of itself: protocol version 3.1, product 0x439.
VERSION, PRODUCT = 0x31, 0x0439
GET, GET_VERSION, GET_ID, READ, GO, WRITE = 0x00, 0x01, 0x02, 0x11, 0x21, 0x31
EXTENDED_ERASE, WRITE_PROTECT, WRITE_UNPROTECT, READ_PROTECT, READ_UNPROTECT = 0x44, 0x63, 0x73, 0x82, 0x92
COMMANDS = (GET, GET_VERSION, GET_ID, READ, GO, WRITE, EXTENDED_ERASE,
            WRITE_PROTECT, WRITE_UNPROTECT, READ_PROTECT, READ_UNPROTECT)

FLASH, FLASH_BYTES, PAGE = 0x08000000, 64 << 10, 2 << 10
RAM, RAM_BYTES = 0x20000000, 16 << 10
SYSTEM, SYSTEM_BYTES = 0x1FFFD800, 0x2000  # the bootloader's own code; reads as zeros here
OPTIONS, OPTION_BYTES = 0x1FFFF800, 16
ERASED_OPTIONS = bytes((0xAA, 0x55, 0xFF, 0x00, 0xFF, 0x00, 0xFF, 0x00)) + b'\xFF\x00' * 4


class Memory:
    """A board's chip as its bootloader reads and writes it. The flash outlives the power."""

    def __init__(self):
        self.flash = bytearray(b'\xFF' * FLASH_BYTES)
        self.options = bytearray(ERASED_OPTIONS)
        self.ram = bytearray(RAM_BYTES)
        self.written = 0  # bytes of flash written since the last erase, for diagnostics

    def power_on(self):
        self.ram = bytearray(RAM_BYTES)

    def _region(self, address, length):
        for start, store in ((FLASH, self.flash), (RAM, self.ram), (OPTIONS, self.options)):
            if start <= address and address + length <= start + len(store):
                return store, address - start
        if SYSTEM <= address and address + length <= SYSTEM + SYSTEM_BYTES:
            return None, 0
        raise ValueError(f'no memory at {address:#010x}')

    def read(self, address, length):
        store, offset = self._region(address, length)
        return bytes(length) if store is None else bytes(store[offset:offset + length])

    def write(self, address, data):
        store, offset = self._region(address, len(data))
        if store is None:
            raise ValueError('the system memory cannot be written')
        if store is self.flash:
            # Programming flash can only clear bits; a page is all ones after an erase.
            data = bytes(old & new for old, new in zip(store[offset:offset + len(data)], data))
            self.written += len(data)
        store[offset:offset + len(data)] = data

    def erase(self, pages=None):
        """Erase the given flash pages, or all of them."""
        for page in range(FLASH_BYTES // PAGE) if pages is None else pages:
            if not 0 <= page < FLASH_BYTES // PAGE:
                raise ValueError(f'no page {page}')
            self.flash[page * PAGE:(page + 1) * PAGE] = b'\xFF' * PAGE
        self.written = 0


def _xor(data):
    check = 0
    for byte in data:
        check ^= byte
    return check


class Bootloader:
    """One session of a chip's bootloader, from power-on to the jump into a program.

    feed() takes what arrives on the serial line and returns what the bootloader sends back.
    When a Go command has been obeyed, or a command that ends in a reset of the chip, `left`
    says so: the address jumped to, or 'reset'."""

    def __init__(self, memory):
        self.memory = memory
        self.left = None
        self.commands = {}  # command -> how often it was obeyed, for diagnostics
        self._buffer, self._out = bytearray(), bytearray()
        self._session = self._run()

    def feed(self, data):
        if self.left is not None:
            return b''
        self._buffer += data
        self._out.clear()  # the same object throughout: the session holds on to it
        try:
            next(self._session)  # runs until it needs more than has arrived
        except StopIteration:
            pass
        return bytes(self._out)

    def _take(self, count):
        while len(self._buffer) < count:
            yield
        taken = bytes(self._buffer[:count])
        del self._buffer[:count]
        return taken

    def _address(self):
        """An address and its checksum, acknowledged, or refused (None) when the checksum is
        wrong or the chip has no memory there."""
        *address, check = yield from self._take(5)
        address = int.from_bytes(bytes(address), 'big')
        try:
            if _xor(address.to_bytes(4, 'big')) != check:
                raise ValueError('checksum')
            self.memory.read(address, 1)
        except ValueError:
            self._out.append(NACK)
            return None
        self._out.append(ACK)
        return address

    def _run(self):
        # The first byte is 7F, by which the chip measures the line's speed.
        while (yield from self._take(1))[0] != SYNC:
            pass
        self._out.append(ACK)
        while self.left is None:
            command, check = yield from self._take(2)
            if command ^ check != 0xFF or command not in COMMANDS:
                self._out.append(NACK)
                continue
            self._out.append(ACK)
            done = yield from self._obey(command)
            if done:
                self.commands[command] = self.commands.get(command, 0) + 1

    def _obey(self, command):
        """Carry out one acknowledged command; False when it was refused part-way."""
        out, memory = self._out, self.memory
        if command == GET:
            out += bytes((len(COMMANDS), VERSION, *COMMANDS, ACK))
        elif command == GET_VERSION:
            out += bytes((VERSION, 0, 0, ACK))
        elif command == GET_ID:
            out += bytes((1, PRODUCT >> 8, PRODUCT & 0xFF, ACK))
        elif command == READ:
            address = yield from self._address()
            if address is None:
                return False
            count, check = yield from self._take(2)
            try:
                if count ^ check != 0xFF:
                    raise ValueError('checksum')
                data = memory.read(address, count + 1)
            except ValueError:
                out.append(NACK)
                return False
            out.append(ACK)
            out += data
        elif command == WRITE:
            address = yield from self._address()
            if address is None:
                return False
            count = (yield from self._take(1))[0]
            *data, check = yield from self._take(count + 2)
            try:
                if _xor(data) ^ count != check:
                    raise ValueError('checksum')
                memory.write(address, bytes(data))
            except ValueError:
                out.append(NACK)
                return False
            out.append(ACK)
        elif command == EXTENDED_ERASE:
            count = int.from_bytes((yield from self._take(2)), 'big')
            if count >= 0xFFF0:  # FFFF: everything; FFFE and FFFD: one bank of a chip that has two
                check = (yield from self._take(1))[0]
                listed, pages = (count >> 8, count & 0xFF), None
            else:
                *listed, check = yield from self._take(2 * (count + 1) + 1)
                pages = [listed[i] << 8 | listed[i + 1] for i in range(0, len(listed), 2)]
                listed = (count >> 8, count & 0xFF, *listed)
            try:
                if _xor(listed) != check or count in (0xFFFE, 0xFFFD):
                    raise ValueError('checksum, or a bank this chip lacks')
                memory.erase(pages)
            except ValueError:
                out.append(NACK)
                return False
            out.append(ACK)
        elif command == GO:
            address = yield from self._address()  # there must be memory to jump into
            if address is None:
                return False
            self.left = address
        elif command == WRITE_PROTECT:
            count = (yield from self._take(1))[0]
            *sectors, check = yield from self._take(count + 2)
            if _xor(sectors) ^ count != check:
                out.append(NACK)
                return False
            out.append(ACK)  # accepted, and not modelled: nothing is protected here
            self.left = 'reset'
        else:  # the protection commands: acknowledged a second time, then the chip resets
            if command == READ_UNPROTECT:
                memory.erase()  # taking the read protection off wipes the flash
            out.append(ACK)
            self.left = 'reset'
        return True
