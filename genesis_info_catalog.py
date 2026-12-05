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

_LANG_VALUES = ('en', 'zh', 'both')

_LANG_ERROR = "lang must be 'en', 'zh' or 'both'"

_HINTS = {
    'empty': {
        'zh': '未给出查询词；返回实体清单。可传 query（如 "钻头尺寸"、"gTOOLdrill_size"）或 entity/data_type。',
        'en': 'No query term given; returning the entity list. Pass query (e.g. "drill size" or "gTOOLdrill_size") or entity/data_type.',
    },
    'no_match': {
        'zh': '目录未命中。Genesis 10.05 可能有新字段；可直接用 run_genesis_info 试探，或先查 entity（如 -t layer）。',
        'en': 'No catalog hit. Genesis 10.05 may expose new fields; try run_genesis_info directly, or look up entity first (e.g. -t layer).',
    },
    'variable_not_found': {
        'zh': '目录没有这个变量。可用 info_catalog(query=...) 按中文说明搜索，或直接运行 INFO 查看实际返回。',
        'en': 'The catalog has no such variable. Search info_catalog(query=...) by description, or run INFO to see the actual response.',
    },
}


def _normalise_lang(lang: str) -> str:
    """Validate and normalise the output language."""
    value = lang.strip().lower() if isinstance(lang, str) else ''
    if value not in _LANG_VALUES:
        raise ValueError(_LANG_ERROR)
    return value


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _text_values(field: str, chinese: str, english: str, lang: str,
                 missing: list[str] | None, key: str) -> dict[str, str]:
    """Localized mapping fragment for one Chinese/English text pair.

    ``zh`` keeps the Chinese value only (today's shape), ``en`` uses the English
    value and ``both`` returns the English value plus a ``*_zh`` sibling.
    """
    if lang == 'zh':
        return {field: chinese}
    text = english
    if not text:
        if missing is not None and _is_cjk(chinese):
            missing.append(key)
        text = chinese
    values = {field: text}
    if lang == 'both':
        values[field + '_zh'] = chinese
    return values


def _echo_query(query: str, lang: str) -> str:
    """Echo the query without letting user input put CJK into ``en`` payloads.

    Chinese, Japanese or Korean query text is unicode-escaped in English mode so
    the whole response stays ASCII; ``zh``/``both`` echo the original text.
    """
    if lang != 'en' or query.isascii():
        return query
    return query.encode('unicode_escape').decode('ascii')


def _how_to_values(record: dict[str, Any], lang: str) -> dict[str, str]:
    """Localized ``how_to`` fragment; the Chinese form contains 序号 for check."""
    if lang == 'zh':
        return {'how_to': record['how_to']}
    values = {'how_to': record.get('how_to_en') or record['how_to']}
    if lang == 'both':
        values['how_to_zh'] = record['how_to']
    return values


def _hint_values(name: str, lang: str) -> dict[str, str]:
    pair = _HINTS[name]
    if lang == 'zh':
        return {'hint': pair['zh']}
    values = {'hint': pair['en']}
    if lang == 'both':
        values['hint_zh'] = pair['zh']
    return values


def _error_values(english: str, chinese: str, lang: str) -> dict[str, str]:
    if lang == 'zh':
        return {'error': chinese}
    values = {'error': english}
    if lang == 'both':
        values['error_zh'] = chinese
    return values


def _category_variables(category: dict[str, Any]) -> list[str]:
    if category.get('kind') == 'text':
        return []
    prefix = 'g' + category['name']
    params = category.get('params') or []
    return [prefix + str(param) for param in params] if params else [prefix]


def _how_to(entity: dict[str, Any], category: dict[str, Any],
            lang: str = 'zh') -> str:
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
        parts.append('-o action=<序号>' if lang == 'zh' else '-o action=<n>')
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
                'description_en': category.get('description_en', ''),
                'kind': kind,
                'live': bool(category.get('live')),
                'variables': variables_for_category,
                'how_to': _how_to(entity, category),
                'how_to_en': _how_to(entity, category, 'en'),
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
                    'description_en': category.get('description_en', ''),
                    'how_to': record['how_to'],
                    'how_to_en': record['how_to_en'],
                }
        entities[entity_name] = {
            'name': entity_name,
            'description': entity.get('description', ''),
            'description_en': entity.get('description_en', ''),
            'path': entity.get('path', ''),
            'path_en': entity.get('path_en', ''),
            'example': entity.get('example', ''),
            'categories': entity_categories,
        }

    _CACHE = {
        'source': catalog_data.SOURCE,
        'usage_notes': list(catalog_data.USAGE_NOTES),
        'usage_notes_en': list(catalog_data.USAGE_NOTES_EN),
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
    """Score free-text descriptions, including Chinese substring/bigram overlap.

    English descriptions additionally match on whole query words, so a query such
    as ``drill size`` still hits ``... finished/drill size, drill bit ...``.
    """
    if not description or not term:
        return 0
    lowered = description.lower()
    direct = _score(lowered, term)
    if direct:
        return direct
    if _is_cjk(term):
        if _is_cjk(description):
            overlap = _bigrams(lowered) & _bigrams(term)
            if overlap:
                return 20 + 5 * len(overlap)
            if term in lowered:
                return 25
        return 0
    words = [word for word in re.split(r'[^0-9a-z_+.\-]+', term) if len(word) >= 2]
    if words:
        hits = [word for word in words if word in lowered]
        if len(hits) == len(words):
            return 30 + 5 * len(hits)
        if hits:
            return 15 + 5 * len(hits)
    return 0


def _variable_view(meta: dict[str, Any], lang: str, missing: list[str]) -> dict[str, Any]:
    """Localized view of a gVAR variable record."""
    view: dict[str, Any] = {
        'variable': meta['variable'],
        'entity': meta['entity'],
        'category': meta['category'],
        'param': meta['param'],
    }
    view.update(_text_values(
        'description', meta.get('description', ''), meta.get('description_en', ''),
        lang, missing, f"{meta['entity']}.{meta['category']}.description"))
    view.update(_how_to_values(meta, lang))
    return view


def _category_view(record: dict[str, Any], lang: str, missing: list[str],
                   include_entity: bool = False) -> dict[str, Any]:
    """Localized view of a data-category record."""
    view: dict[str, Any] = {
        'name': record['name'],
        'params': record['params'],
        'options': record['options'],
    }
    view.update(_text_values(
        'description', record.get('description', ''), record.get('description_en', ''),
        lang, missing, f"{record.get('entity', '?')}.{record['name']}.description"))
    view.update({
        'kind': record['kind'],
        'live': record['live'],
        'variables': record['variables'],
    })
    view.update(_how_to_values(record, lang))
    if include_entity:
        view['entity'] = record.get('entity')
    return view


def _matched_lang(chinese_score: int, english_score: int) -> str:
    if chinese_score and english_score:
        return 'both'
    if chinese_score:
        return 'zh'
    if english_score:
        return 'en'
    return 'code'


def _summarise_matched_lang(matches: list[dict[str, Any]]) -> str:
    seen = {item.get('matched_lang') for item in matches}
    if 'both' in seen or ('zh' in seen and 'en' in seen):
        return 'both'
    if 'zh' in seen:
        return 'zh'
    if 'en' in seen:
        return 'en'
    if 'code' in seen:
        return 'code'
    return 'none'


def _search_impl(query: str, limit: int, lang: str, missing: list[str]) -> dict[str, Any]:
    """Language-aware search shared by ``search`` and the MCP payload builder."""
    data = index()
    term = (query or '').strip()
    if not term:
        entities: list[dict[str, Any]] = []
        for name, info in data['entities'].items():
            item: dict[str, Any] = {'entity': name}
            item.update(_text_values(
                'description', info['description'], info.get('description_en', ''),
                lang, missing, f'{name}.description'))
            item.update(_text_values(
                'path', info.get('path', ''), info.get('path_en', ''),
                lang, missing, f'{name}.path'))
            item['category_count'] = len(info['categories'])
            entities.append(item)
        return {
            'query': _echo_query(query, lang),
            'matches': [],
            'entities': entities,
            **_hint_values('empty', lang),
            'matched_lang': 'none',
        }

    lowered = term.lower()
    matches: list[dict[str, Any]] = []

    for variable, meta in data['variables'].items():
        score = _score(variable, lowered)
        if score:
            matches.append({
                'match': 'variable', 'score': score,
                **_variable_view(meta, lang, missing),
                'matched_lang': 'code',
            })

    for entity_name, entity in data['entities'].items():
        name_score = _score(entity_name.lower(), lowered)
        chinese_score = _text_score(entity['description'], lowered)
        english_score = _text_score(entity.get('description_en', ''), lowered)
        score = name_score or chinese_score or english_score
        if score:
            item = {
                'match': 'entity', 'score': score - 5, 'entity': entity_name,
            }
            item.update(_text_values(
                'description', entity['description'], entity.get('description_en', ''),
                lang, missing, f'{entity_name}.description'))
            item.update(_text_values(
                'path', entity.get('path', ''), entity.get('path_en', ''),
                lang, missing, f'{entity_name}.path'))
            item['categories'] = list(entity['categories'])
            item['how_to'] = f'-t {entity_name}' + (
                '' if entity_name == 'root' else f' -e {entity["path"].replace("$JOB", "<job>")}')
            item['matched_lang'] = (
                _matched_lang(chinese_score, english_score)
                if (chinese_score or english_score) else 'code')
            matches.append(item)
        for category in entity['categories'].values():
            category_chinese_score = _text_score(category['description'], lowered)
            category_english_score = _text_score(category.get('description_en', ''), lowered)
            category_score = max(
                _score(category['name'].lower(), lowered),
                category_chinese_score - 10 if category_chinese_score else 0,
                category_english_score - 10 if category_english_score else 0,
            )
            if category_score:
                item = {
                    'match': 'category', 'score': category_score, 'entity': entity_name,
                    'category': category['name'],
                }
                item.update(_text_values(
                    'description', category['description'], category.get('description_en', ''),
                    lang, missing, f"{entity_name}.{category['name']}.description"))
                item.update({
                    'params': category['params'], 'options': category['options'],
                    'variables': category['variables'], 'kind': category['kind'],
                })
                item.update(_how_to_values(category, lang))
                item['matched_lang'] = (
                    _matched_lang(category_chinese_score, category_english_score)
                    if (category_chinese_score or category_english_score) else 'code')
                matches.append(item)
            for param in category['params']:
                param_score = _score(param.lower(), lowered)
                if param_score:
                    item = {
                        'match': 'param', 'score': param_score + 10,
                        'entity': entity_name, 'category': category['name'], 'param': param,
                    }
                    item.update(_text_values(
                        'description', category['description'], category.get('description_en', ''),
                        lang, missing, f"{entity_name}.{category['name']}.description"))
                    item.update(_how_to_values(category, lang))
                    item['matched_lang'] = 'code'
                    matches.append(item)
            for option in category['options']:
                option_score = _score(option.lower(), lowered)
                if option_score:
                    item = {
                        'match': 'option', 'score': option_score + 10,
                        'entity': entity_name, 'category': category['name'], 'option': option,
                    }
                    item.update(_text_values(
                        'description', category['description'], category.get('description_en', ''),
                        lang, missing, f"{entity_name}.{category['name']}.description"))
                    item.update(_how_to_values(category, lang))
                    item['matched_lang'] = 'code'
                    matches.append(item)

    if not matches:
        close = difflib.get_close_matches(lowered, list(data['variables']), n=3, cutoff=0.6)
        return {
            'query': _echo_query(query, lang),
            'matches': [],
            'suggestions': [
                _variable_view(data['variables'][name], lang, missing) for name in close
            ],
            **_hint_values('no_match', lang),
            'matched_lang': 'none',
        }

    matches.sort(key=lambda item: (-item['score'], item.get('entity', ''), item.get('category', '')))
    visible = matches[:max(1, limit)]
    return {
        'query': _echo_query(query, lang),
        'matches': visible,
        'total': len(matches),
        'matched_lang': _summarise_matched_lang(matches),
    }


def search(query: str, limit: int = 10, lang: str = 'en') -> dict[str, Any]:
    """Search entities, categories, params, options, variables and descriptions.

    Chinese and English descriptions are searched in every ``lang`` mode; each
    match reports the text language that matched (``matched_lang``). In English
    mode a non-ASCII query echo is unicode-escaped so the payload stays ASCII.
    """
    language = _normalise_lang(lang)
    missing: list[str] = []
    result = _search_impl(query, limit, language, missing)
    if language != 'zh':
        result['translation_missing'] = _unique(missing)
    return result


def _with_translation_meta(result: dict[str, Any], lang: str,
                           missing: list[str]) -> dict[str, Any]:
    """Attach ``translation_missing`` to en/both responses (never to zh)."""
    if lang != 'zh':
        result['translation_missing'] = _unique(missing)
    return result


def describe_variable(name: str, lang: str = 'en') -> dict[str, Any] | None:
    """Resolve gXXX back to entity/category/param."""
    language = _normalise_lang(lang)
    missing: list[str] = []
    data = index()
    term = (name or '').strip()
    if not term:
        return None
    lowered = term.lower()
    if not lowered.startswith('g'):
        lowered = 'g' + lowered
    exact = data['variables'].get(lowered)
    if exact:
        return _with_translation_meta(
            {**_variable_view(exact, language, missing), 'match': 'exact'}, language, missing)

    for variable, meta in data['variables'].items():
        if variable.startswith(lowered):
            return _with_translation_meta(
                {**_variable_view(meta, language, missing), 'match': 'prefix'}, language, missing)

    close = difflib.get_close_matches(lowered, list(data['variables']), n=3, cutoff=0.6)
    if close:
        return _with_translation_meta({
            'match': 'suggestion',
            'suggestions': [_variable_view(data['variables'][item], language, missing) for item in close],
        }, language, missing)
    result = {
        'match': 'not_found',
        'suggestions': [],
        **_hint_values('variable_not_found', language),
    }
    return _with_translation_meta(result, language, missing)


def _entity_detail_impl(entity: str, lang: str, missing: list[str],
                        include_entity: bool = True) -> dict[str, Any] | None:
    data = index()
    name = (entity or '').strip()
    found = data['entities'].get(name) or data['entities'].get(name.lower())
    if found:
        result: dict[str, Any] = {'name': found['name']}
        result.update(_text_values(
            'description', found['description'], found.get('description_en', ''),
            lang, missing, f"{found['name']}.description"))
        result.update(_text_values(
            'path', found.get('path', ''), found.get('path_en', ''),
            lang, missing, f"{found['name']}.path"))
        result['example'] = found.get('example', '')
        result['categories'] = {
            category_name: _category_view(record, lang, missing, include_entity=include_entity)
            for category_name, record in found['categories'].items()
        }
        return result
    close = difflib.get_close_matches(name.lower(), list(data['entities']), n=3, cutoff=0.5)
    if close:
        result = _error_values(f'unknown entity {entity!r}', f'未知实体 {entity!r}', lang)
        result['suggestions'] = close
        return result
    return None


def entity_detail(entity: str, lang: str = 'en') -> dict[str, Any] | None:
    language = _normalise_lang(lang)
    missing: list[str] = []
    result = _entity_detail_impl(entity, language, missing, include_entity=True)
    if result is None:
        return None
    return _with_translation_meta(result, language, missing)


def _category_detail_impl(entity: str, data_type: str, lang: str,
                          missing: list[str]) -> dict[str, Any] | None:
    data = index()
    entity_info = data['entities'].get((entity or '').strip())
    if not entity_info:
        return None
    wanted = (data_type or '').strip()
    found = entity_info['categories'].get(wanted) or entity_info['categories'].get(wanted.upper())
    if found:
        return _category_view(found, lang, missing, include_entity=True)
    alias = catalog_data.ERRATA_ALIASES.get(wanted.upper())
    if alias and alias in entity_info['categories']:
        view = _category_view(entity_info['categories'][alias], lang, missing, include_entity=True)
        view['errata_alias'] = f'{wanted} → {alias}'
        return view
    close = difflib.get_close_matches(wanted.upper(), list(entity_info['categories']), n=3, cutoff=0.5)
    if close:
        result = _error_values(
            f'entity {entity!r} has no data category {data_type!r}',
            f'实体 {entity!r} 没有数据类别 {data_type!r}', lang)
        result['suggestions'] = close
        return result
    return None


def category_detail(entity: str, data_type: str, lang: str = 'en') -> dict[str, Any] | None:
    language = _normalise_lang(lang)
    missing: list[str] = []
    result = _category_detail_impl(entity, data_type, language, missing)
    if result is None:
        return None
    return _with_translation_meta(result, language, missing)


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
        result['warnings'].append(f'cannot parse arguments: {exc}')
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
                result['warnings'].append(f'{token} is missing a value')
                break
            key, value = token, tokens[index_pos + 1]
            index_pos += 2
        elif token == '-help':
            result['mode'] = 'help'
            index_pos += 1
            continue
        else:
            result['warnings'].append(f'unrecognised argument: {token!r}')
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
        result['warnings'].append(f'catalog has no entity {entity!r}')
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
                        f'{result["data_type"]!r} is a legacy spelling; the supported name is {alias!r}')
                    result['suggestions'].append(alias)
                else:
                    result['warnings'].append(
                        f'catalog has no data category {result["data_type"]!r} for entity {entity!r}')
                    result['suggestions'].extend(
                        _suggest(result['data_type'], list(entity_info['categories'])))
                    result['catalog_hit'] = False
            else:
                result['category'] = category
                if category['params']:
                    unknown = [item for item in result['params'] if item not in category['params']]
                    for item in unknown:
                        result['warnings'].append(f'{item!r} is not a catalog parameter of {category["name"]!r}')
                        result['suggestions'].extend(_suggest(item, category['params']))
                if category['options']:
                    unknown_options = [item for item in result['options'] if item not in category['options']]
                    for item in unknown_options:
                        result['warnings'].append(f'{item!r} is not a catalog option of {category["name"]!r}')
                        result['suggestions'].extend(_suggest(item, category['options']))
                if category['kind'] == 'text':
                    result['warnings'].append(
                        f'{category["name"]!r} is text output and produces no set gVAR variables; read raw_lines instead')
        if entity != 'root' and not result['path']:
            result['warnings'].append(f'entity {entity!r} requires an -e path ({entity_info["path"]})')
    return result


def hint_for_failure(args: str, status: int | None = None) -> str:
    """Build a short, actionable hint for a failed INFO call."""
    validation = validate_args(args)
    pieces: list[str] = []
    if status is not None:
        pieces.append(f'Genesis status {status}')
    if validation['warnings']:
        pieces.append('; '.join(validation['warnings']))
    if validation['suggestions']:
        pieces.append('possible correct spelling: ' + ', '.join(dict.fromkeys(validation['suggestions'])))
    if not validation['catalog_hit'] and validation['entity']:
        pieces.append("use info_catalog(entity=...) to list this entity's data categories")
    return '; '.join(pieces)


def _usage_notes(data: dict[str, Any], lang: str, missing: list[str]) -> list[str]:
    """Return the usage notes in the requested language, note by note."""
    chinese_notes = list(data['usage_notes'])
    if lang == 'zh':
        return chinese_notes
    english_notes = list(data.get('usage_notes_en') or [])
    localized: list[str] = []
    for position, chinese in enumerate(chinese_notes):
        english = english_notes[position] if position < len(english_notes) else ''
        if not english:
            missing.append(f'USAGE_NOTES[{position}]')
            english = chinese
        localized.append(english)
    return localized


def info_catalog(query: str = '', entity: str = '', data_type: str = '',
                 lang: str = 'en') -> dict[str, Any]:
    """MCP tool payload: entity detail, category detail, search, or index.

    ``lang='en'`` (default) returns English titles/descriptions/notes and lists any
    missing translation under ``translation_missing``; ``lang='zh'`` keeps the
    Chinese output; ``lang='both'`` returns the English value plus a ``*_zh``
    sibling. Search always matches both Chinese and English descriptions and
    reports the language that matched in ``matched_lang``. English payloads stay
    ASCII: a non-ASCII query echo is unicode-escaped in the ``query`` field.
    """
    language = _normalise_lang(lang)
    missing: list[str] = []
    data = index()
    if entity and data_type:
        detail = _category_detail_impl(entity, data_type, language, missing)
        if detail is None:
            result = _error_values(f'unknown entity {entity!r}', f'未知实体 {entity!r}', language)
            result['entities'] = entity_names()
            return _with_translation_meta(result, language, missing)
        return _with_translation_meta(
            {'source': data['source'], 'entity': entity, 'category': detail},
            language, missing)
    if entity:
        detail = _entity_detail_impl(entity, language, missing, include_entity=False)
        if detail is None:
            result = _error_values(f'unknown entity {entity!r}', f'未知实体 {entity!r}', language)
            result['entities'] = entity_names()
            return _with_translation_meta(result, language, missing)
        result = {
            'source': data['source'],
            'entity': detail.get('name', entity),
            'description': detail.get('description'),
        }
        if 'description_zh' in detail:
            result['description_zh'] = detail['description_zh']
        result['path'] = detail.get('path')
        if 'path_zh' in detail:
            result['path_zh'] = detail['path_zh']
        result['example'] = detail.get('example')
        result['categories'] = (
            list(detail['categories'].values()) if 'categories' in detail
            else detail.get('suggestions')
        )
        result['usage_notes'] = _usage_notes(data, language, missing)
        if language == 'both':
            result['usage_notes_zh'] = list(data['usage_notes'])
        return _with_translation_meta(result, language, missing)
    found = _search_impl(query if query.strip() else '', 10, language, missing)
    result = {
        'source': data['source'],
        **found,
        'usage_notes': _usage_notes(data, language, missing),
    }
    if language == 'both':
        result['usage_notes_zh'] = list(data['usage_notes'])
    return _with_translation_meta(result, language, missing)


def catalog_payload(query: str = '', entity: str = '', data_type: str = '',
                    lang: str = 'en') -> dict[str, Any]:
    """Backward-compatible alias used by the MCP server."""
    return info_catalog(query=query, entity=entity, data_type=data_type, lang=lang)
