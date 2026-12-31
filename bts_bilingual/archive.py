"""BigFile_PC 档案读取：索引（.idx）、数据（.dat/.dNN）和 segs 分块压缩容器。"""
import bisect
import collections
import json
import os
import struct
import zipfile
import zlib

Entry = collections.namedtuple('Entry', 'type kind id offset size extra part')
CHUNK = 65536
WINDOW = 1 << 20
TYPE_CONTAINER, TYPE_FONT, TYPE_TEXTURE = 29, 13002, 2137


class Archive:
    """只读访问游戏文件。

    如果给出已有的 patch.zip，则把其中备份的原始字节叠加到读取结果上，
    这样即使双语补丁已经安装，也能读到原版内容。
    """

    def __init__(self, game, overlay=None):
        self.game = game
        self.ranges = {}
        self.sizes = {}
        self._index = {}
        if overlay:
            with zipfile.ZipFile(overlay) as z:
                manifest, old = json.loads(z.read('manifest.json')), z.read('old.bin')
            self.sizes[manifest['append']['file']] = manifest['append']['size']
            p = 0
            for name, off, n in manifest['ranges']:
                self.ranges.setdefault(name, []).append((off, old[p:p + n]))
                p += n
            for r in self.ranges.values():
                r.sort(key=lambda x: x[0])

    def path(self, file):
        return os.path.join(self.game, file)

    def file_size(self, file):
        return self.sizes.get(file) or os.path.getsize(self.path(file))

    def read_at(self, file, off, n):
        with open(self.path(file), 'rb') as f:
            f.seek(off)
            data = f.read(n)
        ranges = self.ranges.get(file)
        if not ranges:
            return data
        data = bytearray(data)
        i = max(0, bisect.bisect_right(ranges, off, key=lambda x: x[0]) - 1)
        while i < len(ranges) and ranges[i][0] < off + len(data):
            o, b = ranges[i]
            lo, hi = max(o, off), min(o + len(b), off + len(data))
            if lo < hi:
                data[lo - off:hi - off] = b[lo - o:hi - o]
            i += 1
        return bytes(data)

    def read_file(self, file):
        return self.read_at(file, 0, self.file_size(file))

    def names(self):
        return sorted(f[:-4] for f in os.listdir(self.game) if f.startswith('BigFile_PC') and f.endswith('.idx'))

    def index(self, name):
        if name not in self._index:
            b = self.read_file(name + '.idx')
            n, = struct.unpack_from('>I', b, 100)
            self._index[name] = [Entry(*struct.unpack_from('>7I', b, 104 + 28 * i)) for i in range(n)]
        return self._index[name]

    def data_file(self, name, entry):
        return name + ('.dat' if entry.part == 0 else '.d%02d' % entry.part)

    def read(self, name, entry):
        return self.read_at(self.data_file(name, entry), entry.offset, entry.size)


def segs_table(b):
    """返回 (数据区起点, [(压缩长度, 解压长度, 偏移|压缩标志)])"""
    n, = struct.unpack_from('<H', b, 6)
    return (16 + 8 * n + 15) & ~15, [struct.unpack_from('<HHI', b, 16 + 8 * i) for i in range(n)]


def unsegs(b):
    if b[:4] != b'segs':
        return b
    base, table = segs_table(b)
    out = []
    for z, u, o in table:
        z, u, a = z or CHUNK, u or CHUNK, base + (o & ~1)
        out.append(zlib.decompress(b[a:a + z]) if o & 1 else b[a:a + z])
        if len(out[-1]) != u:
            raise ValueError('segs 分块长度不符')
    r = b''.join(out)
    if len(r) != struct.unpack_from('<I', b, 8)[0]:
        raise ValueError('segs 总长度不符')
    return r


def pack_block(data, room, exact=False):
    """压缩一个分块，使结果落在 (room-5, room]；exact 时必须恰好等于 room。

    多余的空间用空的 stored 块填充，解压结果不变。
    """
    for strategy in (0, 1):
        for mem in (9, 8, 7, 6, 5):
            for level in (9, 8, 7, 6, 5, 4):
                o = zlib.compressobj(level, 8, 15, mem, strategy)
                body = o.compress(data) + o.flush(zlib.Z_SYNC_FLUSH)
                end = o.flush()
                gap = room - len(body) - len(end)
                if gap < 0:
                    o = zlib.compressobj(level, 8, 15, mem, strategy)
                    plain = o.compress(data) + o.flush()
                    if len(plain) == room or (not exact and len(plain) <= room):
                        return plain
                    continue
                if exact and gap % 5:
                    continue
                return body + b'\0\0\0\xff\xff' * (gap // 5) + end
    return None


def layout_ok(old, new):
    """引擎对容器布局的要求；不满足时游戏会在载入时崩溃。

    分块不跨 1MB 边界、按 16 字节紧接，最后一块恰好结束在头部记录的总长度处。
    """
    base, table = segs_table(new)
    _, table0 = segs_table(old)
    prev = 0
    for i, ((z, u, o), (_, u0, o0)) in enumerate(zip(table, table0)):
        a = base + (o & ~1)
        e = a + (z or CHUNK)
        if u != u0 or a % 16 or a // WINDOW != (e - 1) // WINDOW or a // WINDOW != (base + (o0 & ~1)) // WINDOW:
            return False
        if i and a != (prev + 15) & ~15 and a % WINDOW:
            return False
        prev = e
    return prev == base + struct.unpack_from('<I', new, 12)[0] <= len(new)


def resegs(raw, x, y):
    """把容器 raw 的内容从 x 换成等长的 y，保持容器总长和未改动的分块；放不下时返回 None。"""
    if raw[:4] != b'segs':
        return y
    base, table = segs_table(raw)
    count, z = len(table), bytearray(raw)
    start = [base + (t[2] & ~1) for t in table]
    same = [x[i * CHUNK:(i + 1) * CHUNK] == y[i * CHUNK:(i + 1) * CHUNK] for i in range(count)]
    i = 0
    while i < count:
        if same[i]:
            i += 1
            continue
        w, j = start[i] // WINDOW, i
        while j < count and start[j] // WINDOW == w and not same[j]:
            j += 1
        # 改动组的可用空间：同一窗口里后面还有块就到它的起点，否则沿用原来的结束位置
        tail = j < count and start[j] // WINDOW == w
        limit = start[j] if tail else start[j - 1] + (table[j - 1][0] or CHUNK)
        blocks = [y[k * CHUNK:(k + 1) * CHUNK] for k in range(i, j)]
        need = [len(zlib.compress(u, 9)) + 16 for u in blocks]
        pos = end = start[i]
        for n, u in enumerate(blocks):
            room = limit - pos - sum((q + 15) & ~15 for q in need[n + 1:])
            last = not tail and n == len(blocks) - 1
            c = pack_block(u, room if last else min(room, 65520), last)
            if c is None:
                return None
            z[pos:pos + len(c)] = c
            struct.pack_into('<HHI', z, 16 + 8 * (i + n), len(c), table[i + n][1], (pos - base) | 1)
            end = pos + len(c)
            pos = (end + 15) & ~15
        if (pos if tail else end) != limit:
            return None
        z[end:limit] = b'\0' * (limit - end)
        i = j
    z = bytes(z)
    if len(z) != len(raw) or unsegs(z) != y or not layout_ok(raw, z):
        raise ValueError('重新打包后的容器未通过校验')
    return z


def diff(a, b, block=4096):
    """返回 [(偏移, 原始字节, 新字节)]，按 4KB 对齐合并相邻改动。"""
    out = []
    for i in range(0, len(a), block):
        p, q = a[i:i + block], b[i:i + block]
        if p != q:
            if out and out[-1][0] + len(out[-1][1]) == i:
                o, u, v = out[-1]
                out[-1] = (o, u + p, v + q)
            else:
                out.append((i, p, q))
    return out
