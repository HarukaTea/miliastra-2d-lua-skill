"""只读清点 Scratch (.sb3) 项目的角色、造型、音效与广播消息路由（无需解压或运行原项目）。"""
import argparse
import json
from collections import Counter
from pathlib import Path
from zipfile import BadZipFile, ZipFile


def asset_rows(entries, names):
    rows = []
    for index, entry in enumerate(entries, 1):
        file = entry.get('md5ext') or f"{entry['assetId']}.{entry['dataFormat']}"
        rows.append({'index': index, 'file': file, 'present': file in names,
                     **{key: entry[key] for key in ('name', 'dataFormat', 'rotationCenterX',
                        'rotationCenterY', 'bitmapResolution', 'rate', 'sampleCount') if key in entry}})
    return rows


def read_project(path):
    with ZipFile(path) as archive:
        return json.loads(archive.read('project.json')), set(archive.namelist())


def inventory(path, target=None, full=False):
    project, names = read_project(path)
    targets = []
    totals = Counter()
    missing = set()
    for index, obj in enumerate(project['targets']):
        if target is not None and obj['name'] != target:
            continue
        costumes = asset_rows(obj['costumes'], names)
        sounds = asset_rows(obj['sounds'], names)
        missing.update(a['file'] for a in costumes + sounds if not a['present'])
        scripts = []
        for block_id, b in obj['blocks'].items():
            if isinstance(b, dict) and b.get('topLevel') and not b.get('shadow'):
                scripts.append({'id': block_id, 'opcode': b['opcode'], 'fields': b.get('fields', {})})
        counts = {'costumes': len(costumes), 'sounds': len(sounds), 'top_level_stacks': len(scripts)}
        totals.update(counts)
        row = {'index': index, 'name': obj['name'], 'isStage': obj['isStage'], **counts}
        if full or target is not None:
            row.update(saved_state={k: obj[k] for k in ('x', 'y', 'size', 'direction',
                       'rotationStyle', 'layerOrder', 'visible', 'currentCostume') if k in obj},
                       costume_entries=costumes, sound_entries=sounds, stacks=scripts)
        targets.append(row)
    if not targets:
        raise ValueError(f'no matching target: {target!r}')
    return {'target_count': len(targets), 'totals': dict(totals), 'missing_files': sorted(missing),
            'targets': targets}


def enclosing_stack(blocks, block_id):
    """Walk parent links to the hat or custom block, preserving IDs for source lookup."""
    visited = set()
    while block_id not in visited:
        visited.add(block_id)
        block = blocks.get(block_id)
        if not isinstance(block, dict):
            break
        if block.get('topLevel') or block.get('parent') is None:
            entry = {'id': block_id, 'opcode': block['opcode'], 'fields': block.get('fields', {})}
            if block['opcode'] == 'procedures_definition':
                _, prototype, *_ = block['inputs']['custom_block']
                entry['procedure'] = blocks[prototype]['mutation']['proccode']
            return entry
        block_id = block['parent']
    return None


def broadcast_value(block, blocks, route):
    if route == 'receive':
        return block.get('fields', {}).get('BROADCAST_OPTION')
    inputs = block.get('inputs', {}).get('BROADCAST_INPUT', [])
    if len(inputs) < 2:
        return None
    value = inputs[1]  # Third slot is a shadow, which a reporter can override.
    if isinstance(value, list) and len(value) == 3 and value[0] == 11:
        return value[1:]
    if isinstance(value, str):
        menu = blocks.get(value)
        if isinstance(menu, dict) and menu.get('opcode') == 'event_broadcast_menu':
            return menu.get('fields', {}).get('BROADCAST_OPTION')
    return None


def broadcast_routes(path, message):
    project, _ = read_project(path)
    kinds = {'event_broadcast': 'send', 'event_broadcastandwait': 'send_and_wait',
             'event_whenbroadcastreceived': 'receive'}
    targets = project['targets']
    names = {}
    for target in targets:
        names.update(target.get('broadcasts', {}))
    routes = []
    unresolved = Counter()
    for target_index, target in enumerate(targets):
        blocks = target['blocks']
        for key, block in blocks.items():
            if not isinstance(block, dict) or block.get('shadow'):
                continue
            route = kinds.get(block['opcode'])
            if route is None:
                continue
            value = broadcast_value(block, blocks, route)
            if not isinstance(value, list) or len(value) != 2:
                unresolved[route] += 1
                continue
            label, message_id = value
            label = names.get(message_id, label)
            if message == label or message == message_id:
                routes.append({'target_index': target_index, 'target': target['name'],
                               'route': route, 'block': key, 'name': label, 'message_id': message_id,
                               'stack': enclosing_stack(blocks, key)})
    return {'query': message, 'routes': routes, 'unresolved_totals': dict(unresolved)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('sb3', type=Path, help='Scratch .sb3 项目文件路径')
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--target', help='指定角色或舞台名称，输出其完整造型、音效与积木入口')
    mode.add_argument('--full', action='store_true', help='输出全部角色与舞台的完整明细')
    mode.add_argument('--broadcast', help='按广播名称或 ID 查找所有发送处与接收入口')
    args = p.parse_args()
    try:
        if args.broadcast is not None:
            result = broadcast_routes(args.sb3, args.broadcast)
            status = 0 if result['routes'] else 1
        else:
            result = inventory(args.sb3, args.target, args.full)
            status = 1 if result['missing_files'] else 0
    except (OSError, BadZipFile, ValueError, KeyError, TypeError, AttributeError) as error:
        p.exit(2, f'{error}\n')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return status


if __name__ == '__main__':
    raise SystemExit(main())
