# -*- coding: utf-8 -*-
r"""Offline i18n tests for the bundled Genesis INFO catalog.

Run from the repository root::

    .\.venv\Scripts\python.exe -m unittest discover -s tests -v

Nothing here connects to Genesis, sends COM/AUX or writes CAM data: the tests
only import the offline catalog modules (and, for the tool-level validation
test, the already-inert ``server`` module).
"""
from __future__ import annotations

import codecs
import json
import os
import re
import sys
import unittest

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_DIR not in sys.path:
    sys.path.insert(0, REPO_DIR)

import genesis_info_catalog as catalog  # noqa: E402
import genesis_info_catalog_data as catalog_data  # noqa: E402

CJK_RE = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]')

# Representative queries from the tool's three entry points plus the empty query.
SAMPLE_CASES = (
    {},
    {'query': '钻头尺寸'},
    {'entity': 'layer'},
    {'entity': 'layer', 'data_type': 'TOOL'},
    {'entity': 'check'},
    {'entity': 'check', 'data_type': 'MEAS'},
    {'entity': 'ncset'},
    {'query': 'gTOOLdrill_size'},
)


def _dump(payload):
    return json.dumps(payload, ensure_ascii=False)


def _hit_signature(result):
    return [
        (item['match'], item.get('entity'), item.get('category'),
         item.get('param'), item.get('option'))
        for item in result['matches']
    ]


class EnglishDefaultTest(unittest.TestCase):
    def test_representative_responses_are_cjk_free(self):
        for kwargs in SAMPLE_CASES:
            with self.subTest(kwargs=kwargs):
                payload = catalog.info_catalog(**kwargs)
                self.assertEqual(CJK_RE.findall(_dump(payload)), [])

    def test_non_ascii_query_echo_is_ascii_safe(self):
        payload = catalog.info_catalog(query='钻头尺寸')
        self.assertNotEqual(payload['query'], '钻头尺寸')
        self.assertNotRegex(payload['query'], CJK_RE)
        self.assertEqual(codecs.decode(payload['query'], 'unicode_escape'), '钻头尺寸')

        zh = catalog.info_catalog(query='钻头尺寸', lang='zh')
        self.assertEqual(zh['query'], '钻头尺寸')
        both = catalog.info_catalog(query='钻头尺寸', lang='both')
        self.assertEqual(both['query'], '钻头尺寸')

    def test_source_is_neutral_english(self):
        source = catalog.info_catalog()['source']
        self.assertEqual(set(source), {'kind', 'scope', 'note'})
        for forbidden in ('author', 'title', 'year', 'pages'):
            self.assertNotIn(forbidden, source)
        self.assertEqual(CJK_RE.findall(_dump(source)), [])
        self.assertNotIn('刘才林', _dump(source))

    def test_default_lang_is_english(self):
        result = catalog.info_catalog(entity='layer', data_type='TOOL')
        category = result['category']
        self.assertNotRegex(category['description'], CJK_RE)
        self.assertIn('Drill', category['description'])
        self.assertNotIn('description_zh', category)
        entity = catalog.info_catalog(entity='layer')
        self.assertNotRegex(entity['description'], CJK_RE)
        self.assertNotIn('usage_notes_zh', entity)
        self.assertTrue(all(not CJK_RE.search(note) for note in entity['usage_notes']))

    def test_translation_missing_is_empty_for_the_full_catalog(self):
        for kwargs in SAMPLE_CASES:
            with self.subTest(kwargs=kwargs):
                self.assertEqual(catalog.info_catalog(**kwargs).get('translation_missing'), [])

    def test_every_catalog_description_has_english_text(self):
        count = 0
        for entity in catalog_data.ENTITIES:
            self.assertTrue(entity.get('description_en'), entity['name'])
            self.assertNotRegex(entity['description_en'], CJK_RE)
            count += 1
            for category in entity['categories']:
                self.assertTrue(category.get('description_en'),
                                '%s.%s' % (entity['name'], category['name']))
                self.assertNotRegex(category['description_en'], CJK_RE)
                count += 1
        self.assertEqual(count, 191)

    def test_usage_notes_english_parallels_the_chinese_list(self):
        self.assertEqual(len(catalog_data.USAGE_NOTES), 7)
        self.assertEqual(len(catalog_data.USAGE_NOTES_EN), len(catalog_data.USAGE_NOTES))
        for note in catalog_data.USAGE_NOTES_EN:
            self.assertTrue(note)
            self.assertNotRegex(note, CJK_RE)


class LanguageModesTest(unittest.TestCase):
    def test_zh_keeps_chinese_and_the_same_hit_set(self):
        zh = catalog.info_catalog(query='钻头尺寸', lang='zh')
        en = catalog.info_catalog(query='钻头尺寸')
        self.assertTrue(CJK_RE.search(_dump(zh)))
        self.assertEqual(_hit_signature(zh), _hit_signature(en))
        self.assertNotEqual(zh['matches'][0]['description'], en['matches'][0]['description'])
        self.assertRegex(zh['matches'][0]['description'], CJK_RE)
        zh_entity = catalog.info_catalog(entity='layer', lang='zh')
        self.assertRegex(_dump(zh_entity), CJK_RE)
        self.assertTrue(all(CJK_RE.search(note) for note in zh_entity['usage_notes']))

    def test_both_returns_paired_fields(self):
        category = catalog.info_catalog(
            entity='layer', data_type='TOOL', lang='both')['category']
        self.assertIn('description', category)
        self.assertIn('description_zh', category)
        self.assertNotRegex(category['description'], CJK_RE)
        self.assertRegex(category['description_zh'], CJK_RE)

        entity = catalog.info_catalog(entity='layer', lang='both')
        self.assertIn('description_zh', entity)
        self.assertIn('usage_notes_zh', entity)
        self.assertEqual(len(entity['usage_notes']), len(entity['usage_notes_zh']))
        self.assertNotRegex(_dump(entity['usage_notes']), CJK_RE)
        self.assertRegex(_dump(entity['usage_notes_zh']), CJK_RE)

    def test_chinese_query_still_matches_in_english_mode(self):
        result = catalog.info_catalog(query='钻头尺寸')
        self.assertTrue(result['matches'])
        self.assertEqual(result['matched_lang'], 'zh')
        self.assertTrue(all(item['matched_lang'] in ('zh', 'both') for item in result['matches']))
        self.assertEqual(CJK_RE.findall(_dump(result)), [])

    def test_usage_notes_are_english_on_the_default_query_path(self):
        for kwargs in ({}, {'query': 'drill size'}):
            with self.subTest(kwargs=kwargs):
                result = catalog.info_catalog(**kwargs)
                self.assertTrue(result['usage_notes'])
                self.assertNotRegex(_dump(result['usage_notes']), CJK_RE)
                self.assertTrue(all(note.startswith(('INFO', 'Variable', 'csh', '-o', 'FEATURES', 'Unknown'))
                                    for note in result['usage_notes']))
                self.assertEqual(result['translation_missing'], [])

    def test_english_query_matches_and_reports_en(self):
        result = catalog.info_catalog(query='drill size')
        self.assertTrue(result['matches'])
        self.assertIn(result['matched_lang'], ('en', 'both'))
        self.assertIn('en', {item['matched_lang'] for item in result['matches']})

    def test_variable_query_reports_code_match(self):
        result = catalog.info_catalog(query='gTOOLdrill_size')
        self.assertTrue(result['matches'])
        self.assertEqual(result['matched_lang'], 'code')

    def test_lang_value_is_case_insensitive(self):
        result = catalog.info_catalog(entity='layer', lang='EN')
        self.assertIn('categories', result)
        zh = catalog.info_catalog(entity='layer', lang='Zh')
        self.assertRegex(_dump(zh), CJK_RE)

    def test_invalid_lang_raises(self):
        for value in ('fr', 'english', '', 'zh-cn'):
            with self.subTest(lang=value):
                with self.assertRaises(ValueError):
                    catalog.info_catalog(lang=value)
        with self.assertRaises(ValueError):
            catalog.info_catalog(lang=None)
        with self.assertRaises(ValueError):
            catalog.search('drill', lang='fr')

    def test_search_entry_point_accepts_lang(self):
        result = catalog.search('drill size', lang='both')
        self.assertIn('translation_missing', result)
        self.assertTrue(result['matches'])
        self.assertIn('description_zh', result['matches'][0])


class ServerToolLangTest(unittest.TestCase):
    def test_info_catalog_tool_forwards_and_validates_lang(self):
        import server  # inert import; already exercised by the existing suite

        result = server.info_catalog(entity='layer', data_type='TOOL', lang='EN')
        self.assertNotRegex(result['category']['description'], CJK_RE)
        with self.assertRaises(ValueError):
            server.info_catalog(lang='fr')
        with self.assertRaises(ValueError):
            server.info_catalog(lang=1)


if __name__ == '__main__':
    unittest.main()
