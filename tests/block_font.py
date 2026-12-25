"""A small TrueType font for the tests, for machines that have no font the tests know."""
import struct


def name_table(names):
    """The table with the names of a font, as Windows and FreeType read them."""
    records, text = b"", b""
    for number, name in names:
        records += struct.pack(">HHHHHH", 3, 1, 0x409, number, len(name), len(text))
        text += name
    return struct.pack(">HHH", 0, len(names), 6 + len(records)) + records + text


def block_font(path, family=""):
    """Writes the font to `path` and gives the path as text. `family` is the name subtitles ask for."""
    names = [(n, text.encode("utf-16-be")) for n, text in ((1, family), (2, "Regular"), (4, family), (6, family)) if family]
    units, boxes = 1024, {"A": (100, 0, 600, 700), "g": (100, -200, 500, 500), "x": (100, 0, 500, 500)}
    letters = [chr(c) for c in range(32, 127)]
    glyf, loca, hmtx = b"", [0], struct.pack(">Hh", 600, 0)
    loca.append(0)
    for letter in letters:
        if letter != " ":
            l, b, r, t = boxes.get(letter, (100, 0, 550, 700 if letter.isupper() or letter.isdigit() else 500))
            glyf += struct.pack(">hhhhhHH", 1, l, b, r, t, 3, 0) + bytes([1] * 4)
            glyf += struct.pack(">hhhhhhhh", l, 0, r - l, 0, b, t - b, 0, b - t)
            glyf += bytes(-len(glyf) % 4)
        loca.append(len(glyf))
        hmtx += struct.pack(">Hh", 650, 0)
    count = len(letters) + 1
    sub = struct.pack(">HHHHHHH", 4, 32, 0, 4, 4, 1, 0) + struct.pack(">HHHHHHHHH", 126, 0xFFFF, 0, 32, 0xFFFF,
                                                                      (1 - 32) & 0xFFFF, 1, 0, 0)
    tables = {
        b"cmap": struct.pack(">HHHHI", 0, 1, 3, 1, 12) + sub,
        b"glyf": glyf,
        b"head": struct.pack(">IIIIHHqqhhhhHHhhh", 0x10000, 0, 0, 0x5F0F3CF5, 0, units, 0, 0, 0, -200, 700, 800, 0, 8, 2, 1, 0),
        b"hhea": struct.pack(">IhhhHhhhhhhhhhhhH", 0x10000, 800, -200, 0, 650, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, count),
        b"hmtx": hmtx,
        b"loca": struct.pack(f">{len(loca)}I", *loca),
        b"maxp": struct.pack(">IHHHHHHHHHHHHHH", 0x10000, count, 4, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0),
        b"name": name_table(names),
        b"post": struct.pack(">IIhhIIIII", 0x30000, 0, -100, 50, 0, 0, 0, 0, 0),
    }
    at, directory, body = 12 + 16 * len(tables), b"", b""
    for tag, data in sorted(tables.items()):
        directory += struct.pack(">4sIII", tag, 0, at + len(body), len(data))
        body += data + bytes(-len(data) % 4)
    path.write_bytes(struct.pack(">IHHHH", 0x10000, len(tables), 128, 3, 16) + directory + body)
    return str(path)
