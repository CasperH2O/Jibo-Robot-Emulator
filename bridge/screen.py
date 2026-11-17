"""The robot's screen, read straight from the virtual machine's memory.

The guest's display driver (kernel/stubs/vhw-display.c) draws into ordinary guest memory and
says where: "<physical address> <width> <height> <pitch>". The launcher gives QEMU its guest
memory as a shared file, so the host can map the same pages and look at the picture without
any copy passing through the guest. Pixels are four bytes: blue, green, red, unused.
"""
import mmap
import struct
import zlib

RAM_BASE = 0x80000000  # where the machine's memory starts in the guest's physical address space


class Screen:
    def __init__(self, ram_path):
        self.ram_path = ram_path
        self.ram = None
        self.offset = self.width = self.height = self.pitch = 0

    def locate(self, scanout):
        """Take the display driver's description of where the picture is; True if there is one."""
        try:
            address, width, height, pitch = (int(value, 0) for value in scanout.split())
        except ValueError:
            address = width = height = pitch = 0
        if not address or not width or not height:
            self.width = self.height = 0
            return False
        if self.ram is None:
            with open(self.ram_path, 'rb') as handle:
                self.ram = mmap.mmap(handle.fileno(), 0, prot=mmap.PROT_READ)
        self.offset, self.width, self.height, self.pitch = address - RAM_BASE, width, height, pitch
        return 0 <= self.offset and self.offset + height * pitch <= len(self.ram)

    def close(self):
        if self.ram is not None:
            self.ram.close()
        self.ram = None
        self.width = self.height = 0

    def frame(self):
        """The picture now, as rows of blue-green-red-unused pixels; None without a picture."""
        if not self.width or self.ram is None:
            return None
        data = self.ram[self.offset:self.offset + self.height * self.pitch]
        if self.pitch == self.width * 4:
            return data
        return b''.join(data[row * self.pitch:row * self.pitch + self.width * 4]
                        for row in range(self.height))

    def pixel(self, x, y):
        """[red, green, blue] at a point of the picture; None outside it or without a picture."""
        if self.ram is None or not (0 <= x < self.width and 0 <= y < self.height):
            return None
        at = self.offset + y * self.pitch + 4 * x
        blue, green, red = self.ram[at:at + 3]
        return [red, green, blue]

    def describe(self):
        """A few numbers about the picture now: how much of it is lit, and a checksum."""
        frame = self.frame()
        if frame is None:
            return None
        pixels = self.width * self.height
        # Count pixels where any of blue, green or red is brighter than near-black.
        lit = sum(1 for index in range(0, len(frame), 4 * 97)
                  if frame[index] > 24 or frame[index + 1] > 24 or frame[index + 2] > 24)
        return {'width': self.width, 'height': self.height, 'checksum': zlib.crc32(frame),
                'lit': round(lit / (pixels / 97), 4)}

    def png(self):
        """The picture now as a PNG file; None without a picture."""
        frame = self.frame()
        if frame is None:
            return None
        width, height = self.width, self.height
        rgb = bytearray(width * height * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = frame[2::4], frame[1::4], frame[0::4]
        stride = width * 3
        rows = b''.join(b'\0' + rgb[row * stride:(row + 1) * stride] for row in range(height))

        def chunk(kind, data):
            return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))

        return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
                + chunk(b'IDAT', zlib.compress(rows, 1)) + chunk(b'IEND', b''))
