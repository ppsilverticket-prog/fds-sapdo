# -*- coding: utf-8 -*-
"""FDS 5 / FDS 6 결과(.smv, .sf) 읽기. 결과 폴더에는 아무것도 쓰지 않습니다."""
import os
import re
import struct
import threading
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np

EPS = 1e-4
IN_PLANE = {0: (1, 2), 1: (0, 2), 2: (0, 1)}      # 단면에 수직인 축 -> 그림의 가로축, 세로축
COMPONENTS = ("U-VELOCITY", "V-VELOCITY", "W-VELOCITY")


class FdsError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 오류."""


# 끝이 잘려 나간 UTF-8 글자: 뒤따를 바이트가 모자란 채 빈칸이나 줄 끝을 만난 것
CUT_UTF8 = re.compile(rb"(?:[\xc2-\xdf]|[\xe0-\xef][\x80-\xbf]?|[\xf0-\xf4][\x80-\xbf]{0,2})(?=[\x00-\x7f]|$)")


def decode_lines(raw):
    """UTF-8과 CP949 한글을 줄마다 가려 읽습니다.

    FDS는 이름을 정해진 바이트 수에서 자르므로 한글이 글자 중간에서 끊길 수 있습니다.
    그런 줄은 끊긴 글자만 버리고, 그 때문에 다른 줄까지 잘못 읽지 않게 합니다.
    """
    lines = raw.removeprefix(b"\xef\xbb\xbf").splitlines()
    out, unsure, votes = [], [], 0
    for n, line in enumerate(lines):
        if line.isascii():
            out.append(line.decode("ascii"))
            continue
        try:
            text = CUT_UTF8.sub(b"", line).decode("utf-8")
        except UnicodeDecodeError:                # 올바른 UTF-8이 아니면 CP949
            text = line.decode("cp949", "ignore")
            votes -= 1
        else:
            if any(ch >= "\u0800" for ch in text):  # UTF-8 한글은 모두 U+0800 이상
                votes += 1
            else:                                 # '창'(CP949)처럼 양쪽으로 읽히는 줄은 나중에 정합니다
                unsure.append(n)
        out.append(text)
    if votes <= 0:
        for n in unsure:
            out[n] = lines[n].decode("cp949", "ignore")
    return out


class FrameCache:
    """읽은 값을 메모리에 남겨, 색이나 글자만 바꿀 때 디스크를 다시 읽지 않게 합니다."""

    def __init__(self, limit=300_000_000):
        self.limit, self.size, self.items, self.lock = limit, 0, OrderedDict(), threading.Lock()

    def get(self, key):
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
                return self.items[key]
        return None

    def put(self, key, value):
        with self.lock:
            if key in self.items:
                return
            self.items[key] = value
            self.size += value.nbytes
            while self.size > self.limit and len(self.items) > 1:
                self.size -= self.items.popitem(last=False)[1].nbytes


CACHE = FrameCache()


@dataclass
class Slice:
    """.sf 파일 하나 (격자 하나, 물리량 하나)."""
    path: str
    mesh: int                 # 0부터
    quantity: str
    unit: str
    bounds: tuple             # i1, i2, j1, j2, k1, k2
    centered: bool            # FDS 6 CELL_CENTERED=.TRUE.
    axis: int = 0             # 단면에 수직인 축
    pos: float = 0.0
    half: float = 0.0         # 단면에 수직인 방향 격자 크기의 절반

    OFFSET = 3 * 38 + 32      # 이름 3줄 + 격자 범위

    @property
    def shape(self):
        return tuple(self.bounds[2 * n + 1] - self.bounds[2 * n] + 1 for n in range(3))

    @property
    def frame_bytes(self):
        return 20 + 4 * int(np.prod(self.shape))

    def frame_count(self):
        """끝까지 다 쓰인 시각의 수. 계산이 도중에 멈춰 잘린 마지막 시각은 세지 않습니다."""
        return max(0, (os.path.getsize(self.path) - self.OFFSET) // self.frame_bytes)

    def _time(self, f, i):
        f.seek(self.OFFSET + i * self.frame_bytes + 4)
        return struct.unpack("<f", f.read(4))[0]

    def last_time(self):
        n = self.frame_count()
        if n == 0:
            raise FdsError(f"저장된 시각이 없습니다: {os.path.basename(self.path)}")
        with open(self.path, "rb") as f:
            return self._time(f, n - 1)

    def read(self, target, average, last, magnitude=False):
        """target 시각(average > 0이면 앞뒤 평균)의 값과 실제로 쓴 시각을 돌려줍니다."""
        n = self.frame_count()
        with open(self.path, "rb") as f:
            def time_at(i):
                return self._time(f, i)

            # 시각은 늘 커지므로 이분 탐색으로 찾습니다 (네트워크 드라이브에서도 빠름)
            i0 = i1 = None
            if average > 0:
                i0 = bisect_left(range(n), target - average - EPS, key=time_at)
                i1 = bisect_right(range(n), min(target + average, last) + EPS, key=time_at) - 1
            if i0 is None or i1 < i0:
                i = min(bisect_left(range(n), target, key=time_at), n - 1)
                if i > 0 and target - time_at(i - 1) <= time_at(i) - target:
                    i -= 1
                i0 = i1 = i
            times = (time_at(i0), time_at(i1), i1 - i0 + 1)
            key = (self.path, os.path.getmtime(self.path), i0, i1, magnitude)
            values = CACHE.get(key)
            if values is None:
                total = np.zeros(int(np.prod(self.shape)))
                for i in range(i0, i1 + 1):
                    f.seek(self.OFFSET + i * self.frame_bytes + 16)
                    q = np.frombuffer(f.read(4 * total.size), "<f4")
                    total += np.abs(q) if magnitude else q
                values = (total / (i1 - i0 + 1)).astype("f4").reshape(self.shape, order="F").squeeze(axis=self.axis)
                CACHE.put(key, values)
        return values, times


@dataclass
class Field:
    """격자 하나의 단면 값. 셀 경계 좌표와 셀 값, 기준선을 그릴 점 좌표와 점 값을 가집니다."""
    a: np.ndarray
    b: np.ndarray
    cells: np.ndarray
    pa: np.ndarray
    pb: np.ndarray
    points: np.ndarray


@dataclass
class Plane:
    """한 물리량의 단면 하나. 여러 격자의 슬라이스를 묶은 것입니다."""
    quantity: str
    axis: int
    pos: float
    slices: list

    def last_time(self):
        return min(s.last_time() for s in self.slices)


class Case:
    """.smv 하나에서 격자, 벽(OBST), VENT, 측정점, 슬라이스 목록을 읽습니다."""

    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.folder = os.path.dirname(self.path)
        self.chid = os.path.splitext(os.path.basename(self.path))[0]
        self.name = os.path.basename(self.folder) or self.chid
        self.version = ""
        self.notes = []
        self.surfaces, self.meshes, self.devices, self.slices, self.toggles = [], [], [], [], []
        self._obst, self._vent = [], []           # (격자, 번호, 격자 색인 6개, SURF 색인)
        self._parse(self._read_lines())
        self._finish()

    # ---------------------------------------------------------------- .smv 읽기
    def _read_lines(self):
        with open(self.path, "rb") as f:
            return decode_lines(f.read())

    def _parse(self, t):
        pending, size, i, n = [], (0, 0, 0), 0, len(t)
        try:
            while i < n:
                s = t[i]
                key = s.split(None, 1)[0] if s[:1].isalpha() else ""
                if key in ("VERSION", "FDSVERSION"):
                    word = t[i + 1].split()
                    self.version = word[-1] if key == "VERSION" else word[0].replace("FDS-", "").replace("FDS", "")
                elif key == "SURFACE":
                    self.surfaces.append(t[i + 1].strip())
                elif key == "GRID":
                    size = tuple(int(v) for v in t[i + 1].split()[:3])
                    self.meshes.append([None, None, None])
                elif key in ("TRNX", "TRNY", "TRNZ"):
                    axis = "XYZ".index(key[-1])
                    first = i + 2 + int(t[i + 1].split()[0])
                    rows = t[first:first + size[axis] + 1]
                    self.meshes[-1][axis] = np.array([float(r.split()[1]) for r in rows])
                    i = first + size[axis]
                elif key in ("OBST", "VENT"):
                    i = self._parse_boxes(t, i, key)
                elif key == "DEVICE":
                    xyz = tuple(float(v) for v in t[i + 2].split()[:3])
                    self.devices.append((t[i + 1].split("%")[0].strip(), xyz))
                elif key in ("SLCF", "SLCC"):
                    pending.append((s, t[i + 1].strip(), t[i + 2].strip(), t[i + 4].strip(), key == "SLCC"))
                    i += 4
                elif key in ("HIDE_OBST", "SHOW_OBST"):
                    number, when = t[i + 1].split()[:2]
                    self.toggles.append((float(when), int(s.split()[1]) - 1, int(number), key == "SHOW_OBST"))
                i += 1
        except (IndexError, ValueError) as e:
            raise FdsError(f".smv 파일 {i + 1}번째 줄 근처를 읽지 못했습니다: {self.path}\n({e})") from e
        if not self.meshes:
            raise FdsError(f"격자(GRID) 정보가 없는 .smv 파일입니다: {self.path}")
        self._open_slices(pending)

    def _parse_boxes(self, t, i, key):
        count = int(t[i + 1].split()[0])
        mesh, store = len(self.meshes) - 1, self._obst if key == "OBST" else self._vent
        for k in range(count):
            # 첫 묶음은 입력 좌표, 둘째 묶음은 실제 계산에 쓰인 격자 색인
            q = t[i + 2 + k].split("!")[0].split()
            ijk = [int(v) for v in t[i + 2 + count + k].split("!")[0].split()[:6]]
            surfs = [int(v) for v in (q[7:13] if key == "OBST" else q[7:8])]
            store.append((mesh, k + 1, ijk, surfs))
        return i + 1 + 2 * count

    def _open_slices(self, pending):
        def header(item):
            line, name, quantity, unit, centered = item
            path = os.path.join(self.folder, name)
            if not os.path.exists(path):          # 한글 CHID는 Windows가 파일 이름을 다른 글자로 저장하기도 합니다
                tail = re.search(r"_\d+_\d+\.sf$", name, re.I)
                path = os.path.join(self.folder, self.chid + tail.group()) if tail else path
            try:
                with open(path, "rb") as f:
                    f.seek(3 * 38 + 4)
                    bounds = struct.unpack("<6i", f.read(24))
            except (OSError, struct.error):
                return name
            return Slice(path, int(line.split()[1]) - 1, quantity, unit, bounds, centered)

        with ThreadPoolExecutor(8) as pool:       # 네트워크 드라이브에서 파일이 많을 때를 위해 함께 엽니다
            opened = list(pool.map(header, pending))
        missing = [s for s in opened if isinstance(s, str)]
        volumes = 0
        for s in opened:
            if isinstance(s, str):
                continue
            flat = [n for n in range(3) if s.bounds[2 * n] == s.bounds[2 * n + 1]]
            if len(flat) != 1:
                volumes += 1
                continue
            grid, k = self.meshes[s.mesh][flat[0]], s.bounds[2 * flat[0]]
            s.axis = flat[0]
            s.pos = float((grid[k - 1] + grid[k]) / 2 if s.centered and k > 0 else grid[k])
            s.half = float(max(np.diff(grid[max(k - 1, 0):k + 2]))) / 2
            self.slices.append(s)
        if missing:
            self.notes.append(f"슬라이스 파일 {len(missing)}개를 열지 못해 뺐습니다 (예: {missing[0]})")
        if volumes:
            self.notes.append(f"평면이 아닌 슬라이스 {volumes}개는 지원하지 않아 뺐습니다")

    def _finish(self):
        def arrays(items, faces):
            boxes, surfs = np.zeros((len(items), 6)), np.zeros((len(items), faces), int)
            for n, (mesh, _, ijk, ids) in enumerate(items):
                boxes[n] = [self.meshes[mesh][k // 2][ijk[k]] for k in range(6)]
                surfs[n] = ids
            return boxes, surfs

        self.obst_box, self.obst_surf = arrays(self._obst, 6)
        self.vent_box, self.vent_surf = arrays(self._vent, 1)
        self.obst_key = {(mesh, number): n for n, (mesh, number, _, _) in enumerate(self._obst)}
        self.extent = tuple(f(m[a][k] for m in self.meshes) for a in range(3) for f, k in ((min, 0), (max, -1)))
        del self._obst, self._vent

    # ---------------------------------------------------------------- 고를 수 있는 것
    def quantities(self):
        return list(dict.fromkeys(s.quantity for s in self.slices))

    def unit(self, quantity):
        return next((s.unit for s in self.slices if s.quantity == quantity), "")

    def surface_usage(self):
        """실제로 쓰인 SURF 이름 -> (VENT 수, OBST 수)."""
        used = {}
        for n, name in enumerate(self.surfaces):
            vents, obsts = int((self.vent_surf == n).sum()), int((self.obst_surf == n).any(axis=1).sum())
            if vents or obsts:
                old = used.get(name, (0, 0))
                used[name] = (old[0] + vents, old[1] + obsts)
        return used

    def _slices_at(self, quantity, axis, pos):
        """격자마다 pos에 가장 가까운 슬라이스. 격자 크기가 달라 높이가 조금 다른 것도 함께 묶습니다."""
        by_mesh = {}
        for s in self.slices:
            if s.quantity == quantity and s.axis == axis:
                by_mesh.setdefault(s.mesh, []).append(s)
        picked = []
        for mesh in sorted(by_mesh, reverse=True):     # 겹친 격자는 먼저 적힌(촘촘한) 격자가 위에 오도록
            best = min(by_mesh[mesh], key=lambda s: (abs(s.pos - pos), s.centered))
            if abs(best.pos - pos) <= best.half + EPS:
                same = [s for s in by_mesh[mesh] if abs(s.pos - best.pos) < EPS and s.centered == best.centered]
                picked += {s.bounds: s for s in same}.values()
        return picked

    def planes(self, quantity):
        """물리량 하나의 단면 목록 (평면도 먼저)."""
        out = []
        for axis in (2, 0, 1):
            found = {}
            for pos in sorted({round(s.pos, 4) for s in self.slices if s.quantity == quantity and s.axis == axis}):
                found[pos] = self._slices_at(quantity, axis, pos)
            ids = {p: {id(s) for s in v} for p, v in found.items()}
            for p, v in found.items():
                # 다른 높이에 이미 포함된 조각만으로 된 높이는 목록에서 뺍니다
                if any(ids[p] < ids[q] or (ids[p] == ids[q] and q < p) for q in ids if q != p):
                    continue
                out.append(Plane(quantity, axis, p, v))
        return out

    def nearest_plane(self, quantity, axis, pos):
        planes = [p for p in self.planes(quantity) if p.axis == axis]
        if not planes:
            raise FdsError(f"[{self.name}] {'XYZ'[axis]} 방향 단면에 '{quantity}' 슬라이스가 없습니다.")
        return min(planes, key=lambda p: abs(p.pos - pos))

    def direction_planes(self, plane):
        """화살표에 쓸, 단면 안의 두 속도 성분. 없으면 None."""
        found = [self._slices_at(COMPONENTS[a], plane.axis, plane.pos) for a in IN_PLANE[plane.axis]]
        if not all(found):
            return None
        return [Plane(COMPONENTS[a], plane.axis, plane.pos, v) for a, v in zip(IN_PLANE[plane.axis], found)]

    # ---------------------------------------------------------------- 값과 도형
    def load(self, plane, time, average, last, scale=1.0, magnitude=False):
        fields, used = [], None
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(lambda s: s.read(time, average, last, magnitude), plane.slices))
        for s, (q, times) in zip(plane.slices, results):
            a, b = (self.meshes[s.mesh][n][s.bounds[2 * n]:s.bounds[2 * n + 1] + 1] for n in IN_PLANE[s.axis])
            q = q * scale
            if s.centered:
                pa, pb = (a[:-1] + a[1:]) / 2, (b[:-1] + b[1:]) / 2
                points = cells = q[1:, 1:]
            else:
                pa, pb, points = a, b, q
                cells = 0.25 * (q[:-1, :-1] + q[1:, :-1] + q[:-1, 1:] + q[1:, 1:])
            fields.append(Field(a, b, cells, pa, pb, points))
            used = times
        return fields, used

    def _visible(self, time):
        """해당 시각에 있는 벽. 아직 내려오지 않은 셔터 등은 뺍니다."""
        shown = np.ones(len(self.obst_box), bool)
        for when, mesh, number, on in sorted(self.toggles, key=lambda q: q[0]):
            if when <= time and (mesh, number) in self.obst_key:
                shown[self.obst_key[(mesh, number)]] = on
        return shown

    def bodies(self, plane, time, names, skip=()):
        """SURF 이름이 names에 드는 OBST 가운데 단면이 지나는 것의 (가로 시작, 끝, 세로 시작, 끝).

        한 면이라도 skip에 들면 뺍니다. 단면 바로 위에 얹힌 슬래브는 넣지 않습니다.
        """
        def uses(group):
            return np.isin(self.obst_surf, [n for n, s in enumerate(self.surfaces) if s in group]).any(axis=1)

        lo, hi = self.obst_box[:, 2 * plane.axis], self.obst_box[:, 2 * plane.axis + 1]
        hit = self._visible(time) & (lo < plane.pos - EPS) & (hi >= plane.pos - EPS) & uses(names) & ~uses(skip)
        a, b = IN_PLANE[plane.axis]
        return np.unique(self.obst_box[hit][:, [2 * a, 2 * a + 1, 2 * b, 2 * b + 1]], axis=0)

    def marks(self, plane, time, names, depth, whole):
        """SURF 이름이 names에 드는 VENT와 OBST 면을 단면에 투영한 사각형.

        depth: 단면에 수직인 방향의 (시작, 끝). whole이면 OBST는 면이 아니라 전체를 하나로 봅니다(팬 표식용).
        """
        ids = [n for n, s in enumerate(self.surfaces) if s in names]
        boxes = [self.vent_box[np.isin(self.vent_surf[:, 0], ids)]]
        hit = np.isin(self.obst_surf, ids) & self._visible(time)[:, None]
        if whole:
            boxes.append(self.obst_box[hit.any(axis=1)])
        else:
            for face in range(6):
                box = self.obst_box[hit[:, face]].copy()
                other = face + 1 if face % 2 == 0 else face - 1
                box[:, other] = box[:, face]
                boxes.append(box)
        box = np.concatenate(boxes)
        lo, hi = box[:, 2 * plane.axis], box[:, 2 * plane.axis + 1]
        a, b = IN_PLANE[plane.axis]
        keep = (hi >= depth[0] - EPS) & (lo <= depth[1] + EPS)
        return np.unique(box[keep][:, [2 * a, 2 * a + 1, 2 * b, 2 * b + 1]], axis=0)

    def points(self, plane, words, depth):
        """이름에 words 중 하나가 들어간 측정점의 (이름, 가로, 세로)."""
        a, b = IN_PLANE[plane.axis]
        out = {}
        for name, xyz in self.devices:
            if any(w in name.lower() for w in words) and depth[0] - EPS <= xyz[plane.axis] <= depth[1] + EPS:
                out[(name, xyz[a], xyz[b])] = None
        return list(out)


def find_smv(folder):
    """폴더와 그 아래에서 .smv 파일을 모두 찾습니다."""
    found = []
    for root, _, files in os.walk(folder):
        found += [os.path.join(root, f) for f in files if f.lower().endswith(".smv")]
    return sorted(found)
