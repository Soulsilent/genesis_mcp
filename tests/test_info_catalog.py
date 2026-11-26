import unittest

import genesis_info_catalog as catalog


class GenesisInfoCatalogTests(unittest.TestCase):
    def test_index_covers_known_entities_and_categories(self):
        data = catalog.index()
        for entity in ('root', 'job', 'step', 'layer', 'matrix', 'check', 'stackup', 'ncset'):
            self.assertIn(entity, data['entities'])
        self.assertIn('TOOL', data['entities']['layer']['categories'])
        self.assertGreaterEqual(len(data['entities']), 20)

    def test_search_by_chinese_description_and_variable(self):
        chinese = catalog.search('钻头尺寸')
        self.assertTrue(chinese['matches'])
        self.assertTrue(any(item.get('category') == 'TOOL' and item.get('entity') == 'layer'
                            for item in chinese['matches']))
        variable = catalog.search('gTOOLdrill_size')
        self.assertEqual(variable['matches'][0]['match'], 'variable')
        self.assertEqual(variable['matches'][0]['category'], 'TOOL')

    def test_describe_variable_exact_and_suggestion(self):
        detail = catalog.describe_variable('gTOOLdrill_size')
        self.assertEqual(detail['entity'], 'layer')
        self.assertEqual(detail['category'], 'TOOL')
        self.assertEqual(detail['param'], 'drill_size')
        self.assertIn('-t layer', detail['how_to'])

        self.assertEqual(catalog.describe_variable('gROWlayer_type')['category'], 'ROW')
        self.assertIsNone(catalog.describe_variable(''))
        uncertain = catalog.describe_variable('gTOTALLY_UNKNOWN')
        self.assertIn(uncertain['match'], {'suggestion', 'prefix', 'not_found'})

    def test_category_detail_lists_expected_variables(self):
        detail = catalog.category_detail('layer', 'TOOL')
        self.assertIn('gTOOLnum', detail['variables'])
        self.assertIn('drill_size', detail['params'])
        self.assertIn('-d TOOL', detail['how_to'])

        missing = catalog.category_detail('layer', 'TOOLL')
        self.assertIn('suggestions', missing)
        self.assertIn('TOOL', missing['suggestions'])

        self.assertIsNone(catalog.category_detail('layer', 'ZZZZZ'))
        self.assertIsNone(catalog.category_detail('no_such_entity', 'TOOL'))

    def test_validate_args_accepts_known_query(self):
        result = catalog.validate_args('-t layer -e 123/orig/c1 -d TOOL')
        self.assertTrue(result['catalog_hit'])
        self.assertEqual(result['warnings'], [])
        self.assertEqual(result['data_type'], 'TOOL')
        self.assertIn('gTOOLnum', result['category']['variables'])

    def test_validate_args_suggests_on_unknown_data_type(self):
        result = catalog.validate_args('-t layer -e 123/orig/c1 -d TOOLL')
        self.assertFalse(result['catalog_hit'])
        self.assertTrue(result['warnings'])
        self.assertIn('TOOL', result['suggestions'])

    def test_validate_args_maps_errata_alias(self):
        result = catalog.validate_args('-t step -e 123/orig -d CHICKS_LIST')
        self.assertIn('CHECKS_LIST', result['suggestions'])
        self.assertTrue(any('拼写' in warning for warning in result['warnings']))

    def test_validate_args_warns_missing_path_and_unknown_entity(self):
        missing_path = catalog.validate_args('-t layer -d TOOL')
        self.assertTrue(any('需要 -e' in warning for warning in missing_path['warnings']))

        unknown_entity = catalog.validate_args('-t layr -e 1/2/3 -d TOOL')
        self.assertTrue(unknown_entity['warnings'])
        self.assertIn('layer', unknown_entity['suggestions'])

    def test_validate_args_flags_unknown_params_and_text_output(self):
        params = catalog.validate_args('-t layer -e 1/2/3 -d TOOL -p dril_size')
        self.assertTrue(any('目录参数中没有' in warning for warning in params['warnings']))
        self.assertIn('drill_size', params['suggestions'])

        text = catalog.validate_args('-t layer -e 1/2/3 -d FEATURES')
        self.assertTrue(any('文本型输出' in warning for warning in text['warnings']))

    def test_catalog_payload_modes(self):
        index_payload = catalog.catalog_payload()
        self.assertIn('entities', index_payload)
        self.assertGreaterEqual(len(index_payload['entities']), 20)

        entity_payload = catalog.catalog_payload(entity='matrix')
        names = [item['name'] for item in entity_payload['categories']]
        self.assertIn('ROW', names)
        row = next(item for item in entity_payload['categories'] if item['name'] == 'ROW')
        self.assertIn('gROWname', row['variables'])

        category_payload = catalog.catalog_payload(entity='matrix', data_type='COL')
        self.assertEqual(category_payload['category']['name'], 'COL')
        self.assertTrue(category_payload['category']['variables'])

    def test_hint_for_failure_mentions_suggestions(self):
        hint = catalog.hint_for_failure('-t layer -e 1/2/3 -d TOOLL')
        self.assertIn('TOOL', hint)


if __name__ == '__main__':
    unittest.main()
