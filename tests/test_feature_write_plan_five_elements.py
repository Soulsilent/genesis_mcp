"""Offline tests for the five-element feature-plan extensions.

Covers attributes, pad layout/rotation parameters, text angle/mirror and text
variants, full-circle arcs as two half-arcs, and backward compatibility with
the previously valid command strings.

Plain unittest; no Genesis connection and no command execution.
"""
import unittest

from feature_write_plan import plan_feature


def _fields(command):
    head, *pairs = command.split(',')
    return head, dict(pair.split('=', 1) for pair in pairs)


LINE = {'kind': 'line', 'start': [1, 2], 'end': [3, 4], 'symbol': 'r100'}
PAD = {'kind': 'pad', 'position': [2, 4], 'symbol': 'r500'}
CIRCLE = {'kind': 'circle', 'position': [1, 2], 'diameter_mm': 0.8}
TEXT = {'kind': 'text', 'position': [0, 0], 'text': 'TEST', 'font': 'standard',
        'width_mm': 1, 'height_mm': 2}
SURFACE = {'kind': 'surface', 'vertices': [[0, 0], [1, 0], [1, 1], [0, 1]]}
ARC = {'kind': 'arc', 'start': [1, 0], 'end': [0, 1], 'center': [0, 0],
       'symbol': 'r100', 'direction': 'ccw'}

LINE_COMMAND = 'add_line,attributes=no,xs=1,ys=2,xe=3,ye=4,symbol=r100,polarity=positive'
PAD_COMMAND = ('add_pad,attributes=no,x=2,y=4,symbol=r500,polarity=positive,'
               'angle=0,mirror=no,nx=1,ny=1,dx=0,dy=0,xscale=1,yscale=1')
CIRCLE_COMMAND = ('add_pad,attributes=no,x=1,y=2,symbol=r800,polarity=positive,'
                  'angle=0,mirror=no,nx=1,ny=1,dx=0,dy=0,xscale=1,yscale=1')
TEXT_COMMAND = ('add_text,attributes=no,type=string,x=0,y=0,text=TEST,x_size=1,y_size=2,'
                'w_factor=1,polarity=positive,angle=0,mirror=no,fontname=standard,ver=1')
SURFACE_COMMANDS = [
    'add_surf_strt,surf_type=feature',
    'add_surf_poly_strt,x=0,y=0',
    'add_surf_poly_seg,x=1,y=0',
    'add_surf_poly_seg,x=1,y=1',
    'add_surf_poly_seg,x=0,y=1',
    'add_surf_poly_seg,x=0,y=0',
    'add_surf_poly_end',
    'add_surf_end,attributes=no,polarity=positive',
]
ARC_COMMAND = ('add_arc,attributes=no,xs=1,ys=0,xe=0,ye=1,xc=0,yc=0,'
               'symbol=r100,polarity=positive,direction=ccw')
CHINESE_COMMAND = ('add_text,mirror=no,bar_char_set=full_ascii,fontname=standard,x=0,'
                   'bar_type=UPC39,bar_height=0.178,y=0,text=TEST,bar_width=0.008,'
                   'y_size=2,ver=1,x_size=1,angle=0,bar_add_string_pos=top,'
                   'bar_add_string=yes,w_factor=1,bar_background=yes,'
                   'polarity=positive,type=string,attributes=no')

ALL_BASELINE = {'line': LINE, 'pad': PAD, 'circle': CIRCLE, 'text': TEXT,
                'surface': SURFACE, 'arc': ARC}


class BaselineCommandTests(unittest.TestCase):
    """The original command strings must stay byte-for-byte identical."""

    def test_all_kinds_baseline(self):
        self.assertEqual(plan_feature(LINE), [LINE_COMMAND])
        self.assertEqual(plan_feature(PAD), [PAD_COMMAND])
        self.assertEqual(plan_feature(CIRCLE), [CIRCLE_COMMAND])
        self.assertEqual(plan_feature(TEXT), [TEXT_COMMAND])
        self.assertEqual(plan_feature(SURFACE), SURFACE_COMMANDS)
        self.assertEqual(plan_feature(ARC), [ARC_COMMAND])

    def test_new_parameters_do_not_leak_into_baseline(self):
        pad = plan_feature(PAD)[0]
        for token in ('nx=1', 'ny=1', 'dx=0', 'dy=0', 'xscale=1', 'yscale=1'):
            self.assertIn(token, pad)
        text = plan_feature(TEXT)[0]
        self.assertIn('angle=0,mirror=no,fontname=standard', text)
        self.assertEqual(text.count('type='), 1)
        self.assertNotIn('bar_', text)

    def test_circle_is_still_pad_sugar_without_layout_parameters(self):
        with self.assertRaisesRegex(ValueError, 'unsupported fields for circle.*angle'):
            plan_feature(dict(CIRCLE, angle=90))
        with self.assertRaisesRegex(ValueError, 'unsupported fields for circle.*mirror'):
            plan_feature(dict(CIRCLE, mirror='x'))

    def test_text_type_defaults_to_string(self):
        self.assertEqual(plan_feature(TEXT)[0], plan_feature(dict(TEXT, text_type='string'))[0])

    def test_closed_polygon_signed_zero(self):
        commands = plan_feature({'kind': 'surface', 'vertices': [[-0.0, 0], [1, 0], [0, 1], [0.0, 0]]})
        self.assertEqual(commands[1], 'add_surf_poly_strt,x=0,y=0')

    def test_previously_valid_preview_style_feature(self):
        self.assertIn('x_size=1,y_size=2', plan_feature(TEXT)[0])
        self.assertIn('symbol=r800', plan_feature(CIRCLE)[0])


class AttributeTests(unittest.TestCase):
    def test_attribute_commands_match_genesisclasses_syntax(self):
        feature = dict(PAD, attributes=['.smd', '.net_name=GND'])
        commands = plan_feature(feature)
        self.assertEqual(commands[0], 'cur_atr_reset')
        self.assertEqual(commands[1], 'cur_atr_set,attribute=.smd')
        self.assertEqual(commands[2], 'cur_atr_set,attribute=.net_name,text=GND,option=GND')
        self.assertRegex(commands[3], r'add_pad,attributes=yes,')
        self.assertEqual(commands[-1], 'cur_atr_reset')
        self.assertEqual(len(commands), 5)

    def test_attributes_off_for_every_kind_keeps_baseline(self):
        for kind, feature in ALL_BASELINE.items():
            with self.subTest(kind=kind):
                self.assertEqual(plan_feature(dict(feature, attributes=[])), plan_feature(feature))

    def test_attributes_on_for_every_kind(self):
        for kind, feature in ALL_BASELINE.items():
            with self.subTest(kind=kind):
                commands = plan_feature(dict(feature, attributes=['.smd']))
                self.assertEqual(commands[0], 'cur_atr_reset')
                self.assertEqual(commands[-1], 'cur_atr_reset')
                adds = [command for command in commands
                        if command.startswith(('add_pad,', 'add_line,', 'add_text,',
                                               'add_arc,', 'add_surf_end,'))]
                self.assertEqual(len(adds), 1)
                self.assertRegex(adds[0], r'(?:^|,)attributes=yes(?:,|$)')

    def test_attributes_surface_prefix_precedes_builder(self):
        commands = plan_feature(dict(SURFACE, attributes=['.smd']))
        self.assertEqual(commands[0], 'cur_atr_reset')
        self.assertEqual(commands[1], 'cur_atr_set,attribute=.smd')
        self.assertEqual(commands[2], 'add_surf_strt,surf_type=feature')
        self.assertEqual(commands[-1], 'cur_atr_reset')
        self.assertEqual(commands[-2], 'add_surf_end,attributes=yes,polarity=positive')

    def test_malformed_attributes_rejected(self):
        bad_values = [
            '.smd', 5, [''], [None], [123], ['a b'], ['a,b'],
            ['.smd='], ['.smd=a=b'], ['.smd= x'], ['a' * 129], ['.smd'] * 33,
            ['.smd\n'], ['.smd', 5],
        ]
        for value in bad_values:
            with self.subTest(value=value), self.assertRaises(ValueError) as caught:
                plan_feature(dict(PAD, attributes=value))
            self.assertIn('attributes', str(caught.exception))


class LayoutAndTextParameterTests(unittest.TestCase):
    def test_pad_angle_mirror_and_layout_emission(self):
        feature = dict(PAD, angle=90, mirror='y', n_x=2, n_y=3, d_x=1.5, d_y=2.25,
                       x_scale=1.1, y_scale=0.9)
        self.assertEqual(
            plan_feature(feature),
            ['add_pad,attributes=no,x=2,y=4,symbol=r500,polarity=positive,angle=90,mirror=y,'
             'nx=2,ny=3,dx=1500,dy=2250,xscale=1.1,yscale=0.9'])

    def test_angle_accepts_only_right_angle_steps(self):
        for base in (PAD, TEXT):
            for angle in (0, 90, 180, 270):
                with self.subTest(kind=base['kind'], angle=angle):
                    command = plan_feature(dict(base, angle=angle))[0]
                    self.assertIn(f'angle={angle},', command)

    def test_angle_rejects_arbitrary_values(self):
        for base in (PAD, TEXT):
            for angle in (30, 45, 1, -90, 360, 90.5):
                with self.subTest(kind=base['kind'], angle=angle), \
                        self.assertRaisesRegex(ValueError, r'angle must be one of 0, 90, 180 or 270'):
                    plan_feature(dict(base, angle=angle))

    def test_pad_spacing_converts_mm_to_micrometres(self):
        command = plan_feature(dict(PAD, d_x=0.5, d_y=1))[0]
        self.assertIn(',dx=500,dy=1000,', command)
        command = plan_feature(dict(PAD, d_x=-0.5, d_y=0.001))[0]
        self.assertIn(',dx=-500,dy=1,', command)

    def test_pad_spacing_rounds_to_whole_micrometres(self):
        self.assertIn(',dx=1,', plan_feature(dict(PAD, d_x=0.0005))[0])
        self.assertIn(',dx=0,', plan_feature(dict(PAD, d_x=0.0004))[0])

    def test_pad_spacing_bound_is_2540_mm(self):
        self.assertIn(',dx=2540000,', plan_feature(dict(PAD, d_x=2540))[0])
        with self.assertRaisesRegex(ValueError, r'd_x must be within \+/-2540 mm'):
            plan_feature(dict(PAD, d_x=2540.001))

    def test_pad_layout_parameters_appear_only_when_supplied(self):
        partial = plan_feature(dict(PAD, n_x=2))[0]
        self.assertIn('angle=0,mirror=no,nx=2,ny=1,dx=0,dy=0,xscale=1,yscale=1', partial)

    def test_text_angle_mirror_and_width_factor(self):
        feature = dict(TEXT, position=[1, 2], text='A B', width_mm=1.5, height_mm=2.5,
                       width_factor=0.8, angle=90, mirror='x', polarity='negative')
        self.assertEqual(
            plan_feature(feature),
            ['add_text,attributes=no,type=string,x=1,y=2,text=A B,x_size=1.5,y_size=2.5,'
             'w_factor=0.8,polarity=negative,angle=90,mirror=x,fontname=standard,ver=1'])

    def test_text_accepts_unicode_and_spaces(self):
        commands = plan_feature(dict(TEXT, text='中文 字符'))
        self.assertIn('text=中文 字符', commands[0])

    def test_kinds_without_parameters_reject_them(self):
        cases = [
            ('line', dict(LINE, angle=90), 'angle'),
            ('arc', dict(ARC, mirror='no'), 'mirror'),
            ('surface', dict(SURFACE, angle=90), 'angle'),
            ('circle', dict(CIRCLE, angle=90), 'angle'),
            ('text', dict(TEXT, n_x=2), 'n_x'),
            ('line', dict(LINE, text_type='canned'), 'text_type'),
        ]
        for kind, feature, field in cases:
            with self.subTest(kind=kind, field=field), \
                    self.assertRaisesRegex(ValueError, f'unsupported fields for {kind}.*{field}'):
                plan_feature(feature)

    def test_unknown_field_error_lists_all_offenders(self):
        with self.assertRaises(ValueError) as caught:
            plan_feature(dict(LINE, angle=90, mirror='x', n_x=2))
        message = str(caught.exception)
        for field in ('angle', 'mirror', 'n_x'):
            self.assertIn(field, message)


class PadArrayCopyLimitTests(unittest.TestCase):
    """n_x * n_y, not each factor, is the bounded quantity."""

    def test_huge_product_is_rejected(self):
        with self.assertRaisesRegex(ValueError, r'n_x \* n_y must be at most 1000'):
            plan_feature(dict(PAD, n_x=10000, n_y=10000))
        for n_x, n_y in ((1000, 2), (2, 1000), (10000, 1), (1, 10000)):
            with self.subTest(n_x=n_x, n_y=n_y), \
                    self.assertRaisesRegex(ValueError, r'must be at most 1000 pad copies'):
                plan_feature(dict(PAD, n_x=n_x, n_y=n_y))

    def test_product_at_the_limit_is_accepted(self):
        for n_x, n_y in ((1000, 1), (1, 1000), (40, 25), (25, 40)):
            with self.subTest(n_x=n_x, n_y=n_y):
                command = plan_feature(dict(PAD, n_x=n_x, n_y=n_y))[0]
                self.assertIn(',nx=%d,ny=%d,' % (n_x, n_y), command)

    def test_each_factor_keeps_its_own_range(self):
        for field, value in (('n_x', 0), ('n_x', 10001), ('n_y', 0), ('n_y', 10001)):
            with self.subTest(field=field, value=value), \
                    self.assertRaisesRegex(ValueError, field + ' must be an integer'):
                plan_feature(dict(PAD, **{field: value}))


class ControlCharacterAlignmentTests(unittest.TestCase):
    """The planner must reject what the executor's grammar rejects."""

    def test_text_rejects_every_c0_c1_control(self):
        for char in ('\x00', '\x01', '\t', '\n', '\r', '\x1f', '\x7f', '\x85', '\x9f'):
            with self.subTest(char=repr(char)):
                with self.assertRaisesRegex(ValueError, 'control characters'):
                    plan_feature(dict(TEXT, text='A' + char + 'B'))
        for text_type in ('string', 'canned', 'chinese'):
            with self.subTest(text_type=text_type), \
                    self.assertRaisesRegex(ValueError, 'control characters'):
                plan_feature(dict(TEXT, text_type=text_type, text='A\x01B'))

    def test_attribute_values_reject_every_c0_c1_control(self):
        for char in ('\x01', '\x7f', '\x85', '\x9f'):
            with self.subTest(char=repr(char)):
                with self.assertRaisesRegex(ValueError, 'control characters'):
                    plan_feature(dict(PAD, attributes=['.net_name=A' + char + 'B']))

    def test_plain_text_and_attributes_still_work(self):
        self.assertIn('text=A B', plan_feature(dict(TEXT, text='A B'))[0])
        self.assertIn('cur_atr_set,attribute=.net_name,text=网络,option=网络',
                      plan_feature(dict(PAD, attributes=['.net_name=网络'])))


class FullCircleArcTests(unittest.TestCase):
    def _full_circle(self, direction='ccw', center=(0, 0), start=(1, 0)):
        return {'kind': 'arc', 'start': list(start), 'end': list(start),
                'center': list(center), 'symbol': 'r100', 'direction': direction}

    def test_full_circle_becomes_two_contiguous_half_arcs(self):
        commands = plan_feature(self._full_circle())
        self.assertEqual(len(commands), 2)
        head_a, first = _fields(commands[0])
        head_b, second = _fields(commands[1])
        self.assertEqual(head_a, 'add_arc')
        self.assertEqual(head_b, 'add_arc')
        self.assertEqual((first['xs'], first['ys']), ('1', '0'))
        self.assertEqual((first['xe'], first['ye']), ('-1', '0'))
        self.assertEqual((second['xs'], second['ys']), ('-1', '0'))
        self.assertEqual((second['xe'], second['ye']), ('1', '0'))
        self.assertEqual((first['xe'], first['ye']), (second['xs'], second['ys']))
        self.assertEqual((second['xe'], second['ye']), (first['xs'], first['ys']))
        for arc in (first, second):
            self.assertEqual(arc['direction'], 'ccw')
            self.assertEqual((arc['xc'], arc['yc']), ('0', '0'))
            self.assertEqual(arc['symbol'], 'r100')
            self.assertEqual(arc['polarity'], 'positive')
            self.assertEqual(arc['attributes'], 'no')

    def test_full_circle_uses_requested_direction_for_both_arcs(self):
        for direction in ('cw', 'ccw'):
            with self.subTest(direction=direction):
                commands = plan_feature(self._full_circle(direction))
                _, first = _fields(commands[0])
                _, second = _fields(commands[1])
                self.assertEqual(first['direction'], direction)
                self.assertEqual(second['direction'], direction)

    def test_full_circle_off_axis_split_point(self):
        commands = plan_feature(self._full_circle(center=(2, 3), start=(2.5, 3)))
        _, first = _fields(commands[0])
        _, second = _fields(commands[1])
        self.assertEqual((first['xe'], first['ye']), ('1.5', '3'))
        self.assertEqual((second['xs'], second['ys']), ('1.5', '3'))

    def test_full_circle_with_attributes(self):
        commands = plan_feature(dict(self._full_circle(), attributes=['.smd']))
        self.assertEqual(len(commands), 5)
        self.assertEqual(commands[0], 'cur_atr_reset')
        self.assertEqual(commands[1], 'cur_atr_set,attribute=.smd')
        self.assertEqual(commands[-1], 'cur_atr_reset')
        for command in commands[2:4]:
            self.assertRegex(command, r'add_arc,attributes=yes,')

    def test_full_circle_zero_radius_rejected(self):
        with self.assertRaisesRegex(ValueError, 'radius.*full circle'):
            plan_feature(self._full_circle(start=(0, 0)))

    def test_full_circle_split_point_outside_mm_bounds_rejected(self):
        with self.assertRaisesRegex(ValueError, 'split point.*2540'):
            plan_feature(self._full_circle(center=(2000, 0), start=(-1000, 0)))

    def test_mismatched_radius_rejected(self):
        feature = dict(ARC, center=[0, 0.5])
        with self.assertRaisesRegex(ValueError, 'equidistant from center'):
            plan_feature(feature)

    def test_center_off_perpendicular_bisector_rejected(self):
        feature = dict(ARC, start=[1, 0], end=[3, 0], center=[2.5, 0.5])
        with self.assertRaisesRegex(ValueError, 'equidistant from center'):
            plan_feature(feature)

    def test_plain_arc_command_is_unchanged(self):
        self.assertEqual(plan_feature(ARC), [ARC_COMMAND])


class TextVariantTests(unittest.TestCase):
    def test_canned_text_uses_canned_type(self):
        commands = plan_feature(dict(TEXT, text_type='canned'))
        self.assertEqual(
            commands,
            ['add_text,attributes=no,type=canned_text,x=0,y=0,text=TEST,x_size=1,y_size=2,'
             'w_factor=1,polarity=positive,angle=0,mirror=no,fontname=standard,ver=1'])

    def test_chinese_text_mirrors_add_chinese_text(self):
        self.assertEqual(plan_feature(dict(TEXT, text_type='chinese')), [CHINESE_COMMAND])

    def test_chinese_text_accepts_unicode(self):
        commands = plan_feature(dict(TEXT, text_type='chinese', text='中文'))
        self.assertIn('text=中文', commands[0])
        self.assertTrue(commands[0].startswith('add_text,mirror=no,bar_char_set=full_ascii'))

    def test_chinese_text_honours_angle_mirror_and_attributes(self):
        feature = dict(TEXT, text_type='chinese', angle=180, mirror='y',
                       width_factor=0.5, attributes=['.smd'])
        commands = plan_feature(feature)
        self.assertEqual(commands[0], 'cur_atr_reset')
        self.assertEqual(commands[1], 'cur_atr_set,attribute=.smd')
        self.assertIn('mirror=y', commands[2])
        self.assertIn('angle=180', commands[2])
        self.assertIn('w_factor=0.5', commands[2])
        self.assertIn('attributes=yes', commands[2])
        self.assertEqual(commands[-1], 'cur_atr_reset')

    def test_invalid_text_type_rejected(self):
        with self.assertRaisesRegex(ValueError, 'text_type must be string, chinese or canned'):
            plan_feature(dict(TEXT, text_type='barcode'))


class RegressionTableTests(unittest.TestCase):
    """Expectations copied from the HEAD test_feature_write_plan.py cases."""

    def test_regression_table(self):
        cases = [
            ({'kind': 'circle', 'position': [1, 2], 'diameter_mm': 0.8},
             [CIRCLE_COMMAND]),
            ({'kind': 'line', 'start': [0, 1], 'end': [2, 3], 'symbol': 'r100'},
             ['add_line,attributes=no,xs=0,ys=1,xe=2,ye=3,symbol=r100,polarity=positive']),
            ({'kind': 'pad', 'position': [2, 4], 'symbol': 'r500'},
             [PAD_COMMAND]),
            ({'kind': 'text', 'position': [0, 0], 'text': 'TEST', 'font': 'standard',
              'width_mm': 1, 'height_mm': 2},
             [TEXT_COMMAND]),
            ({'kind': 'surface', 'vertices': [[0, 0], [1, 0], [1, 1], [0, 1]]},
             SURFACE_COMMANDS),
            ({'kind': 'arc', 'start': [1, 0], 'end': [0, 1], 'center': [0, 0],
              'symbol': 'r100', 'direction': 'ccw'},
             [ARC_COMMAND]),
        ]
        for feature, expected in cases:
            with self.subTest(kind=feature['kind']):
                self.assertEqual(plan_feature(feature), expected)

    def test_regression_surface_tail(self):
        self.assertEqual(plan_feature(SURFACE)[-2:],
                         ['add_surf_poly_end', 'add_surf_end,attributes=no,polarity=positive'])

    def test_full_circle_now_supported(self):
        # HEAD expected ValueError here; the requested extension replaces it.
        commands = plan_feature({'kind': 'arc', 'start': [1, 0], 'end': [1, 0],
                                 'center': [0, 0], 'symbol': 'r1', 'direction': 'cw'})
        self.assertEqual(len(commands), 2)


class ValidationMatrixTests(unittest.TestCase):
    def test_non_object_and_bad_kind(self):
        for feature in (None, [], 'pad'):
            with self.subTest(feature=feature), self.assertRaises(ValueError):
                plan_feature(feature)
        with self.assertRaisesRegex(ValueError, 'kind must be'):
            plan_feature({'kind': []})
        with self.assertRaisesRegex(ValueError, 'kind must be'):
            plan_feature({'kind': 'bogus'})

    def test_validation_failure_matrix(self):
        cases = [
            ({'kind': 'pad', 'position': [0, 0], 'symbol': 'r100', 'polarity': 'both'}, 'polarity'),
            ({'kind': 'line', 'start': [0, 0], 'end': [0, 0], 'symbol': 'r100'}, 'endpoints must differ'),
            ({'kind': 'line', 'start': [0, 0], 'end': [1, 1], 'symbol': ''}, 'symbol'),
            ({'kind': 'pad', 'position': [float('nan'), 0], 'symbol': 'r100'}, 'position'),
            ({'kind': 'pad', 'position': [0, 0], 'symbol': 'r100,polarity=negative'}, 'symbol'),
            ({'kind': 'pad', 'position': [0, 0], 'symbol': 'r100', 'angle': float('inf')}, 'angle'),
            ({'kind': 'pad', 'position': [0, 0], 'symbol': 'r100', 'angle': True}, 'angle'),
            ({'kind': 'pad', 'position': [0, 0], 'symbol': 'r100', 'angle': 360001}, 'angle'),
            ({'kind': 'pad', 'position': [0, 0], 'symbol': 'r100', 'mirror': 'yes'}, 'mirror'),
            ({'kind': 'pad', 'position': [0, 0], 'symbol': 'r100', 'n_x': 0}, 'n_x'),
            ({'kind': 'pad', 'position': [0, 0], 'symbol': 'r100', 'n_x': True}, 'n_x'),
            ({'kind': 'pad', 'position': [0, 0], 'symbol': 'r100', 'n_y': 1.5}, 'n_y'),
            ({'kind': 'pad', 'position': [0, 0], 'symbol': 'r100', 'd_x': 3000}, 'd_x'),
            ({'kind': 'pad', 'position': [0, 0], 'symbol': 'r100', 'x_scale': 0}, 'x_scale'),
            ({'kind': 'pad', 'position': [0, 0], 'symbol': 'r100', 'y_scale': -1}, 'y_scale'),
            ({'kind': 'pad', 'position': [2540.000000001, 0], 'symbol': 'r100'}, 'within'),
            ({'kind': 'pad', 'position': [10 ** 400, 0], 'symbol': 'r100'}, 'finite'),
            ({'kind': 'text', 'position': [0, 0], 'text': 'BAD,TEXT', 'font': 'standard',
              'width_mm': 1, 'height_mm': 1}, 'text'),
            ({'kind': 'text', 'position': [0, 0], 'text': 'TEST', 'font': 'bad font',
              'width_mm': 1, 'height_mm': 1}, 'font'),
            ({'kind': 'text', 'position': [0, 0], 'text': 'TEST', 'font': 'standard',
              'width_mm': 1e308, 'height_mm': 1}, 'text sizes'),
            ({'kind': 'text', 'position': [0, 0], 'text': 'TEST', 'font': 'standard',
              'width_mm': 1, 'height_mm': 0}, 'text sizes'),
            ({'kind': 'text', 'position': [0, 0], 'text': 'TEST', 'font': 'standard',
              'width_mm': 1, 'height_mm': 1, 'width_factor': 0}, 'width_factor'),
            ({'kind': 'circle', 'position': [0, 0], 'diameter_mm': 0.0001}, 'micrometre'),
            ({'kind': 'circle', 'position': [0, 0], 'diameter_mm': 0.30000000005}, 'micrometre'),
            ({'kind': 'surface', 'vertices': [[0, 0], [1, 1]]}, '3 to 1000'),
            ({'kind': 'surface', 'vertices': [[0, 0], [1, 1], [2, 2]]}, 'overlap or reverse'),
            ({'kind': 'surface', 'vertices': [[0, 0], [3, 3], [0, 3], [2, 0]]}, 'must not intersect'),
            ({'kind': 'arc', 'start': [1, 0], 'end': [0, 1], 'center': [0, 0],
              'symbol': 'r100', 'direction': 'CW'}, 'direction'),
            ({'kind': 'arc'}, 'start'),
        ]
        for feature, expected in cases:
            with self.subTest(feature=feature), self.assertRaisesRegex(ValueError, expected):
                plan_feature(feature)

    def test_attribute_injection_is_rejected(self):
        for value in (['.smd,polarity=negative'], ['.smd\ntext=evil'], ['.smd\x00']):
            with self.subTest(value=value), self.assertRaises(ValueError):
                plan_feature(dict(PAD, attributes=value))

    def test_command_strings_contain_no_newlines(self):
        feature = dict(TEXT, text_type='chinese', text='中文', attributes=['.smd'])
        for command in plan_feature(feature):
            self.assertNotIn('\n', command)
            self.assertNotIn('\r', command)


if __name__ == '__main__':
    unittest.main()
