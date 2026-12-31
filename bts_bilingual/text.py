"""把简体中文槽里的字幕改写为“英文在上、中文在下”，并保持文本表总长度不变。"""
import re
import struct
import zlib

from .archive import TYPE_CONTAINER, diff, resegs, unsegs

LINE_WIDTH = 1800      # 单行上限（字体单位）
CN_WIDTH = 41          # 一个小号汉字的宽度
NBSP = '\xa0'          # 普通空格的宽度被引擎固定得很窄，英文词距改用这个字形
# 双语文本变长的部分，从这些语言的文本里腾出空间
DONORS = ['CRO', 'HUN', 'CZE', 'GRE', 'TUR', 'FIN', 'NOR', 'DAN', 'SWE', 'MEX', 'BRA', 'CHI', 'KOR', 'POL', 'DUT', 'POR']
SKIP_KEYS = 'IW_5000'
SKIP_ENTRIES = {('BigFile_PC', 32667)}
TAG = re.compile(r'(\{\s*\*?\s*(?:TC:[^}]*|[\d\-]+)\s*\})')
NORMALIZE = str.maketrans({'’': "'", '‘': "'", '–': '-', '…': '...', 'â': 'a', 'é': 'e', 'è': 'e', 'ê': 'e',
                           'ï': 'i', 'ö': 'o', 'ç': 'c', NBSP: ' '})
# 少数几条字幕的中英文分段标记不一致，需要人工对齐。
# 这里只记录“原文 CRC + 复制哪几段原文 / 插入什么标记”，不含台词。
FIXES = {
    'IW_1602_TABLE_DIAL_RCL_C00102': ((4206668956, [(0, 66), (67, 106)]), (289616011, [(0, 5), 'TC:40900|41400', (2, 37)])),
    'IW_0902_LEVEL2_ENDCYC_JHO16_C00007': ((2057510250, [(0, 11), '*', (11, 65)]), None),
    'IW_0801_JUSTIN_FLIRT_JUST_C00138': ((2600153436, [(0, 60), '{*TC:10700|11560}so…']), None),
    'IW_1705_ESCAPE_GUN_JHO20_C00004': (None, (2052469614, [(0, 62), '}', (62, 66)])),
    'IW_1602_ARRIVAL_DOOR_RCL_C00027': (None, (3468550569, [(0, 10), '{', (10, 22)])),
    'IW_0705_DAWKINS_CHANNELING_NDA55_C00004': (
        (435002905, [(0, 5), 'TC:14660|15510', (6, 11), (97, 102), (5, 102), '6', (116, 292)]), None),
    'IW_2602_INFRAWORLD_STAY_JHO25_C00004': (None, (2745743789, [(0, 75), (79, 94)])),
    'IW_2506_END_INFRAWORLD_RCL_C00007': (None, (3820154387, [(0, 104), (96, 102), (133, 208)])),
}


def parse_table(d, p):
    """解析 LOCALIZ_ 文本表。每条为 (键, 文本, 类型, 长度字段的位置)。"""
    u = lambda q: struct.unpack_from('<I', d, q)[0]
    if u(p + 8) != 5:
        raise ValueError('未知的文本表版本')
    start = q = p + 12
    count = u(q + 1)
    q += 5
    if count >= 40:
        raise ValueError('文本表语言数异常')
    langs = {}
    for _ in range(count):
        if d[q] != 1 or u(q + 1) != 3:
            raise ValueError('文本表语言头异常')
        lang = d[q + 5:q + 8].decode('ascii')
        n = u(q + 8)
        q += 12
        items = []
        for _ in range(n):
            k = u(q)
            key = d[q + 4:q + 4 + k].decode('latin1')
            q += 4 + k
            t = u(q)
            if k >= 200 or t >= 20000:
                raise ValueError('文本表条目异常')
            items.append((key, d[q + 4:q + 4 + t].decode('utf-16le'), u(q + 4 + t), q))
            q += 8 + t
        n = u(q)
        q += 4
        for _ in range(n):
            q += 4 + u(q)
            q += 10 if d[q] else 1
        langs[lang] = items
    return start, q, langs


def _apply(text, fix):
    if not fix:
        return text
    crc, ops = fix
    if zlib.crc32(text.encode('utf-8')) != crc:
        return text
    return ''.join(o if isinstance(o, str) else text[o[0]:o[1]] for o in ops)


class Merger:
    def __init__(self, widths):
        self.widths = widths

    def measure(self, s):
        return sum(19 if c == ' ' else self.widths.get(c, 34) + 3 for c in s)

    def wrap_en(self, s):
        words = s.split(' ')

        def greedy(limit):
            out, cur = [], ''
            for w in words:
                t = cur + ' ' + w if cur else w
                if cur and self.measure(t) > limit:
                    out.append(cur)
                    cur = w
                else:
                    cur = t
            return out + [cur]

        n = len(greedy(LINE_WIDTH))
        if n == 1:
            return [s]
        lo, hi = 100, LINE_WIDTH   # 行数不变的前提下让各行尽量等长
        while hi - lo > 8:
            mid = (lo + hi) // 2
            if len(greedy(mid)) <= n:
                hi = mid
            else:
                lo = mid
        return greedy(hi)

    def segment(self, en, cn):
        en = re.sub(r'\{B\}|[\r\n]+', ' ', en).translate(NORMALIZE)
        en = re.sub(r' {2,}', ' ', en).strip()
        cn = clean_cn(cn)
        lines = [x.replace(' ', NBSP) for x in self.wrap_en(en)] if en else []
        return '\r\n'.join(lines + (wrap_cn(cn) if cn else []))

    def merge(self, key, en, cn):
        """返回双语文本；无法与英文配对时返回只重排过的中文。"""
        if key in FIXES:
            en, cn = _apply(en, FIXES[key][0]), _apply(cn, FIXES[key][1])
        if en.strip():
            head = '{S}' if re.match(r'\{[Ss]\}', cn) or re.match(r'\{[Ss]\}', en) else ''
            (e0, es), (c0, cs) = split_tags(en), split_tags(cn)
            if [t for t, _ in es] == [t for t, _ in cs]:
                return head + self.segment(e0, c0) + ''.join(t + self.segment(a, b) for (t, a), (_, b) in zip(es, cs))
        return ''.join(q if TAG.fullmatch(q) or q == '{S}' else '\r\n'.join(wrap_cn(clean_cn(q)))
                       for q in re.split(r'(\{[^}]*\})', cn.replace('{B}', ' ')))


def clean_cn(s):
    s = re.sub(r'[ ]*(\{B\}|[\r\n]+)[ ]*', ' ', s).strip()
    # 半角 ASCII 码位留给大号英文字形，中文行里的字母数字改用全角码位
    return ''.join(chr(ord(c) + 0xFEE0) if '!' <= c <= '~' else c for c in s)


def wrap_cn(s):
    limit = LINE_WIDTH // CN_WIDTH
    if len(s) <= limit:
        return [s]
    n = -(-len(s) // limit)
    target = -(-len(s) // n)
    out = []
    while len(s) > limit or (len(s) > target and len(out) < n - 1):
        k = target
        for j in range(min(limit, len(s) - 1), max(1, target - 8), -1):
            if s[j - 1] in '，。！？、…； ' and s[j] not in '，。！？、…；」”':
                k = j
                break
        else:
            while k < min(limit, len(s) - 1) and s[k] in '，。！？、…；」”':
                k += 1
        out.append(s[:k].strip())
        s = s[k:].strip()
    return [x for x in out + [s] if x]


def split_tags(t):
    p = TAG.split(re.sub(r'^\{[Ss]\}', '', t))
    return p[0], [(re.sub(r'\s', '', p[i]), p[i + 1]) for i in range(1, len(p), 2)]


def rebuild_table(x, table, merger, blank):
    """返回 (等长的新文本表或 None, {键: 新文本})。blank：额外清空前几种让位语言，换取更好的压缩率。"""
    start, end, langs = table
    english = {k: t for k, t, _, _ in langs['ENG']}
    size = lambda a: struct.unpack_from('<I', x, a)[0]
    edits, new, need = {}, {}, 0
    for key, text, kind, a in langs['CHS']:
        if kind != 1 or key.startswith(SKIP_KEYS) or not text.strip():
            continue
        new[key] = merger.merge(key, english.get(key, ''), text)
        edits[a] = new[key].encode('utf-16le')
        need += len(edits[a]) - size(a)
    if not edits:
        return None, new
    for i, lang in enumerate(DONORS):
        for _, _, _, a in langs.get(lang, ()):
            n = size(a)
            if need > 0:
                cut = min(n, need)
                need -= cut
                edits[a] = b' \0' * ((n - cut) // 2)
            elif i < blank:
                edits[a] = b' \0' * (n // 2)
    if need > 0:
        raise ValueError('文本表空间不足')
    if need < 0:
        a = langs[DONORS[0]][0][3]
        edits[a] = b' \0' * ((size(a) - need) // 2)
    out, q = [], start
    for a, b in sorted(edits.items()):
        out += [x[q:a], struct.pack('<I', len(b)), b]
        q = a + 4 + size(a)
    out.append(x[q:end])
    r = b''.join(out)
    if len(r) != end - start:
        raise ValueError('文本表长度不一致')
    return r, new


def find_tables(x):
    out, p = [], x.find(b'LOCALIZ_')
    while p >= 0:
        t = parse_table(x, p)
        if {'ENG', 'CHS'} <= t[2].keys():
            out.append(t)
        p = x.find(b'LOCALIZ_', p + 8)
    return out


def text_jobs(archive):
    jobs = [(n, e) for n in archive.names() for e in archive.index(n)
            if e.type == TYPE_CONTAINER and (n, e.id) not in SKIP_ENTRIES]
    return sorted(jobs, key=lambda j: -j[1].size)


def convert(archive, merger, name, entry):
    """返回 ([(偏移, 旧, 新)], {键: 新文本})"""
    raw = archive.read(name, entry)
    x = unsegs(raw)
    tables = find_tables(x)
    texts = {}
    if not tables:
        return [], texts
    for blank in range(len(DONORS) + 1):
        y = bytearray(x)
        changed = False
        for t in tables:
            r, new = rebuild_table(x, t, merger, blank)
            texts.update(new)
            if r:
                y[t[0]:t[1]] = r
                changed = True
        if not changed:
            return [], texts
        z = resegs(raw, x, bytes(y))
        if z is not None:
            return diff(raw, z), texts
    raise ValueError('%s #%d 的双语文本放不回原容器' % (name, entry.id))
