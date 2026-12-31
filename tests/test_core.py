"""只使用合成数据，不需要游戏文件。"""
import json
import os
import random
import re
import struct
import tempfile
import unittest
import zipfile
import zlib

import numpy as np

from bts_bilingual import archive, font, patch, text

WIDTHS = {c: 24 for c in font.LATIN}


def table(langs):
    """langs: {语言: [(键, 文本)]}"""
    b = b'LOCALIZ_' + struct.pack('<IBI', 5, 0, len(langs))
    for lang, items in langs.items():
        b += struct.pack('<BI', 1, 3) + lang.encode() + struct.pack('<I', len(items))
        for k, t in items:
            t = t.encode('utf-16le')
            b += struct.pack('<I', len(k)) + k.encode() + struct.pack('<I', len(t)) + t + struct.pack('<I', 1)
        b += struct.pack('<I', 0)
    return b


def container(data):
    chunks = [data[i:i + archive.CHUNK] for i in range(0, len(data), archive.CHUNK)]
    base = (16 + 8 * len(chunks) + 15) & ~15
    rows, body = [], b''
    for u in chunks:
        z = zlib.compress(u, 6)
        body += b'\0' * (-len(body) % 16)
        if (base + len(body)) // archive.WINDOW != (base + len(body) + len(z) - 1) // archive.WINDOW:
            body += b'\0' * (-(base + len(body)) % archive.WINDOW)
        rows.append(struct.pack('<HHI', len(z), len(u) & 0xffff, len(body) | 1))
        body += z
    head = b'segs' + struct.pack('<HHII', 1, len(chunks), len(data), len(body)) + b''.join(rows)
    return head.ljust(base, b'\0') + body


class TextTest(unittest.TestCase):
    def setUp(self):
        self.m = text.Merger(WIDTHS)

    def test_two_lines(self):
        self.assertEqual(self.m.merge('IW_0001_A', '{S}{*1}Hello there.{*2}Bye.', '{S}{*1}你好。{*2}再见。'),
                         '{S}{*1}Hello\xa0there.\r\n你好。{*2}Bye.\r\n再见。')

    def test_ascii_in_chinese_uses_full_width(self):
        self.assertEqual(self.m.merge('k', 'Go to A1', '去A1'), 'Go\xa0to\xa0A1\r\n去Ａ１')

    def test_mismatched_tags_keep_chinese(self):
        self.assertEqual(self.m.merge('k', '{S}{*1}One', '{S}{*1}一{*2}二'), '{S}{*1}一{*2}二')

    def test_page_break_removed(self):
        self.assertNotIn('{B}', self.m.merge('k', 'One{B}two', '一{B}二'))

    def test_wrapping_respects_width_and_keeps_words(self):
        words = ['word%d' % i for i in range(60)]
        lines = self.m.wrap_en(' '.join(words))
        self.assertGreater(len(lines), 1)
        self.assertEqual(' '.join(lines).split(' '), words)
        self.assertLessEqual(max(map(self.m.measure, lines)), text.LINE_WIDTH)
        cn = '这是一段用来测试换行的文字，' * 12
        self.assertEqual(''.join(text.wrap_cn(cn)), cn)
        self.assertLessEqual(max(map(len, text.wrap_cn(cn))), text.LINE_WIDTH // text.CN_WIDTH)

    def test_fix_ignored_when_source_differs(self):
        key = next(iter(text.FIXES))
        self.assertEqual(self.m.merge(key, 'Hi', '嗨'), 'Hi\r\n嗨')


class ContainerTest(unittest.TestCase):
    def build(self):
        rnd = random.Random(1)
        langs = {'ENG': [('IW_0001_%d' % i, 'English line %d' % i) for i in range(20)],
                 'CHS': [('IW_0001_%d' % i, '中文字幕%d' % i) for i in range(20)]}
        for d in text.DONORS:
            langs[d] = [('IW_0001_%d' % i, ''.join(rnd.choice('abcdefgh ') for _ in range(40))) for i in range(20)]
        # 前后都放压缩率很低的数据，并跨过一个 1MB 窗口
        return rnd.randbytes(3000) + b'x' * 60000 + table(langs) + bytes(rnd.choice(b'abcd') for _ in range(5 << 20))

    def test_convert_keeps_size_and_layout(self):
        x = self.build()
        raw = container(x)
        self.assertTrue(archive.layout_ok(raw, raw))

        class Fake:
            read = staticmethod(lambda name, entry: raw)
        changes, texts = text.convert(Fake, text.Merger(WIDTHS), 'n', archive.Entry(29, 0, 1, 0, len(raw), 0, 0))
        z = bytearray(raw)
        for o, a, b in changes:
            self.assertEqual(z[o:o + len(a)], a)
            z[o:o + len(b)] = b
        z = bytes(z)
        self.assertEqual(len(z), len(raw))
        self.assertTrue(archive.layout_ok(raw, z))
        y = archive.unsegs(z)
        self.assertEqual(len(y), len(x))
        (_, _, langs), = text.find_tables(y)
        self.assertEqual(langs['CHS'][3][1], 'English\xa0line\xa03\r\n中文字幕３')
        self.assertEqual(langs['ENG'][3][1], 'English line 3')
        self.assertEqual(texts['IW_0001_3'], langs['CHS'][3][1])

    def test_exact_packing(self):
        rnd = random.Random(3)
        u = bytes(rnd.choice(b'abcdef ') for _ in range(6000))
        o = zlib.compressobj(9)
        n = len(o.compress(u) + o.flush(zlib.Z_SYNC_FLUSH) + o.flush()) + 45
        c = archive.pack_block(u, n, True)
        self.assertEqual((len(c), zlib.decompress(c)), (n, u))


class FontTest(unittest.TestCase):
    def test_bc3_round_trip(self):
        ramp = np.tile((np.arange(64) * 4).astype(np.uint8), (64, 1))
        lum, alpha = font.bc3_decode(font.bc3_encode(ramp, 255 - ramp), 64, 64)
        self.assertLess(np.abs(lum.astype(int) - ramp).max(), 12)
        self.assertLess(np.abs(alpha.astype(int) - (255 - ramp)).max(), 4)

    def test_shelf_pack_never_overlaps(self):
        rnd = random.Random(2)
        items = [(chr(0x4e00 + i), rnd.randint(8, 42)) for i in range(400)]
        pos, pages = font.shelf_pack(items)
        seen = {}
        for c, w in items:
            p, x, y = pos[c]
            self.assertTrue(p < pages and x + w <= font.SIZE and y + font.CELL <= font.SIZE)
            seen.setdefault((p, y), []).append((x, x + w))
        for spans in seen.values():
            spans.sort()
            self.assertTrue(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])))


class PatchTest(unittest.TestCase):
    def test_install_uninstall(self):
        with tempfile.TemporaryDirectory() as d:
            files = {'BigFile_PC.dat': os.urandom(9000), 'BigFile_PC.idx': os.urandom(500)}
            for f, b in files.items():
                with open(os.path.join(d, f), 'wb') as h:
                    h.write(b)

            def current():
                a = archive.Archive(d)
                return {f: a.read_file(f) for f in files}
            old = files['BigFile_PC.dat'][100:300] + files['BigFile_PC.idx'][8:16]
            new = bytes(b ^ 255 for b in old)
            os.makedirs(os.path.dirname(patch.patch_path(d)))
            with zipfile.ZipFile(patch.patch_path(d), 'w') as z:
                z.writestr('manifest.json', json.dumps({'append': {'file': 'BigFile_PC.dat', 'size': 9000},
                                                        'ranges': [['BigFile_PC.dat', 100, 200], ['BigFile_PC.idx', 8, 8]]}))
                z.writestr('old.bin', old)
                z.writestr('new.bin', new)
                z.writestr('append.bin', b'extra')
            p = patch.Patch(d)
            self.assertEqual(p.state(), (2, 0, 0))
            p.install()
            self.assertEqual(p.state(), (0, 2, 0))
            # 叠加备份后，即使已安装也能读到原版内容
            a = archive.Archive(d, patch.patch_path(d))
            self.assertEqual({f: a.read_file(f) for f in files}, files)
            with open(os.path.join(d, 'BigFile_PC.idx'), 'r+b') as f:
                f.seek(8)
                f.write(b'12345678')
            self.assertEqual(p.state(), (0, 1, 1))
            p.install()
            p.uninstall()
            self.assertEqual(current(), files)


class RepositoryTest(unittest.TestCase):
    def test_no_game_data(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for path, dirs, names in os.walk(root):
            dirs[:] = [x for x in dirs if x not in ('.git', 'build', 'dist', '__pycache__')]
            for n in names:
                self.assertIsNone(re.search(r'\.(bin|dat|idx|idm|zip|dds|pkl|png|jpg)$', n), n)


if __name__ == '__main__':
    unittest.main()
