import unittest
from unittest.mock import patch
import server
from feature_write_plan import plan_feature


class WritePlanTests(unittest.TestCase):
    def test_bound_writer_requires_manual_confirmation_before_connection(self):
        with patch.object(server, '_get_root', side_effect=AssertionError('must not connect')):
            with self.assertRaisesRegex(PermissionError, 'explicit confirmation'):
                server.write_bound_feature_plan(42, '123', 'orig', ['top'],
                    [{'kind': 'circle', 'position': [0, 0], 'diameter_mm': .3}], '0' * 64, False)


        with patch.object(server, '_get_root', side_effect=AssertionError('must not connect')):
            result = server.preview_feature_write('123', 'edit', 'test', [
                {'kind': 'line', 'start': [0, 1], 'end': [2, 3], 'symbol': 'r100'},
                {'kind': 'pad', 'position': [2, 4], 'symbol': 'r500'},
                {'kind': 'text', 'position': [0, 0], 'text': 'TEST', 'font': 'standard', 'width_mm': 1, 'height_mm': 2},
                {'kind': 'surface', 'vertices': [[0, 0], [1, 0], [1, 1], [0, 1]]},
            ])
        self.assertFalse(result['executed'])
        self.assertEqual(len(result['features']), 4)
        self.assertEqual(result['features'][3]['commands'][-2:], ['add_surf_poly_end', 'add_surf_end,attributes=no,polarity=positive'])
        self.assertIn('x_size=1,y_size=2', result['features'][2]['commands'][0])
        circle = plan_feature({'kind': 'circle', 'position': [1, 2], 'diameter_mm': 0.8})
        self.assertIn('symbol=r800', circle[0])
        arc = plan_feature({'kind': 'arc', 'start': [1, 0], 'end': [0, 1], 'center': [0, 0], 'symbol': 'r100', 'direction': 'ccw'})
        self.assertEqual(arc, ['add_arc,attributes=no,xs=1,ys=0,xe=0,ye=1,xc=0,yc=0,symbol=r100,polarity=positive,direction=ccw'])

    def test_shared_manifest_builder_matches_preview(self):
        import hashlib
        features = [{'kind': 'circle', 'position': [1, 2], 'diameter_mm': 0.3}]
        built = server._build_feature_manifest(42, '123', 'orig', ['top'], features)
        preview = server.preview_bound_feature_write(42, '123', 'orig', ['top'], features)
        self.assertEqual(built, preview['manifest'])
        self.assertEqual(hashlib.sha256(server._canonical_feature_manifest(built)).hexdigest(), preview['sha256'])
        self.assertFalse(preview['authorized'])

    def test_preview_discloses_unvalidated_live_scope(self):
        result = server.preview_feature_write('123', 'orig', 'top', [{'kind': 'circle', 'position': [0, 0], 'diameter_mm': .3}])
        self.assertIn('write_bound_feature_plan', result['warning'])
        self.assertIn('INFO read-back', result['warning'])


        with patch('copy.deepcopy', side_effect=AssertionError('must not copy')):
            with self.assertRaisesRegex(ValueError, 'between 1 and 100'):
                server.preview_feature_write('123', 'orig', 'top', [{}] * 101)

    def test_preview_rejects_excessive_command_plan(self):
        features = [{'kind': 'circle'}] * 11
        with patch('feature_write_plan.plan_feature', return_value=['command'] * 1000), \
             patch.object(server, '_get_root', side_effect=AssertionError('must not connect')):
            with self.assertRaisesRegex(ValueError, '10000 commands'):
                server.preview_feature_write('123', 'orig', 'top', features)

    def test_circle_requires_exact_micrometre_after_formatting(self):
        feature = {'kind': 'circle', 'position': [0, 0], 'diameter_mm': 0.30000000005}
        with self.assertRaisesRegex(ValueError, 'whole micrometre'):
            plan_feature(feature)
        feature['diameter_mm'] = 0.3
        self.assertIn('symbol=r300', plan_feature(feature)[0])

    def test_feature_list_mutation_during_planning_isolated(self):
        from feature_write_plan import plan_feature as real_plan
        features = [{'kind': 'circle', 'position': [0, 0], 'diameter_mm': .3},
                    {'kind': 'circle', 'position': [1, 1], 'diameter_mm': .3}]
        calls = 0
        def mutate(item):
            nonlocal calls
            calls += 1
            if calls == 1:
                features[1]['position'][0] = 99
                features.append({'kind': 'bad'})
            return real_plan(item)
        with patch('feature_write_plan.plan_feature', side_effect=mutate):
            result = server.preview_bound_feature_write(42, '123', 'orig', ['top'], features)
        self.assertEqual(len(result['manifest']['features']), 2)
        self.assertIn('x=1,y=1', result['manifest']['features'][1]['commands'][0])

    def test_layer_list_mutation_during_planning_isolated(self):
        from feature_write_plan import plan_feature as real_plan
        layers = ['top', 'bot']
        feature = {'kind': 'circle', 'position': [1, 1], 'diameter_mm': .3}
        def mutate(item):
            layers[1] = 'other,affected=yes'
            layers.append('extra')
            return real_plan(item)
        with patch('feature_write_plan.plan_feature', side_effect=mutate):
            result = server.preview_bound_feature_write(42, '123', 'orig', layers, [feature])
        self.assertEqual(result['manifest']['layer_names'], ['top', 'bot'])
        self.assertNotIn('other', ' '.join(result['manifest']['setup_commands']))

    def test_multi_layer_preview_no_connection_and_exact_targets(self):
        features = [{'kind': 'circle', 'position': [1, 1], 'diameter_mm': .3}]
        with patch.object(server, '_get_root', side_effect=AssertionError('must not connect')):
            result = server.preview_multi_layer_feature_write('123', 'orig', ['top', 'bottom'], features)
            self.assertFalse(result['executed'])
            self.assertEqual(result['layer_names'], ['top', 'bottom'])
            self.assertEqual(result['work_layer'], 'top')
            self.assertIn('every listed affected layer', result['warning'])
            with self.assertRaises(ValueError):
                server.preview_multi_layer_feature_write('123', 'orig', ['top', 'top'], features)
            with self.assertRaises(ValueError):
                server.preview_multi_layer_feature_write('123', 'orig', ['top'], [None])

    def test_bound_manifest_digest_and_no_authorization(self):
        features = [{'kind': 'circle', 'position': [1, 1], 'diameter_mm': .3}]
        with patch.object(server, '_get_root', side_effect=AssertionError('must not connect')):
            first = server.preview_bound_feature_write(21208, '123', 'orig', ['top', 'bot'], features)
            same = server.preview_bound_feature_write(21208, '123', 'orig', ['top', 'bot'], features)
            other = server.preview_bound_feature_write(21209, '123', 'orig', ['top', 'bot'], features)
            reordered = server.preview_bound_feature_write(21208, '123', 'orig', ['bot', 'top'], features)
            changed = server.preview_bound_feature_write(21208, '123', 'orig', ['top', 'bot'], [{'kind': 'circle', 'position': [2, 1], 'diameter_mm': .3}])
            fewer = server.preview_bound_feature_write(21208, '123', 'orig', ['top'], features)
        self.assertFalse(first['executed'])
        self.assertFalse(first['authorized'])
        self.assertEqual(first['sha256'], same['sha256'])
        self.assertNotEqual(first['sha256'], other['sha256'])
        self.assertNotEqual(first['sha256'], reordered['sha256'])
        self.assertNotEqual(first['sha256'], changed['sha256'])
        self.assertNotEqual(first['sha256'], fewer['sha256'])
        self.assertEqual(first['manifest']['layer_names'], ['top', 'bot'])
        self.assertIn('write_to_all_affected_layers', first['manifest']['effects'])
        with self.assertRaises(ValueError):
            server.preview_bound_feature_write(True, '123', 'orig', ['top'], features)

    def test_reject_unsupported_fields_and_invalid_kind(self):
        with self.assertRaisesRegex(ValueError, 'unsupported fields'):
            plan_feature({'kind': 'pad', 'position': [1, 1], 'symbol': 'r100', 'mirror': True})
        with self.assertRaisesRegex(ValueError, 'kind must be'):
            plan_feature({'kind': []})

    def test_small_translated_surface_area_does_not_cancel(self):
        shifted = [[1000, 1000], [1000.0000001, 1000], [1000.0000001, 1000.0000001], [1000, 1000.0000001]]
        origin = [[0, 0], [0.0000001, 0], [0.0000001, 0.0000001], [0, 0.0000001]]
        self.assertTrue(plan_feature({'kind': 'surface', 'vertices': shifted}))
        self.assertTrue(plan_feature({'kind': 'surface', 'vertices': origin}))
        with self.assertRaises(ValueError):
            plan_feature({'kind': 'surface', 'vertices': [[1000, 1000], [1001, 1001], [1002, 1002]]})

    def test_surface_adjacent_reversal_rejected(self):
        with self.assertRaisesRegex(ValueError, 'overlap or reverse'):
            plan_feature({'kind': 'surface', 'vertices': [[0, 0], [3, 0], [1, 0], [1, 2], [0, 2]]})
        self.assertTrue(plan_feature({'kind': 'surface', 'vertices': [[0, 0], [1, 0], [2, 0], [2, 1], [0, 1]]}))

    def test_closed_polygon_signed_zero(self):
        commands = plan_feature({'kind': 'surface', 'vertices': [[-0.0, 0], [1, 0], [0, 1], [0.0, 0]]})
        self.assertEqual(commands[1], 'add_surf_poly_strt,x=0,y=0')

    def test_reject_invalid(self):
        for item in [
            {'kind': 'line', 'start': [-0.0, 0], 'end': [0.0, 0], 'symbol': 'r100'},
            {'kind': 'arc', 'start': [-0.0, 0], 'end': [0.0, 0], 'center': [1, 0], 'symbol': 'r100', 'direction': 'cw'},
            {'kind': 'line', 'start': [0, 0], 'end': [0, 0], 'symbol': 'r100'},
            {'kind': 'pad', 'position': [float('nan'), 0], 'symbol': 'r100'},
            {'kind': 'pad', 'position': [0, 0], 'symbol': 'r100,polarity=negative'},
            {'kind': 'surface', 'vertices': [[0, 0], [1, 1], [2, 2]]},
            {'kind': 'text', 'position': [0, 0], 'text': 'BAD,TEXT', 'font': 'standard', 'width_mm': 1, 'height_mm': 1},
            {'kind': 'surface', 'vertices': [[0, 0], [3, 3], [0, 3], [2, 0]]},
            {'kind': 'pad', 'position': [2540.000000001, 0], 'symbol': 'r100'},
            {'kind': 'pad', 'position': [2541, 0], 'symbol': 'r100'},
            {'kind': 'pad', 'position': [10**400, 0], 'symbol': 'r100'},
            {'kind': 'arc', 'start': [1, 0], 'end': [1, 0], 'center': [0, 0], 'symbol': 'r1', 'direction': 'cw'},
            {'kind': 'circle', 'position': [0, 0], 'diameter_mm': 0.0001},
            {'kind': 'pad', 'position': [0, 0], 'symbol': 'r' * 129},
            {'kind': 'text', 'position': [0, 0], 'text': 'TEST', 'font': 'standard', 'width_mm': 1e308, 'height_mm': 1},
            {'kind': 'arc'},
        ]:
            with self.subTest(item=item), self.assertRaises(ValueError):
                plan_feature(item)


if __name__ == '__main__':
    unittest.main()
