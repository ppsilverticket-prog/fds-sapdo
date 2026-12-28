# -*- coding: utf-8 -*-
"""FDS 삽도 프로그램 화면. 실행: python app.py"""
import io
import json
import os
import queue
import sys
import threading
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import colorchooser, filedialog, messagebox, ttk
from tkinter import font as tkfont

import numpy as np

import figure as fg
from fds_data import IN_PLANE, Case, FdsError, find_smv

APP = "FDS 삽도"
VIEWS = {"전체": "full", "확대": "zoom", "전체 + 확대": "both"}
LAYOUTS = {"시각마다 따로 저장": "separate", "한 장에 모으기": "grid"}
HELP = """1. [.smv 추가] 또는 [폴더에서 찾기]로 FDS 결과를 불러옵니다. 여러 개를 넣으면 같은 설정으로 함께 저장합니다.
2. [그림] 탭에서 물리량, 단면, 시각을 고릅니다. 시각은 60, 120, 180처럼 여러 개를 적을 수 있습니다.
3. [도면 표시] 탭에서 SURF마다 제트팬, 급기, 배기, 화점, 벽, 기둥 같은 역할을 확인하고 고칩니다.
4. 확대할 곳은 미리보기에서 마우스로 끌어 고릅니다.
5. [저장] 탭에서 폴더와 형식을 정하고 [그림 저장]을 누릅니다.

FDS 입력 파일에 아래 같은 줄이 있어야 그 높이의 그림을 그릴 수 있습니다.
&SLCF PBZ=1.8, QUANTITY='VELOCITY', VECTOR=.TRUE. /

원본 결과 파일은 읽기만 하고 바꾸지 않습니다."""


class Worker(threading.Thread):
    """파일 읽기와 그리기를 화면과 따로 처리합니다. 결과는 화면이 꺼내 가는 큐에 넣습니다."""

    def __init__(self):
        super().__init__(daemon=True)
        self.jobs, self.results = queue.Queue(), queue.Queue()
        self.start()

    def run(self):
        fg.use_korean_font()
        while True:
            func, done = self.jobs.get()
            try:
                value, error = func(), None
            except (FdsError, OSError, MemoryError) as e:
                value, error = None, str(e) or type(e).__name__
            except Exception:
                value, error = None, "예상하지 못한 오류입니다.\n" + traceback.format_exc()
            self.results.put((done, value, error))

    def submit(self, func, done):
        self.jobs.put((func, done))


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP)
        self.unit = self.winfo_fpixels("1i") / 96            # 고해상도 화면 배율
        wide, high = self.winfo_screenwidth(), self.winfo_screenheight()
        self.small = high < self.px(850)                     # 노트북처럼 세로가 짧은 화면
        self.geometry(f"{min(self.px(1320), int(wide * 0.96))}x{min(self.px(820), int(high * 0.86))}+{self.px(10)}+{self.px(5)}")
        self.minsize(min(self.px(1000), wide), min(self.px(600), int(high * 0.86)))
        style = ttk.Style(self)
        if style.theme_use() == "default":
            style.theme_use("clam")
        style.configure("Treeview", rowheight=self.px(22))
        if "Malgun Gothic" in tkfont.families(self):             # Windows 언어 설정과 관계없이 한글 글꼴을 씁니다
            for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont", "TkTooltipFont"):
                tkfont.nametofont(name, self).configure(family="Malgun Gothic")
        self.worker = Worker()
        self.cases, self.roles, self.color_memory = [], {}, {}
        self.planes, self.shown, self.image = [], None, None
        self.ticket, self.timer, self.stop, self.busy = 0, None, False, False
        self.saved_quantity = None
        self._variables()
        self._menu()
        self._layout()
        self.after(60, self._poll)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.say("왼쪽 위 [.smv 추가]로 FDS 결과를 불러오세요.")

    def px(self, n):
        return int(round(n * self.unit))

    # ---------------------------------------------------------------- 화면 만들기
    def _variables(self):
        st = fg.Settings()
        text = dict(quantity="", plane="", times="60, 120, 180", average="0", vmin="0", vmax="1.2", cmap=st.cmap,
                    threshold="", spacing="", min_speed="0.05", arrow_speed="", depth0="",
                    depth1="", point_words=st.point_words, view="전체", zoom0="", zoom1="", zoom2="", zoom3="", title="",
                    width="16", dpi="300", font_size="9", layout="시각마다 따로 저장", columns="",
                    outdir=str(Path.home() / "FDS 삽도"))
        self.v = {k: tk.StringVar(self, s) for k, s in text.items()}
        flags = dict(reverse=False, arrows=True, walls=True, show_title=True, png=True, pdf=False, svg=False)
        self.v.update({k: tk.BooleanVar(self, b) for k, b in flags.items()})
        for n, (label, color) in enumerate(zip(st.role_labels, st.role_colors)):
            self.v[f"label{n}"], self.v[f"color{n}"] = tk.StringVar(self, label), tk.StringVar(self, color)
        self.preview_time = tk.StringVar(self)
        for name, var in self.v.items():
            if name not in ("quantity", "plane", "outdir", "png", "pdf", "svg"):
                var.trace_add("write", self.changed)
        self.v["times"].trace_add("write", lambda *_: self._sync_times())
        self.v["point_words"].trace_add("write", lambda *_: self._sync_points())

    def _menu(self):
        bar = tk.Menu(self)
        m = tk.Menu(bar, tearoff=0)
        m.add_command(label="작업 열기...", command=self.open_project)
        m.add_command(label="작업 저장...", command=self.save_project)
        m.add_separator()
        m.add_command(label="끝내기", command=self.close)
        bar.add_cascade(label="파일", menu=m)
        bar.add_command(label="사용법", command=lambda: messagebox.showinfo("사용법", HELP, parent=self))
        self.config(menu=bar)

    def _layout(self):
        pad = self.px(8)
        left = ttk.Frame(self, padding=pad, width=self.px(430))
        left.pack(side="left", fill="y")
        left.pack_propagate(False)
        right = ttk.Frame(self, padding=(0, pad, pad, pad))
        right.pack(side="left", fill="both", expand=True)

        ttk.Label(left, text="FDS 결과").pack(anchor="w")
        self.tree = ttk.Treeview(left, columns=("name", "version", "end"), show="headings", height=2 if self.small else 4,
                                 selectmode="browse")
        for key, label, width in (("name", "이름", 250), ("version", "FDS", 60), ("end", "끝 시각", 70)):
            self.tree.heading(key, text=label)
            self.tree.column(key, width=self.px(width), stretch=key == "name")
        self.tree.pack(fill="x")
        self.tree.bind("<<TreeviewSelect>>", lambda _: self._case_selected())
        self.tree.bind("<Double-1>", lambda _: self.rename_case())
        row = ttk.Frame(left)
        row.pack(fill="x", pady=(self.px(4), pad))
        for label, command in ((".smv 추가", self.add_files), ("폴더에서 찾기", self.add_folder),
                               ("이름 바꾸기", self.rename_case), ("빼기", self.remove_case)):
            ttk.Button(row, text=label, command=command).pack(side="left", expand=True, fill="x")

        self.save_button = ttk.Button(left, text="그림 저장", command=self.export)
        self.save_button.pack(side="bottom", fill="x", ipady=self.px(5), pady=(pad, 0))
        tabs = self.tabs = ttk.Notebook(left)
        tabs.pack(fill="both", expand=True)
        for name, build in (("그림", self._tab_data), ("도면 표시", self._tab_marks), ("영역·제목", self._tab_view),
                            ("저장", self._tab_save)):
            frame = ttk.Frame(tabs, padding=pad)
            frame.columnconfigure(1, weight=1)
            tabs.add(frame, text=name)
            build(frame)

        bar = ttk.Frame(right)
        bar.pack(fill="x")
        ttk.Label(bar, text="미리보기 시각(초)").pack(side="left")
        ttk.Button(bar, text="◀", width=3, command=lambda: self._step_time(-1)).pack(side="left", padx=(pad, 0))
        self.time_box = ttk.Combobox(bar, textvariable=self.preview_time, width=8, state="readonly")
        self.time_box.pack(side="left")
        self.time_box.bind("<<ComboboxSelected>>", self.changed)
        ttk.Button(bar, text="▶", width=3, command=lambda: self._step_time(1)).pack(side="left")
        self.readout = ttk.Label(bar, anchor="e")
        self.readout.pack(side="right", fill="x", expand=True)
        self.canvas = tk.Canvas(right, bg="#E9EAEC", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True, pady=(pad, 0))
        self.canvas.bind("<Configure>", self.changed)
        self.canvas.bind("<Motion>", self._hover)
        self.canvas.bind("<ButtonPress-1>", self._drag_start)
        self.canvas.bind("<B1-Motion>", self._drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._drag_end)
        self.status = ttk.Label(right, anchor="w", justify="left")
        self.status.pack(fill="x", pady=(self.px(4), 0))
        self.status.bind("<Configure>", lambda e: self.status.configure(wraplength=e.width))

    def _row(self, parent, label, *widgets, hint=None):
        """이름, 입력칸들, 설명을 한 줄에 놓습니다."""
        r = parent.grid_size()[1]
        ttk.Label(parent, text=label).grid(row=r, column=0, sticky="w", pady=self.px(3), padx=(0, self.px(8)))
        box = ttk.Frame(parent)
        box.grid(row=r, column=1, sticky="ew")
        for make in widgets:
            make(box).pack(side="left", padx=(0, self.px(4)))
        if hint:
            ttk.Label(parent, text=hint, foreground="#666666", wraplength=self.px(390), justify="left").grid(
                row=r + 1, column=0, columnspan=2, sticky="w", pady=(0, self.px(4)))
        return box

    def _entry(self, name, width=8):
        return lambda p: ttk.Entry(p, textvariable=self.v[name], width=width)

    def _check(self, name, label):
        return lambda p: ttk.Checkbutton(p, text=label, variable=self.v[name])

    @staticmethod
    def _text(s):
        return lambda p: ttk.Label(p, text=s)

    def _head(self, parent, text):
        r = parent.grid_size()[1]
        if r:
            ttk.Separator(parent).grid(row=r, column=0, columnspan=2, sticky="ew", pady=self.px(6))
        ttk.Label(parent, text=text, font=("TkDefaultFont", 10, "bold")).grid(row=r + 1, column=0, columnspan=2, sticky="w")

    def _combo(self, name, values, width=26):
        def make(p):
            box = ttk.Combobox(p, textvariable=self.v[name], values=list(values), width=width, state="readonly")
            setattr(self, f"{name}_box", box)
            return box
        return make

    def _tab_data(self, f):
        self._head(f, "무엇을 그릴까요")
        self._row(f, "물리량", self._combo("quantity", ()))
        self._row(f, "단면", self._combo("plane", ()))
        self.quantity_box.bind("<<ComboboxSelected>>", lambda _: self._quantity_selected())
        self.plane_box.bind("<<ComboboxSelected>>", self.changed)
        self._row(f, "시각 (초)", self._entry("times", 28))
        self._row(f, "앞뒤 평균 (초)", self._entry("average"), self._text("0이면 그 순간 값"))
        self._head(f, "색")
        self._row(f, "범위", self._entry("vmin"), self._text("~"), self._entry("vmax"),
                  lambda p: ttk.Button(p, text="결과에 맞춤", command=self.fit_range))
        self._row(f, "색상", self._combo("cmap", fg.CMAPS, 20))
        self._row(f, "", self._check("reverse", "낮은 값을 진하게"))
        self._row(f, "기준선", self._entry("threshold"), self._text("이 값의 경계를 검은 선으로 표시"),
                  hint="빈칸이면 표시하지 않습니다. 처음 값은 인명안전기준에서 흔히 쓰는 값이니 대상물에 맞게 확인하세요.")
        self._head(f, "화살표")
        self._row(f, "", self._check("arrows", "기류 방향을 화살표로 표시"))
        self._row(f, "간격 (m)", self._entry("spacing"), self._text("빈칸이면 자동"))
        self._row(f, "최소 풍속 (m/s)", self._entry("min_speed"), self._text("이보다 느리면 생략"))
        self._row(f, "최대 길이 풍속", self._entry("arrow_speed"), self._text("빈칸이면 자동"))

    def _color(self, name):
        def make(p):
            b = tk.Button(p, width=2, relief="solid", bd=1, bg=self.v[name].get(), activebackground=self.v[name].get())

            def pick():
                color = colorchooser.askcolor(self.v[name].get(), parent=self)[1]
                if color:
                    self.v[name].set(color)
            b.configure(command=pick)
            self.v[name].trace_add("write", lambda *_: b.configure(bg=self.v[name].get(), activebackground=self.v[name].get()))
            return b
        return make

    def _tab_marks(self, f):
        self._head(f, "SURF별 역할")
        r = f.grid_size()[1]
        f.rowconfigure(r, weight=1, minsize=self.px(110))      # 화면이 작아도 표가 밀려 사라지지 않게 합니다
        box = ttk.Frame(f)
        box.grid(row=r, column=0, columnspan=2, sticky="nsew")
        self.surf_tree = ttk.Treeview(box, columns=("surf", "count", "role"), show="headings", height=7)
        for key, label, width in (("surf", "SURF 이름", 180), ("count", "VENT / OBST", 110), ("role", "역할", 90)):
            self.surf_tree.heading(key, text=label)
            self.surf_tree.column(key, width=self.px(width), stretch=key == "surf")
        scroll = ttk.Scrollbar(box, command=self.surf_tree.yview)
        self.surf_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.surf_tree.pack(side="left", fill="both", expand=True)
        role = tk.StringVar(self)

        def combo(p):
            self.role_box = ttk.Combobox(p, textvariable=role, values=[*fg.ROLES, fg.NO_ROLE], width=12, state="readonly",
                                         height=len(fg.ROLES) + 1)
            self.role_box.bind("<<ComboboxSelected>>", lambda _: self._set_role(role.get()))
            return self.role_box
        self._row(f, "고른 SURF를", combo, self._text("(으)로 표시"))
        self.surf_tree.bind("<<TreeviewSelect>>", lambda _: role.set(
            self.surf_tree.set(self.surf_tree.selection()[0], "role") if self.surf_tree.selection() else ""))
        self._head(f, "색과 범례 이름")
        grid = ttk.Frame(f)
        grid.grid(row=f.grid_size()[1], column=0, columnspan=2, sticky="ew")
        for n in range(len(fg.ROLES)):
            cell = ttk.Frame(grid)
            cell.grid(row=n // 3, column=n % 3, sticky="w", padx=(0, self.px(6)), pady=self.px(1))
            self._color(f"color{n}")(cell).pack(side="left")
            ttk.Entry(cell, textvariable=self.v[f"label{n}"], width=8).pack(side="left", padx=self.px(3))
        cell = ttk.Frame(grid)
        cell.grid(row=len(fg.ROLES) // 3, column=len(fg.ROLES) % 3, columnspan=2, sticky="w")
        ttk.Checkbutton(cell, text="벽·기둥 표시", variable=self.v["walls"]).pack(side="left")
        self._row(f, "표시 범위 (m)", self._entry("depth0"), self._text("~"), self._entry("depth1"),
                  hint="비우면 평면도는 모든 높이, 세로 단면은 앞뒤 1 m를 표시합니다.")
        self._row(f, "측정점 이름", self._entry("point_words", 24))
        self.point_note = ttk.Label(f, foreground="#666666", wraplength=self.px(390), justify="left")
        self.point_note.grid(row=f.grid_size()[1], column=0, columnspan=2, sticky="w")

    def _tab_view(self, f):
        self._head(f, "보여 줄 영역")
        self._row(f, "보기", self._combo("view", VIEWS, 14))
        self._row(f, "가로 (m)", self._entry("zoom0"), self._text("~"), self._entry("zoom1"))
        self._row(f, "세로 (m)", self._entry("zoom2"), self._text("~"), self._entry("zoom3"),
                  hint="미리보기에서 마우스로 끌면 확대할 영역이 여기에 들어갑니다.")
        self._head(f, "제목과 글자")
        self._row(f, "", self._check("show_title", "제목 표시"))
        self._row(f, "제목", self._entry("title", 30), hint="빈칸이면 '기류 평면도'처럼 자동으로 붙입니다. "
                                                           "둘째 줄에는 결과 이름, 위치, 실제로 그린 시각을 적습니다.")
        self._row(f, "글자 크기 (pt)", self._entry("font_size"))

    def _tab_save(self, f):
        self._head(f, "크기와 형식")
        self._row(f, "그림 가로 (cm)", self._entry("width"), self._text("세로는 도면 비율에 맞춤"))
        self._row(f, "해상도 (dpi)", self._entry("dpi"))
        self._row(f, "형식", self._check("png", "PNG"), self._check("pdf", "PDF"), self._check("svg", "SVG"))
        self._head(f, "여러 시각과 여러 결과")
        self._row(f, "저장 방식", self._combo("layout", LAYOUTS, 20))
        self._row(f, "한 줄에", self._entry("columns"), self._text("장 (빈칸이면 자동)"),
                  hint="목록에 있는 결과를 모두 저장합니다. 색 범위가 같으므로 그림끼리 바로 비교할 수 있습니다.")
        self._head(f, "저장할 폴더")
        r = f.grid_size()[1]
        ttk.Entry(f, textvariable=self.v["outdir"]).grid(row=r, column=0, columnspan=2, sticky="ew", pady=self.px(3))
        ttk.Button(f, text="폴더 고르기", command=self._pick_outdir).grid(row=r + 1, column=0, sticky="w")

    def close(self):
        if not self.busy or messagebox.askokcancel(APP, "그림을 저장하는 중입니다. 그만두고 닫을까요?", parent=self):
            self.destroy()

    # ---------------------------------------------------------------- 결과 목록
    def say(self, message, error=False):
        self.status.configure(text=message, foreground="#B3261E" if error else "#333333")

    def _poll(self):
        self.after(60, self._poll)                               # 먼저 예약해야 안내 창이 떠 있는 동안에도 멈추지 않습니다
        try:
            while True:
                done, value, error = self.worker.results.get_nowait()
                done(value, error)
        except queue.Empty:
            pass

    def add_files(self):
        paths = filedialog.askopenfilenames(parent=self, title="FDS 결과(.smv) 고르기", filetypes=[("Smokeview", "*.smv")])
        if paths:
            self.load_cases([(p, None) for p in paths])

    def add_folder(self):
        folder = filedialog.askdirectory(parent=self, title="이 폴더와 아래 폴더에서 .smv를 모두 찾습니다")
        if folder:
            self.say("폴더에서 .smv를 찾는 중...")
            self.worker.submit(lambda: find_smv(folder), self._folder_found)

    def _folder_found(self, paths, error):
        if error:
            return self.say(error, True)
        if not paths:
            return self.say("그 폴더에는 .smv 파일이 없습니다.", True)
        if len(paths) > 1 and not messagebox.askyesno(APP, f".smv 파일 {len(paths)}개를 찾았습니다. 모두 불러올까요?", parent=self):
            return self.say("불러오지 않았습니다. 필요한 것만 [.smv 추가]로 고르세요.")
        self.load_cases([(p, None) for p in paths])

    def load_cases(self, items, then=None):
        """items: (경로, 이름) 목록. 이름이 None이면 폴더 이름을 씁니다."""
        known = {os.path.normcase(c["case"].path) for c in self.cases}
        items = [q for q in items if os.path.normcase(os.path.abspath(q[0])) not in known]
        self.say(f"결과 {len(items)}개를 읽는 중...")

        def work():
            loaded, problems = [], []
            for path, name in items:
                try:
                    case = Case(path)
                    if not case.slices:
                        raise FdsError(f"단면 슬라이스(&SLCF)가 없습니다: {path}")
                    loaded.append((case, name or case.name, case.slices[0].last_time()))
                    problems += [f"[{case.name}] {n}" for n in case.notes]
                except (FdsError, OSError) as e:
                    problems.append(str(e))
            return loaded, problems

        def done(value, error):
            if error:
                return self.say(error, True)
            loaded, problems = value
            first = not self.cases
            for case, name, end in loaded:
                taken, base, n = {c["name"] for c in self.cases}, name, 2
                while name in taken:
                    name, n = f"{base} ({n})", n + 1
                iid = self.tree.insert("", "end", values=(name, case.version.split("-")[0], f"{end:.0f}초"))
                self.cases.append(dict(case=case, name=name, end=end, iid=iid))
            if loaded and first and then is None:
                self._first_times(loaded[0][2])
            self._sync_surfaces()
            self.say("\n".join(problems) if problems else f"결과 {len(loaded)}개를 불러왔습니다.", bool(problems))
            if loaded and first:
                self.tree.selection_set(self.cases[0]["iid"])
            if then:
                then()
            self.changed()
        self.worker.submit(work, done)

    def _first_times(self, end):
        times = [t for t in (60, 120, 180) if t <= end + 1]
        self.v["times"].set(", ".join(f"{t}" for t in times) or f"{end:.0f}")

    def current(self):
        chosen = self.tree.selection()
        return next((c for c in self.cases if chosen and c["iid"] == chosen[0]), self.cases[0] if self.cases else None)

    def rename_case(self):
        c = self.current()
        if not c:
            return
        win = tk.Toplevel(self)
        win.title("그림에 적을 이름")
        win.transient(self)
        entry = ttk.Entry(win, width=44)
        entry.insert(0, c["name"])
        entry.pack(padx=self.px(12), pady=self.px(12))

        def ok(*_):
            name = entry.get().strip()
            if not name or any(o is not c and o["name"] == name for o in self.cases):
                return messagebox.showwarning(APP, "비어 있거나 이미 쓰는 이름입니다.", parent=win)
            c["name"] = name
            self.tree.set(c["iid"], "name", name)
            win.destroy()
            self.changed()
        ttk.Button(win, text="확인", command=ok).pack(pady=(0, self.px(12)))
        entry.bind("<Return>", ok)
        entry.focus_set()
        entry.select_range(0, "end")
        win.grab_set()

    def remove_case(self):
        c = self.current()
        if c:
            self.cases.remove(c)
            self.tree.delete(c["iid"])
            if self.cases:
                self.tree.selection_set(self.cases[0]["iid"])
            else:
                self.ticket += 1
                self.shown = None
                self.canvas.delete("all")
            self._sync_surfaces()

    def _case_selected(self):
        c = self.current()
        if not c:
            return
        quantities = c["case"].quantities()
        self.quantity_map = {self._quantity_label(q, c["case"].unit(q)): q for q in quantities}
        self.quantity_box.configure(values=list(self.quantity_map))
        chosen = self.quantity()
        if chosen not in quantities:
            chosen = "VELOCITY" if "VELOCITY" in quantities else quantities[0]
        self.v["quantity"].set(next(k for k, q in self.quantity_map.items() if q == chosen))
        self._quantity_selected()
        self._sync_points()

    @staticmethod
    def _quantity_label(q, unit):
        label = fg.preset_for(q, unit).label
        return q if label == q else f"{label}  [{q}]"

    def quantity(self):
        return getattr(self, "quantity_map", {}).get(self.v["quantity"].get(), self.saved_quantity)

    def plane(self):
        return next((p for label, p in self.planes if label == self.v["plane"].get()), None)

    def _quantity_selected(self):
        q, case, old = self.quantity(), self.current()["case"], self.plane()
        if q != self.saved_quantity:
            self._swap_colors(q, case)
        self._list_planes(q, (old.axis, old.pos) if old else (2, 1.8))
        self.changed()

    def _list_planes(self, quantity, wanted):
        names = {2: "평면도 Z = {:.2f} m", 0: "세로 단면 X = {:.2f} m", 1: "세로 단면 Y = {:.2f} m"}
        self.planes = [(names[p.axis].format(p.pos), p) for p in self.current()["case"].planes(quantity)]
        self.plane_box.configure(values=[label for label, _ in self.planes])
        best = min(self.planes, key=lambda q: (q[1].axis != wanted[0], abs(q[1].pos - wanted[1])))
        self.v["plane"].set(best[0])

    COLOR_KEYS = ("vmin", "vmax", "cmap", "threshold", "reverse")

    def _swap_colors(self, q, case):
        """물리량을 바꾸면 색 설정도 그 물리량의 것으로 바꿉니다. 전에 고친 값이 있으면 그것을 씁니다."""
        if self.saved_quantity:
            self.color_memory[self.saved_quantity] = {k: self.v[k].get() for k in self.COLOR_KEYS}
        self.saved_quantity = q
        p = fg.preset_for(q, case.unit(q))
        values = self.color_memory.get(q) or dict(
            vmin="" if p.vmin is None else f"{p.vmin:g}", vmax="" if p.vmax is None else f"{p.vmax:g}", cmap=p.cmap,
            threshold="" if p.threshold is None else f"{p.threshold:g}", reverse=p.reverse)
        for k, value in values.items():
            self.v[k].set(value)

    def _sync_times(self):
        try:
            times = [f"{t:g}" for t in self._times()]
        except ValueError:
            return
        self.time_box.configure(values=times)
        if self.preview_time.get() not in times:
            self.preview_time.set(times[0])

    def _step_time(self, d):
        times = list(self.time_box["values"])
        if times:
            n = times.index(self.preview_time.get()) if self.preview_time.get() in times else 0
            self.preview_time.set(times[max(0, min(len(times) - 1, n + d))])
            self.changed()

    def _sync_surfaces(self):
        used = {}
        for c in self.cases:
            for name, (vents, obsts) in c["case"].surface_usage().items():
                old = used.get(name, (0, 0))
                used[name] = (old[0] + vents, old[1] + obsts)
        self.surf_tree.delete(*self.surf_tree.get_children())
        solid = (fg.ROLES[fg.WALL], fg.ROLES[fg.COLUMN])
        role = {name: self.roles.get(name) or fg.guess_role(name) for name in used}
        for name, (_, obsts) in used.items():
            if not obsts and role[name] in solid:                # VENT에만 쓰인 SURF는 벽으로 그릴 것이 없습니다
                role[name] = fg.NO_ROLE
        order = [*fg.ROLES, fg.NO_ROLE]
        for name in sorted(used, key=lambda s: (order.index(role[s]), s)):
            self.surf_tree.insert("", "end", iid=name, values=(name, f"{used[name][0]} / {used[name][1]}", role[name]))

    def _set_role(self, role):
        only_vent = []
        for name in self.surf_tree.selection():
            if role in (fg.ROLES[fg.WALL], fg.ROLES[fg.COLUMN]) and self.surf_tree.set(name, "count").endswith("/ 0"):
                only_vent.append(name)
                continue
            self.roles[name] = role
            self.surf_tree.set(name, "role", role)
        if only_vent:
            messagebox.showinfo(APP, "벽과 기둥은 OBST에만 쓸 수 있습니다.\n"
                                     f"VENT에만 쓰인 SURF라 바꾸지 않았습니다: {', '.join(only_vent)}", parent=self)
        self.changed()

    def _sync_points(self):
        c = self.current()
        if not c or not hasattr(self, "point_note"):
            return
        words = [w.strip().lower() for w in self.v["point_words"].get().split(",") if w.strip()]
        names = list(dict.fromkeys(n for n, _ in c["case"].devices))
        hit = [n for n in names if any(w in n.lower() for w in words)]
        some = ", ".join((hit or names)[:6])
        if hit:
            note = f"측정점(DEVC) {len(names)}개 가운데 {len(hit)}개 표시: {some}"
        else:
            note = f"이름에 이 글자가 든 측정점이 없습니다. 있는 이름: {some}" if names else "이 결과에는 측정점(DEVC)이 없습니다."
        self.point_note.configure(text=note)

    # ---------------------------------------------------------------- 설정 모으기
    def _number(self, name, label, blank=False, low=None):
        s = self.v[name].get().strip()
        if not s and blank:
            return None
        try:
            value = float(s)
        except ValueError:
            raise ValueError(f"{label}: 숫자를 적어 주세요.") from None
        if not np.isfinite(value) or (low is not None and value < low):
            raise ValueError(f"{label}: {low:g} 이상이어야 합니다." if low is not None else f"{label}: 숫자를 적어 주세요.")
        return value

    def _times(self):
        try:
            times = [float(s) for s in self.v["times"].get().replace("초", " ").replace(",", " ").split()]
        except ValueError:
            times = []
        if not times or min(times) < 0:
            raise ValueError("시각: 60, 120, 180처럼 적어 주세요.")
        return list(dict.fromkeys(times))

    def settings(self):
        """화면 값을 Settings로 바꿉니다. 잘못된 값이 있으면 ValueError."""
        v, num = self.v, self._number
        q, plane = self.quantity(), self.plane()
        if not self.cases or q is None or plane is None:
            raise ValueError("먼저 FDS 결과를 불러오세요.")
        lo, hi = num("vmin", "색 범위"), num("vmax", "색 범위")
        if lo >= hi:
            raise ValueError("색 범위: 왼쪽 값이 오른쪽 값보다 작아야 합니다.")
        zoom = [num(f"zoom{n}", "확대 영역", blank=True) for n in range(4)]
        view = VIEWS[v["view"].get()]
        if view != "full":
            if None in zoom:
                raise ValueError("확대 영역: 미리보기에서 마우스로 끌어 고르거나 값을 적어 주세요.")
            if zoom[0] >= zoom[1] or zoom[2] >= zoom[3]:
                raise ValueError("확대 영역: 왼쪽 값이 오른쪽 값보다 작아야 합니다.")
        spacing, arrow_speed = num("spacing", "화살표 간격", True, 0.01), num("arrow_speed", "최대 길이 풍속", True, 0.001)
        columns = num("columns", "한 줄에 놓을 장수", True, 1)
        width, dpi, size = num("width", "그림 가로", low=5), num("dpi", "해상도", low=50), num("font_size", "글자 크기", low=4)
        if width > 100 or dpi > 1200:
            raise ValueError("그림 가로는 100 cm, 해상도는 1200 dpi까지 적을 수 있습니다.")
        return fg.Settings(
            quantity=q, axis=plane.axis, pos=plane.pos, times=self._times(), average=num("average", "앞뒤 평균", low=0),
            vmin=lo, vmax=hi, cmap=v["cmap"].get(), reverse=v["reverse"].get(), threshold=num("threshold", "기준선", True),
            arrows=v["arrows"].get(), spacing=spacing, min_speed=num("min_speed", "최소 풍속", low=0), arrow_speed=arrow_speed,
            walls=v["walls"].get(), roles=dict(self.roles),
            role_labels=[v[f"label{n}"].get() for n in range(len(fg.ROLES))],
            role_colors=[v[f"color{n}"].get() for n in range(len(fg.ROLES))],
            depth=[num("depth0", "표시 범위", True), num("depth1", "표시 범위", True)], point_words=v["point_words"].get(),
            view=view, zoom=None if None in zoom else zoom, show_title=v["show_title"].get(), title=v["title"].get(),
            width=width, dpi=int(dpi), font_size=size, formats=[k for k in ("png", "pdf", "svg") if v[k].get()],
            layout=LAYOUTS[v["layout"].get()], columns=int(columns) if columns else None)

    def apply_settings(self, st):
        """저장해 둔 Settings를 화면에 되돌립니다."""
        def show(value):
            return "" if value is None else f"{value:g}"
        texts = dict(times=", ".join(show(t) for t in st.times), average=show(st.average), vmin=show(st.vmin), vmax=show(st.vmax),
                     cmap=st.cmap, threshold=show(st.threshold), spacing=show(st.spacing), min_speed=show(st.min_speed),
                     arrow_speed=show(st.arrow_speed), depth0=show(st.depth[0]),
                     depth1=show(st.depth[1]), point_words=st.point_words, title=st.title, width=show(st.width),
                     dpi=show(st.dpi), font_size=show(st.font_size), columns=show(st.columns),
                     view=next(k for k, x in VIEWS.items() if x == st.view),
                     layout=next(k for k, x in LAYOUTS.items() if x == st.layout))
        texts.update({f"zoom{n}": show(z) for n, z in enumerate(st.zoom or [None] * 4)})
        texts.update({f"label{n}": s for n, s in enumerate(st.role_labels)})
        texts.update({f"color{n}": s for n, s in enumerate(st.role_colors)})
        flags = dict(reverse=st.reverse, arrows=st.arrows, walls=st.walls, show_title=st.show_title,
                     **{k: k in st.formats for k in ("png", "pdf", "svg")})
        for k, value in {**texts, **flags}.items():
            self.v[k].set(value)

    # ---------------------------------------------------------------- 미리보기
    def changed(self, *_):
        """값이 바뀌면 잠시 기다렸다가 한 번만 다시 그립니다."""
        if self.timer:
            self.after_cancel(self.timer)
        self.timer = self.after(350, self.preview)

    def preview(self):
        self.timer = None
        c = self.current()
        if not c or self.busy:
            return
        if not self.v["vmin"].get().strip() and not self.v["vmax"].get().strip():
            return self.fit_range()
        try:
            st = self.settings()
        except ValueError as e:
            return self.say(str(e), True)
        self.ticket += 1
        ticket, size = self.ticket, (max(self.canvas.winfo_width() - 16, 200), max(self.canvas.winfo_height() - 16, 200))
        times = [float(self.preview_time.get())] if self.preview_time.get() else st.times[:1]
        jobs = [(c["case"], c["name"], t) for t in times]
        if st.layout == "grid":
            jobs = [(o["case"], o["name"], t) for o in self.cases for t in st.times]
        self.readout.configure(text="그리는 중...")

        def work():
            if ticket != self.ticket:                            # 그 사이 값이 또 바뀌었으면 건너뜁니다
                return None
            shots = [fg.load_shot(case, name, st, t) for case, name, t in jobs]
            fig, placed, _ = fg.render(shots, st)
            dpi = min(size[0] / fig.get_figwidth(), size[1] / fig.get_figheight())
            data = io.BytesIO()
            fig.savefig(data, format="png", dpi=dpi)
            spots = [(ax.get_position().bounds, box, shot) for ax, box, shot in placed]
            return data.getvalue(), spots, [w for s in shots for w in s.warnings], st

        def done(value, error):
            if ticket != self.ticket:
                return
            self.readout.configure(text="")
            if error:
                return self.say(error, True)
            if value is None:
                return
            data, spots, warnings, used = value
            self.image = tk.PhotoImage(master=self, data=data)
            self.canvas.delete("all")
            x = (self.canvas.winfo_width() - self.image.width()) // 2
            y = (self.canvas.winfo_height() - self.image.height()) // 2
            self.canvas.create_image(x, y, image=self.image, anchor="nw")
            self.shown = (x, y, self.image.width(), self.image.height(), spots, used)
            self.say("\n".join(dict.fromkeys(warnings)) or "마우스를 올리면 값이 보이고, 끌면 확대할 영역을 고릅니다.", bool(warnings))
        self.worker.submit(work, done)

    def _locate(self, x, y, keep=None):
        """화면 좌표를 도면 좌표로 바꿉니다. (몇 번째 그림, 가로, 세로) 또는 None."""
        if not self.shown:
            return None
        x0, y0, w, h, spots, _ = self.shown
        u, v = (x - x0) / w, 1 - (y - y0) / h
        for n, ((left, low, width, height), box, _) in enumerate(spots):
            inside = left <= u <= left + width and low <= v <= low + height
            if (inside and keep is None) or keep == n:
                s, t = np.clip([(u - left) / width, (v - low) / height], 0, 1)
                return n, box[0] + s * (box[1] - box[0]), box[2] + t * (box[3] - box[2])
        return None

    def _hover(self, e):
        spot = self._locate(e.x, e.y)
        if not spot:
            return self.readout.configure(text="")
        n, a, b = spot
        shot, st = self.shown[4][n][2], self.shown[5]
        names = ["XYZ"[k] for k in IN_PLANE[shot.plane.axis]]
        p = fg.preset_for(st.quantity, shot.case.unit(st.quantity))
        text = f"{names[0]} {a:.2f} m   {names[1]} {b:.2f} m"
        for f in reversed(shot.fields):
            if f.a[0] <= a <= f.a[-1] and f.b[0] <= b <= f.b[-1]:
                i = min(np.searchsorted(f.a, a, side="right") - 1, len(f.a) - 2)
                j = min(np.searchsorted(f.b, b, side="right") - 1, len(f.b) - 2)
                text += f"   {p.label} {f.cells[i, j]:.4g} {p.unit}"
                break
        self.readout.configure(text=text)

    def _drag_start(self, e):
        self.drag = (e.x, e.y, self._locate(e.x, e.y))

    def _drag_move(self, e):
        if self.drag[2]:
            self.canvas.delete("drag")
            self.canvas.create_rectangle(self.drag[0], self.drag[1], e.x, e.y, outline="#111111", width=2, dash=(4, 2), tags="drag")

    def _drag_end(self, e):
        self.canvas.delete("drag")
        x, y, start = self.drag
        if not start or abs(e.x - x) < 8 or abs(e.y - y) < 8:
            return
        _, a, b = self._locate(e.x, e.y, keep=start[0])
        ends = sorted((start[1], a)) + sorted((start[2], b))
        for n, value in enumerate(ends):
            self.v[f"zoom{n}"].set(f"{value:.1f}" if max(ends[1] - ends[0], ends[3] - ends[2]) > 5 else f"{value:.2f}")
        if self.v["view"].get() == "전체":
            self.v["view"].set("전체 + 확대")

    def fit_range(self):
        """적어 둔 시각과 불러온 결과 전체를 보고 색 범위를 정합니다."""
        if not self.cases:
            return
        old = self.v["vmin"].get(), self.v["vmax"].get()
        try:
            if not all(s.strip() for s in old):
                self.v["vmin"].set("0")
                self.v["vmax"].set("1")
            st = self.settings()
        except ValueError as e:
            return self.say(str(e), True)
        jobs = [(c["case"], c["name"], t) for c in self.cases for t in st.times]
        st.arrows = False
        self.say("결과 값을 살펴보는 중...")

        def work():
            shots = []
            for case, name, t in jobs:
                if st.quantity in case.quantities():
                    shots.append(fg.load_shot(case, name, st, t))
            return fg.auto_range(shots, st)

        def done(value, error):
            if error:
                return self.say(error, True)
            if self.quantity() == st.quantity:
                self.v["vmin"].set(f"{value[0]:g}")
                self.v["vmax"].set(f"{value[1]:g}")
        self.worker.submit(work, done)

    # ---------------------------------------------------------------- 저장
    def _pick_outdir(self):
        folder = filedialog.askdirectory(parent=self, title="그림을 저장할 폴더")
        if folder:
            self.v["outdir"].set(folder)

    def export(self):
        if self.busy:
            self.stop = True
            return self.say("지금 그리는 그림까지만 저장하고 멈춥니다...")
        try:
            st = self.settings()
            if not st.formats:
                raise ValueError("형식: PNG, PDF, SVG 가운데 하나는 골라 주세요.")
            if not self.v["outdir"].get().strip():
                raise ValueError("저장할 폴더를 골라 주세요.")
        except ValueError as e:
            return messagebox.showwarning(APP, str(e), parent=self)
        outdir = Path(self.v["outdir"].get().strip())
        cases = [(c["case"], c["name"]) for c in self.cases]
        groups = [[(case, name, t)] for case, name in cases for t in st.times]
        if st.layout == "grid":
            groups = [[(case, name, t) for case, name in cases for t in st.times]]
        self.busy, self.stop = True, False
        self.save_button.configure(text="중지")
        answer = queue.Queue()

        def ask(path):
            """이미 있는 파일을 처음 만났을 때 한 번만 묻습니다."""
            def show(*_):
                answer.put(messagebox.askyesnocancel(APP, f"같은 이름의 파일이 이미 있습니다.\n{path.name}\n\n예: 덮어쓰기\n"
                                                          "아니요: 이름 뒤에 번호를 붙여 새로 저장\n취소: 그만두기", parent=self))
            self.worker.results.put((show, None, None))
            return answer.get()

        def work():
            outdir.mkdir(parents=True, exist_ok=True)
            saved, notes, names, overwrite = [], [], set(), None
            for k, group in enumerate(groups):
                if self.stop:
                    notes.append(f"중지해서 {len(groups)}장 가운데 {k}장까지만 처리했습니다.")
                    break
                self.worker.results.put((lambda *_, k=k: self.say(f"그리는 중... {k + 1} / {len(groups)}"), None, None))
                try:
                    shots = [fg.load_shot(case, name, st, t) for case, name, t in group]
                    notes += [w for s in shots for w in s.warnings]
                    name = fg.file_name(shots, st)
                    if name in names:                            # 끝 시각을 넘는 시각들이 같은 그림이 된 경우
                        continue
                    names.add(name)
                    paths = [outdir / f"{name}.{ext}" for ext in st.formats]
                    if any(p.exists() for p in paths):
                        if overwrite is None:
                            overwrite = ask(next(p for p in paths if p.exists()))
                            if overwrite is None:
                                notes.append("그만두었습니다.")
                                break
                        if not overwrite:
                            n = 2
                            while any((outdir / f"{name} ({n}).{ext}").exists() for ext in st.formats):
                                n += 1
                            paths = [outdir / f"{name} ({n}).{ext}" for ext in st.formats]
                    fig, _, _ = fg.render(shots, st)
                    for path in paths:
                        fig.savefig(path, dpi=st.dpi)
                        saved.append(path)
                except (FdsError, OSError) as e:
                    notes.append(str(e))
            return saved, list(dict.fromkeys(notes))

        def done(value, error):
            self.busy = False
            self.save_button.configure(text="그림 저장")
            self.changed()                                       # 저장하는 동안 바뀐 값이 있으면 미리보기에 반영
            if error:
                self.say(error, True)
                return messagebox.showerror(APP, error, parent=self)
            saved, notes = value
            message = f"파일 {len(saved)}개를 저장했습니다.\n{outdir}" if saved else "저장한 파일이 없습니다."
            if notes:
                message += "\n\n확인할 점\n" + "\n".join(f"- {n}" for n in notes[:12])
                message += f"\n- 이 밖에 {len(notes) - 12}건" if len(notes) > 12 else ""
            self.say(message.replace("\n\n", "\n"), bool(notes))
            if saved and hasattr(os, "startfile"):
                if messagebox.askyesno(APP, message + "\n\n폴더를 열까요?", parent=self):
                    os.startfile(outdir)
            else:
                messagebox.showinfo(APP, message, parent=self)
        self.worker.submit(work, done)

    # ---------------------------------------------------------------- 작업 파일
    def save_project(self):
        try:
            st = self.settings()
        except ValueError as e:
            return messagebox.showwarning(APP, str(e), parent=self)
        path = filedialog.asksaveasfilename(parent=self, title="작업 저장", defaultextension=".json",
                                            filetypes=[("FDS 삽도 작업", "*.json")])
        if path:
            data = dict(program="fds_sapdo", cases=[dict(path=c["case"].path, name=c["name"]) for c in self.cases],
                        settings=st.to_dict(), outdir=self.v["outdir"].get())
            try:
                Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError as e:
                return messagebox.showerror(APP, str(e), parent=self)
            self.say(f"작업을 저장했습니다: {path}")

    def open_project(self):
        path = filedialog.askopenfilename(parent=self, title="작업 열기", filetypes=[("FDS 삽도 작업", "*.json")])
        if path:
            self.read_project(path)

    def read_project(self, path):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            if data["program"] != "fds_sapdo":
                raise KeyError("program")
            st = fg.Settings.from_dict(data["settings"])
            items = [(c["path"], c["name"]) for c in data["cases"]]
        except (OSError, ValueError, KeyError, TypeError) as e:
            return messagebox.showerror(APP, f"작업 파일을 읽지 못했습니다.\n{e}", parent=self)
        for c in self.cases:
            self.tree.delete(c["iid"])
        self.cases, self.roles, self.color_memory = [], dict(st.roles), {}
        self.v["outdir"].set(data.get("outdir") or self.v["outdir"].get())
        self.v["quantity"].set("")
        self.saved_quantity = st.quantity
        self.apply_settings(st)

        def then():
            if not self.cases:
                return
            self.update_idletasks()                              # 목록 선택이 먼저 처리되게 합니다
            self._case_selected()
            if self.quantity() == st.quantity:
                self._list_planes(st.quantity, (st.axis, st.pos))
        self.load_cases(items, then)


def main():
    if sys.platform == "win32":
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)       # 고해상도 화면에서 글자가 흐려지지 않게
        except (AttributeError, OSError):
            pass
    app = App()
    paths = [a for a in sys.argv[1:] if os.path.exists(a)]        # .smv나 작업 파일을 프로그램 위로 끌어다 놓은 경우
    if paths and paths[0].lower().endswith(".json"):
        app.read_project(paths[0])
    elif paths:
        app.load_cases([(q, None) for p in paths for q in (find_smv(p) if os.path.isdir(p) else [p])])
    app.mainloop()


if __name__ == "__main__":
    main()
