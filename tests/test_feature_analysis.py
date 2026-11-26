import unittest

from feature_analysis import parse_feature_info


class FeatureAnalysisTests(unittest.TestCase):
    def test_input_limits_fail_closed(self):
        with self.assertRaisesRegex(ValueError, 'safety limits'):
            parse_feature_info(['x'] * 100001)
        with self.assertRaisesRegex(ValueError, 'safety limits'):
            parse_feature_info(['x' * 65537])
        with self.assertRaisesRegex(ValueError, 'safety limits'):
            parse_feature_info(['valid', None])

    def test_malformed_text_attribute_reports_partial_parse(self):
        line = "#1 #T 1 2 standard P 0 N 1 1 1 TEST 1 ;.foo='broken\n"
        result = parse_feature_info([line])
        text = result['texts'][0]
        self.assertEqual(text['text'], 'TEST')
        self.assertEqual(text['body_parse_status'], 'parsed')
        self.assertEqual(text['attribute_parse_status'], 'failed')
        self.assertIn('attribute parse failed', result['warnings'][0]['message'])
        self.assertEqual(result['raw_lines'], [line])

    def test_actual_genesis_1005_surface_and_text_records(self):
        lines = ['### Layer - mcp_test_1030 features data ###\n',
                 "#3    #T 1 3 standard P 0 N 1 1 1.00000 'TEST' 1;.nomenclature\n",
                 '#5    #S P 0\n', '#     #OB 1 5 I\n', '#     #OS 1 7\n',
                 '#     #OS 3 7\n', '#     #OS 3 5\n', '#     #OS 1 5\n', '#     #OE\n']
        result = parse_feature_info(lines)
        self.assertEqual(result['texts'][0]['text'], 'TEST')
        self.assertEqual(result['texts'][0]['attribute_tokens'], ['.nomenclature'])
        contour = result['surfaces'][0]['contours'][0]
        self.assertEqual([(r['x'], r['y']) for r in contour['records'] if r['kind'] in ('OB', 'OS')],
                         [(1, 5), (1, 7), (3, 7), (3, 5), (1, 5)])
        self.assertEqual(contour['records'][-1]['kind'], 'OE')
        self.assertEqual(result['raw_lines'], lines)

    def test_surface_pdf_example_and_unknown_arc_are_preserved(self):
        lines = ['### Layer - comp features data ###', '#7 #S P 0',
                 '#OB 1.5 2.8 I', '#OS 1.5 3.9', '#OC 1 2 3',
                 '#OE', '#SE', '#L 1 2 3 4 r2 P 0']
        result = parse_feature_info(lines)
        self.assertEqual(result['raw_lines'], lines)
        surface = result['surfaces'][0]
        self.assertEqual(surface['index'], 7)
        summary = result['surface_summaries'][0]
        self.assertEqual((summary['contour_count'], summary['contour_starts'], summary['line_segments'], summary['arc_records']), (1, 1, 1, 1))
        self.assertIn('not proof', summary['warning'])
        self.assertEqual(surface['raw_lines'], lines[1:7])
        self.assertEqual(surface['contours'][0]['records'][0]['marker'], 'I')
        self.assertEqual(surface['contours'][0]['records'][1]['y'], 3.9)
        self.assertEqual([w['line'] for w in result['warnings']], [5, 6, 7])

    def test_text_quotes_semicolon_and_attribute(self):
        line = '#12 #T 1 2 standard P 90 N 0.5 0.6 1 "a; b" 1 ;.foo=bar'
        result = parse_feature_info([line])
        text = result['texts'][0]
        self.assertEqual(text['text'], 'a; b')
        self.assertEqual(text['angle'], 90)
        self.assertEqual(text['x_size'], 0.5)
        self.assertEqual(text['raw_line'], line)
        self.assertEqual(result['warnings'], [])

    def test_malformed_and_unrecognized_lines_are_not_lost(self):
        lines = ['#S P 0', '#OS not-a-number 2', '#OB bad 2 I',
                 '#T 1 2', 'unrecognized', '#OB 1 2 I']
        result = parse_feature_info(lines)
        self.assertEqual(result['raw_lines'], lines)
        self.assertEqual([w['line'] for w in result['warnings']], [2, 3, 4, 4, 5, 6])
        self.assertNotIn('text', result['texts'][0])

    def test_quoted_semicolon_is_text(self):
        line = '#12 #T 1 2 standard P 90 N 0.5 0.6 1 ";" 1 ;.foo=bar'
        result = parse_feature_info([line])
        self.assertEqual(result['texts'][0]['text'], ';')
        self.assertEqual(result['texts'][0]['attribute_tokens'], ['.foo=bar'])
        self.assertEqual(result['warnings'], [])

    def test_unknown_surface_record_does_not_end_contour(self):
        lines = ['#S P 0', '#OB 1 2 I', '#XX foo', '#OS 3 4', '#OE', '#SE']
        result = parse_feature_info(lines)
        contour = result['surfaces'][0]['contours'][0]
        self.assertEqual(contour['records'][2]['kind'], 'OS')
        self.assertEqual(contour['records'][2]['x'], 3)
        self.assertEqual(result['surfaces'][0]['raw_lines'], lines)

    def test_incomplete_and_invalid_contour_warns(self):
        for lines, phrase in [
            (['#1 #S P 0', '#OB 0 0 I'], 'input ended before contour end'),
            (['#1 #S P 0', '#OB 0 0 I', '#2 #P 1 1 r10 P 0 0 N'], 'new feature encountered before contour end'),
            (['#1 #S P 0', '#OC 1 2'], 'contour record without contour start'),
            (['#1 #S P 0', '#OB 0 0 I', '#OB 1 1 I', '#OE'], 'contour start encountered before previous contour end'),
        ]:
            with self.subTest(lines=lines):
                result = parse_feature_info(lines)
                self.assertEqual(result['raw_lines'], lines)
                self.assertTrue(any(phrase in warning['message'] for warning in result['warnings']))

    def test_unknown_indexed_feature_ends_prior_surface(self):
        lines = ['#1 #S P 0', '#OB 0 0 I', '#OE', '#2 #CUSTOM x', '#OB 1 1 I', '#OE']
        result = parse_feature_info(lines)
        self.assertEqual(result['surfaces'][0]['raw_lines'], lines[:3])
        self.assertTrue(any('outside surface' in w['message'] for w in result['warnings']))
        self.assertEqual(result['raw_lines'], lines)

    def test_multiple_contours(self):
        result = parse_feature_info(['#S P 0', '#OB 1 2 I', '#OE',
                                     '#OB 3 4 H', '#OS 5 6', '#OE', '#SE'])
        self.assertEqual(len(result['surfaces'][0]['contours']), 2)
        self.assertEqual([w['line'] for w in result['warnings']], [3, 6, 7])


if __name__ == '__main__':
    unittest.main()
