"""用游戏自带字体重建字幕字体：大号英文 + 小号中文放进同一套图集。"""
import math
import re
import struct

import numpy as np
from PIL import Image, ImageFilter

from .archive import TYPE_FONT, TYPE_TEXTURE
from .text import NBSP

SIZE = 512
CELL = 51        # 字形行高
SCALE = 0.72     # 中文缩放比例
LATIN_FONT = 925
LATIN = ' !"$%&\'()*+,-./0123456789:;=?ABCDEFGHIJKLMNOPQRSTUVWXYZ_abcdefghijklmnopqrstuvwxyz' + NBSP
BIG = 'BigFile_PC'
HEADER = 161     # 贴图数据前的头部长度
BC3_SIZE, RGBA_SIZE = 349705, SIZE * SIZE * 4


# ---- BC3 编解码 -------------------------------------------------------------
def _alpha_palette(a0, a1):
    p = np.zeros((len(a0), 8), int)
    p[:, 0], p[:, 1] = a0, a1
    for i in range(1, 7):
        low = ((5 - i) * a0 + i * a1) // 5 if i < 5 else (0 if i == 5 else 255)
        p[:, i + 1] = np.where(a0 > a1, ((7 - i) * a0 + i * a1) // 7, low)
    return p


def _green(c):
    return ((c >> 5) & 63) * 255 // 63


def _color_palette(c0, c1):
    a, b = _green(c0), _green(c1)
    return np.stack([a, b, (2 * a + b) // 3, (a + 2 * b) // 3], 1)


def _unpack(blocks, palette, bits, width, w, h):
    out = np.zeros((h, w), np.uint8)
    n = np.arange(len(blocks))
    bx, by = n % (w // 4) * 4, n // (w // 4) * 4
    mask = np.uint64((1 << width) - 1)
    for k in range(16):
        out[by + k // 4, bx + k % 4] = palette[n, ((bits >> np.uint64(width * k)) & mask).astype(int)]
    return out


def bc3_decode(b, w=SIZE, h=SIZE):
    """返回 (亮度, 透明度)"""
    b = np.frombuffer(b[:w * h], np.uint8).reshape(-1, 16)
    bits = np.zeros(len(b), np.uint64)
    for i in range(6):
        bits |= b[:, 2 + i].astype(np.uint64) << np.uint64(8 * i)
    alpha = _unpack(b, _alpha_palette(b[:, 0].astype(int), b[:, 1].astype(int)), bits, 3, w, h)
    c0 = b[:, 8].astype(int) | b[:, 9].astype(int) << 8
    c1 = b[:, 10].astype(int) | b[:, 11].astype(int) << 8
    bits = np.zeros(len(b), np.uint64)
    for i in range(4):
        bits |= b[:, 12 + i].astype(np.uint64) << np.uint64(8 * i)
    return _unpack(b, _color_palette(c0, c1), bits, 2, w, h), alpha


def bc3_encode(lum, alpha):
    def blocks(im):
        h, w = im.shape
        return im.reshape(h // 4, 4, w // 4, 4).transpose(0, 2, 1, 3).reshape(-1, 16).astype(int)

    def rgb565(v):
        q = (v * 31 + 127) // 255
        return (q << 11) | (((v * 63 + 127) // 255) << 5) | q

    a, l = blocks(alpha), blocks(lum)
    out = np.zeros((len(a), 16), np.uint8)
    hi, lo = a.max(1), a.min(1)
    ix = np.abs(a[:, :, None] - _alpha_palette(hi, lo)[:, None, :]).argmin(2)
    ix[hi == lo] = 0
    out[:, 0], out[:, 1] = hi, lo
    bits = np.zeros(len(a), np.uint64)
    for k in range(16):
        bits |= ix[:, k].astype(np.uint64) << np.uint64(3 * k)
    for i in range(6):
        out[:, 2 + i] = (bits >> np.uint64(8 * i)) & np.uint64(255)
    c0, c1 = rgb565(l.max(1)), rgb565(l.min(1))
    ix = np.abs(l[:, :, None] - _color_palette(c0, c1)[:, None, :]).argmin(2)
    ix[c0 == c1] = 0
    out[:, 8], out[:, 9], out[:, 10], out[:, 11] = c0 & 255, c0 >> 8, c1 & 255, c1 >> 8
    bits = np.zeros(len(a), np.uint64)
    for k in range(16):
        bits |= ix[:, k].astype(np.uint64) << np.uint64(2 * k)
    for i in range(4):
        out[:, 12 + i] = (bits >> np.uint64(8 * i)) & np.uint64(255)
    return out.tobytes()


# ---- 字形 -------------------------------------------------------------------
def scaled(lum, alpha, w, src_base, dst_base, x0=0):
    """按 SCALE 缩小，使原图 src_base 行落在新图 dst_base 行，并加粗黑色描边。"""
    out = []
    for im in (lum, alpha):
        canvas = Image.new('F', (im.shape[1] + 40, im.shape[0] + 80), 0)
        canvas.paste(Image.fromarray(im).convert('F'), (20, 40))
        box = (20 + x0, 40 + src_base - dst_base / SCALE, 20 + x0 + w / SCALE, 40 + src_base + (CELL - dst_base) / SCALE)
        out.append(np.clip(np.asarray(canvas.resize((w, CELL), Image.LANCZOS, box=box)).round(), 0, 255).astype(np.uint8))
    outline = Image.fromarray(out[0]).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(0.8))
    out[1] = np.maximum(out[1], np.asarray(outline))
    out[0] = np.minimum(out[0], out[1])
    return out[0], out[1]


def cut(pages, glyph):
    u, v, w, h = (int(round(z * SIZE)) for z in glyph[2:6])
    lum, alpha = pages[glyph[1]]
    return lum[v:v + h, u:u + w], alpha[v:v + h, u:u + w]


def shelf_pack(items):
    """[(字符, 宽)] -> ({字符: (页, x, y)}, 页数)"""
    rows, pos, per = [], {}, SIZE // CELL
    for c, w in sorted(items, key=lambda z: -z[1]):
        for r, used in enumerate(rows):
            if used + w <= SIZE:
                break
        else:
            r, used = len(rows), 0
            rows.append(0)
        pos[c] = (r // per, used, r % per * CELL)
        rows[r] = used + w
    return pos, math.ceil(len(rows) / per)


class Font:
    def __init__(self, data):
        self.data = data
        self.at = data.find(b'FTB\0')
        self.head = struct.unpack_from('<30i', data, self.at)
        self.names = [m.group().decode() for m in re.finditer(rb'Resources[ -~]+?\.dds', data)]
        self.glyphs = [struct.unpack_from('<IIffffiiii', data, self.at + 80 + 40 * k) for k in range(self.head[5])]

    @property
    def scene(self):
        """场景字幕字体返回场景号，其他字体返回 None。"""
        if not self.names or '_CHS' not in self.names[0]:
            return None
        m = re.match(r'_(\d{4})', self.names[0].split('\\')[-1])
        return m[1] if m and m[1] != '5000' else None

    def pages(self):
        tail, q, out = self.data[self.at + 16 + self.head[2] + 4 * self.head[3]:], 4, []
        for _ in range(struct.unpack_from('<I', tail, 0)[0]):
            n, = struct.unpack_from('<I', tail, q)
            out.append(struct.unpack_from('<I', tail, q + 4 + n)[0])
            q += 8 + n
        return out


class FontBuilder:
    def __init__(self, archive):
        self.archive = archive
        index = archive.index(BIG)
        self.fonts = {e.id: e for e in index if e.type == TYPE_FONT}
        self.textures = {e.id: e for e in index if e.type == TYPE_TEXTURE}
        latin = self.load(LATIN_FONT)
        pages = [self.image(t) for t in latin.pages()]
        self.latin_glyphs = {chr(g[0]): g for g in latin.glyphs}
        self.latin = {c: self._latin(pages, c) for c in LATIN}
        self.widths = {c: g[0].shape[1] for c, g in self.latin.items()}

    def load(self, i):
        return Font(self.archive.read(BIG, self.fonts[i]))

    def texture(self, t):
        return self.archive.read(BIG, self.textures[t])

    def image(self, t):
        x = self.texture(t)
        if len(x) == BC3_SIZE:
            return bc3_decode(x[HEADER:])
        a = np.frombuffer(x[HEADER:HEADER + RGBA_SIZE], np.uint8).reshape(SIZE, SIZE, 4)
        return a[..., 0].copy(), a[..., 3].copy()

    def _latin(self, pages, c):
        if c in ' ' + NBSP:
            w = 10 if c == ' ' else 15
            return np.zeros((CELL, w), np.uint8), np.zeros((CELL, w), np.uint8)
        lum, alpha = cut(pages, self.latin_glyphs[c])
        xs = np.nonzero((alpha > 12).any(0))[0]
        x0, x1 = xs.min(), xs.max() + 1
        return lum[12:12 + CELL, x0:x1], alpha[12:12 + CELL, x0:x1]

    def scene_fonts(self):
        return sorted(i for i in self.fonts if self.load(i).scene)

    def _glyph(self, pages, old, kind, src):
        if kind == 'big':
            return self.latin[src]
        if kind == 'small':
            lum, alpha = self.latin[src]
            return scaled(lum, alpha, max(4, math.ceil(lum.shape[1] * SCALE)), 39, 39)
        lum, alpha = cut(pages, old[src])
        w = lum.shape[1]
        if w >= 50:
            return scaled(lum, alpha, 38, 4, 8, (w - 38 / SCALE) / 2)
        return scaled(lum, alpha, max(4, round(w * SCALE)), 4, 8)

    def build(self, i, used, scene_used):
        """返回 (字体编号, 新字体数据, [(贴图编号, 新贴图)])。used / scene_used：全部 / 本场景文本用到的字符。"""
        font = self.load(i)
        page_ids = font.pages()
        pages = [self.image(t) for t in page_ids]
        old = {chr(g[0]): g for g in font.glyphs}
        plan = {c: ('big', c) for c in LATIN}
        for c in old:
            if ' ' < c <= '~':
                full = chr(ord(c) + 0xFEE0)
                if full not in old and c in self.latin and c not in '{}|':
                    plan[full] = ('small', c)
            elif c != ' ':
                plan[c] = ('cn', c)
        im = {c: self._glyph(pages, old, *p) for c, p in plan.items()}
        wide = lambda c: im[c][0].shape[1] >= 36 and c >= '\u2e80'

        def fit(options):
            # 字形两侧要留透明隔离边，否则会采样到相邻字形，字母旁边出现竖线
            for narrow_pad, wide_pad in options:
                pad = {c: wide_pad if wide(c) else narrow_pad for c in im}
                pos, n = shelf_pack([(c, g[0].shape[1] + pad[c]) for c, g in im.items()])
                if n <= len(pages):
                    return wide_pad, {c: (p, x + (pad[c] + 1) // 2, y) for c, (p, x, y) in pos.items()}
            return None

        r = fit([(4, 4)])
        if r is None:
            for c in [c for c in im if '\uff01' <= c <= '\uff5e' and c not in used and plan[c][0] == 'small']:
                del im[c]
            r = fit([(4, 4), (4, 2), (4, 1), (3, 1), (2, 1)])
            for c in '&=*()_%$+;/"9QXZjqzVJUY':
                if r is not None:
                    break
                if c not in scene_used and im.pop(c, None):
                    r = fit([(2, 1)])
        if r is None:
            raise ValueError('字体 %d 的图集放不下双语字形' % i)
        wide_pad, pos = r
        for c in im:
            lum, alpha = (z.copy() for z in im[c])
            for z in (lum, alpha):
                z[0] = z[-1] = 0
                if wide_pad < 4 and wide(c):
                    z[:, 0] = z[:, -1] = 0
            im[c] = lum, alpha
        sheets = [(np.zeros((SIZE, SIZE), np.uint8), np.zeros((SIZE, SIZE), np.uint8)) for _ in pages]
        glyphs = b''
        for c in sorted(im):
            p, x, y = pos[c]
            w = im[c][0].shape[1]
            for sheet, z in zip(sheets[p], im[c]):
                sheet[y:y + CELL, x:x + w] = z
            glyphs += struct.pack('<IIffffIIII', ord(c), p, x / SIZE, y / SIZE, w / SIZE, CELL / SIZE, 0, 0, 0, 0)
        return i, self._font_blob(font, im, glyphs, len(pages)), [
            (t, self._texture_blob(self.texture(t), *s)) for s, t in zip(sheets, page_ids)]

    @staticmethod
    def _font_blob(font, im, glyphs, npages):
        d, b, head = font.data, font.at, font.head
        q = b + 16
        body = d[q:q + head[2]]
        table = head[18]
        if head[16] != npages:
            raise ValueError('字体页数不符')
        delta = 40 * (len(im) - head[5])
        pointers = struct.unpack_from('<%dQ' % npages, body, table)
        h = bytearray(body[:64])
        struct.pack_into('<II', h, 0, ord(min(im)), len(im))
        struct.pack_into('<I', h, 12, sum(ord(c) >= 256 for c in im))
        struct.pack_into('<I', h, 56, table + delta)
        new = bytes(h) + glyphs + struct.pack('<%dQ' % npages, *[p + delta for p in pointers]) + body[table + 8 * npages:]
        reloc = struct.pack('<%dI' % head[3], 0x28, 0x38, *[table + delta + 8 * k for k in range(npages)])
        m = d.find(b'MMSTFONT')
        prefix = bytearray(d[:q])
        size, _, full = struct.unpack_from('<3I', d, m + 12)
        struct.pack_into('<I', prefix, m + 12, size + delta)
        struct.pack_into('<I', prefix, m + 20, full + delta)
        struct.pack_into('<I', prefix, b + 8, head[2] + delta)
        out = bytes(prefix) + new + reloc + d[q + head[2] + 4 * head[3]:]
        if len(out) != len(d) + delta:
            raise ValueError('字体长度不一致')
        return out

    @staticmethod
    def _texture_blob(x, lum, alpha):
        r, s = x[:HEADER], SIZE
        lum, alpha = lum.astype(float), alpha.astype(float)
        while s >= 4:
            r += bc3_encode(lum.round().astype(np.uint8), alpha.round().astype(np.uint8))
            s //= 2
            lum, alpha = (z.reshape(s, 2, s, 2).mean((1, 3)) for z in (lum, alpha))
        return r + x[len(r):]
