"""Workspace shell; App owns capture and translation state."""
import tkinter as tk
import ui_kit as UK
import modes as MD

def fit_initial_window(root):
    """Fit the first window inside the available desktop, including its taskbar."""
    width, height = root.winfo_screenwidth(), root.winfo_screenheight()
    try:
        import ctypes
        from ctypes import wintypes
        area = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0):
            width, height = area.right - area.left, area.bottom - area.top
    except (AttributeError, OSError):
        pass
    # 屏幕尺寸是物理像素，窗口目标尺寸按逻辑像素给出再换算
    px = UK.px
    usable_width, usable_height = max(px(640), width - px(32)), max(px(480), height - px(64))
    root.minsize(min(px(1000), usable_width), min(px(640), usable_height))
    root.geometry(f'{min(px(1280), usable_width)}x{min(px(820), usable_height)}')

def lang_names():
    """{语言代码: 中文名}；翻译模块不可用时只留中英两项，控件照常能画。"""
    try:
        from translator import LANG_NAME
        return LANG_NAME
    except Exception:
        return {"zh": "中文", "en": "英语"}


def lang_hints():
    """语言选择器的 (右侧小字, 搜索别名)；翻译模块不可用时都为空。"""
    try:
        from translator import LANG_HINT, LANG_KEYS
        return dict(hints=LANG_HINT, keywords=LANG_KEYS)
    except Exception:
        return {}


def tcfg_pair(tcfg):
    return (getattr(tcfg, "lang_a", "zh"), getattr(tcfg, "lang_b", "en"))


def topic_choices(tcfg):
    """{显示名: 主题 key}；重名的主题在名字后标上 key 以便区分。"""
    from collections import Counter
    from translator import all_topics
    topics = all_topics(tcfg)
    counts = Counter(t.get('name') or k for k, t in topics.items())
    choices = {}
    for key, topic in topics.items():
        name = topic.get('name') or key
        label = name if counts[name] == 1 else f'{name} [{key}]'
        while label in choices:
            label += f' [{key}]'
        choices[label] = key
    return choices


def refresh_topic(self):
    choices = topic_choices(self.tcfg)
    self._topic_choices = choices
    select = self.topic_select
    select.options = list(choices)
    select.value = next((label for label, key in choices.items() if key == self.tcfg.topic),
                        self._translation_topic_name())
    select._paint()


def project_options(tcfg):
    """实时会议项目选择器选项：未分组 + 已建项目 + 新建入口。"""
    names = []
    for item in (getattr(tcfg, "projects", None) or []):
        s = str(item or "").strip()
        if s and s not in names:
            names.append(s)
    cur = (getattr(tcfg, "active_project", "") or "").strip()
    if cur and cur not in names:
        names.append(cur)
    return ["未分组"] + names + ["+ 新建项目…"]


def refresh_project(self):
    select = getattr(self, "project_select", None)
    if select is None or not select.winfo_exists():
        return
    select.options = project_options(self.tcfg)
    cur = (getattr(self.tcfg, "active_project", "") or "").strip()
    select.value = cur if cur else "未分组"
    select._paint()

NAV = [("实时会议", "live", "show_live", "Ctrl+1"),
       ("历史会议", "history", "open_history", "Ctrl+2"),
       ("设置", "settings", "open_settings", "Ctrl+,")]


def build_nav(self, parent):
    """方案 C 融合侧栏：品牌 + 会议源切换 + 主导航 + 最近会议快速列表 + 帮助/版本。"""
    from PIL import ImageTk
    import brand
    nav = tk.Frame(parent, bg=UK.C.N100, width=204)
    nav.pack(side="left", fill="y")
    nav.pack_propagate(False)
    # 右侧 1px 细分隔线
    tk.Frame(parent, bg=UK.C.LINE, width=1).pack(side="left", fill="y")

    head = tk.Frame(nav, bg=UK.C.N100)
    head.pack(fill="x", padx=14, pady=(16, 10))
    self._brand_img = ImageTk.PhotoImage(brand.render(UK.px(24)), master=nav)
    tk.Label(head, image=self._brand_img, bg=UK.C.N100).pack(side="left")
    tk.Label(head, text="TeamSub", font=UK.F_HEAD, bg=UK.C.N100,
             fg=UK.C.TEXT).pack(side="left", padx=(8, 0))
    try:
        from teamsub import APP_VERSION
    except ImportError:
        APP_VERSION = ""
    if APP_VERSION:
        tk.Label(head, text=f"v{APP_VERSION}", font=UK.F_MINI,
                 bg=UK.C.N100, fg=UK.C.T3).pack(side="right")

    # 会议源切换直接置顶侧栏，释放右侧顶栏空间
    src_row = tk.Frame(nav, bg=UK.C.N100)
    src_row.pack(fill="x", padx=12, pady=(0, 12))
    self.mode_sw = UK.ModeSwitch(src_row, modes=MD.all_modes(), value=self.mode,
                                 command=self.set_mode,
                                 on_blocked=self.on_mode_blocked,
                                 bg=UK.C.N100)
    self.mode_sw.pack(anchor="w")
    self.btn_open_web = UK.Pill(
        src_row, "打开网页端", self.open_teams_web,
        kind="secondary", height=30, padx=10, bg=UK.C.N100,
        font=(UK.FAMILY, 9), tooltip="启动防休眠 Teams 网页会议窗口（全屏遮挡不中断）",
    )
    if self.mode == "teams_web":
        self.btn_open_web.pack(fill="x", pady=(8, 0))

    self.nav_buttons = {}
    font = (UK.FAMILY, 10)
    for label, icon, action, key in NAV:
        btn = UK.Pill(nav, label, getattr(self, action),
                      kind="selected" if label == "实时会议" else "ghost",
                      height=36, padx=10, bg=UK.C.N100, font=font, align="left",
                      icon=icon, icon_size=16, tooltip=key)
        btn.pack(fill="x", padx=10, pady=2)
        self.nav_buttons[label] = btn

    # 底部帮助入口先占位，中间留给「最近会议」快速切换区
    help_btn = UK.Pill(nav, "帮助", self.show_help, kind="ghost", height=36, padx=10,
                       bg=UK.C.N100, font=font, align="left", icon="help", icon_size=16,
                       tooltip="F1")
    help_btn.pack(side="bottom", fill="x", padx=10, pady=(4, 12))
    self.nav_buttons["帮助"] = help_btn

    tk.Frame(nav, bg=UK.C.LINE, height=1).pack(fill="x", padx=14, pady=(10, 8))
    recent_head = tk.Frame(nav, bg=UK.C.N100)
    recent_head.pack(fill="x", padx=14, pady=(0, 6))
    tk.Label(recent_head, text="最近会议", font=UK.F_MINI,
             bg=UK.C.N100, fg=UK.C.T3, anchor="w").pack(side="left")
    self.recent_box = tk.Frame(nav, bg=UK.C.N100)
    self.recent_box.pack(fill="both", expand=True, padx=10)
    self.root.after(200, lambda: refresh_recent(self))
    return nav


def refresh_recent(self):
    """异步刷新左侧栏「最近会议」快捷列表（最多 6 场），不阻塞界面。"""
    box = getattr(self, "recent_box", None)
    if box is None or not box.winfo_exists():
        return
    try:
        from teamsub import CAPTION_DIR
        import meeting_repository as MR
    except Exception:
        return

    def load():
        sessions, _ = MR.list_sessions(CAPTION_DIR)
        return sessions[:6]

    def apply(sessions):
        if not box.winfo_exists():
            return
        for w in box.winfo_children():
            w.destroy()
        if not sessions:
            tk.Label(box, text="暂无历史记录", font=UK.F_MINI,
                     bg=UK.C.N100, fg=UK.C.T3, anchor="w").pack(fill="x", padx=6, pady=4)
            return
        for s in sessions:
            item = tk.Frame(box, bg=UK.C.N100, padx=8, pady=6, cursor="hand2")
            item.pack(fill="x", pady=1)
            title = UK.fit_text(s.title or "未命名会议", UK.F_MINI, 162)
            # 简化日期为 MM-DD HH:MM · N 条
            short_t = s.started_label[-11:] if len(s.started_label) >= 11 else s.started_label
            meta = f"{short_t} · {s.count} 条"
            l1 = tk.Label(item, text=title, font=UK.F_MINI, bg=UK.C.N100,
                          fg=UK.C.TEXT, anchor="w", cursor="hand2")
            l1.pack(fill="x")
            l2 = tk.Label(item, text=meta, font=UK.F_TIME, bg=UK.C.N100,
                          fg=UK.C.T3, anchor="w", cursor="hand2")
            l2.pack(fill="x")

            def _open(_e=None, session=s):
                if getattr(self, "_sheet_open", False) and not self._allow_leave_sheet():
                    return
                import frontend_views as FV
                self.background(
                    lambda: MR.merge_sessions([session.path]),
                    lambda recs: FV.view_history(self, session, recs),
                )

            def _hover(on, frame=item, a=l1, b=l2):
                bg = UK.C.N150 if on else UK.C.N100
                frame.configure(bg=bg)
                a.configure(bg=bg)
                b.configure(bg=bg)

            for w in (item, l1, l2):
                w.bind("<Button-1>", _open)
                w.bind("<Enter>", lambda _e, fn=_hover: fn(True))
                w.bind("<Leave>", lambda _e, fn=_hover: fn(False))

    self.background(load, apply, lambda _e: None)


def build(self):
    root = self.root
    m = MD.get(self.mode) or MD.get(MD.DEFAULT_MODE)
    root.title(f"TeamSub · {m['short']} 实时字幕")
    if not getattr(self, "_built_once", False):
        fit_initial_window(root)
    self._built_once = True
    root.configure(bg=UK.C.N50)

    self.f_ui, self.f_ui_b = UK.F_UI, UK.F_HEAD
    self.f_small, self.f_mono, self.f_body = UK.F_SMALL, UK.F_BODY, UK.F_BODY
    self.var_pin = tk.BooleanVar(value=self.pinned)
    self.var_simplify = tk.BooleanVar(value=self.simplify)

    build_nav(self, root)
    # 右侧主区：实时会议页与内推层（历史/设置/帮助…）互为覆盖关系，
    # 内推层盖住整个主区，页面标题与导航始终一致。
    self.main_area = tk.Frame(root, bg=UK.C.N50)
    self.main_area.pack(side="left", fill="both", expand=True)
    r = self.live_page = tk.Frame(self.main_area, bg=UK.C.N50)
    r.pack(fill="both", expand=True)
    # ---------- 顶栏（单层精简：会议名 + 状态 ｜ 翻译开关 + 更多 + 导出） ----------
    head = tk.Frame(r, bg=UK.C.N50)
    head.pack(fill="x", padx=20, pady=(14, 10))

    lt = tk.Frame(head, bg=UK.C.N50)
    lt.pack(side="left")
    self.lbl_meeting = tk.Label(lt, text=self._meeting_txt, bg=UK.C.N50,
                                fg=UK.C.TEXT, font=UK.F_HEAD)
    self.lbl_meeting.pack(side="left")
    self.status = UK.StatusPill(lt, "连接中", bg=UK.C.N50)
    self.status.pack(side="left", padx=(10, 0))

    rt = tk.Frame(head, bg=UK.C.N50)
    rt.pack(side="right")
    self.btn_export = UK.Pill(rt, "导出整场会议", self.export, kind="primary", height=34,
                              icon="export", tooltip="Ctrl+E")
    self.btn_export.pack(side="right", padx=(8, 0))
    self.btn_more = UK.Pill(rt, "", self._open_menu, kind="ghost", height=34, padx=10,
                            icon="more", icon_size=18, tooltip="更多")
    self.btn_more.pack(side="right", padx=(4, 0))
    tr_box = tk.Frame(rt, bg=UK.C.N50)
    tr_box.pack(side="right", padx=(0, 6))
    self.lbl_tr = tk.Label(tr_box, text="翻译", bg=UK.C.N50,
                           fg=UK.C.TEXT if self.trans_on else UK.C.SUB,
                           font=UK.F_SMALL, cursor="hand2")
    self.lbl_tr.pack(side="left", padx=(0, 8))
    self.sw_tr = UK.Switch(tr_box, value=bool(self.trans_on),
                           command=lambda _v: self.toggle_translate(), bg=UK.C.N50)
    self.sw_tr.pack(side="left")
    self.lbl_tr.bind("<Button-1>", lambda _e: self.sw_tr.toggle())
    UK.Tooltip(self.sw_tr, "开启或关闭实时翻译")

    # ---------- 检索 + 项目 + 主题 + 翻译方向 ----------
    bar = tk.Frame(r, bg=UK.C.N50)
    bar.pack(fill="x", padx=20, pady=(0, 10))
    self.search = UK.SearchBox(bar, width=168, placeholder="搜索字幕或发言人",
                               on_change=self.apply_search, bg=UK.C.N50)
    self.search.pack(side="left")
    self.seg = UK.DirectionPicker(bar, lang_names(), self.tcfg.mode, tcfg_pair(self.tcfg),
                                  command=self.on_mode_pick, bg=UK.C.N50, select_w=84,
                                  **lang_hints())
    self.seg.pack(side="right")

    proj_slot = tk.Frame(bar, bg=UK.C.N50)
    proj_slot.pack(side="left", padx=(10, 0))
    tk.Label(proj_slot, text="项目", font=UK.F_MINI, bg=UK.C.N50,
             fg=UK.C.SUB).pack(side="left", padx=(0, 6))
    self.project_select = UK.SearchSelect(proj_slot, [], command=self.on_project_pick, pop_w=200,
                                          height=36, width=124, bg=UK.C.N50, font=UK.F_SMALL)
    self.project_select.pack(side="left")
    refresh_project(self)

    # 常驻上下文只读取已保存的配置，浏览设置草稿不会改变这里。
    topic_slot = tk.Frame(bar, bg=UK.C.N50)
    topic_slot.pack(side="left", padx=(10, 8))
    tk.Label(topic_slot, text="主题", font=UK.F_MINI, bg=UK.C.N50,
             fg=UK.C.SUB).pack(side="left", padx=(0, 6))
    self.topic_select = UK.SearchSelect(topic_slot, [], command=self.on_topic_pick, pop_w=220,
                                   height=36, width=136, bg=UK.C.N50, font=UK.F_SMALL)
    self.topic_select.pack(side="left")
    refresh_topic(self)

    # 长名称可通过悬停或键盘聚焦查看全称；提示随控件销毁而销毁。
    tip = {"window": None, "after": None}
    def hide_topic_tip(event=None):
        if tip["after"] is not None:
            self.root.after_cancel(tip["after"])
            tip["after"] = None
        if tip["window"] is not None:
            tip["window"].destroy()
            tip["window"] = None
    def show_topic_tip():
        tip["after"] = None
        if not self.topic_select.winfo_exists() or self.topic_select._pop is not None:
            return
        win = tip["window"] = tk.Toplevel(self.topic_select)
        win.overrideredirect(True)
        tk.Label(win, text=self._translation_topic_name(),
                 bg=UK.C.N100, fg=UK.C.TEXT, font=UK.F_SMALL, padx=12, pady=8,
                 wraplength=360, justify="left").pack()
        win.update_idletasks()
        x = min(self.topic_select.winfo_rootx(),
                self.root.winfo_screenwidth() - win.winfo_reqwidth())
        win.geometry(f"+{max(0, x)}+{self.topic_select.winfo_rooty() + UK.px(40)}")
    def queue_topic_tip(event=None):
        hide_topic_tip()
        tip["after"] = self.root.after(400, show_topic_tip)
    for event in ("<Enter>", "<FocusIn>"):
        self.topic_select.bind(event, queue_topic_tip, add="+")
    for event in ("<Leave>", "<FocusOut>", "<Button-1>", "<KeyPress>", "<Destroy>"):
        self.topic_select.bind(event, hide_topic_tip, add="+")

    # ---------- 内容层（sheet 会覆盖在这一层之上） ----------
    self.content = tk.Frame(r, bg=UK.C.N50)
    self.content.pack(fill="both", expand=True)

    # ---------- 底栏 ----------
    foot = tk.Frame(self.content, bg=UK.C.N50)
    foot.pack(fill="x", side="bottom", padx=20, pady=(8, 12))
    self.lbl_stat = tk.Label(foot, text=f"已捕获 {len(self.records)} 条 · {len({r['name'] for r in self.records})} 位发言人", bg=UK.C.N50,
                             fg=UK.C.SUB, font=UK.F_MINI)
    self.lbl_stat.pack(side="left")
    self.lbl_cache = tk.Label(foot, text="", bg=UK.C.N50,
                              fg=UK.C.T3, font=UK.F_MINI)
    self.lbl_cache.pack(side="left", padx=(16, 0))
    self.lbl_save = tk.Label(foot, text=f"已保存 · {self.save_path.stem[-12:]}" if self.save_path else "自动保存至本机", bg=UK.C.N50,
                             fg=UK.C.T3, font=UK.F_MINI)
    self.lbl_save.pack(side="right")
    # 短反馈覆盖统计的显示区域，统计本身继续更新；提示结束不会恢复过期文本。
    self.lbl_feedback = tk.Label(foot, text="", bg=UK.C.N50,
                                 fg=UK.C.A600, font=UK.F_MINI, anchor="w")

    # 结束会议后的快捷归档提示条（默认隐藏，点「结束」清屏后出现）
    self.archive_bar = tk.Frame(self.content, bg=UK.C.N0,
                                highlightbackground=UK.C.LINE, highlightthickness=1,
                                padx=14, pady=8)

    # ---------- 主体 ----------
    body = tk.Frame(self.content, bg=UK.C.N50)
    body.pack(fill="both", expand=True, padx=20)

    side = UK.Card(body, radius=UK.R_CARD, padding=14, bg=UK.C.N50)
    side.configure(width=192)
    side.pack(side="left", fill="y")
    side.pack_propagate(False)
    self.speakers = UK.SpeakerList(side.body, on_pick=self.on_pick_speaker,
                                   bg=UK.C.N0)
    self.speakers.pack(fill="both", expand=True)

    card = UK.Card(body, radius=UK.R_CARD, padding=14, bg=UK.C.N50)
    card.pack(side="left", fill="both", expand=True, padx=(12, 0))

    # 阅读视图与采集控制收进正文卡顶栏，外部只保留两行控制条。
    readbar = tk.Frame(card.body, bg=UK.C.N0)
    readbar.pack(fill="x", pady=(0, 10))
    self.display_switch = UK.Segmented(readbar, ["双语", "原文", "译文"], command=self.set_display,
                                       height=32, bg=UK.C.N0)
    self.display_switch.pack(side="left")
    self.display_switch.set({"both":0, "source":1, "translation":2}.get(getattr(self, "display_mode", "both"), 0))
    UK.Pill(readbar, "字号", self.open_reading, kind="ghost", height=32, padx=10,
            bg=UK.C.N0, icon="text-size", tooltip="字号与行距").pack(side="left", padx=(8, 0))
    self.btn_pause = UK.Pill(readbar, "继续" if self.paused else "暂停", self.toggle_pause,
                             kind="ghost", height=32, padx=10, bg=UK.C.N0,
                             icon={"暂停": "pause", "继续": "play"},
                             icon_size=14, tooltip="暂停或继续采集")
    self.btn_pause.pack(side="right")
    UK.Pill(readbar, "结束", self.end_meeting, kind="danger", height=32, padx=10, bg=UK.C.N0,
            icon="stop", icon_size=14).pack(side="right", padx=(0, 4))
    UK.Pill(readbar, "新建", self.new_meeting, kind="ghost", height=32, padx=10, bg=UK.C.N0,
            icon="plus").pack(side="right", padx=(0, 4))
    UK.Pill(readbar, "清屏", self.clear, kind="ghost", height=32, padx=10, bg=UK.C.N0,
            icon="clear", tooltip="Ctrl+L").pack(side="right", padx=(0, 4))
    tk.Frame(card.body, bg=UK.C.LINE, height=1).pack(fill="x", pady=(0, 10))

    txt_host = tk.Frame(card.body, bg=UK.C.N0)
    txt_host.pack(fill="both", expand=True)
    self.txt = tk.Text(txt_host, wrap="word", bg=UK.C.N0, fg=UK.C.TEXT,
                       font=UK.F_BODY, bd=0, highlightthickness=0,
                       padx=6, pady=0, spacing1=2, spacing3=6,
                       selectbackground=UK.C.A100, selectforeground=UK.C.TEXT,
                       insertbackground=UK.C.TEXT, undo=False)
    sb = UK.ThinScroll(txt_host, self.txt, bg=UK.C.N0,
                       on_user_scroll=self._sync_scroll_hint)
    sb.pack(side="right", fill="y", padx=(6, 0))
    self.txt.pack(side="left", fill="both", expand=True)

    # 正文标签由 transcript_view 统一配置：实时会议与历史阅读共用一份，
    # 改字号/缩进只改一处，两个界面不会走形
    import transcript_view as TV
    TV.configure_tags(self.txt, reading_size=getattr(self, "reading_size", 12),
                      density=getattr(self, "density", "comfort"))
    self.txt.tag_configure("empty", foreground=UK.C.T3, font=UK.F_UI,
                           spacing1=4, spacing3=4)

    self.to_bottom = UK.Pill(txt_host, "回到底部", self._jump_bottom,
                             kind="tint", height=30, icon="arrow-down", icon_size=14)

    build_empty_state(self, txt_host)

    self.txt.tag_bind("trfail", "<Button-1>", self.on_retry_click)
    self.txt.tag_bind("trfail", "<Enter>",
                      lambda e: self.txt.configure(cursor="hand2"))
    self.txt.tag_bind("trfail", "<Leave>",
                      lambda e: self.txt.configure(cursor="xterm"))
    self.txt.bind("<Button-1>", self.on_click, add="+")
    self.txt.bind("<MouseWheel>", self.on_wheel, add="+")
    for key in ("Up", "Down", "Prior", "Next", "Home", "End"):
        self.txt.bind(f"<KeyRelease-{key}>", self.on_wheel, add="+")
    self.txt.bind("<Double-Button-1>", self.on_dblclick)
    self.txt.bind("<Button-3>", self.on_right_click)
    # 右键菜单：命中译文行时 on_right_click 会返回 "break" 接管（修正译法），
    # 没命中就落到这里弹复制菜单——只读正文也能一键复制。
    UK.attach_text_menu(self.txt)

    # ---------- 内推层：覆盖整个主区 ----------
    self.sheet_layer = tk.Frame(self.main_area, bg=UK.C.N50)
    self._sheet_open = False
    self._sheet_stack = []
    self._sheet_title, self._sheet_builder = "", None
    bind_shortcuts(self)
    self.show_placeholder()


def bind_shortcuts(self):
    """全局快捷键。实时页专属的操作在内推层打开时不响应，避免作用到看不见的控件。"""
    root = self.root

    def live_only(action):
        def handler(_event=None):
            if not getattr(self, "_sheet_open", False):
                action()
            return "break"
        return handler

    def go(action):
        def handler(_event=None):
            action()
            return "break"
        return handler

    root.bind("<Escape>", lambda e: self._close_sheet() if self._sheet_open else None)
    root.bind("<Control-e>", live_only(self.export))
    root.bind("<Control-f>", live_only(self.search.entry.focus_set))
    root.bind("<Control-l>", live_only(self.clear))
    root.bind("<Control-Key-1>", go(self.show_live))
    root.bind("<Control-Key-2>", go(self.open_history))
    root.bind("<Control-comma>", go(self.open_settings))
    root.bind("<F1>", go(self.show_help))


EMPTY_STATES = {
    "waiting": ("等待字幕", ""),
    "cleared": ("已清屏", ""),
    "filtered": ("没有匹配的字幕", ""),
}


def build_empty_state(self, parent):
    """正文区的空状态：图标 + 标题 + 说明，文案随原因切换（见 set_empty_state）。"""
    import icons
    box = self.empty_box = tk.Frame(parent, bg=UK.C.N0)
    badge = tk.Canvas(box, width=64, height=64, bg=UK.C.N0, highlightthickness=0, bd=0)
    badge.pack()
    UK.round_rect(badge, 0.5, 0.5, 63.5, 63.5, 20, fill=UK.C.A50, outline=UK.C.A50)
    badge.create_image(32, 32, image=icons.photo("captions", 32, UK.C.A600, master=badge))
    self.empty_title = tk.Label(box, text="", bg=UK.C.N0, fg=UK.C.TEXT, font=UK.F_HEAD)
    self.empty_title.pack(pady=(14, 0))
    self.empty_hint = tk.Label(box, text="", bg=UK.C.N0, fg=UK.C.SUB, font=UK.F_SMALL,
                               justify="center", wraplength=480)
    self.empty_hint.pack(pady=(6, 0))
    set_empty_state(self, "waiting")
    box.place(relx=0.5, rely=0.4, anchor="center")


def set_empty_state(self, reason):
    title, hint = EMPTY_STATES.get(reason, EMPTY_STATES["waiting"])
    if reason == "waiting":
        how = (MD.get(getattr(self, "mode", "")) or {}).get("hint")
        if how:
            hint = how
    try:
        self.empty_title.configure(text=title)
        self.empty_hint.configure(text=hint)
    except (AttributeError, tk.TclError):
        pass

