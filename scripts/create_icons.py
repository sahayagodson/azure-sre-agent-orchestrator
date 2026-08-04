import struct
import zlib
import os

def make_chunk(chunk_type, data):
    chunk = chunk_type + data
    length = struct.pack('>I', len(data))
    crc = struct.pack('>I', zlib.crc32(chunk) & 0xFFFFFFFF)
    return length + chunk + crc

def create_png(width, height, r, g, b, a=255):
    ihdr_data = struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)
    ihdr = make_chunk(b'IHDR', ihdr_data)
    raw = b''
    for y in range(height):
        raw += b'\x00'
        for x in range(width):
            raw += struct.pack('BBBB', r, g, b, a)
    compressed = zlib.compress(raw)
    idat = make_chunk(b'IDAT', compressed)
    iend = make_chunk(b'IEND', b'')
    return b'\x89PNG\r\n\x1a\n' + ihdr + idat + iend

os.makedirs('TeamsResources', exist_ok=True)

with open('TeamsResources/color.png', 'wb') as f:
    f.write(create_png(192, 192, 0, 120, 212))

with open('TeamsResources/outline.png', 'wb') as f:
    f.write(create_png(32, 32, 255, 255, 255))

print('Icons created successfully')
