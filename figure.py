# -*- coding: utf-8 -*-
"""FDS 단면 결과를 보고서용 삽도로 그립니다. 화면(GUI)과 무관하게 쓸 수 있습니다."""
import logging
import math
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import matplotlib
import numpy as np
from matplotlib import font_manager
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import LineCollection, PolyCollection
from matplotlib.colors import LinearSegmentedColormap, Normalize
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import Patch, Rectangle

from fds_data import IN_PLANE, FdsError

CM = 1 / 2.54
INK, ARROW = "#111111", "#1B1630"
MAX_HEIGHT = 24.0                      # 그림 세로 한계 (cm). A4 본문에 들어가는 크기

ROLES = ("제트팬", "급기", "배기", "화점", "개구부", "벽", "기둥")
FAN, WALL, COLUMN = 0, 5, 6            # ROLES에서의 번호. 벽과 기둥은 OBST에만 씁니다
NO_ROLE = "표시 안 함"
ROLE_COLORS = ("#F2590C", "#17A2B8", "#1E8E4E", "#E11D2E", "#8A6D3B", "#2F6FD0", "#475569")
# 위에서부터 먼저 맞는 것으로 정합니다. '방화벽(FIRE WALL)'이 화점이 되지 않도록 벽을 화점보다 먼저 봅니다
ROLE_WORDS = (
    ("제트팬", r"jet|fan|제트|유인|팬"),
    ("급기", r"supply|급기"),
    ("배기", r"exhaust|배기|제연"),
    ("기둥", r"column|pillar|기둥"),
    ("벽", r"wall|shutter|door|벽|셔터|방화문"),
    ("화점", r"fire|burner|hrr|kW|화원|화점|화재"),
    ("개구부", r"^open$"),
)

CMAPS = {
    "보라": ["#FFFFFF", "#CFC6F6", "#8A76E6"],
    "빨강": ["#FFFFFF", "#FBD0BE", "#EE7B5A", "#B3261E"],
    "파랑": ["#FFFFFF", "#BFD9F5", "#5B9BE0", "#1F4E96"],
    "초록": ["#FFFFFF", "#C4E7CC", "#66B97C", "#1D6B38"],
    "회색": ["#FFFFFF", "#C9C9C9", "#8A8A8A", "#4A4A4A"],
    "파랑-빨강 (양방향)": ["#1F4E96", "#8FB8E8", "#F2F2F2", "#F0A58C", "#B3261E"],
    "무지개 (Smokeview)": ["#0000FF", "#00FFFF", "#00FF00", "#FFFF00", "#FF0000"],
}


@dataclass(frozen=True)
class Preset:
    label: str
    unit: str
    scale: float = 1.0
    vmin: float = None                 # None이면 결과 값을 보고 정합니다
    vmax: float = None
    cmap: str = "보라"
    reverse: bool = False              # 낮은 값을 진하게
    threshold: float = None


# 기준선 초깃값은 성능위주설계 인명안전기준(호흡한계선 1.8 m)에서 흔히 쓰는 값이며 화면에서 바꿀 수 있습니다
PRESETS = (
    (r"^VELOCITY$", Preset("풍속", "m/s", vmin=0, vmax=1.2)),
    (r"^U-VELOCITY$", Preset("X방향 속도", "m/s", vmin=-1.2, vmax=1.2, cmap="파랑-빨강 (양방향)")),
    (r"^V-VELOCITY$", Preset("Y방향 속도", "m/s", vmin=-1.2, vmax=1.2, cmap="파랑-빨강 (양방향)")),
    (r"^W-VELOCITY$", Preset("Z방향 속도", "m/s", vmin=-1.2, vmax=1.2, cmap="파랑-빨강 (양방향)")),
    (r"^TEMPERATURE$", Preset("온도", "℃", vmin=20, vmax=100, cmap="빨강", threshold=60)),
    (r"VISIBILITY", Preset("가시거리", "m", vmin=0, vmax=30, cmap="회색", reverse=True, threshold=5)),
    (r"CARBON MONOXIDE VOLUME", Preset("CO 농도", "ppm", 1e6, 0, 2000, "빨강", threshold=1400)),
    (r"CARBON DIOXIDE VOLUME", Preset("CO₂ 농도", "%", 100, 0, 6, "빨강", threshold=5)),
    (r"OXYGEN VOLUME", Preset("O₂ 농도", "%", 100, 10, 21, "파랑", True, 15)),
    (r"SOOT DENSITY", Preset("연기 농도", "mg/m³", cmap="회색")),
    (r"PRESSURE", Preset("압력", "Pa", cmap="파랑-빨강 (양방향)")),
)


def preset_for(quantity, unit=""):
    for pattern, preset in PRESETS:
        if re.search(pattern, quantity, re.I):
            return preset
    return Preset(quantity, {"C": "℃"}.get(unit, unit), cmap="빨강")


def guess_role(surface):
    """SURF 이름을 보고 역할을 짐작합니다. 알 수 없으면 벽으로 봅니다. 화면에서 고칠 수 있습니다."""
    return next((role for role, words in ROLE_WORDS if re.search(words, surface, re.I)), ROLES[WALL])


@dataclass
class Settings:
    # 무엇을
    quantity: str = "VELOCITY"
    axis: int = 2
    pos: float = 1.8
    times: list = field(default_factory=lambda: [60.0, 120.0, 180.0])
    average: float = 0.0
    # 색
    vmin: float = None
    vmax: float = None
    cmap: str = "보라"
    reverse: bool = False
    threshold: float = None
    # 화살표
    arrows: bool = True
    spacing: float = None              # None이면 도면 크기에 맞춤
    min_speed: float = 0.05
    arrow_speed: float = None          # 이 풍속에서 화살표가 가장 김. None이면 자동
    # 도면 표시
    walls: bool = True                 # 벽과 기둥 표시
    roles: dict = field(default_factory=dict)          # SURF 이름 -> 역할 (고친 것만)
    role_labels: list = field(default_factory=lambda: list(ROLES))
    role_colors: list = field(default_factory=lambda: list(ROLE_COLORS))
    depth: list = field(default_factory=lambda: [None, None])   # 표식을 투영할 범위
    point_words: str = "exit, 출구"
    # 영역과 글자
    view: str = "full"                 # full, zoom, both
    zoom: list = None                  # 가로 시작, 끝, 세로 시작, 끝
    show_title: bool = True
    title: str = ""
    # 저장
    width: float = 16.0                # cm
    dpi: int = 300
    font_size: float = 9.0
    formats: list = field(default_factory=lambda: ["png"])
    layout: str = "separate"           # separate, grid
    columns: int = None

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        known = {f.name for f in fields(cls)}
        st = cls(**{k: v for k, v in d.items() if k in known})
        # 벽·기둥 역할이 없던 때 저장한 작업 파일은 모자란 이름과 색을 채웁니다
        old = len(st.role_colors)
        st.role_labels = [*st.role_labels, *ROLES[len(st.role_labels):]]
        st.role_colors = [*st.role_colors, *ROLE_COLORS[old:]]
        if old <= WALL and d.get("wall_color"):
            st.role_colors[WALL] = d["wall_color"]
        return st

    def role_of(self, surface):
        return self.roles.get(surface) or guess_role(surface)


@dataclass
class Shot:
    """한 결과의 한 시각. 그리기에 필요한 값이 모두 들어 있습니다."""
    case: object
    name: str
    plane: object
    fields: list
    arrows: list                       # (가로 성분 Field들, 세로 성분 Field들) 또는 None
    times: tuple
    warnings: list

    @property
    def when(self):
        t0, t1, n = self.times
        return f"{t0:.0f}초" if n == 1 else f"{t0:.0f}~{t1:.0f}초 평균"

    @property
    def where(self):
        return f"높이 {self.plane.pos:.2f} m" if self.plane.axis == 2 else f"{'XYZ'[self.plane.axis]} = {self.plane.pos:.2f} m"

    @property
    def box(self):
        return (min(f.a[0] for f in self.fields), max(f.a[-1] for f in self.fields),
                min(f.b[0] for f in self.fields), max(f.b[-1] for f in self.fields))


def load_shot(case, name, st, time):
    preset, warnings = preset_for(st.quantity), [f"[{name}] {n}" for n in case.notes]
    plane = case.nearest_plane(st.quantity, st.axis, st.pos)
    if abs(plane.pos - st.pos) > 0.05:
        warnings.append(f"[{name}] 요청한 위치 {st.pos:g} m에 슬라이스가 없어 {plane.pos:.2f} m로 그렸습니다.")
    directions = case.direction_planes(plane) if st.arrows else None
    if st.arrows and directions is None:
        warnings.append(f"[{name}] 방향 성분 슬라이스가 없어 화살표를 그리지 않았습니다. &SLCF에 VECTOR=.TRUE.가 필요합니다.")
    # 계산이 도중에 멈추면 격자마다 마지막 시각이 조금 다르므로, 모두에 있는 시각까지만 씁니다
    last = min(p.last_time() for p in [plane] + (directions or []))
    target = min(time, last)
    got, times = case.load(plane, target, st.average, last, preset.scale, magnitude=st.quantity == "VELOCITY")
    arrows = [case.load(p, target, st.average, last)[0] for p in directions] if directions else None
    if abs((times[0] + times[1]) / 2 - time) > 1.5:
        end = f" 결과가 {last:.0f}초까지만 있습니다." if time > last else ""
        warnings.append(f"[{name}] 요청한 시각 {time:g}초가 아니라 {times[0]:.0f}{'' if times[2] == 1 else f'~{times[1]:.0f}'}초로 그렸습니다.{end}")
    return Shot(case, name, plane, got, arrows, times, warnings)


def nice(value):
    """1, 2, 2.5, 5 계열의 보기 좋은 수로 올립니다."""
    if not value > 0:
        return 1.0
    base = 10 ** math.floor(math.log10(value))
    return next(round(k * base, 12) for k in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10) if k * base >= value * 0.999)


def auto_range(shots, st):
    """값의 99.5%가 들어가는 색 범위."""
    q = np.concatenate([f.cells.ravel() for s in shots for f in s.fields])
    lo, hi = (float(v) for v in np.percentile(q, (0.5, 99.5)))
    if "양방향" in st.cmap:
        top = nice(max(abs(lo), abs(hi)))
        return -top, top
    if lo >= 0 and lo < 0.5 * hi:
        return 0.0, nice(hi)
    step = nice((hi - lo) / 10 or abs(hi) / 10)
    return math.floor(lo / step) * step, math.ceil(hi / step + 1e-9) * step or 1.0


def use_korean_font():
    """맑은 고딕을 쓰고, 없는 PC에서는 함께 넣은 나눔고딕을 씁니다."""
    for path in sorted((Path(__file__).resolve().parent / "fonts").glob("*.ttf")):
        font_manager.fontManager.addfont(path)
    names = {f.name for f in font_manager.fontManager.ttflist}
    found = [n for n in ("Malgun Gothic", "AppleGothic", "NanumGothic") if n in names]
    matplotlib.rcParams["font.family"] = found + ["DejaVu Sans"]
    matplotlib.rcParams["axes.unicode_minus"] = False
    matplotlib.rcParams["pdf.fonttype"] = 42
    logging.getLogger("fontTools").setLevel(logging.ERROR)


# -------------------------------------------------------------------- 그리기
def draw_boxes(ax, boxes, color, lw, zorder):
    """두께가 있으면 채운 사각형, 두께가 0이면 선으로 그립니다."""
    if len(boxes) == 0:
        return
    x0, x1, y0, y1 = boxes.T
    thick = (x1 - x0 > 1e-6) & (y1 - y0 > 1e-6)
    if thick.any():
        corners = np.stack([np.stack([x0, y0], 1), np.stack([x1, y0], 1), np.stack([x1, y1], 1), np.stack([x0, y1], 1)], 1)
        ax.add_collection(PolyCollection(corners[thick], facecolors=color, edgecolors=color, linewidths=0.3, zorder=zorder))
    if (~thick).any():
        ends = np.stack([np.stack([x0, y0], 1), np.stack([x1, y1], 1)], 1)
        ax.add_collection(LineCollection(ends[~thick], colors=color, linewidths=lw, zorder=zorder))


def draw_arrows(ax, shot, st, box, width):
    # 간격을 정하지 않으면 인쇄했을 때 화살표 사이가 3.3 mm쯤 되게 합니다
    step = st.spacing or nice((box[1] - box[0]) * 0.33 / width)
    full = st.arrow_speed or (st.vmax if st.quantity == "VELOCITY" and st.vmax else 1.2)
    ga, gb = np.meshgrid(np.arange(box[0] + step / 2, box[1], step), np.arange(box[2] + step / 2, box[3], step))
    ga, gb = ga.ravel(), gb.ravel()
    parts = []
    for component in shot.arrows:
        g = np.zeros_like(ga)
        for f in component:
            hit = (ga >= f.a[0]) & (ga < f.a[-1]) & (gb >= f.b[0]) & (gb < f.b[-1])
            i = np.searchsorted(f.a, ga[hit], side="right") - 1
            j = np.searchsorted(f.b, gb[hit], side="right") - 1
            g[hit] = f.cells[i, j]
        parts.append(g)
    speed = np.hypot(*parts)
    keep = speed > max(st.min_speed, 1e-6)
    if not keep.any():
        return
    # 느린 곳도 방향이 보이도록 길이는 풍속의 제곱근에 비례 (최대 = 화살표 간격)
    length = step * 0.95 * np.clip(np.sqrt(speed[keep] / full), 0.25, 1.0) / speed[keep]
    ax.quiver(ga[keep], gb[keep], parts[0][keep] * length, parts[1][keep] * length, angles="xy", scale_units="xy",
              scale=1, units="xy", width=step * 0.055, pivot="mid", color=ARROW, headwidth=4.5, headlength=5,
              headaxislength=4.5, zorder=3)


def role_marks(shot, st):
    """역할마다 (번호, 사각형들). 팬은 작아서 가운데에 표식 하나로 그립니다."""
    lo, hi = st.depth
    if lo is None and hi is None and shot.plane.axis != 2:       # 세로 단면은 가까운 것만
        lo, hi = shot.plane.pos - 1.0, shot.plane.pos + 1.0
    depth = (-np.inf if lo is None else lo, np.inf if hi is None else hi)
    names = [{s for s in shot.case.surfaces if st.role_of(s) == role} for role in ROLES]
    out = []
    if st.walls:
        out.append((WALL, shot.case.bodies(shot.plane, shot.times[1], names[WALL], skip=names[COLUMN])))
        out.append((COLUMN, shot.case.bodies(shot.plane, shot.times[1], names[COLUMN])))
    for n in range(WALL):
        out.append((n, shot.case.marks(shot.plane, shot.times[1], names[n], depth, whole=n == FAN)))
    out = [(n, boxes) for n, boxes in out if len(boxes)]
    words = [w.strip().lower() for w in st.point_words.split(",") if w.strip()]
    return out, shot.case.points(shot.plane, words, depth)


def draw_panel(ax, shot, st, box, width, marks, points):
    norm, cmap = color_scale(st)
    for f in shot.fields:
        ax.pcolormesh(f.a, f.b, f.cells.T, cmap=cmap, norm=norm, shading="flat", zorder=1, rasterized=True)
    if st.threshold is not None:
        for f in shot.fields:
            if f.points.min() < st.threshold < f.points.max():
                ax.contour(f.pa, f.pb, f.points.T, levels=[st.threshold], colors=INK, linewidths=1.3, zorder=2)
    if shot.arrows:
        draw_arrows(ax, shot, st, box, width)
    size = st.font_size
    for n, boxes in marks:
        if n in (WALL, COLUMN):
            draw_boxes(ax, boxes, st.role_colors[n], 1.2, 4)
        elif n == FAN:
            ax.plot((boxes[:, 0] + boxes[:, 1]) / 2, (boxes[:, 2] + boxes[:, 3]) / 2, "s", color=st.role_colors[n],
                    mec="white", mew=0.6, ms=size * 0.65, zorder=6)
        else:
            draw_boxes(ax, boxes, st.role_colors[n], 3.0, 5)
    middle = (box[0] + box[1]) / 2
    for name, a, b in points:
        if box[0] <= a <= box[1] and box[2] <= b <= box[3]:
            left = a > middle                                     # 이름표가 그림 밖으로 나가지 않게 안쪽에 둡니다
            ax.plot(a, b, "D", color="black", ms=size * 0.45, zorder=8)
            ax.annotate(name, (a, b), xytext=(-size * 0.6 if left else size * 0.6, 0), textcoords="offset points",
                        va="center", ha="right" if left else "left", fontsize=size * 0.9, fontweight="bold", zorder=8,
                        bbox=dict(boxstyle="square,pad=0.15", fc="white", ec="none", alpha=0.85))
    ax.set(xlim=box[:2], ylim=box[2:], xticks=[], yticks=[])


def color_scale(st):
    colors = CMAPS.get(st.cmap, CMAPS["보라"])
    return Normalize(st.vmin, st.vmax), LinearSegmentedColormap.from_list("fds", colors[::-1] if st.reverse else colors)


def has_columns(shots, st):
    return any(obsts and st.role_of(name) == ROLES[COLUMN]
               for case in {s.case for s in shots} for name, (_, obsts) in case.surface_usage().items())


def legend_handles(shots, st, marks, any_points):
    present = {n for m in marks for n, _ in m}
    handles = []
    for n in sorted(present, key=lambda n: (n not in (WALL, COLUMN), n)):
        color, label = st.role_colors[n], st.role_labels[n]
        if n == WALL and label == ROLES[WALL] and not has_columns(shots, st):
            label = "벽·기둥"                                      # 기둥을 따로 나누지 않은 모델
        handles.append(Line2D([], [], marker="s", ls="", color=color, ms=st.font_size * 0.65, label=label) if n == FAN
                       else Patch(color=color, label=label))
    if any_points:
        handles.append(Line2D([], [], marker="D", ls="", color="black", ms=st.font_size * 0.45, label="측정점"))
    if st.threshold is not None:
        handles.append(Line2D([], [], color=INK, lw=1.3, label=f"기준 {st.threshold:g} {preset_for(st.quantity).unit}"))
    if any(s.arrows for s in shots) and st.quantity != "VELOCITY":
        handles.append(Line2D([], [], marker=r"$\rightarrow$", ls="", color=ARROW, ms=st.font_size, label="기류 방향"))
    return handles


def fit_legend(handles, st, width):
    """폭(cm) 안에 들어가는 열 수와 높이(cm)를 잽니다."""
    fig = Figure(figsize=(20, 10), dpi=100)
    canvas = FigureCanvasAgg(fig)
    for ncol in range(len(handles), 0, -1):
        legend = fig.legend(handles=handles, **legend_style(st, ncol))
        box = legend.get_window_extent(canvas.get_renderer())
        legend.remove()
        if box.width / 100 / CM <= width or ncol == 1:
            return ncol, box.height / 100 / CM


def legend_style(st, ncol):
    return dict(ncol=ncol, frameon=False, fontsize=st.font_size * 0.95, handlelength=1.2, columnspacing=1.2,
                handletextpad=0.5, borderpad=0, borderaxespad=0)


def titles(shots, st):
    """제목 첫 줄과 둘째 줄. 여러 장을 모으면 공통인 것만 둘째 줄에 적습니다."""
    first = shots[0]
    label = "기류" if st.quantity == "VELOCITY" else preset_for(st.quantity).label
    head = st.title.strip() or f"{label} {'평면도' if first.plane.axis == 2 else '단면도'}"
    common = []
    if len({s.name for s in shots}) == 1:
        common.append(first.name)
    if len({s.where for s in shots}) == 1:
        common.append(first.where)
    if len({s.when for s in shots}) == 1:
        common.append(first.when)
    return head, " · ".join(common)


def auto_columns(shots, ratio):
    cases, whens = {s.name for s in shots}, {s.when for s in shots}
    if len(cases) > 1 and len(whens) > 1:
        return max(sum(s.name == name for s in shots) for name in cases)
    return min(len(shots), 1 if ratio > 2.5 else 2 if ratio > 1.1 else 3)


def render(shots, st):
    """Shot 목록을 그림 하나로 만듭니다. 그림과, 화면에서 좌표를 되찾는 데 쓸 (축, 영역, Shot) 목록을 돌려줍니다."""
    if st.vmin is None or st.vmax is None:
        lo, hi = auto_range(shots, st)
        st = Settings.from_dict({**st.to_dict(), "vmin": lo if st.vmin is None else st.vmin,
                                 "vmax": hi if st.vmax is None else st.vmax})
    if not st.vmin < st.vmax:
        raise FdsError("색 범위의 최소가 최대보다 작아야 합니다.")
    if st.view != "full" and not st.zoom:
        raise FdsError("확대할 영역을 정해 주세요. 미리보기에서 끌어서 고를 수 있습니다.")
    for s in shots if st.view != "full" else ():
        (a0, a1, b0, b1), (x0, x1, y0, y1) = st.zoom, s.box
        if a0 >= x1 or a1 <= x0 or b0 >= y1 or b1 <= y0:
            raise FdsError(f"[{s.name}] 확대할 영역이 도면({x0:g}~{x1:g}, {y0:g}~{y1:g} m) 밖에 있습니다.")

    tiles = [{"full": [s.box], "zoom": [tuple(st.zoom or ())], "both": [s.box, tuple(st.zoom or ())]}[st.view] for s in shots]
    ratio = [sum((b[1] - b[0]) / (b[3] - b[2]) for b in boxes) for boxes in tiles]
    ncol = min(st.columns or auto_columns(shots, max(ratio)), len(shots))
    nrow = math.ceil(len(shots) / ncol)
    found = [role_marks(s, st) for s in shots]
    marks, points = [m for m, _ in found], [p for _, p in found]

    # 크기는 모두 cm로 정합니다. 가로는 설정한 값, 세로는 도면 비율에 맞춥니다.
    line = st.font_size * 1.45 / 72 * 2.54
    margin, gap = 0.2, 0.4
    head, sub = titles(shots, st) if st.show_title else ("", "")
    top = margin + (line * (1.15 if head else 0) + line * (1.05 if sub else 0) + 0.1 if st.show_title else 0)
    captions = [caption(s, shots) for s in shots]
    cap = line * 1.3 if any(captions) or st.view == "both" else 0
    inner = (st.width - 2 * margin - gap * (ncol - 1)) / ncol
    heights = [(inner - gap * (len(boxes) - 1)) / r for boxes, r in zip(tiles, ratio)]
    rows = [max(heights[r * ncol:(r + 1) * ncol]) for r in range(nrow)]
    bar_w, bar_h = min(7.0, st.width * 0.42), 0.3
    handles = legend_handles(shots, st, marks, any(points))
    legend_cols, legend_h = fit_legend(handles, st, st.width - 2 * margin - bar_w - 0.9) if handles else (1, 0)
    bottom = margin + max(bar_h + line * 2.2, legend_h) + 0.3
    fixed = top + bottom + nrow * cap + gap * (nrow - 1)
    shrink = min(1.0, max(0.2, (MAX_HEIGHT - fixed) / sum(rows)))
    total = fixed + shrink * sum(rows)

    fig = Figure(figsize=(st.width * CM, total * CM), dpi=st.dpi, facecolor="white")
    FigureCanvasAgg(fig)

    def axes(x, y, w, h):                                         # 왼쪽 위에서 잰 cm
        return fig.add_axes((x / st.width, 1 - (y + h) / total, w / st.width, h / total))

    def text(x, y, s, **kw):
        fitted(fig, fig.text(x / st.width, 1 - y / total, s, va="top", ha="left", color=INK, **kw), st.width - x - margin)

    if st.show_title:
        text(margin, margin, head, fontsize=st.font_size * 1.15, fontweight="bold")
        text(margin, margin + line * 1.15, sub, fontsize=st.font_size)

    placed, y = [], top
    for r in range(nrow):
        for k in range(r * ncol, min((r + 1) * ncol, len(shots))):
            x, h = margin + (k - r * ncol) * (inner + gap), heights[k] * shrink
            for n, box in enumerate(tiles[k]):
                w = h * (box[1] - box[0]) / (box[3] - box[2])
                note = captions[k] if n == 0 else "확대"
                if note:
                    t = fig.text(x / st.width, 1 - (y + line * 0.95) / total, note, va="baseline", ha="left", color=INK,
                                 fontsize=st.font_size * 0.95, fontweight="bold")
                    fitted(fig, t, w)
                ax = axes(x, y + cap, w, h)
                draw_panel(ax, shots[k], st, box, w, marks[k], points[k])
                for side in ax.spines.values():
                    side.set(linewidth=1.8 if n else 0.8, zorder=10)
                placed.append((ax, box, shots[k]))
                x += w + gap
            if st.view == "both":
                a0, a1, b0, b1 = st.zoom
                placed[-2][0].add_patch(Rectangle((a0, b0), a1 - a0, b1 - b0, fill=False, ec="black", lw=1.8,
                                                  ls=(0, (4, 2)), zorder=9, clip_on=False))
        y += cap + rows[r] * shrink + gap

    y = total - bottom + 0.3
    bar = axes(margin + 0.1, y, bar_w, bar_h)
    q = [(f.cells.min(), f.cells.max()) for s in shots for f in s.fields]
    slack = 0.005 * (st.vmax - st.vmin)
    below, above = min(v[0] for v in q) < st.vmin - slack, max(v[1] for v in q) > st.vmax + slack
    norm, cmap = color_scale(st)
    cb = fig.colorbar(matplotlib.cm.ScalarMappable(norm, cmap), cax=bar, orientation="horizontal",
                      extend={(0, 0): "neither", (1, 0): "min", (0, 1): "max", (1, 1): "both"}[(int(below), int(above))])
    preset = preset_for(st.quantity, shots[0].case.unit(st.quantity))
    cb.set_label(f"{preset.label} ({preset.unit})" if preset.unit else preset.label, fontsize=st.font_size * 0.95, labelpad=1)
    cb.ax.tick_params(labelsize=st.font_size * 0.9, length=2, pad=1.5)
    cb.outline.set_linewidth(0.5)
    if st.threshold is not None and st.vmin < st.threshold < st.vmax:
        cb.ax.axvline(st.threshold, color=INK, lw=1.3)
    if handles:
        fig.legend(handles=handles, loc="upper left", bbox_to_anchor=((margin + bar_w + 0.9) / st.width, 1 - y / total),
                   **legend_style(st, legend_cols))
    return fig, placed, st


def caption(shot, shots):
    """여러 장을 모을 때 각 그림 위에 적을, 서로 다른 부분."""
    parts = []
    if len({s.name for s in shots}) > 1:
        parts.append(shot.name)
    if len({s.where for s in shots}) > 1:
        parts.append(shot.where)
    if len({s.when for s in shots}) > 1:
        parts.append(shot.when)
    return " · ".join(parts)


def fitted(fig, text, width):
    """글자가 폭(cm)을 넘으면 줄입니다."""
    w = text.get_window_extent(fig.canvas.get_renderer()).width / fig.dpi / CM
    if w > width:
        text.set_fontsize(max(4, text.get_fontsize() * width / w))


def file_name(shots, st):
    first, label = shots[0], preset_for(st.quantity).label
    where = f"{'XYZ'[first.plane.axis]}{first.plane.pos:.2f}m"
    names, whens = list(dict.fromkeys(s.name for s in shots)), list(dict.fromkeys(s.when for s in shots))
    who = names[0] if len(names) == 1 else f"비교 {len(names)}건"
    when = whens[0] if len(whens) == 1 else f"{whens[0]}-{whens[-1]}"
    return re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", f"{who}_{label}_{where}_{when}").strip(" .")
