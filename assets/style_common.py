"""风格工具共用的字段检查、逐卡加载与多文件写入恢复；只依赖标准库。"""
import csv
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile

COLS = ['slug', 'title', 'tags', 'seconds', 'brightness', 'saturation',
        'contrast', 'density', 'dark_ratio', 'palette', 'card']
COLOR = re.compile(r'#[0-9a-fA-F]{6}\Z')


if os.name == 'nt':
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class _Overlapped(ctypes.Structure):
        _fields_ = [('Internal', ctypes.c_size_t), ('InternalHigh', ctypes.c_size_t),
                    ('Offset', wintypes.DWORD), ('OffsetHigh', wintypes.DWORD),
                    ('hEvent', wintypes.HANDLE)]

    _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _kernel32.LockFileEx.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                     wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_Overlapped))
    _kernel32.UnlockFileEx.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                       wintypes.DWORD, ctypes.POINTER(_Overlapped))
    _kernel32.LockFileEx.restype = _kernel32.UnlockFileEx.restype = wintypes.BOOL


@contextmanager
def library_lock(root, *, read_only=False):
    # 锁文件常驻，所有进程锁同一文件；关闭句柄即可释放锁。
    path = Path(root) / '.style-ingest.lock'
    try:
        handle = path.open('rb' if read_only else 'a+b')
    except FileNotFoundError:
        if not read_only:
            raise
        yield  # 只读检查旧库时无需创建锁文件。
        return
    with handle:
        if os.name == 'nt':
            native = msvcrt.get_osfhandle(handle.fileno())
            offset = ctypes.byref(_Overlapped())  # Lock byte zero, even in an empty file.
            flags = 0 if read_only else 0x2  # LOCKFILE_EXCLUSIVE_LOCK
            if not _kernel32.LockFileEx(native, flags, 0, 1, 0, offset):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                yield
            finally:
                if not _kernel32.UnlockFileEx(native, 0, 1, 0, offset):
                    raise ctypes.WinError(ctypes.get_last_error())
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_SH if read_only else fcntl.LOCK_EX)
            yield


def validate_card(data, source, base, check_files=True, pending_files=()):
    """未知值可为 null；已有值必须符合消费者实际使用的结构。"""
    def need(ok, field, message):
        if not ok:
            raise ValueError(f'{source}: {field} {message}')

    def number(value):
        return type(value) in (int, float) and math.isfinite(value)

    def dimensions(value, field):
        if isinstance(value, dict):
            for key, item in value.items():
                dimensions(item, field + '.' + key)
        elif isinstance(value, list):
            for i, item in enumerate(value):
                dimensions(item, f'{field}[{i}]')
        else:
            need(value is None or number(value), field, '必须是有限数字、尺寸数组或 null')

    def finite(value, field):
        if isinstance(value, dict):
            for key, item in value.items():
                finite(item, field + '.' + key)
        elif isinstance(value, list):
            for i, item in enumerate(value):
                finite(item, f'{field}[{i}]')
        elif isinstance(value, float):
            need(math.isfinite(value), field, '不能含 NaN 或 Infinity')

    def file_ref(value, field, directory):
        need(value is None or isinstance(value, str) and bool(value), field, '必须是非空路径或 null')
        if value:
            path = (directory / value).resolve()
            need(path.is_relative_to(root), field, '路径超出风格库：' + value)
            if check_files:
                need(path in pending or path.is_file(), field, '文件不存在：' + value)

    root = Path(base).resolve()
    pending = {Path(p).resolve() for p in pending_files}
    need(isinstance(data, dict), '$', '必须是对象')
    finite(data, '$')
    need(data.get('slug') == Path(source).stem, 'slug', '必须与卡片文件名一致')
    for key in ('title', 'source'):
        if key in data:
            need(isinstance(data[key], str), key, '必须是文本')
    if 'tags' in data:
        need(isinstance(data['tags'], list) and all(isinstance(v, str) for v in data['tags']), 'tags', '必须是文本数组')
    for key in ('sheet', 'card'):
        if key in data:
            file_ref(data[key], key, Path(base) / 'style-cards')
    design = data.get('design', {})
    need(isinstance(design, dict), 'design', '必须是对象')
    for key in ('uses', 'themes', 'moods'):
        value = design.get(key, [])
        need(isinstance(value, list) and all(isinstance(v, str) for v in value), 'design.' + key, '必须是文本数组')
    need(isinstance(design.get('summary', ''), str), 'design.summary', '必须是文本')
    views = design.get('views', [])
    need(isinstance(views, list), 'design.views', '必须是数组')
    if views or 'schema_version' in design:
        need(type(design.get('schema_version')) is int and design['schema_version'] == 1,
             'design.schema_version', '仅支持版本 1')
    ids = set()
    for i, view in enumerate(views):
        field = f'design.views[{i}]'
        need(isinstance(view, dict), field, '必须是对象')
        for key in ('id', 'title'):
            need(isinstance(view.get(key), str) and bool(view[key]), field + '.' + key, '必须是非空文本')
        need(view['id'] not in ids, field + '.id', '页面标识重复')
        ids.add(view['id'])
        for key in ('reference', 'preview', 'example'):
            file_ref(view.get(key), field + '.' + key, Path(base))
        canvas = view.get('canvas')
        need('canvas' in view and (canvas is None or isinstance(canvas, list) and len(canvas) == 2
             and all(number(v) and v > 0 for v in canvas)), field + '.canvas', '必须是 [正数宽, 正数高] 或 null')
        tokens = view.get('tokens')
        need(isinstance(tokens, dict), field + '.tokens', '必须是对象')
        for section in ('colors', 'font_sizes', 'spacing', 'shape', 'states'):
            value = tokens.get(section)
            name = field + '.tokens.' + section
            need(value is None or isinstance(value, dict), name, '必须是对象或 null')
            if section == 'colors' and value:
                for key, color in value.items():
                    need(color is None or isinstance(color, str) and COLOR.fullmatch(color), name + '.' + key, '必须是 #RRGGBB 或 null')
            if section in ('font_sizes', 'spacing', 'shape'):
                dimensions(value, name)
            if section == 'states' and value:
                for state, settings in value.items():
                    state_field = name + '.' + state
                    need(settings is None or isinstance(settings, dict), state_field, '必须是对象或 null')
                    for key, setting in (settings or {}).items():
                        if key == 'scope':
                            need(setting is None or isinstance(setting, str), state_field + '.' + key, '必须是文本或 null')
                        elif key in ('background', 'foreground', 'color', 'border', 'shadow') or isinstance(setting, str) and setting.startswith('#'):
                            need(setting is None or isinstance(setting, str) and COLOR.fullmatch(setting), state_field + '.' + key, '必须是 #RRGGBB 或 null')
        for key in ('evidence', 'reference_note'):
            if key in view:
                need(isinstance(view[key], str), field + '.' + key, '必须是文本')
        need(isinstance(view.get('validation', {}), dict), field + '.validation', '必须是对象')
    return data


def load_card(source, base, check_files=True):
    if not Path(source).resolve().is_relative_to(Path(base).resolve()):
        raise ValueError(f'{source}: 卡片路径超出风格库')
    try:
        data = json.loads(Path(source).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'{source}: JSON 无法读取：{exc}') from exc
    return validate_card(data, source, base, check_files)


def read_index(db):
    with open(db, encoding='utf-8-sig', newline='') as handle:
        reader = csv.DictReader(handle, delimiter='\t')
        if reader.fieldnames != COLS:
            raise ValueError(f'{db}: 索引表头应为 ' + ', '.join(COLS))
        return list(reader)


def load_library(db, *, check_unindexed=False):
    """返回正常卡和错误清单；单卡损坏不阻断其他卡。"""
    rows, errors, seen = [], [], set()
    base = Path(db).resolve().parent
    for line, row in enumerate(read_index(db), 2):
        source = f'{db}: 第 {line} 条记录'
        try:
            if None in row or any(v is None for v in row.values()):
                raise ValueError(source + ': 索引列数不一致')
            slug = row['slug']
            if not slug or any(not (c.isalnum() or c in '-_') for c in slug):
                raise ValueError(source + ': slug 只能包含文字、数字、下划线和连字符')
            if slug in seen:
                raise ValueError(source + ': slug 重复：' + slug)
            seen.add(slug)
            for key in ('seconds', 'brightness', 'saturation', 'contrast', 'density', 'dark_ratio'):
                try:
                    value = float(row[key])
                    if not math.isfinite(value) or value < 0 or (key in ('saturation', 'density', 'dark_ratio') and value > 1) or (key == 'brightness' and value > 255):
                        raise ValueError()
                except ValueError:
                    raise ValueError(f'{source}: {key} 数值无效') from None
            if any(not COLOR.fullmatch(c) for c in row['palette'].split()):
                raise ValueError(source + ': palette 必须为 #RRGGBB 色值列表')
            rel = row['card'].replace('\\', '/')
            card = base / rel if '/' in rel else base / 'style-cards' / rel
            if not card.resolve().is_relative_to(base):
                raise ValueError(source + ': card 路径超出风格库：' + rel)
            if not rel or not card.is_file():
                raise ValueError(source + ': card 文件不存在：' + rel)
            data = load_card(base / 'style-cards' / (slug + '.json'), base)
            rows.append((row, data))
        except (OSError, ValueError, RecursionError) as exc:
            errors.append(str(exc))
    if check_unindexed:
        directory = base / 'style-cards'
        indexed = {directory / (slug + '.json') for slug in seen}
        for path in sorted(directory.glob('*.json')):
            if path not in indexed and path.with_suffix('.md').is_file():
                errors.append(f'{path}: 风格卡缺少索引记录')
    return rows, errors


def publish_files(root, outputs):
    """先准备全部内容和备份，再替换；写入失败回滚，恢复失败保留清单。"""
    root = Path(root).resolve()
    targets = {Path(path).resolve(): content for path, content in outputs.items()}
    if len(targets) != len(outputs) or any(not p.is_relative_to(root) or p == root for p in targets):
        raise ValueError('输出路径必须互不重复且位于指定输出目录内')
    root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix='.style-update-', dir=root)).resolve()
    changed, manifest, keep = [], [], False
    try:
        for i, (target, content) in enumerate(targets.items()):
            target.parent.mkdir(parents=True, exist_ok=True)
            staged, backup = work / f'{i}.new', work / f'{i}.old'
            staged.write_bytes(content)
            existed = target.exists()
            if existed:
                shutil.copy2(target, backup)
            manifest.append({'target': str(target), 'backup': backup.name if existed else None, 'new': staged.name})
        (work / 'recovery.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        try:
            for item in manifest:
                changed.append(item)
                os.replace(work / item['new'], item['target'])
        except BaseException as exc:
            failures = []
            for item in reversed(changed):
                try:
                    if item['backup']:
                        os.replace(work / item['backup'], item['target'])
                    else:
                        Path(item['target']).unlink(missing_ok=True)
                except OSError as restore_error:
                    failures.append(str(restore_error))
            keep = bool(failures)
            if keep:
                raise RuntimeError(f'更新失败且部分恢复未完成；请保留并检查 {work / "recovery.json"}：' + '; '.join(failures)) from exc
            raise RuntimeError('更新失败，已恢复本次写入前的文件：' + str(exc)) from exc
    finally:
        if not keep and work.parent == root:
            shutil.rmtree(work, ignore_errors=True)
