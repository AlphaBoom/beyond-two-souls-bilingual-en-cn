"""生成 patch.zip（只留在用户本机），以及安装、还原和状态检查。"""
import json
import os
import struct
import subprocess
import zipfile
from multiprocessing import Pool

from .archive import TYPE_FONT, Archive, diff
from .font import BIG, FontBuilder
from .text import NBSP, Merger, convert, text_jobs

DATA_DIR = '双语字幕MOD'
EXE = 'BeyondTwoSouls_Steam.exe'
DAT = BIG + '.dat'


class Error(Exception):
    pass


def patch_path(game):
    return os.path.join(game, DATA_DIR, 'patch.zip')


def is_game(path):
    return all(os.path.isfile(os.path.join(path, f)) for f in (EXE, BIG + '.idx', DAT))


def running():
    try:
        return b'BeyondTwoSouls' in subprocess.run(['tasklist'], capture_output=True).stdout
    except OSError:
        return False


# ---- 生成 -------------------------------------------------------------------
_state = {}


def _init(game, overlay):
    _state['args'] = game, overlay


def _archive():
    if 'archive' not in _state:
        _state['archive'] = Archive(*_state['args'])
    return _state['archive']


def _text_job(args):
    name, entry, widths = args
    changes, texts = convert(_archive(), Merger(widths), name, entry)
    return name, entry, changes, texts


def _font_job(args):
    if 'fonts' not in _state:
        _state['fonts'] = FontBuilder(_archive())
    return _state['fonts'].build(*args)


def generate(game, out, overlay=None, jobs=None, progress=lambda stage, done, total: None):
    archive = Archive(game, overlay)
    fonts = FontBuilder(archive)
    scenes = {i: fonts.load(i).scene for i in fonts.scene_fonts()}
    if not scenes:
        raise Error('没有找到简体中文字幕字体，游戏版本可能不受支持。')
    if any(chr(g[0]) == NBSP for i in scenes for g in fonts.load(i).glyphs):
        raise Error('游戏文件已被双语补丁修改过，但找不到对应的备份。\n请先在 Steam 里“验证游戏文件的完整性”，再重新安装。')
    jobs = jobs or max(1, min(8, (os.cpu_count() or 2) // 2))
    ranges = []
    texts = {}
    with Pool(jobs, _init, (game, overlay)) as pool:
        todo = text_jobs(archive)
        for n, (name, entry, changes, new) in enumerate(pool.imap_unordered(_text_job, [(a, e, fonts.widths) for a, e in todo]), 1):
            texts.update(new)
            file = archive.data_file(name, entry)
            ranges += [(file, entry.offset + o, a, b) for o, a, b in changes]
            progress('文本', n, len(todo))
        used = set().union(*map(set, texts.values()))
        scene_used = {}
        for key, text in texts.items():
            scene_used.setdefault(key[3:7], set()).update(text)
        built = []
        args = [(i, used, scene_used.get(s, set())) for i, s in scenes.items()]
        for n, r in enumerate(pool.imap(_font_job, args), 1):
            built.append(r)
            progress('字体', n, len(args))
    base, extra = archive.file_size(DAT), b''
    index = archive.index(BIG)
    row = {(e.type, e.id): k for k, e in enumerate(index)}
    idx, idm = archive.read_file(BIG + '.idx'), archive.read_file(BIG + '.idm')
    for i, blob, textures in built:
        for t, new in textures:
            ranges += [(DAT, fonts.textures[t].offset + o, a, b) for o, a, b in diff(fonts.texture(t), new)]
        # 新字体比原来大，追加到数据文件末尾，并修改两份索引里的位置
        extra += b'\0' * (-(base + len(extra)) % 2048)
        at, k = base + len(extra), row[TYPE_FONT, i]
        o = 104 + 28 * k + 12
        ranges.append((BIG + '.idx', o, idx[o:o + 8], struct.pack('>II', at, len(blob))))
        key = struct.pack('<III', i, index[k].offset, index[k].size)
        o = idm.find(key) + 4
        if o < 4 or idm.find(key, o) >= 0:
            raise Error('BigFile_PC.idm 的结构与预期不符。')
        ranges.append((BIG + '.idm', o, idm[o:o + 8], struct.pack('<II', at, len(blob))))
        extra += blob
    ranges.sort(key=lambda r: r[:2])
    manifest = {'append': {'file': DAT, 'size': base}, 'ranges': [(f, o, len(a)) for f, o, a, _ in ranges]}
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + '.tmp'
    try:
        with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            z.writestr('manifest.json', json.dumps(manifest))
            z.writestr('old.bin', b''.join(r[2] for r in ranges))
            z.writestr('new.bin', b''.join(r[3] for r in ranges))
            z.writestr('append.bin', extra)
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return len(texts), len(built)


# ---- 安装 / 还原 ------------------------------------------------------------
class Patch:
    def __init__(self, game):
        self.game = game
        with zipfile.ZipFile(patch_path(game)) as z:
            m = json.loads(z.read('manifest.json'))
            self.old, self.new, self.extra = z.read('old.bin'), z.read('new.bin'), z.read('append.bin')
        self.ranges = m['ranges']
        self.file, self.base = m['append']['file'], m['append']['size']

    def _each(self, mode):
        files, p = {}, 0
        try:
            for name, off, n in self.ranges:
                f = files.get(name)
                if f is None:
                    f = files[name] = open(os.path.join(self.game, name), mode)
                f.seek(off)
                yield f, p, n
                p += n
        finally:
            for f in files.values():
                f.close()

    def state(self):
        """返回 (原版处数, 双语处数, 未知处数)"""
        old = new = other = 0
        for f, p, n in self._each('rb'):
            cur = f.read(n)
            if cur == self.old[p:p + n]:
                old += 1
            elif cur == self.new[p:p + n]:
                new += 1
            else:
                other += 1
        path = os.path.join(self.game, self.file)
        size = os.path.getsize(path)
        if size < self.base or (new and size != self.base + len(self.extra)):
            other += 1
        elif new:
            with open(path, 'rb') as f:
                f.seek(self.base)
                other += f.read() != self.extra
        return old, new, other

    def install(self):
        with open(os.path.join(self.game, self.file), 'r+b') as f:
            f.seek(self.base)
            f.write(self.extra)
            f.truncate()
        for f, p, n in self._each('r+b'):
            f.write(self.new[p:p + n])

    def uninstall(self):
        for f, p, n in self._each('r+b'):
            f.write(self.old[p:p + n])
        with open(os.path.join(self.game, self.file), 'r+b') as f:
            f.truncate(self.base)
