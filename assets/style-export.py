"""把单页风格参数导出为可粘贴进既有 Lua 脚本的 local THEME 配置。"""
import argparse
import math
from pathlib import Path
import re
from style_common import library_lock, load_card, read_index

COLOR = re.compile(r'#[0-9a-fA-F]{6}\Z')


def lua_string(value):
    escapes = {'\\': '\\\\', '"': '\\"', '\n': '\\n', '\r': '\\r', '\t': '\\t'}
    return '"' + ''.join(escapes.get(c, '\\%03d' % ord(c) if ord(c) < 32 or ord(c) == 127 else c)
                         for c in value) + '"'


def lua_value(value, path='', depth=0):
    if value is None:
        return 'nil'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError(path + ' 含非有限数值')
        return repr(value)
    if isinstance(value, str):
        if path.startswith(('colors.', 'states.')) and COLOR.fullmatch(value):
            return 'Color(%d, %d, %d, 255)' % tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))
        if path.startswith('colors.'):
            raise ValueError(path + ' 必须为 #RRGGBB 或 null')
        return lua_string(value)
    if isinstance(value, (dict, list)):
        lines = ['{']
        items = value.items() if isinstance(value, dict) else enumerate(value, 1)
        for key, item in items:
            child = (path + '.' if path else '') + str(key)
            prefix = '[' + (lua_string(str(key)) if isinstance(value, dict) else str(key)) + '] = '
            comment = ' -- 未记录或未验证；使用前按目标界面补齐' if item is None else ''
            lines.append('    ' * (depth + 1) + prefix + lua_value(item, child, depth + 1) + ',' + comment)
        lines.append('    ' * depth + '}')
        return '\n'.join(lines)
    raise ValueError(path + ' 的参数类型不支持')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--db', required=True, help='项目风格库的 style-digest.tsv 路径')
    ap.add_argument('--slug', required=True, help='风格卡文件标识')
    ap.add_argument('--view', help='页面 id；多页卡必须明确指定，单页卡可省略')
    ap.add_argument('--out', required=True, help='输出 Lua 配置片段路径，相对调用目录')
    args = ap.parse_args(argv)
    if not args.slug or any(not (c.isalnum() or c in '-_') for c in args.slug):
        ap.error('--slug 只能包含文字、数字、下划线和连字符')
    db = Path(args.db).resolve()
    source = db.parent / 'style-cards' / (args.slug + '.json')
    target = Path(args.out).resolve()
    if target in (db, source):
        ap.error('输出不能覆盖风格索引或风格卡 JSON')
    try:
        with library_lock(db.parent, read_only=True):
            if not any(row['slug'] == args.slug for row in read_index(db)):
                raise ValueError(f'{db} 中未收录风格卡 {args.slug}')
            data = load_card(source, db.parent)
        design = data.get('design', {})
        views = design.get('views', [])
        if not views:
            ap.error('此卡尚无页面参数；先根据参考图整理 design.views，不从统计色板猜用途')
        if design.get('schema_version') != 1:
            ap.error('仅支持 design.schema_version = 1 的统一参数')
        matches = [v for v in views if v['id'] == args.view] if args.view else views
        if len(matches) != 1:
            ap.error('请用 --view 选择一个页面：' + ', '.join(v['id'] for v in views))
        view = matches[0]
        tokens = view['tokens']
        config = {'id': args.slug, 'view': view['id'], 'canvas': view['canvas']}
        for section in ('colors', 'font_sizes', 'spacing', 'shape', 'states'):
            config[section] = tokens.get(section)
        # 注释中的换行折成空格；正文字符串单独转义，不执行 JSON 中的文本。
        evidence = ' '.join(str(view.get('evidence', '未记录来源')).splitlines())
        header = [
            '-- 主题配置片段：粘贴到既有脚本的配置区、使用 THEME 的代码之前。',
            '-- 来源：%s.json / %s' % (args.slug, ' '.join(str(view['id']).splitlines())),
            '-- 参数依据：' + evidence,
            '-- 颜色调用官方 Color(r, g, b, a)，通道范围 0–255。',
            '-- canvas 是设计画布；尺寸数组为宽高或偏移，字号数组为范围，需自行选定实际字号。',
            '-- nil 是未知项，不提供默认效果；状态只是外观参数，不包含点击或动画逻辑。',
            '-- 本片段不创建控件、不加载外部模块，不改变已有生命周期和模板索引。',
            '-- 包内字体仅供本地预览，本片段不会给游戏导入字体；实机效果仍需验证。',
            '',
        ]
        rendered = '\n'.join(header) + 'local THEME = ' + lua_value(config) + '\n'
    except (OSError, ValueError, KeyError, TypeError) as exc:
        ap.error('无法导出主题参数：' + str(exc))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(rendered, encoding='utf-8')
    print('已导出 %s / %s：%s' % (args.slug, view['id'], target))
    print('这是配置片段；将 local THEME 整段放进现有脚本的配置区。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
