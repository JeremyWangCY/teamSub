"""Immutable meeting snapshots and formatters; no UI or translation API calls."""
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading


_ILLEGAL_FILENAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_SESSION_STAMP_RE = re.compile(r'(\d{4}-\d{2}-\d{2})_(\d{6})')
_TEAMS_SUFFIX_RE = re.compile(r'\s*[|\-–—]\s*Microsoft\s+Teams(?:\s*[|\-–—].*)?$', re.IGNORECASE)
_PIPE_ORG_EMAIL_RE = re.compile(r'\s*\|\s*[^|]+(?:\s*\|\s*[^|]*@[^|]*)+$')
_DASH_ORG_EMAIL_RE = re.compile(r'\s+-\s+[^-]+(?:\s+-\s+[^-]*@[^-]*)+$')
_SINGLE_EMAIL_SUFFIX_RE = re.compile(r'(?:\s*\|\s*|\s+-\s+)[^\s|\-]*@[^\s|\-]*$')
_WIN_RESERVED_NAMES = frozenset(
    {'CON', 'PRN', 'AUX', 'NUL'}
    | {f'COM{i}' for i in range(1, 10)}
    | {f'LPT{i}' for i in range(1, 10)}
)


def strip_window_suffix(name):
    """Strip Teams window title suffixes like `| Company | email` or `- Company - email`."""
    original = str(name or '').strip()
    if not original:
        return ''
    text = original
    for _ in range(3):
        updated = _TEAMS_SUFFIX_RE.sub('', text).strip()
        if updated == text:
            break
        text = updated
    for pattern in (_PIPE_ORG_EMAIL_RE, _DASH_ORG_EMAIL_RE, _SINGLE_EMAIL_SUFFIX_RE):
        updated = pattern.sub('', text).strip()
        if updated and updated != text:
            text = updated
    return text or original


def sanitize_filename(name, max_len=120):
    """Sanitize a meeting title for use as a Windows filename stem."""
    text = strip_window_suffix(name)
    text = _ILLEGAL_FILENAME_RE.sub('-', text)
    text = re.sub(r'\s+', ' ', text)
    text = re.sub(r'_+', '_', text)
    text = text.strip(' .')
    if max_len and len(text) > max_len:
        text = text[:max_len].rstrip(' ._-')
    if not text or not text.strip(' -_.'):
        return ''
    if text.upper() in _WIN_RESERVED_NAMES:
        return ''
    return text


def resolve_meeting_datetime(started=None, records=None, now=None):
    """Determine the meeting start datetime from session metadata or records."""
    if isinstance(started, datetime):
        return started
    if isinstance(started, str) and started.strip():
        try:
            return datetime.fromisoformat(started.strip())
        except ValueError:
            pass
    for r in (records or ()):
        ts = r.get('ts')
        if isinstance(ts, datetime):
            return ts
    for r in (records or ()):
        origin = str(r.get('source_session') or '')
        m = _SESSION_STAMP_RE.search(origin)
        if m:
            try:
                return datetime.strptime(m.group(1) + m.group(2), '%Y-%m-%d%H%M%S')
            except ValueError:
                pass
    return now or datetime.now()


def resolve_export_dir(configured=''):
    """Return configured export directory as Path (creating it if needed), or None if unset."""
    raw = str(configured or '').strip()
    if not raw:
        return None
    target = Path(raw)
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return target


def resolve_archive_dir(configured, title, *, started=None, records=None, now=None):
    """Resolve `<meeting_folder>/<YYYY-MM-DD>/` under `configured` export_dir.

    Reuses an existing first-level subfolder whose name contains the sanitized
    meeting name (e.g. a user-prefixed folder), otherwise creates `<export_dir>/<meeting>/<date>`.
    """
    base = resolve_export_dir(configured)
    if base is None:
        return None
    clean = sanitize_filename(title)
    if not clean:
        return base
    dt = resolve_meeting_datetime(started=started, records=records, now=now)
    date_folder = f'{dt:%Y-%m-%d}'

    matched = None
    needle = clean.casefold()
    try:
        subdirs = [p for p in base.iterdir() if p.is_dir()]
    except OSError:
        subdirs = []
    exact = [p for p in subdirs if p.name.casefold() == needle]
    if exact:
        matched = exact[0]
    else:
        contains = [p for p in subdirs if needle in p.name.casefold()]
        if contains:
            matched = min(contains, key=lambda p: (len(p.name), p.name.casefold()))

    meeting_dir = matched if matched is not None else (base / clean)
    target = meeting_dir / date_folder
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return target


def helm_workspace_root(config_path=None):
    """Return Helm workspace root Path from ~/.helm/config.json if configured and present."""
    cfg_path = Path(config_path) if config_path is not None else (Path.home() / '.helm' / 'config.json')
    if not cfg_path.is_file():
        return None
    try:
        cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
    except Exception:
        return None
    if not isinstance(cfg, dict):
        return None
    ws = cfg.get('workspace')
    if not isinstance(ws, dict):
        return None
    raw_root = str(ws.get('root') or '').strip()
    if not raw_root:
        return None
    root = Path(raw_root)
    return root if root.is_dir() else None


def export_to_helm(title, records, *, started=None, options=None, config_path=None, trigger_refresh=True):
    """One-click export into `<helm_workspace>/会议转录/<meeting>/<YYYY-MM-DD>/<meeting>_YYYY-MM-DD.md`."""
    root = helm_workspace_root(config_path=config_path)
    if root is None:
        raise RuntimeError('未检测到有效的 Helm 工作区配置（~/.helm/config.json）')
    opt = options if isinstance(options, ExportOptions) else ExportOptions(format='md')
    if opt.format != 'md':
        opt = ExportOptions(
            format='md',
            content=opt.content,
            names=opt.names,
            timestamps=opt.timestamps,
            synthetic_timing=False,
        )
    base_dir = root / '会议转录'
    archive_dir = resolve_archive_dir(str(base_dir), title, started=started, records=records)
    if archive_dir is None:
        raise RuntimeError('无法创建 Helm 导出目录')
    filename = default_export_filename(title, 'md', started=started, records=records, export_dir=archive_dir)
    clean_title = strip_window_suffix(title) or str(title or '').strip() or '会议记录'
    output = write_export(archive_dir / filename, clean_title, records, opt)
    if trigger_refresh:
        notify_helm_portal_refresh(config_path=config_path)
    return output


def notify_helm_portal_refresh(config_path=None):
    """Best-effort, non-blocking Helm portal refresh if ~/.helm/config.json exists."""
    cfg_path = Path(config_path) if config_path is not None else (Path.home() / '.helm' / 'config.json')
    if not cfg_path.is_file():
        return False
    try:
        cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
    except Exception:
        return False
    if not isinstance(cfg, dict) or not (cfg.get('portal') or cfg.get('workspace')):
        return False

    ws_root = ''
    if isinstance(cfg.get('workspace'), dict):
        ws_root = str(cfg['workspace'].get('root') or '').strip()

    commands = []
    helm_bin = shutil.which('helm')
    if helm_bin:
        commands.append([helm_bin, 'portal'])
    portal_cfg = cfg.get('portal') if isinstance(cfg.get('portal'), dict) else {}
    cli_hint = str(portal_cfg.get('cli') or cfg.get('helm_root') or '').strip()
    py_bin = shutil.which('python') or shutil.which('py')
    if cli_hint and py_bin:
        hint_path = Path(cli_hint)
        cli_script = hint_path / 'helm' / 'cli.py' if hint_path.is_dir() else hint_path
        if cli_script.is_file():
            commands.append([py_bin, str(cli_script), 'portal'])
    if py_bin:
        commands.append([py_bin, '-m', 'helm', 'portal'])

    def _run():
        try:
            from helm.portal import build_portal  # type: ignore
            if ws_root:
                build_portal(Path(ws_root))
                return
        except Exception:
            pass
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        for cmd in commands:
            try:
                proc = subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=20,
                    creationflags=flags,
                )
                if proc.returncode == 0:
                    return
            except Exception:
                continue

    threading.Thread(target=_run, name='TeamSub-HelmRefresh', daemon=True).start()
    return True


def default_export_filename(title, ext, *, started=None, records=None, export_dir=None, now=None):
    """Build `<sanitized title>_YYYY-MM-DD.<ext>` with fallback and collision avoidance."""
    ext = str(ext or 'md').lstrip('.')
    dt = resolve_meeting_datetime(started=started, records=records, now=now)
    clean = sanitize_filename(title)
    if not clean:
        base = f'会议记录_{dt:%Y%m%d_%H%M%S}'
        candidate = f'{base}.{ext}'
        if export_dir is None:
            return candidate
        folder = Path(export_dir)
        if not (folder / candidate).exists():
            return candidate
        idx = 2
        while (folder / f'{base}_{idx}.{ext}').exists():
            idx += 1
        return f'{base}_{idx}.{ext}'

    base = f'{clean}_{dt:%Y-%m-%d}'
    candidate = f'{base}.{ext}'
    if export_dir is None:
        return candidate
    folder = Path(export_dir)
    if not (folder / candidate).exists():
        return candidate
    with_time = f'{base}_{dt:%H%M}.{ext}'
    if not (folder / with_time).exists():
        return with_time
    idx = 2
    while (folder / f'{base}_{dt:%H%M}_{idx}.{ext}').exists():
        idx += 1
    return f'{base}_{dt:%H%M}_{idx}.{ext}'


@dataclass(frozen=True)
class ExportOptions:
    format: str = 'md'
    content: str = 'both'
    names: bool = True
    timestamps: bool = True
    synthetic_timing: bool = False


def snapshot(records):
    return copy.deepcopy([{k: v for k, v in r.items() if not k.startswith('_')}
                          for r in records])


def filtered(records, speaker=None, query='', start=0):
    query = query.casefold().strip()
    return [r for r in records[start:] if (not speaker or r['name'] == speaker)
            and (not query or query in (r.get('text', '') + '\n' + r.get('tr', '')
                                       + '\n' + r.get('name', '')).casefold())]


def missing_translation(records):
    return sum(1 for r in records if r.get('tr_status') != 'skip'
               and not (r.get('tr_status') == 'ok' and r.get('tr')))


def _stamp(r):
    ts = r.get('ts')
    if isinstance(ts, datetime):
        return ts.strftime('%H:%M:%S')
    for key in ('display_time', 'legacy_time'):
        val = (r.get(key) or '').strip()
        if val and val not in ('--:--:--', '时间未知'):
            return val
    return '时间未知'


def _lines(r, opt):
    source = r.get('text', '').strip()
    translation = r.get('tr', '').strip() if r.get('tr_status') == 'ok' else ''
    if opt.content == 'source':
        return [source]
    if opt.content == 'translation':
        return [translation or (source if r.get('tr_status') == 'skip' else '[译文未完成]')]
    return [source] + ([translation] if translation else
                       ([] if r.get('tr_status') == 'skip' else ['[译文未完成]']))


def _srt_time(seconds):
    ms = max(0, round(seconds * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f'{h:02}:{m:02}:{s:02},{ms:03}'


def format_meeting(title, records, opt=ExportOptions()):
    if opt.format not in ('md', 'txt', 'srt') or opt.content not in ('both', 'source', 'translation'):
        raise ValueError('不支持的导出选项')
    if opt.format == 'srt':
        sources = {r.get('source_session', '') for r in records}
        known = all(isinstance(r.get('ts'), datetime) for r in records)
        if (not known or len(sources) > 1) and not opt.synthetic_timing:
            raise ValueError('包含未知时间或多个会议片段，请明确选择「阅读时间轴」或使用 Markdown / TXT。')
        base = records[0]['ts'] if records and known else None
        starts = [i * 3.0 if opt.synthetic_timing else max(0, (r['ts'] - base).total_seconds())
                  for i, r in enumerate(records)]
        out = []
        for i, r in enumerate(records):
            end = min(starts[i] + 6, starts[i+1]) if i+1 < len(starts) else starts[i]+3
            end = max(starts[i]+0.1, end)
            lines = _lines(r, opt)
            if opt.names:
                lines[0] = f"{r.get('display_name') or r['name']}: {lines[0]}"
            out += [str(i+1), f'{_srt_time(starts[i])} --> {_srt_time(end)}', *lines, '']
        return '\n'.join(out)
    md = opt.format == 'md'
    out = [('# ' if md else '') + title, '', f'条目：{len(records)} · 未完成译文：{missing_translation(records)}', '']
    previous = None
    for r in records:
        origin = r.get('source_session')
        if origin and origin != previous:
            out += [('## ' if md else '') + '来源：' + origin, '']
            previous = origin
        meta = []
        if opt.timestamps:
            meta.append('[' + _stamp(r) + ']')
        if opt.names:
            meta.append(r.get('display_name') or r['name'])
        if meta:
            label = ' '.join(meta)
            out.append('**' + label + '**' if md else label)
        lines = _lines(r, opt)
        out.append(lines[0])
        out.extend(('> ' if md else '') + part for line in lines[1:] for part in line.splitlines())
        if md and r.get('qa'):
            out.append('> ⚠ ' + '；'.join(x.get('detail', '') for x in r['qa']))
        out.append('')
    return '\n'.join(out)


def write_export(path, title, records, options):
    path = Path(path)
    content = format_meeting(title, records, options)
    fd, temp = tempfile.mkstemp(dir=path.parent, suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    if options.format == 'srt':
        # SRT cannot carry metadata without creating bogus cues.
        note = ('阅读时间轴：按每条 3 秒生成，不对应会议录像。' if options.synthetic_timing else
                '采集相对时间轴：以首条采集记录为零点，不保证与会议录像同步。')
        path.with_suffix(path.suffix + '.说明.txt').write_text(note, encoding='utf-8')
    return path
