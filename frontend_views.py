"""History, reading preferences and export flows, independent from live capture."""
import copy
import os
from pathlib import Path
import time
import tkinter as tk
from tkinter import filedialog, messagebox
from dataclasses import replace
import ui_kit as UK
import meeting_export as ME
import meeting_repository as MR
import meeting_translation as MT


def label(parent, text, *, small=False):
    w = tk.Label(parent, text=text, bg=parent.cget('bg'), fg=UK.C.SUB if small else UK.C.TEXT,
                 font=UK.F_SMALL if small else UK.F_HEAD, justify='left', anchor='w', wraplength=720)
    w.pack(anchor='w', pady=(8, 8))
    return w


def card(parent):
    c = UK.Card(parent, padding=20, autosize=False)
    c.pack(fill='both', expand=True)
    return c.body


def open_export(app, records=None, title=None, initial_format=None, started=None):
    live = records is None
    frozen = ME.snapshot(app.records if live else records)
    raw_title = (title if title is not None else getattr(app.reader, 'meeting_title', '')) or ''
    title = raw_title or '会议记录'
    current = ME.snapshot(ME.filtered(app.records, app.speaker_filter, app.search.value(),
                                     getattr(app, 'display_start', 0))) if live else frozen
    if not frozen:
        app._notice('还没有可导出的记录。')
        return

    def build(parent):
        b = card(parent)
        saved = getattr(app.tcfg, 'export_preferences', {})
        if not isinstance(saved, dict):
            saved = {}
        formats = {'md': 'Markdown', 'txt': 'TXT', 'srt': 'SRT'}
        contents = {'both': '对照', 'source': '原文', 'translation': '译文'}
        selected_format = initial_format or saved.get('format', 'md')
        selected_content = saved.get('content', 'both')
        label(b, title, small=True)
        row = tk.Frame(b, bg=UK.C.N0)
        row.pack(fill='x', pady=8)
        pick = {'scope': '整场会议' if live else '所选历史记录',
                'fmt': formats.get(selected_format, 'Markdown'),
                'content': contents.get(selected_content, '对照')}
        if live:
            scope_seg = UK.Segmented(row, ['整场会议', '当前筛选'],
                                     command=lambda v: pick.update(scope=v), bg=UK.C.N0)
            scope_seg.pack(side='left', padx=(0, 12))
            scope_seg.set(0)
        fmt_opts = ['Markdown', 'TXT', 'SRT']
        srt_check_holder = {}
        def on_fmt_pick(v):
            pick['fmt'] = v
            chk = srt_check_holder.get('w')
            if chk is not None:
                if v == 'SRT':
                    if not chk.winfo_manager():
                        chk.pack(side='left', padx=(0, 16))
                else:
                    chk.pack_forget()
        fmt_seg = UK.Segmented(row, fmt_opts,
                               command=on_fmt_pick, bg=UK.C.N0)
        fmt_seg.pack(side='left', padx=(0, 12))
        fmt_seg.set(fmt_opts.index(pick['fmt']) if pick['fmt'] in fmt_opts else 0)
        cnt_opts = ['对照', '原文', '译文']
        cnt_seg = UK.Segmented(row, cnt_opts,
                               command=lambda v: pick.update(content=v), bg=UK.C.N0)
        cnt_seg.pack(side='left')
        cnt_seg.set(cnt_opts.index(pick['content']) if pick['content'] in cnt_opts else 0)
        choices = tk.Frame(b, bg=UK.C.N0)
        choices.pack(fill='x', pady=8)
        name = tk.BooleanVar(value=saved.get('names', True) if isinstance(saved.get('names', True), bool) else True)
        stamp = tk.BooleanVar(value=saved.get('timestamps', True) if isinstance(saved.get('timestamps', True), bool) else True)
        synthetic = tk.BooleanVar(value=saved.get('synthetic_timing', False) if isinstance(saved.get('synthetic_timing', False), bool) else False)
        def check(text, var, show=True):
            w = UK.Check(choices, text, var, bg=UK.C.N0)
            if show:
                w.pack(side='left', padx=(0, 16))
            return w
        check('包含姓名', name)
        check('正文时间', stamp)
        srt_check_holder['w'] = check('SRT 阅读时间轴（每条 3 秒）', synthetic, show=(pick['fmt'] == 'SRT'))
        note = label(b, '', small=True)
        preview = tk.Text(b, height=3, wrap='word', bg=UK.C.N100, fg=UK.C.TEXT,
                          font=UK.F_UI, padx=16, pady=12, relief='flat', bd=0)
        preview.pack(fill='both', expand=True, pady=(4,0))
        UK.attach_text_menu(preview)      # 预览稿也允许右键复制
        app._sheet_footer.pack(side='bottom',fill='x',padx=36,pady=(6,14))
        result = label(app._sheet_footer, '', small=True)
        actions = tk.Frame(app._sheet_footer, bg=UK.C.N50)
        actions.pack(fill='x')
        open_row = tk.Frame(actions, bg=UK.C.N50)
        open_row.pack(side='left')
        state = {'signature': None, 'busy':False}

        def selected():
            return current if live and pick['scope'] == '当前筛选' else frozen

        def options():
            return ME.ExportOptions({'Markdown':'md', 'TXT':'txt', 'SRT':'srt'}[pick['fmt']],
                {'原文':'source', '译文':'translation', '对照':'both'}[pick['content']],
                name.get(), stamp.get(), synthetic.get())

        def update():
            if not b.winfo_exists():
                return
            recs, opt = selected(), options()
            sig = (pick['scope'], opt, ME.missing_translation(recs))
            if sig != state['signature']:
                state['signature'] = sig
                missing = ME.missing_translation(recs)
                note.configure(text=f'{len(recs)} 条 · 未完成译文 {missing} 条' + (' · 采集相对时间' if opt.format == 'srt' and not opt.synthetic_timing else ''))
                preview.configure(state='normal')
                preview.delete('1.0', 'end')
                try:
                    preview.insert('end', ME.format_meeting(title+'（前 3 条预览）', recs[:3], opt)
                                   + ('\n…（预览前 3 条，导出含全部）' if len(recs)>3 else ''))
                except ValueError as exc:
                    preview.insert('end', str(exc))
                preview.configure(state='disabled')
            app.root.after(250, update)

        def save(recs, opt):
            if not recs:
                result.configure(text='当前筛选没有记录，请改选整场会议。', fg=UK.C.RED)
                state['busy'] = False
                return
            try:
                ME.format_meeting(title, recs, opt)
            except ValueError as exc:
                result.configure(text=str(exc), fg=UK.C.RED)
                state['busy'] = False
                return
            export_dir = ME.resolve_archive_dir(
                getattr(app.tcfg, 'export_dir', ''),
                raw_title,
                started=started,
                records=recs,
            )
            initial_name = ME.default_export_filename(
                raw_title, opt.format, started=started, records=recs, export_dir=export_dir)
            dialog_kwargs = dict(
                parent=app.root, title='导出会议快照',
                defaultextension='.'+opt.format, initialfile=initial_name,
                filetypes=[(opt.format.upper(), '*.'+opt.format)],
            )
            if export_dir is not None and export_dir.is_dir():
                dialog_kwargs['initialdir'] = str(export_dir)
            path = filedialog.asksaveasfilename(**dialog_kwargs)
            if not path:
                state['busy'] = False
                return
            # File extension is an explicit contract, including when the user types a different suffix.
            path = str(Path(path).with_suffix('.'+opt.format))
            if Path(path).exists() and not messagebox.askyesno('覆盖文件', '目标文件已存在，确认覆盖？', parent=app.root):
                state['busy'] = False
                return
            result.configure(text='正在写入…', fg=UK.C.SUB)
            def done(output):
                state['busy'] = False
                app.tcfg.export_preferences = dict(format=opt.format, content=opt.content,
                    names=opt.names, timestamps=opt.timestamps, synthetic_timing=opt.synthetic_timing)
                try:
                    app.tcfg.save()
                except OSError:
                    app.flash('导出完成，但无法保存导出选项')
                ME.notify_helm_portal_refresh()
                if not result.winfo_exists():
                    app.flash('导出完成：'+str(output))
                    return
                result.configure(text=f'已导出 {len(recs)} 条 · {output.name[:45]}', fg=UK.C.GREEN)
                for w in open_row.winfo_children():
                    w.destroy()
                UK.Pill(open_row, '打开文件', lambda: os.startfile(str(output)), kind='secondary').pack(side='left')
                UK.Pill(open_row, '打开文件夹', lambda: os.startfile(str(output.parent)), kind='ghost').pack(side='left', padx=12)
            def failed(exc):
                state['busy'] = False
                if result.winfo_exists():
                    result.configure(text='导出失败：'+str(exc), fg=UK.C.RED)
            app.background(lambda: ME.write_export(path, title, recs, opt), done, failed)

        def export_now():
            if state['busy']:
                return
            state['busy'] = True
            save(ME.snapshot(selected()), options())

        UK.Pill(actions, '导出', export_now, kind='primary', height=36).pack(side='right')
        update()
    app._show_sheet('导出会议', build, push=not live)


def rename_meeting(app, session, saved):
    if MT.active_job(app, session.path):
        app._notice('这场会议正在补译，请完成或取消补译后再重命名。')
        return
    if not MR.editable(session.path):
        app._notice('旧版 Markdown 请先续接并另存为新版会议，再重命名。')
        return
    title = UK.ask_string(app.root, '重命名会议', initial=session.title)
    if title is None:
        return
    try:
        title = MR.validate_title(title)
    except ValueError as exc:
        messagebox.showerror('重命名会议', str(exc), parent=app.root)
        return
    if title == session.title:
        return
    def done(value):
        if app.save_path and MT.job_key(app.save_path.with_suffix('.sqlite3')) == MT.job_key(session.path):
            app.reader.meeting_title = value
            app._meeting_txt = '会议：' + value
            app.lbl_meeting.configure(text=app._meeting_txt)
        saved(replace(session, title=value))
        app.flash('会议名称已保存')
    app.background(lambda: MR.rename_session(session.path, title), done,
                   lambda exc: app._notice('重命名失败：' + str(exc)))


def _all_project_names(app, sessions=()):
    """合并配置中的项目文件夹与磁盘历史会议中出现过的项目名（保序去重）。"""
    names = []
    for item in (getattr(app.tcfg, 'projects', None) or []):
        s = str(item or '').strip()
        if s and s not in names:
            names.append(s)
    cur = (getattr(app.tcfg, 'active_project', '') or '').strip()
    if cur and cur not in names:
        names.append(cur)
    for s in sessions:
        p = (getattr(s, 'project', '') or '').strip()
        if p and p not in names:
            names.append(p)
    return names


def _ask_project(app, initial='', sessions=(), title='移动到项目'):
    """弹出紧凑选择器，返回选中的项目名（空串=未分组），取消返回 None。"""
    root = app.root
    win = tk.Toplevel(root)
    win.withdraw()
    win.title(title)
    win.transient(root)
    win.resizable(False, False)
    win.configure(bg=UK.C.N50)
    result = {'value': None}
    body = tk.Frame(win, bg=UK.C.N50)
    body.pack(fill='both', expand=True, padx=20, pady=(18, 16))

    names = _all_project_names(app, sessions)
    opts = ['未分组'] + names + ['+ 新建项目…']
    cur = initial if initial in names else '未分组'

    tk.Label(body, text='项目文件夹', bg=UK.C.N50, fg=UK.C.SUB, font=UK.F_SMALL, anchor='w').pack(anchor='w', pady=(0, 6))
    sel = UK.SearchSelect(body, opts, value=cur, width=280, height=36, bg=UK.C.N50, font=UK.F_SMALL)
    sel.pack(fill='x')

    def on_pick(val):
        if val != '+ 新建项目…':
            return
        raw = UK.ask_string(win, '新建项目文件夹')
        if raw is None:
            sel.set(cur)
            return
        try:
            name = MR.validate_project(raw)
        except ValueError as exc:
            messagebox.showerror('新建项目', str(exc), parent=win)
            sel.set(cur)
            return
        if not name:
            sel.set(cur)
            return
        if name not in names:
            names.append(name)
            app.tcfg.projects = list(names)
            try:
                app.tcfg.save()
            except OSError:
                pass
            import frontend_shell as FS
            FS.refresh_project(app)
        sel.options = ['未分组'] + names + ['+ 新建项目…']
        sel.set(name)

    sel.command = on_pick

    row = tk.Frame(body, bg=UK.C.N50)
    row.pack(fill='x', pady=(18, 0))

    def ok(_=None):
        v = sel.get()
        if v == '+ 新建项目…':
            return
        result['value'] = '' if v == '未分组' else v
        win.destroy()

    def cancel(_=None):
        win.destroy()

    UK.Pill(row, '确定', ok, kind='primary', bg=UK.C.N50).pack(side='right')
    UK.Pill(row, '取消', cancel, kind='secondary', bg=UK.C.N50).pack(side='right', padx=(0, 8))
    win.bind('<Return>', ok)
    win.bind('<Escape>', cancel)
    win.protocol('WM_DELETE_WINDOW', cancel)
    win.update_idletasks()
    w = max(win.winfo_reqwidth(), UK.px(320))
    h = max(win.winfo_reqheight(), UK.px(140))
    x = root.winfo_rootx() + (root.winfo_width() - w) // 2
    y = root.winfo_rooty() + (root.winfo_height() - h) // 3
    win.geometry(f'{w}x{h}+{max(0, x)}+{max(0, y)}')
    win.deiconify()
    try:
        win.grab_set()
    except tk.TclError:
        pass
    root.wait_window(win)
    return result['value']


def open_history(app):
    from teamsub import CAPTION_DIR
    # folder: '__all__' = 全部会议, '' = 未分组, 其他字符串 = 指定项目名
    state = {'all': [], 'visible': [], 'query': '', 'selected': set(),
             'folder': '__all__', 'scroll': 0.0, 'loaded': False, 'errors': [],
             'note': ''}      # 一次性提示（删除结果等），刷新列表后会再显示一遍
    def build(parent):
        b = card(parent)

        # 搜索在左，计数/结果提示靠右，同一行
        search_row = tk.Frame(b, bg=UK.C.N0)
        search_row.pack(fill='x', pady=(0, 12))
        search = UK.SearchBox(search_row, width=360, placeholder='搜索标题、项目、日期或文件名', bg=UK.C.N0)
        search.pack(side='left')
        status = tk.Label(search_row, text='正在读取本地记录…', bg=UK.C.N0, fg=UK.C.SUB,
                          font=UK.F_SMALL, anchor='e', justify='right', wraplength=320)
        status.pack(side='right')
        if state['query']:
            search._ph = False
            search.entry.configure(fg=UK.C.TEXT)
            search.var.set(state['query'])

        split = tk.Frame(b, bg=UK.C.N0)
        split.pack(fill='both', expand=True)

        # 左侧：项目文件夹栏
        folder_col = tk.Frame(split, bg=UK.C.N0, width=184)
        folder_col.pack(side='left', fill='y', padx=(0, 12))
        folder_col.pack_propagate(False)
        tk.Frame(split, bg=UK.C.LINE, width=1).pack(side='left', fill='y', padx=(0, 12))

        f_head = tk.Frame(folder_col, bg=UK.C.N0)
        f_head.pack(fill='x', pady=(0, 8))
        tk.Label(f_head, text='项目文件夹', bg=UK.C.N0, fg=UK.C.SUB, font=UK.F_SMALL).pack(side='left')

        f_ops = tk.Frame(folder_col, bg=UK.C.N0)
        f_ops.pack(side='bottom', fill='x', pady=(8, 0))
        f_list = tk.Frame(folder_col, bg=UK.C.N0)
        f_list.pack(fill='both', expand=True)

        frame = tk.Frame(split, bg=UK.C.N0)
        frame.pack(side='left', fill='both', expand=True)
        # 两行式列表：标题一行，时间/条数/时长一行，文件尾号靠右；可多选。
        listing = UK.RowList(frame, bg=UK.C.N0)
        sb = UK.ThinScroll(frame, listing, bg=UK.C.N0)
        sb.pack(side='right', fill='y', padx=(6, 0))
        listing.pack(side='left', fill='both', expand=True)

        def create_folder():
            raw = UK.ask_string(app.root, '新建项目文件夹')
            if raw is None:
                return
            try:
                name = MR.validate_project(raw)
            except ValueError as exc:
                messagebox.showerror('新建项目', str(exc), parent=app.root)
                return
            if not name:
                return
            projects = _all_project_names(app, state['all'])
            if name not in projects:
                projects.append(name)
                app.tcfg.projects = projects
                try:
                    app.tcfg.save()
                except OSError:
                    pass
                import frontend_shell as FS
                FS.refresh_project(app)
            state['folder'] = name
            render_folders()
            filter_list()

        UK.Pill(f_head, '新建', create_folder, kind='ghost', icon='plus', bg=UK.C.N0,
                height=26, padx=6, font=UK.F_MINI).pack(side='right')

        def rename_folder():
            old = state['folder']
            if old in ('__all__', ''):
                return
            raw = UK.ask_string(app.root, '重命名项目文件夹', initial=old)
            if raw is None:
                return
            try:
                new_name = MR.validate_project(raw)
            except ValueError as exc:
                messagebox.showerror('重命名项目', str(exc), parent=app.root)
                return
            if not new_name or new_name == old:
                return
            projects = [new_name if p == old else p for p in _all_project_names(app, state['all'])]
            dedup = []
            for p in projects:
                if p not in dedup:
                    dedup.append(p)
            app.tcfg.projects = dedup
            if getattr(app.tcfg, 'active_project', '') == old:
                app.tcfg.active_project = new_name
                if app.save_store is not None and hasattr(app.save_store, 'set_project'):
                    app.save_store.set_project(new_name)
            try:
                app.tcfg.save()
            except OSError:
                pass
            import frontend_shell as FS
            FS.refresh_project(app)
            state['folder'] = new_name

            def done(_n):
                if not b.winfo_exists():
                    return
                state['note'] = f'已重命名项目：{new_name}'
                refresh()
            app.background(lambda: MR.rename_project_in_sessions(CAPTION_DIR, old, new_name), done,
                           lambda exc: app._notice('重命名项目失败：' + str(exc)))

        def delete_folder():
            old = state['folder']
            if old in ('__all__', ''):
                return
            cnt = sum(1 for s in state['all'] if s.project == old)
            msg = (f'删除项目文件夹「{old}」？\n\n'
                   + (f'里面的 {cnt} 场会议不会被删除，会自动移回「未分组」。' if cnt else '该文件夹内暂无会议。'))
            if not messagebox.askyesno('删除项目文件夹', msg, parent=app.root, default='no'):
                return
            app.tcfg.projects = [p for p in _all_project_names(app, state['all']) if p != old]
            if getattr(app.tcfg, 'active_project', '') == old:
                app.tcfg.active_project = ''
                if app.save_store is not None and hasattr(app.save_store, 'set_project'):
                    app.save_store.set_project('')
            try:
                app.tcfg.save()
            except OSError:
                pass
            import frontend_shell as FS
            FS.refresh_project(app)
            state['folder'] = '__all__'

            def done(_n):
                if not b.winfo_exists():
                    return
                state['note'] = f'已删除项目「{old}」'
                refresh()
            app.background(lambda: MR.rename_project_in_sessions(CAPTION_DIR, old, ''), done,
                           lambda exc: app._notice('删除项目失败：' + str(exc)))

        def render_folders():
            for w in f_list.winfo_children():
                w.destroy()
            for w in f_ops.winfo_children():
                w.destroy()
            names = _all_project_names(app, state['all'])
            total = len(state['all'])
            ungrouped = sum(1 for s in state['all'] if not s.project)
            items = [('__all__', '全部会议', total), ('', '未分组', ungrouped)]
            for nm in names:
                items.append((nm, nm, sum(1 for s in state['all'] if s.project == nm)))

            if state['folder'] not in [k for k, _, _ in items]:
                state['folder'] = '__all__'

            for key, label_txt, cnt in items:
                active = (state['folder'] == key)
                bg = UK.C.A100 if active else UK.C.N0
                fg = UK.C.A600 if active else UK.C.TEXT
                row_f = tk.Frame(f_list, bg=bg, padx=8, pady=6, cursor='hand2')
                row_f.pack(fill='x', pady=1)
                short_nm = UK.fit_text(label_txt, UK.F_SMALL, 128)
                l_name = tk.Label(row_f, text=short_nm, bg=bg, fg=fg, font=UK.F_SMALL, anchor='w', cursor='hand2')
                l_name.pack(side='left', fill='x', expand=True)
                l_cnt = tk.Label(row_f, text=str(cnt), bg=bg, fg=UK.C.A600 if active else UK.C.T3,
                                 font=UK.F_MINI, anchor='e', cursor='hand2')
                l_cnt.pack(side='right')

                def _pick(_e=None, k=key):
                    state['folder'] = k
                    state['scroll'] = 0.0
                    render_folders()
                    filter_list()

                for w in (row_f, l_name, l_cnt):
                    w.bind('<Button-1>', _pick)

            if state['folder'] not in ('__all__', ''):
                UK.Pill(f_ops, '改名', rename_folder, kind='ghost', bg=UK.C.N0,
                        height=28, padx=8, font=UK.F_MINI).pack(side='left')
                UK.Pill(f_ops, '删文件夹', delete_folder, kind='danger', bg=UK.C.N0,
                        height=28, padx=8, font=UK.F_MINI).pack(side='right')

        def update_status():
            if not state['loaded']:
                status.configure(text='正在读取本地记录…')
                return
            count, selected_count = len(state['visible']), len(listing.curselection())
            if not state['all'] and state['errors']:
                text = '无法读取会议记录，请检查文件后刷新。'
            elif not state['all']:
                text = '暂无会议记录'
            elif not count:
                text = '没有找到匹配的会议，请修改或清空搜索条件。'
            else:
                text = f'{count} 场' + (f' · 已选择 {selected_count} 场' if selected_count else '')
            if state['errors']:
                text += f' · {len(state["errors"])} 个文件无法读取，可尝试刷新'
            # 删除结果必须活过一次刷新：删完总要重读列表，先写 status 再刷新
            # 会被 update_status 覆盖掉，用户看不到「删了几个」，只剩一句
            # 「N 场」——分不清是删成功了还是列表压根没变。
            if state['note']:
                text = state['note'] + '　' + text
            status.configure(text=text)

        def row_text(session):
            """列表一行：开始时间 · 标题 · 条数 · 时长 · 文件尾号。

            标题是自动取的会议名（飞书会议常常全叫「飞书会议」），所以真正
            能区分两场的是**开始时间**和文件尾号：前者给人看，后者对得上磁
            盘上的文件。时长让用户一眼认出是不是自己要删的那场。
            """
            text = session.summary()
            if session.path.suffix.lower() == '.sqlite3':
                text += f'  ·  {session.path.stem[-12:]}'
            return text

        def filter_list():
            query = search.value().casefold()
            state['query'] = search.value()
            folder = state['folder']
            # 搜索词同时匹配显示用的时间与项目名：用户是照着列表上看到的信息去搜的。
            pool = state['all']
            if folder == '':
                pool = [s for s in pool if not s.project]
            elif folder != '__all__':
                pool = [s for s in pool if s.project == folder]
            state['visible'] = [s for s in pool
                                if query in (s.title + s.project + s.started + s.path.name
                                             + s.started_label + s.duration_label).casefold()]
            state['selected'].intersection_update(str(s.path) for s in state['visible'])
            listing.delete(0,'end')
            for i, s in enumerate(state['visible']):
                meta = []
                if folder == '__all__' and s.project:
                    meta.append(f'[{s.project}]')
                meta.extend([s.started_label, f'{s.count} 条'])
                if s.duration_label:
                    meta.append(s.duration_label)
                if s.legacy:
                    meta.append('旧版')
                tail = s.path.stem[-12:] if s.path.suffix.lower() == '.sqlite3' else ''
                listing.insert('end', row_text(s), title=s.title or '未命名会议',
                               meta=' · '.join(meta), aside=tail)
                if str(s.path) in state['selected']:
                    listing.selection_set(i)
            listing.yview_moveto(state['scroll'])
            update_status()
        search.on_change = filter_list
        def on_selection(_event):
            # 用户一动选择，上一次的删除结果就不再是当前语境，撤掉。
            # （程序里 selection_set 不会触发 <<ListboxSelect>>，所以刷新列表
            # 不会误清刚写下的提示。）
            state['note'] = ''
            state['selected'] = {str(state['visible'][i].path) for i in listing.curselection()}
            update_status()
        listing.bind('<<ListboxSelect>>', on_selection)
        def loaded(value):
            if not b.winfo_exists():
                return
            sessions, errors = value
            state['all'] = sessions
            state['loaded'] = True
            state['errors'] = errors
            render_folders()
            filter_list()
        def refresh():
            store = app.save_store
            def load():
                if store and hasattr(store, 'flush'):
                    store.flush()
                return MR.list_sessions(CAPTION_DIR)
            app.background(load, loaded)
        def selected():
            return [state['visible'][i] for i in listing.curselection()]
        def rename_selected():
            sessions = selected()
            if len(sessions) != 1:
                status.configure(text='重命名时请选择一场会议。')
                return
            state['selected'] = {str(sessions[0].path)}
            state['scroll'] = listing.yview()[0]
            def renamed(session):
                if not b.winfo_exists():
                    return
                state['all'] = [session if s.path == session.path else s for s in state['all']]
                filter_list()
                import frontend_shell as FS
                FS.refresh_recent(app)
            rename_meeting(app, sessions[0], renamed)
        listing.bind('<F2>', lambda e: rename_selected())
        def read(action):
            sessions = selected()
            if not sessions:
                status.configure(text='请先选择会议记录。')
                return
            if action in ('view','resume') and len(sessions)!=1:
                status.configure(text='查看或续接请选一场；合并或导出支持多选。')
                return
            ordered = sorted(sessions, key=lambda s: s.started) if len(sessions) > 1 else sessions
            paths = [s.path for s in ordered]
            state['scroll'] = listing.yview()[0]
            if action == 'resume':
                app.resume_meeting(sessions[0])
            else:
                def done(records):
                    title = ordered[0].title if len(ordered)==1 else f'{ordered[0].title}（合并 {len(ordered)} 场）'
                    if action == 'export':
                        open_export(app, records, title, started=ordered[0].started)
                    else:
                        view_history(app, sessions[0], records)
                app.background(lambda: MR.merge_sessions(paths), done)
        def same_file(path, other):
            return MT.job_key(path) == MT.job_key(other)

        def is_recording(session):
            path = getattr(app, 'save_path', None)
            return bool(path) and (same_file(path, session.path)
                                   or same_file(path.with_suffix('.sqlite3'), session.path))

        def confirm_text(sessions):
            """确认框正文：逐场写清时间，让用户在按下删除前还有机会认出选错。

            以前这里只有标题——而自动命名的会议全叫「飞书会议」，几场同名的会
            议在框里长得一模一样，等于没给用户任何核对依据。
            """
            lines = []
            for s in sessions[:5]:
                lines.append('· ' + s.summary())
            if len(sessions) > 5:
                lines.append(f'· 另外还有 {len(sessions) - 5} 场')
            body = '\n'.join(lines)
            live = [s for s in sessions if is_recording(s)]
            if live:
                body += ('\n\n正在记录的这一场会先停止采集并保存，再移入回收站；'
                         '之后新的字幕会记到一场新会议里。')
            body += '\n\n记录会移入系统回收站，可以在资源管理器里还原。'
            return body

        def do_delete():
            sessions = selected()
            if not sessions:
                status.configure(text='请先选择要删除的会议记录。')
                return
            if any(MT.active_job(app, s.path) for s in sessions):
                status.configure(text='所选会议正在补译，请先在会议记录里取消补译。')
                return
            # 用系统确认框而不是 _confirm()：后者会推一层界面，删完还要弹回来，
            # 而且它的回调是异步的，容易在列表已重建的情况下操作旧控件。
            if not messagebox.askyesno(
                    f'删除会议记录（{len(sessions)} 场）',
                    confirm_text(sessions),
                    parent=app.root, default='no'):
                return
            paths = [s.path for s in sessions]
            if any(is_recording(s) for s in sessions):
                # 脱离当前会话要走界面线程：它会重建界面、改保存状态标签，
                # 从工作线程调 Tk 会抛 TclError，删除反而不执行。
                # 顺序也必须是「先脱离、再删文件」，反过来就是写线程还开着
                # 却去删它正在写的库。
                try:
                    app.detach_session()
                except Exception as exc:
                    status.configure(text='删除未完成：' + str(exc)[:300])
                    return
            active = getattr(app, 'save_path', None)

            def work():
                return MR.delete_sessions(paths, active_path=active)

            def done(value):
                if not b.winfo_exists():
                    return
                refused = value.refused
                if refused and not value.removed:
                    state['note'] = '未删除：' + '；'.join(refused)[:300]
                elif refused:
                    state['note'] = (f'已移入回收站 {len(value.removed)} 个文件；'
                                     '未删除：' + '；'.join(refused)[:240])
                else:
                    state['note'] = f'已移入回收站 {len(value.removed)} 个文件'
                refresh()          # 无论成败都重读列表，界面反映真实磁盘状态
                import frontend_shell as FS
                FS.refresh_recent(app)

            def failed(exc):
                state['note'] = '删除未完成：' + str(exc)[:300]
                refresh()

            status.configure(text='正在删除…')
            app.background(work, done, failed)

        app._sheet_footer.pack(side='bottom',fill='x',padx=24,pady=(8,12))
        row = tk.Frame(app._sheet_footer,bg=UK.C.N50)
        row.pack(fill='x')
        def move_selected():
            sessions = selected()
            if not sessions:
                status.configure(text='请先选择要移动项目的会议。')
                return
            initial = sessions[0].project if len(sessions) == 1 else ''
            target = _ask_project(app, initial=initial, sessions=state['all'],
                                  title=f'移动项目（{len(sessions)} 场）')
            if target is None:
                return
            paths = [s.path for s in sessions]
            # 若包含正在录制的会议，同步更新实时会话状态
            if any(is_recording(s) for s in sessions):
                app.tcfg.active_project = target
                if target and target not in (app.tcfg.projects or []):
                    app.tcfg.projects = list(app.tcfg.projects or []) + [target]
                try:
                    app.tcfg.save()
                except OSError:
                    pass
                if app.save_store is not None and hasattr(app.save_store, 'set_project'):
                    app.save_store.set_project(target)
                import frontend_shell as FS
                FS.refresh_project(app)

            def done(res):
                if not b.winfo_exists():
                    return
                moved, failed = res
                dest = target or '未分组'
                if failed and not moved:
                    state['note'] = '移动失败：' + '；'.join(failed)[:200]
                elif failed:
                    state['note'] = f'已移至「{dest}」{moved} 场；失败 {len(failed)} 场'
                else:
                    state['note'] = f'已移至「{dest}」（{moved} 场）'
                refresh()
            app.background(lambda: MR.move_sessions_to_project(paths, target), done,
                           lambda exc: app._notice('移动项目失败：' + str(exc)))

        def do_combine():
            sessions = selected()
            if len(sessions) < 2:
                status.configure(text='合并请至少选择 2 场会议。')
                return
            if any(MT.active_job(app, s.path) for s in sessions):
                status.configure(text='所选会议正在补译，请先取消补译再合并。')
                return
            ordered = sorted(sessions, key=lambda s: s.started)
            merged_title = ordered[0].title
            lines = ['· ' + s.summary() for s in ordered[:6]]
            if len(ordered) > 6:
                lines.append(f'· 另外还有 {len(ordered) - 6} 场')
            body = (f'将把以下 {len(ordered)} 场会议按时间顺序合并为 1 场「{merged_title}」，'
                    '并自动去除重启衔接产生的重复字幕：\n\n'
                    + '\n'.join(lines)
                    + '\n\n原零散记录会移入系统回收站（可还原）。')
            if any(is_recording(s) for s in ordered):
                body += '\n\n正在记录的这一场会先停止采集并保存，之后新字幕将记到新会议里。'
            if not messagebox.askyesno(f'合并会议（{len(ordered)} 场）', body,
                                       parent=app.root, default='yes'):
                return
            paths = [s.path for s in ordered]
            if any(is_recording(s) for s in ordered):
                try:
                    app.detach_session()
                except Exception as exc:
                    status.configure(text='合并未完成：' + str(exc)[:300])
                    return
            active = getattr(app, 'save_path', None)

            def work():
                new_path, kept, deduped = MR.combine_sessions(
                    paths, title=merged_title, directory=CAPTION_DIR)
                del_res = MR.delete_sessions(paths, active_path=active)
                return new_path, kept, deduped, del_res

            def done(res):
                if not b.winfo_exists():
                    return
                _new_path, kept, deduped, del_res = res
                dup_txt = f'，去重 {deduped} 条' if deduped else ''
                if del_res.refused:
                    state['note'] = (f'已合并为 1 场（共 {kept} 条{dup_txt}），'
                                     f'但有 {len(del_res.refused)} 个旧文件未移入回收站')
                else:
                    state['note'] = f'已合并 {len(ordered)} 场为 1 场（共 {kept} 条{dup_txt}）'
                refresh()
                import frontend_shell as FS
                FS.refresh_recent(app)

            def failed(exc):
                state['note'] = '合并失败：' + str(exc)[:300]
                refresh()

            status.configure(text='正在合并会议…')
            app.background(work, done, failed)

        # 1000px 最小窗口下整排要放得下：所有行操作统一收敛到底栏。
        for text, action, kind, icon in [('打开记录', 'view', 'tint', None),
                                         ('导出', 'export', 'primary', 'export')]:
            UK.Pill(row, text, lambda a=action: read(a), kind=kind, icon=icon, padx=10).pack(side='left', padx=(0, 6))
        UK.Pill(row, '合并', do_combine, kind='secondary', padx=10,
                tooltip='将多选的零散记录按时间合并为 1 场').pack(side='left', padx=(0, 6))
        UK.Pill(row, '续接', lambda: read('resume'), kind='ghost', padx=10).pack(side='left', padx=(0, 6))
        UK.Pill(row, '移动项目', move_selected, kind='ghost', padx=10).pack(side='left', padx=(0, 6))
        UK.Pill(row, '重命名', rename_selected, kind='ghost', icon='edit',
                padx=10, tooltip='F2').pack(side='left', padx=(0, 6))
        UK.Pill(row, '删除', do_delete, kind='danger', icon='trash', padx=10,
                tooltip='移入系统回收站，可还原').pack(side='left', padx=(0, 6))
        def open_records_folder():
            try:
                CAPTION_DIR.mkdir(parents=True, exist_ok=True)
                os.startfile(str(CAPTION_DIR.resolve()))
            except OSError as exc:
                app._notice('无法打开记录文件夹：' + str(exc))
        UK.Pill(row, '刷新', refresh, kind='ghost', icon='refresh', padx=10).pack(side='right')
        UK.Pill(row, '记录文件夹', open_records_folder, kind='secondary', padx=10).pack(side='right', padx=(0, 6))
        listing.bind('<Double-Button-1>',lambda e: read('view'))
        refresh()
    app._show_sheet('历史会议', build)


def record_at(txt, x, y):
    """点在哪条记录的「编辑这条」上？没有就返回 None。

    用「坐标 → 字符索引 → 标签名」反查，而不是给每个标签单独 tag_bind：
    正文是只读的 Text，逐条 bind 在重排后容易失效，反查则永远跟着当前内容走
    （实时界面的右键「修正译文」也是同一套路）。
    """
    try:
        index = txt.index(f"@{x},{y}")
    except tk.TclError:
        return None
    for tag in txt.tag_names(index):
        if tag.startswith('ed') and tag[2:].isdigit():
            return int(tag[2:])
    return None


def ask_backfill(app, missing):
    """补译前选方向与主题（只作用于这次补译，不改实时翻译的设置）。

    确定返回要覆盖到配置副本上的字段，取消返回 None。
    """
    import frontend_shell as FS
    cfg = app.tcfg
    root = app.root
    win = tk.Toplevel(root)
    win.withdraw()
    win.title('补译会议记录')
    win.transient(root)
    win.resizable(False, False)
    win.configure(bg=UK.C.N50)
    result = {'value': None}
    body = tk.Frame(win, bg=UK.C.N50)
    body.pack(fill='both', expand=True, padx=20, pady=(18, 16))
    body.columnconfigure(1, weight=1)

    tk.Label(body, text='方向', bg=UK.C.N50, fg=UK.C.SUB, font=UK.F_SMALL
             ).grid(row=0, column=0, sticky='w', padx=(0, 12))
    picker = UK.DirectionPicker(body, FS.lang_names(), cfg.mode, FS.tcfg_pair(cfg),
                                bg=UK.C.N50, select_w=96, **FS.lang_hints())
    picker.grid(row=0, column=1, sticky='w')
    choices = FS.topic_choices(cfg)
    current = next((label for label, key in choices.items() if key == cfg.topic),
                   next(iter(choices), ''))
    tk.Label(body, text='主题', bg=UK.C.N50, fg=UK.C.SUB, font=UK.F_SMALL
             ).grid(row=1, column=0, sticky='w', padx=(0, 12), pady=(10, 0))
    topic = UK.SearchSelect(body, list(choices), value=current, width=328, height=36,
                      bg=UK.C.N50, font=UK.F_SMALL)
    topic.grid(row=1, column=1, sticky='w', pady=(10, 0))
    engine = f'{cfg.active_engine_profile or cfg.engine} · {cfg.model or cfg.engine}'
    tk.Label(body, text=f'{missing} 条 · {engine}', bg=UK.C.N50, fg=UK.C.SUB,
             font=UK.F_MINI, anchor='w').grid(row=3, column=0, columnspan=2,
                                             sticky='we', pady=(14, 0))
    row = tk.Frame(body, bg=UK.C.N50)
    row.grid(row=4, column=0, columnspan=2, sticky='we', pady=(14, 0))
    body.rowconfigure(2, weight=1)      # 空出的高度留给下拉层：语言列表展开不出窗

    def ok(_=None):
        mode, lang_a, lang_b = picker.get()
        result['value'] = dict(mode=mode, lang_a=lang_a, lang_b=lang_b,
                               topic=choices.get(topic.get(), cfg.topic))
        win.destroy()

    def cancel(_=None):
        win.destroy()

    UK.Pill(row, '开始补译', ok, kind='primary', bg=UK.C.N50).pack(side='right')
    UK.Pill(row, '取消', cancel, kind='secondary', bg=UK.C.N50).pack(side='right', padx=(0, 8))
    win.bind('<Return>', ok)
    win.bind('<Escape>', cancel)
    win.protocol('WM_DELETE_WINDOW', cancel)
    win.update_idletasks()
    height = max(win.winfo_reqheight(), UK.px(330))
    x = root.winfo_rootx() + (root.winfo_width() - win.winfo_reqwidth()) // 2
    y = root.winfo_rooty() + (root.winfo_height() - height) // 3
    win.geometry(f'{win.winfo_reqwidth()}x{height}+{max(0, x)}+{max(0, y)}')
    win.deiconify()
    try:
        win.grab_set()
    except tk.TclError:
        pass
    app._backfill_dialog = win      # 测试与截图脚本从这里拿到弹窗
    root.wait_window(win)
    return result['value']


def view_history(app, session, records):
    """历史详情：正文画法与实时会议完全一致，默认只读，「编辑」才可改。

    旧实现把整场记录塞进一段 ``state='disabled'`` 的 Text，内容来自纯文本
    导出：没有序号圆点、没有译文缩进、说话人不带颜色，和实时界面像两个
    产品。现在统一走 transcript_view，同一个 render_block 画两边。
    """
    import transcript_view as TV

    page_size = 200
    # 状态放在 build 外面：推层/弹层都会重跑 build，滚动位置、页码、编辑开关
    # 都得从这里恢复，不能活在 build 的局部变量里
    state = {'records': records, 'page': 0, 'query': '', 'editing': False, 'failed_only': False,
             'display': getattr(app, 'display_mode', 'both'), 'dirty': 0}
    key = MT.job_key(session.path)

    def shown():
        records = ME.filtered(state['records'], None, state['query'])
        job = app._translation_jobs.get(key)
        if state['failed_only'] and job:
            failures = job.progress()['failure_details']
            records = [rec for rec in records if rec.get('id') in failures]
        return records

    def build(parent):
        b = card(parent)

        # ---------------- 标题行 ----------------
        head = tk.Frame(b, bg=UK.C.N0)
        head.pack(fill='x')
        # 先为操作预留宽度，长会议名不能把补译等按钮挤出窗口。
        actions = tk.Frame(head, bg=UK.C.N0)
        actions.pack(side='right', padx=(12,0), anchor='n')
        title_box = tk.Frame(head, bg=UK.C.N0)
        title_box.pack(side='left', fill='x', expand=True)
        title_label = tk.Label(title_box, text=session.title, bg=UK.C.N0, fg=UK.C.TEXT,
                 font=UK.F_HEAD, anchor='w', justify='left',
                 wraplength=360)
        title_label.pack(anchor='w')
        meta = tk.Label(title_box, text='', bg=UK.C.N0, fg=UK.C.T3,
                        font=UK.F_MINI, anchor='w', justify='left', wraplength=360)
        meta.pack(anchor='w', pady=(4, 0))

        def wrap_title(event):
            title_label.configure(wraplength=max(80,UK.lpx(event.width)))
            meta.configure(wraplength=max(80,UK.lpx(event.width)))
        title_box.bind('<Configure>',wrap_title)

        # ---------------- 检索 + 显示模式 ----------------
        bar = tk.Frame(b, bg=UK.C.N0)
        bar.pack(fill='x', pady=(12, 8))
        search = UK.SearchBox(bar, width=300, placeholder='搜索这场会议',
                              bg=UK.C.N0)
        search.pack(side='left')
        seg = UK.Segmented(bar, ['双语', '原文', '译文'],
                           command=lambda label: pick_display(label), bg=UK.C.N0)
        seg.pack(side='left', padx=12)
        seg.set({'both': 0, 'source': 1, 'translation': 2}.get(state['display'], 0))

        cur_proj = {'value': getattr(session, 'project', '') or ''}
        proj_btn = None
        if MR.editable(session.path):
            def change_detail_project():
                target = _ask_project(app, initial=cur_proj['value'], title='更改会议所属项目')
                if target is None or target == cur_proj['value']:
                    return
                def done(val):
                    cur_proj['value'] = val
                    if proj_btn is not None and proj_btn.winfo_exists():
                        proj_btn.set_text(f"项目：{val or '未分组'}")
                    if app.save_path and MT.job_key(app.save_path.with_suffix('.sqlite3')) == MT.job_key(session.path):
                        app.tcfg.active_project = val
                        try:
                            app.tcfg.save()
                        except OSError:
                            pass
                        import frontend_shell as FS
                        FS.refresh_project(app)
                    app.flash(f"已归入项目：{val or '未分组'}")
                app.background(lambda: MR.set_session_project(session.path, target), done,
                               lambda exc: app._notice('更改项目失败：' + str(exc)))
            proj_btn = UK.Pill(bar, f"项目：{cur_proj['value'] or '未分组'}", change_detail_project,
                               kind='secondary', bg=UK.C.N0, height=34, padx=10)
            proj_btn.pack(side='left')
        readout = tk.Label(bar, text='', bg=UK.C.N0, fg=UK.C.T3, font=UK.F_MINI)
        readout.pack(side='right')

        # ---------------- 正文 ----------------
        # 顶层已是卡片，正文区直接用 1px 分隔线承接，避免卡片套卡片。
        tk.Frame(b, bg=UK.C.LINE, height=1).pack(fill='x', pady=(4, 10))
        holder = tk.Frame(b, bg=UK.C.N0)
        holder.pack(fill='both', expand=True)
        txt = tk.Text(holder, wrap='word', bg=UK.C.N0, fg=UK.C.TEXT,
                      font=UK.F_BODY, bd=0, highlightthickness=0,
                      padx=6, pady=0, spacing1=2, spacing3=6,
                      selectbackground=UK.C.A100, selectforeground=UK.C.TEXT,
                      insertbackground=UK.C.TEXT, undo=False)
        scroll = UK.ThinScroll(holder, txt, bg=UK.C.N0)
        scroll.pack(side='right', fill='y', padx=(6, 0))
        txt.pack(side='left', fill='both', expand=True)
        TV.configure_tags(txt, reading_size=app.reading_size,
                          density=getattr(app, 'density', 'comfort'))

        def readonly(on):
            """只读态：不能输入、光标不用 I 形，但选中复制仍然可用。"""
            txt.configure(state='disabled' if on else 'normal',
                          cursor='arrow' if on else 'xterm',
                          takefocus=0 if on else 1)

        def paint(reset_scroll=False):
            chosen = shown()
            state['chosen'] = chosen          # 编辑回调按「过滤后的序号」定位
            total = max(1, (len(chosen) + page_size - 1) // page_size)
            state['page'] = max(0, min(state['page'], total - 1))
            start = state['page'] * page_size
            batch = chosen[start:start + page_size]
            keep = 0.0 if reset_scroll else state.get('scroll', 0.0)
            txt.configure(state='normal')
            txt.delete('1.0', 'end')
            for i, rec in enumerate(batch):
                end = TV.render_block(txt, i, rec, app, state['display'],
                                      retry=False)
                if state['failed_only']:
                    job = app._translation_jobs.get(key)
                    error = job.progress()['failure_details'].get(rec.get('id'), '') if job else ''
                    if error:
                        txt.insert(end, "  补译失败：" + error + "\n")
                if state['editing'] and MR.editable(session.path):
                    tag = f"ed{start + i}"
                    txt.insert(end, "  ✎ 编辑这条\n", ("editmark", tag))
                    txt.tag_bind(tag, "<Enter>",
                                 lambda e: txt.configure(cursor="hand2"))
                    txt.tag_bind(tag, "<Leave>",
                                 lambda e: txt.configure(cursor="arrow"))
            # 正文始终只读：编辑是「选中某一条进编辑页」，而不是让整篇变成
            # 一个大输入框——那样一按错键就改到别人的发言，还没法撤销
            readonly(True)
            if keep:
                # 从编辑页回来时停在原位：长会议里每次保存都跳回顶部很难用
                txt.yview_moveto(keep)
                state['scroll'] = keep
            readout.configure(
                text=f'{len(chosen)} 条 · 第 {state["page"] + 1}/{total} 页'
                     + (f' · 已改 {state["dirty"]} 条' if state['dirty'] else ''))
            # 只有一页时翻页按钮没有意义，整行隐藏
            if total > 1 and not pager.winfo_manager():
                pager.pack(side='left')
            elif total <= 1 and pager.winfo_manager():
                pager.pack_forget()
            meta.configure(text=f'{len(state["records"])} 条 · {session.started.replace("T", " ")}'
                               + (' · 旧版 Markdown（只读）' if session.legacy else ''))

        def pick_display(label):
            state['display'] = {'双语': 'both', '原文': 'source',
                                '译文': 'translation'}[label]
            paint(reset_scroll=True)

        def find():
            state['query'] = search.value()
            state['page'] = 0
            paint(reset_scroll=True)

        search.on_change = find

        def turn(delta):
            state['page'] += delta
            paint(reset_scroll=True)

        def toggle_edit():
            if MT.active_job(app, session.path):
                app._notice('补译正在保存记录，请完成或取消补译后再编辑。')
                return
            if session.legacy or not MR.editable(session.path):
                app._notice('这份记录是旧版 Markdown 文件，没有数据库可比对，暂时只读。\n'
                            '可以在实时会议里用「续接该会议」另存为新版后再编辑。')
                return
            state['editing'] = not state['editing']
            rebuild_actions()
            paint()

        def do_export_helm():
            recs = ME.snapshot(state['records'])
            if not recs:
                progress.configure(text='没有可导出的记录。', fg=UK.C.RED)
                return
            saved = getattr(app.tcfg, 'export_preferences', {})
            if not isinstance(saved, dict):
                saved = {}
            opt = ME.ExportOptions(
                format='md',
                content=saved.get('content', 'both') if saved.get('content') in ('both', 'source', 'translation') else 'both',
                names=saved.get('names', True) if isinstance(saved.get('names', True), bool) else True,
                timestamps=saved.get('timestamps', True) if isinstance(saved.get('timestamps', True), bool) else True,
            )
            progress.configure(text='正在导出到 Helm…', fg=UK.C.SUB)
            helm_root = ME.helm_workspace_root()

            def done(output):
                if not progress.winfo_exists():
                    app.flash('已导出到 Helm：' + output.name)
                    return
                try:
                    rel = str(output.relative_to(helm_root)) if helm_root else output.name
                except ValueError:
                    rel = output.name
                progress.configure(text=f'已导出到 Helm：{rel}', fg=UK.C.GREEN)

            def failed(exc):
                if progress.winfo_exists():
                    progress.configure(text='导出到 Helm 失败：' + str(exc), fg=UK.C.RED)

            app.background(
                lambda: ME.export_to_helm(session.title, recs, started=session.started, options=opt),
                done,
                failed,
            )

        def rebuild_actions():
            for w in actions.winfo_children():
                w.destroy()
            UK.Pill(actions, '导出整场记录',
                    lambda: open_export(app, state['records'], session.title, started=session.started),
                    kind='primary').pack(side='right')
            if ME.helm_workspace_root() is not None:
                UK.Pill(actions, '导出到 Helm', do_export_helm,
                        kind='tint').pack(side='right', padx=(0, 10))
            UK.Pill(actions, '完成编辑' if state['editing'] else '编辑记录',
                    toggle_edit,
                    kind='tint' if state['editing'] else 'ghost').pack(
                        side='right', padx=(0, 10))
            UK.Pill(actions, '取消补译' if MT.active_job(app, session.path) else '补译',
                    backfill, kind='tint').pack(side='right', padx=(0, 10))
            UK.Pill(actions, '重命名', lambda: rename_meeting(app, session, renamed),
                    kind='ghost', bg=UK.C.N0, icon='edit').pack(side='right', padx=(0, 6))
        def renamed(value):
            nonlocal session
            session = value
            if title_label.winfo_exists():
                title_label.configure(text=session.title)

        def backfill():
            job = MT.active_job(app, session.path)
            if job:
                job.cancel.set()
                return
            if not MR.editable(session.path):
                progress.configure(text='旧版 Markdown 请先续接并另存为新版会议。', fg=UK.C.RED)
                return
            missing = ME.missing_translation(state['records'])
            if not missing:
                progress.configure(text='译文已完整。', fg=UK.C.GREEN)
                return
            if not app._has_credentials():
                progress.configure(text='请先在设置中配置翻译服务。', fg=UK.C.RED)
                return
            choice = ask_backfill(app, missing)
            if choice is None:
                return
            cfg = copy.deepcopy(app.tcfg)
            for name, value in choice.items():
                setattr(cfg, name, value)
            job = MT.TranslationJob(session.path, state['records'], cfg,
                persist=lambda results, cancel: MT.persist_for_app(app, session.path, results, cancel))
            app._translation_jobs[key] = job
            state['editing'] = False
            state['failed_only'] = False
            failure_button.set_text('查看失败项')
            failure_button.pack_forget()
            job.start()
            rebuild_actions()
            paint()

        def open_editor(index):
            chosen = state.get('chosen') or state['records']
            if not (0 <= index < len(chosen)):
                return
            try:
                state['scroll'] = txt.yview()[0]     # 回来时停在原地
            except tk.TclError:
                pass
            edit_record(app, session, chosen[index], state)

        def on_text_click(event):
            """只读正文里唯一可点的东西就是「编辑这条」。"""
            index = record_at(txt, event.x, event.y)
            if index is None:
                return None
            open_editor(index)
            return 'break'

        # 挂在控件上而不是逐标签 bind：命中逻辑与鼠标共用同一条路径，
        # 也方便回归测试直接调用（event_generate 造不出 Text 的标签点击）
        txt.marker_click = on_text_click
        txt.bind('<Button-1>', on_text_click, add='+')
        # 只读正文也要能右键复制：Ctrl+C 一直可用，但右键是用户的第一反应，
        # 右键没菜单等于「不能复制」。
        UK.attach_text_menu(txt)

        # ---------------- 底部 ----------------
        app._sheet_footer.pack(side='bottom', fill='x', padx=24, pady=(8, 12))
        progress = tk.Label(app._sheet_footer, text='', bg=UK.C.N50,
                            fg=UK.C.SUB, font=UK.F_MINI, anchor='w',
                            justify='left', wraplength=720)
        progress.pack(fill='x', pady=(0, 6))
        row = tk.Frame(app._sheet_footer, bg=UK.C.N50)
        row.pack(fill='x')
        pager = tk.Frame(row, bg=UK.C.N50)
        prev_btn = UK.Pill(pager, '上一页', lambda: turn(-1), kind='ghost')
        prev_btn.pack(side='left')
        next_btn = UK.Pill(pager, '下一页', lambda: turn(1), kind='ghost')
        next_btn.pack(side='left', padx=12)
        failure_button = UK.Pill(row, '查看失败项', lambda: toggle_failures(), kind='ghost')
        def toggle_failures():
            state['failed_only'] = not state['failed_only']
            state['page'] = 0
            failure_button.set_text('显示全部' if state['failed_only'] else '查看失败项')
            paint(reset_scroll=True)

        rebuild_actions()
        readonly(True)
        paint()
        seen = {'job': None, 'count': 0, 'done': False}

        def poll_progress():
            if not b.winfo_exists():
                return
            job = app._translation_jobs.get(key)
            if job is not None:
                if seen['job'] is not job:
                    seen.update(job=job, count=0, done=False)
                    seen['expected'] = {r['id']: r for r in job.records}
                value = job.progress(seen['count'])
                updates = dict(value['updates'])
                if updates:
                    state['scroll'] = txt.yview()[0]
                    for rec in state['records']:
                        expected = seen['expected'].get(rec['id'], {})
                        if rec['id'] in updates and MR.translation_unchanged(rec, expected):
                            rec.update(updates[rec['id']])
                    seen['count'] += len(value['updates'])
                    paint()
                phase = '补译中'
                if value['done']:
                    phase = '补译停止' if value['error'] else ('补译已取消' if value['cancelled'] else '补译完成')
                text = (f'{phase} {value["completed"]}/{value["total"]}'
                        f' · 已保存 {value["saved"]} · 失败 {value["failed"]}')
                if value['changed']:
                    text += f' · 记录已变更，跳过 {value["changed"]}'
                error = value['error'] or value['last_error']
                if error:
                    text += ' · ' + error[:120]
                progress.configure(text=text, fg=UK.C.RED if error else UK.C.SUB)
                if value['done'] and not seen['done']:
                    seen['done'] = True
                    rebuild_actions()
                    if value['failure_details']:
                        failure_button.pack(side='left')
                    else:
                        failure_button.pack_forget()
            app.root.after(200, poll_progress)

        poll_progress()

    app._show_sheet('会议记录', build, push=True)


def edit_record(app, session, rec, state):
    """编辑单条记录：改完写回数据库并重投影 Markdown。"""
    def build(parent):
        box = UK.Card(parent, padding=20, autosize=False)
        box.pack(fill='both', expand=True)
        b = box.body
        b.columnconfigure(0, weight=1, uniform='edit')
        b.columnconfigure(1, weight=1, uniform='edit')
        b.rowconfigure(3, weight=1)

        def caption(text, row, column, **kw):
            tk.Label(b, text=text, bg=UK.C.N0, fg=UK.C.SUB,
                     font=UK.F_SMALL).grid(row=row, column=column, sticky='w',
                                           **kw)

        caption('发言人', 0, 0, pady=(0, 8))
        caption('原文', 2, 0, pady=(10, 8))
        caption('译文', 2, 1, padx=(16, 0), pady=(10, 8))

        name = UK.Field(b, value=rec.get('name', ''), bg=UK.C.N0)
        name.grid(row=1, column=0, sticky='we', padx=(0, 16))

        source = tk.Text(b, height=3, wrap='word', font=UK.F_UI, bg=UK.C.N100,
                         fg=UK.C.TEXT, bd=0, padx=12, pady=10,
                         insertbackground=UK.C.TEXT)
        source.grid(row=3, column=0, sticky='nsew', padx=(0, 16))
        source.insert('1.0', rec.get('text', ''))

        trans = tk.Text(b, height=3, wrap='word', font=UK.F_UI, bg=UK.C.N100,
                        fg=UK.C.TEXT, bd=0, padx=12, pady=10,
                        insertbackground=UK.C.TEXT)
        trans.grid(row=3, column=1, sticky='nsew')
        trans.insert('1.0', rec.get('tr', '') or '')

        status = tk.Label(b, text='', bg=UK.C.N0, fg=UK.C.T3, font=UK.F_MINI,
                          justify='left', anchor='w', wraplength=620)
        status.grid(row=4, column=0, columnspan=2, sticky='we', pady=(10, 0))

        app._sheet_footer.pack(side='bottom', fill='x', padx=24, pady=(8, 12))
        row = tk.Frame(app._sheet_footer, bg=UK.C.N50)
        row.pack(fill='x')
        busy = {'on': False}
        initial = (name.get(), source.get('1.0', 'end-1c'), trans.get('1.0', 'end-1c'))

        def allow_leave():
            if busy['on']:
                status.configure(text='正在保存，请稍候。', fg=UK.C.SUB)
                return False
            current = (name.get(), source.get('1.0', 'end-1c'), trans.get('1.0', 'end-1c'))
            return current == initial or messagebox.askyesno(
                '放弃未保存的修改？', '会议记录已修改但尚未保存。确定放弃修改？',
                parent=app.root, default='no')

        app._sheet_guard = allow_leave

        def save():
            if busy['on']:
                return
            text = source.get('1.0', 'end').strip()
            if not text:
                status.configure(text='原文不能为空。', fg=UK.C.RED)
                return
            tr = trans.get('1.0', 'end').strip()
            fields = {'text': text, 'tr': tr, 'qa': [],
                      'tr_status': 'ok' if tr else 'none',
                      'name': name.get().strip() or rec.get('name', ''),
                      'raw': name.get().strip() or rec.get('raw', '')}
            busy['on'] = True
            status.configure(text='正在写回记录…', fg=UK.C.SUB)

            def done(written):
                if written != 1:
                    failed(RuntimeError('这条记录已不存在，请刷新会议后重试。'))
                    return
                # 先改内存里的记录再关层：关层会按父层 builder 重画整个详情页，
                # 它读的就是这份记录，顺序反了会先画出旧文本再被覆盖
                rec.update(fields)
                state['dirty'] = state.get('dirty', 0) + 1
                app.flash(f'已保存 {written} 条修改')
                app._close_sheet(skip_guard=True)

            def failed(exc):
                busy['on'] = False
                if status.winfo_exists():
                    status.configure(text='保存失败：' + str(exc), fg=UK.C.RED)

            active = app.save_path and MT.job_key(app.save_path.with_suffix('.sqlite3')) == MT.job_key(session.path)
            live = next((r for r in app.records if r.get('id') == rec['id']), None) if active else None
            if live is not None and app.save_store:
                # 当前会议走已有写队列，并作废正在返回的机器译文，避免覆盖人工修改。
                store = app.save_store
                try:
                    updated = dict(live, **fields)
                    store.upsert(updated, app.name_of(updated), app.ts_of(updated))
                except Exception as exc:
                    failed(exc)
                    return
                app._invalidate_translation(live)
                live.update(fields)
                index = app.records.index(live)
                app.pending_tr.pop(index, None)
                app.full_render()
                app.float_sync(force=True)
                def flush():
                    if hasattr(store, 'flush'):
                        store.flush()
                    if getattr(store, 'last_error', None):
                        raise RuntimeError('记录已保存，但 Markdown 同步失败，请重试。')
                    return 1
                app.background(flush, done, failed)
            else:
                app.background(lambda: MR.save_edits(session.path, {rec['id']: fields}),
                               done, failed)

        UK.Pill(row, '保存', save, kind='primary').pack(side='right')
        UK.Pill(row, '取消', app._close_sheet, kind='ghost').pack(side='right', padx=(0, 8))

    app._show_sheet('编辑记录', build, push=True)


def open_reading(app):
    import transcript_view as TV
    from datetime import datetime

    def build(parent):
        box = UK.Card(parent, padding=20, autosize=True)
        box.pack(fill='x')
        b = box.body
        chosen = {'size': int(getattr(app, 'reading_size', 12) or 12),
                  'density': getattr(app, 'density', 'comfort') or 'comfort'}
        sizes = ['11', '12', '14', '16', '18']
        densities = ['舒适', '紧凑']

        row = tk.Frame(b, bg=UK.C.N0)
        row.pack(fill='x', pady=(0, 14))
        tk.Label(row, text='字号', bg=UK.C.N0, fg=UK.C.SUB, font=UK.F_SMALL).pack(side='left', padx=(0, 10))
        seg_size = UK.Segmented(row, sizes, command=lambda v: on_change(size=int(v)), bg=UK.C.N0)
        seg_size.pack(side='left', padx=(0, 24))
        seg_size.set(sizes.index(str(chosen['size'])) if str(chosen['size']) in sizes else 1)

        tk.Label(row, text='间距', bg=UK.C.N0, fg=UK.C.SUB, font=UK.F_SMALL).pack(side='left', padx=(0, 10))
        seg_den = UK.Segmented(row, densities,
                               command=lambda v: on_change(density='comfort' if v == '舒适' else 'compact'),
                               bg=UK.C.N0)
        seg_den.pack(side='left')
        seg_den.set(0 if chosen['density'] == 'comfort' else 1)

        tk.Frame(b, bg=UK.C.LINE, height=1).pack(fill='x', pady=(2, 12))
        sample = tk.Text(b, height=10, wrap='word', bg=UK.C.N0, fg=UK.C.TEXT,
                         bd=0, highlightthickness=0, padx=4, pady=0, spacing1=2, spacing3=6)
        sample.pack(fill='x')
        demo = [
            dict(name='Jeremy Wang', raw='Jeremy Wang',
                 text='Can we review the headliner section data today?',
                 tr='我们今天能评审一下顶棚断面数据吗？', tr_status='ok',
                 ts=datetime(2026, 11, 20, 10, 0, 5)),
            dict(name='Jeni Mathan', raw='Jeni Mathan',
                 text='Yes, let us check the B-pillar clearance next.',
                 tr='好的，接下来我们看下 B 柱间隙。', tr_status='ok',
                 ts=datetime(2026, 11, 20, 10, 0, 18)),
        ]

        def render_sample():
            TV.configure_tags(sample, reading_size=chosen['size'], density=chosen['density'])
            sample.configure(state='normal')
            sample.delete('1.0', 'end')
            for i, rec in enumerate(demo):
                TV.render_block(sample, i, rec, app, 'both', retry=False)
            sample.configure(state='disabled')
            box.fit()

        def on_change(size=None, density=None):
            if size is not None:
                chosen['size'] = size
            if density is not None:
                chosen['density'] = density
            render_sample()

        render_sample()

        def apply():
            app.reading_size = chosen['size']
            app.density = chosen['density']
            TV.configure_tags(app.txt, reading_size=app.reading_size, density=app.density)
            app.tcfg.reading_size = app.reading_size
            app.tcfg.reading_density = app.density
            app.tcfg.save()
            if app.float_bar is not None:
                app.float_bar.repaint()
            app._close_sheet()

        app._sheet_footer.pack(side='bottom', fill='x', padx=24, pady=(8, 12))
        UK.Pill(app._sheet_footer, '应用', apply, kind='primary').pack(side='right')
    app._show_sheet('阅读偏好', build)
