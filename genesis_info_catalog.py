# -*- coding: utf-8 -*-
"""Genesis INFO 目录的查询与校验逻辑（离线，不连接 Genesis）。

目标：让调用方（AI/脚本）在真正执行 INFO 之前，就能知道
"某个实体/数据类别是什么、参数和选项有哪些、会得到哪些 gVAR 变量、该怎么写 args"。

数据来源见 genesis_info_catalog_data.py；本模块只做索引、搜索、变量反查和参数校验。
校验是"提示型"的：Genesis 10.05 可能有目录里没有的新字段，因此永远不阻断调用。
"""

from __future__ import annotations

import difflib
import re
import shlex
from typing import Any

import genesis_info_catalog_data as catalog_data

_CACHE: dict[str, Any] | None = None

_ARG_KEYS = {
    '-t': 'entity',
    '-e': 'path',
    '-d': 'data_type',
    '-p': 'params',
    '-o': 'options',
    '-s': 'serial',
    '-m': 'mode',
}


def _category_variables(category: dict[str, Any]) -> list[str]:
    if category.get('kind') == 'text':
        return []
    prefix = 'g' + category['name']
    params = category.get('params') or []
    return [prefix + str(param) for param in params] if params else [prefix]


def _how_to(entity: dict[str, Any], category: dict[str, Any]) -> str:
    path = entity['path'].replace('$JOB', '<job>')
    parts = [f'-t {entity["name"]}']
    if entity['name'] != 'root':
        parts.append(f'-e {path}')
    parts.append(f'-d {category["name"]}')
    params = category.get('params') or []
    options = category.get('options') or []
    if params:
        parts.append(f'-p {params[0]}')
    if 'action' in options:
        parts.append('-o action=<序号>')
    elif options:
        parts.append(f'-o {options[0]}')
    return ' '.join(parts)


def index() -> dict[str, Any]:
    """Build (once) the searchable index over the catalog data."""
    global _CACHE
    if _CACHE is not None:
        return _CACHE

    entities: dict[str, Any] = {}
    variables: dict[str, dict[str, Any]] = {}
    categories: dict[str, list[dict[str, Any]]] = {}

    for entity in catalog_data.ENTITIES:
        entity_name = entity['name']
        entity_categories: dict[str, Any] = {}
        for category in entity['categories']:
            kind = category.get('kind', 'vars')
            variables_for_category = _category_variables(category)
            record = {
                'name': category['name'],
                'params': list(category.get('params') or []),
                'options': list(category.get('options') or []),
                'description': category.get('description', ''),
                'kind': kind,
                'live': bool(category.get('live')),
                'variables': variables_for_category,
                'how_to': _how_to(entity, category),
                'entity': entity_name,
            }
            entity_categories[category['name']] = record
            categories.setdefault(category['name'].upper(), []).append(record)
            for variable in variables_for_category:
                param = variable[len('g') + len(category['name']):]
                variables[variable.lower()] = {
                    'variable': variable,
                    'entity': entity_name,
                    'category': category['name'],
                    'param': param or None,
                    'description': category.get('description', ''),
                    'how_to': record['how_to'],
                }
        entities[entity_name] = {
            'name': entity_name,
            'description': entity.get('description', ''),
            'path': entity.get('path', ''),
            'example': entity.get('example', ''),
            'categories': entity_categories,
        }

    _CACHE = {
        'source': catalog_data.SOURCE,
        'usage_notes': list(catalog_data.USAGE_NOTES),
        'errata': dict(catalog_data.ERRATA_ALIASES),
        'entities': entities,
        'categories': categories,
        'variables': variables,
    }
    return _CACHE


def entity_names() -> list[str]:
    return list(index()['entities'])


def _score(entry: str, term: str) -> int:
    if entry == term:
        return 100
    if entry.startswith(term):
        return 80
    if term in entry:
        return 60
    return 0


def _is_cjk(text: str) -> bool:
    return any('\u4e00' <= char <= '\u9fff' for char in text)


def _bigrams(text: str) -> set[str]:
    return {text[index:index + 2] for index in range(len(text) - 1)}


def _text_score(description: str, term: str) -> int:
    """Score free-text descriptions, including Chinese substring/bigram overlap."""
    if not description or not term:
        return 0
    lowered = description.lower()
    direct = _score(lowered, term)
    if direct:
        return direct
    if _is_cjk(term) and _is_cjk(description):
        overlap = _bigrams(lowered) & _bigrams(term)
        if overlap:
            return 20 + 5 * len(overlap)
        if term in lowered:
            return 25
    return 0


def search(query: str, limit: int = 10) -> dict[str, Any]:
    """Search entities, categories, params, options, variables and descriptions."""
    data = index()
    term = (query or '').strip()
    if not term:
        return {
            'query': query,
            'matches': [],
            'entities': [
                {
                    'entity': name,
                    'description': info['description'],
                    'path': info['path'],
                    'category_count': len(info['categories']),
                }
                for name, info in data['entities'].items()
            ],
            'hint': '未给出查询词；返回实体清单。可传 query（如 "钻头尺寸"、"gTOOLdrill_size"）或 entity/data_type。',
        }

    lowered = term.lower()
    matches: list[dict[str, Any]] = []

    for variable, meta in data['variables'].items():
        score = _score(variable, lowered)
        if score:
            matches.append({'match': 'variable', 'score': score, **meta})

    for entity_name, entity in data['entities'].items():
        score = _score(entity_name.lower(), lowered) or _text_score(entity['description'], lowered)
        if score:
            matches.append({
                'match': 'entity', 'score': score - 5, 'entity': entity_name,
                'description': entity['description'], 'path': entity['path'],
                'categories': list(entity['categories']),
                'how_to': f'-t {entity_name}' + ('' if entity_name == 'root' else f' -e {entity["path"].replace("$JOB", "<job>")}'),
            })
        for category in entity['categories'].values():
            category_score = max(
                _score(category['name'].lower(), lowered),
                _text_score(category['description'], lowered) - 10,
            )
            if category_score:
                matches.append({
                    'match': 'category', 'score': category_score, 'entity': entity_name,
                    'category': category['name'], 'description': category['description'],
                    'params': category['params'], 'options': category['options'],
                    'variables': category['variables'], 'kind': category['kind'],
                    'how_to': category['how_to'],
                })
            for param in category['params']:
                if _score(param.lower(), lowered):
                    matches.append({
                        'match': 'param', 'score': _score(param.lower(), lowered) + 10,
                        'entity': entity_name, 'category': category['name'], 'param': param,
                        'description': category['description'], 'how_to': category['how_to'],
                    })
            for option in category['options']:
                if _score(option.lower(), lowered):
                    matches.append({
                        'match': 'option', 'score': _score(option.lower(), lowered) + 10,
                        'entity': entity_name, 'category': category['name'], 'option': option,
                        'description': category['description'], 'how_to': category['how_to'],
                    })

    if not matches:
        close = difflib.get_close_matches(lowered, list(data['variables']), n=3, cutoff=0.6)
        return {
            'query': query,
            'matches': [],
            'suggestions': [
                {'variable': data['variables'][name]['variable'], **data['variables'][name]} for name in close
            ],
            'hint': '目录未命中。Genesis 10.05 可能有新字段；可直接用 run_genesis_info 试探，或先查 entity（如 -t layer）。',
        }

    matches.sort(key=lambda item: (-item['score'], item.get('entity', ''), item.get('category', '')))
    return {'query': query, 'matches': matches[:max(1, limit)], 'total': len(matches)}


def describe_variable(name: str) -> dict[str, Any] | None:
    """Resolve gXXX back to entity/category/param."""
    data = index()
    term = (name or '').strip()
    if not term:
        return None
    lowered = term.lower()
    if not lowered.startswith('g'):
        lowered = 'g' + lowered
    exact = data['variables'].get(lowered)
    if exact:
        return {**exact, 'match': 'exact'}

    for variable, meta in data['variables'].items():
        if variable.startswith(lowered):
            return {**meta, 'match': 'prefix'}

    close = difflib.get_close_matches(lowered, list(data['variables']), n=3, cutoff=0.6)
    if close:
        return {'match': 'suggestion',
                'suggestions': [data['variables'][item] for item in close]}
    return {'match': 'not_found',
            'suggestions': [],
            'hint': '目录没有这个变量。可用 info_catalog(query=...) 按中文说明搜索，或直接运行 INFO 查看实际返回。'}


def entity_detail(entity: str) -> dict[str, Any] | None:
    data = index()
    name = (entity or '').strip()
    found = data['entities'].get(name) or data['entities'].get(name.lower())
    if found:
        return found
    close = difflib.get_close_matches(name.lower(), list(data['entities']), n=3, cutoff=0.5)
    return {'error': f'未知实体 {entity!r}', 'suggestions': close} if close else None


def category_detail(entity: str, data_type: str) -> dict[str, Any] | None:
    data = index()
    entity_info = data['entities'].get((entity or '').strip())
    if not entity_info:
        return None
    wanted = (data_type or '').strip()
    found = entity_info['categories'].get(wanted) or entity_info['categories'].get(wanted.upper())
    if found:
        return found
    alias = catalog_data.ERRATA_ALIASES.get(wanted.upper())
    if alias and alias in entity_info['categories']:
        return {**entity_info['categories'][alias], 'errata_alias': f'{wanted} → {alias}'}
    close = difflib.get_close_matches(wanted.upper(), list(entity_info['categories']), n=3, cutoff=0.5)
    return {'error': f'实体 {entity!r} 没有数据类别 {data_type!r}', 'suggestions': close} if close else None


def _suggest(value: str, candidates: list[str], limit: int = 3) -> list[str]:
    """Case-insensitive close match that keeps the catalog's original spelling."""
    lookup = {candidate.upper(): candidate for candidate in candidates}
    close = difflib.get_close_matches(value.upper(), list(lookup), n=limit, cutoff=0.5)
    return [lookup[item] for item in close]


def validate_args(args: str) -> dict[str, Any]:
    """Parse INFO args and compare them with the catalog (advisory only)."""
    data = index()
    result: dict[str, Any] = {
        'entity': None, 'path': None, 'data_type': None,
        'params': [], 'options': [], 'serial': None, 'mode': None,
        'warnings': [], 'suggestions': [], 'catalog_hit': False,
    }
    try:
        tokens = shlex.split(args)
    except ValueError as exc:
        result['warnings'].append(f'参数无法解析：{exc}')
        return result

    index_pos = 0
    while index_pos < len(tokens):
        token = tokens[index_pos]
        matched = re.fullmatch(r'(-t|-e|-d|-p|-o|-s|-m)=(.*)', token)
        if matched:
            key, value = matched.group(1), matched.group(2)
            index_pos += 1
        elif token in _ARG_KEYS:
            if index_pos + 1 >= len(tokens):
                result['warnings'].append(f'{token} 缺少取值')
                break
            key, value = token, tokens[index_pos + 1]
            index_pos += 2
        elif token == '-help':
            result['mode'] = 'help'
            index_pos += 1
            continue
        else:
            result['warnings'].append(f'无法识别的参数：{token!r}')
            index_pos += 1
            continue

        field = _ARG_KEYS[key]
        if field == 'params':
            result['params'].extend(part for part in re.split(r'[+,]', value) if part)
        elif field == 'options':
            result['options'].extend(part for part in re.split(r'[+,]', value) if part)
        else:
            result[field] = value

    entity = result['entity']
    entity_info = data['entities'].get(entity) if entity else None
    if entity and not entity_info:
        result['warnings'].append(f'目录中没有实体 {entity!r}')
        result['suggestions'].extend(_suggest(entity, list(data['entities'])))
        return result

    if entity_info:
        result['catalog_hit'] = True
        if result['data_type']:
            category = entity_info['categories'].get(result['data_type'])
            if category is None:
                alias = catalog_data.ERRATA_ALIASES.get(result['data_type'].upper())
                category = entity_info['categories'].get(alias) if alias else None
                if category is not None:
                    result['warnings'].append(
                        f'{result["data_type"]!r} 是原书中的拼写，正确写法是 {alias!r}')
                    result['suggestions'].append(alias)
                else:
                    result['warnings'].append(
                        f'实体 {entity!r} 的目录里没有数据类别 {result["data_type"]!r}')
                    result['suggestions'].extend(
                        _suggest(result['data_type'], list(entity_info['categories'])))
                    result['catalog_hit'] = False
            else:
                result['category'] = category
                if category['params']:
                    unknown = [item for item in result['params'] if item not in category['params']]
                    for item in unknown:
                        result['warnings'].append(f'{category["name"]} 的目录参数中没有 {item!r}')
                        result['suggestions'].extend(_suggest(item, category['params']))
                if category['options']:
                    unknown_options = [item for item in result['options'] if item not in category['options']]
                    for item in unknown_options:
                        result['warnings'].append(f'{category["name"]} 的目录选项中没有 {item!r}')
                        result['suggestions'].extend(_suggest(item, category['options']))
                if category['kind'] == 'text':
                    result['warnings'].append(
                        f'{category["name"]} 是文本型输出，不产生 set gVAR 变量，需要用 raw_lines 读取')
        if entity != 'root' and not result['path']:
            result['warnings'].append(f'实体 {entity!r} 需要 -e 路径（{entity_info["path"]}）')
    return result


def hint_for_failure(args: str, status: int | None = None) -> str:
    """Build a short, actionable hint for a failed INFO call."""
    validation = validate_args(args)
    pieces: list[str] = []
    if status is not None:
        pieces.append(f'Genesis 状态码 {status}')
    if validation['warnings']:
        pieces.append('；'.join(validation['warnings']))
    if validation['suggestions']:
        pieces.append('可能的正确写法：' + '、'.join(dict.fromkeys(validation['suggestions'])))
    if not validation['catalog_hit'] and validation['entity']:
        pieces.append('可用 info_catalog(entity=...) 查看该实体的数据类别')
    return '；'.join(pieces)


def catalog_payload(query: str = '', entity: str = '', data_type: str = '') -> dict[str, Any]:
    """MCP tool payload: entity detail, category detail, search, or index."""
    data = index()
    if entity and data_type:
        detail = category_detail(entity, data_type)
        if detail is None:
            return {'error': f'未知实体 {entity!r}', 'entities': entity_names()}
        return {'source': data['source'], 'entity': entity, 'category': detail}
    if entity:
        detail = entity_detail(entity)
        if detail is None:
            return {'error': f'未知实体 {entity!r}', 'entities': entity_names()}
        return {
            'source': data['source'],
            'entity': detail.get('name', entity),
            'description': detail.get('description'),
            'path': detail.get('path'),
            'example': detail.get('example'),
            'categories': [
                {
                    'name': item['name'],
                    'params': item['params'],
                    'options': item['options'],
                    'description': item['description'],
                    'kind': item['kind'],
                    'live': item['live'],
                    'variables': item['variables'],
                    'how_to': item['how_to'],
                }
                for item in (detail.get('categories') or {}).values()
            ] if 'categories' in detail else detail.get('suggestions'),
            'usage_notes': data['usage_notes'],
        }
    found = search(query) if query.strip() else search('')
    return {'source': data['source'], **found, 'usage_notes': data['usage_notes']}
