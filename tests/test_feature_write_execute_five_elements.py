"""Offline tests for the extended frozen feature-command whitelist.

Covers the forms added to feature_write_plan: attribute blocks, pad
layout/rotation parameters, text angle/mirror and canned/chinese text, and
full-circle arcs emitted as two half arcs.  Every command string comes from
feature_write_plan.plan_feature, so the tests double as the plan->execute
round-trip check.

Live Genesis 10.05 findings encoded here: add_pad angle is a discrete option
({0, 90, 180, 270}; the plan also limits add_text angle to that set), add_pad
dx/dy are micrometres while x/y stay millimetres, and add_arc direction cw/ccw
plus the add_text bar_* form are accepted as-is.
No Genesis connection and no live COM/AUX command is sent; the fake root only
records calls.
"""
import unittest
from types import SimpleNamespace

from feature_write_execute import (
    CHANNEL_INPUT_UNIT,
    WriteFailure,
    _execute_frozen,
    _validate_feature_commands,
    _validate_frozen_manifest,
    channel_command,
    channel_input_unit,
    convert_channel_commands,
    execute,
)
from feature_write_plan import CANONICAL_UNIT, plan_feature


class Root:
    """Minimal COM/AUX recorder returning the responses the executor expects."""

    def __init__(self):
        self.commands = []
        self.COMANS = ''
        self.fail = None
        self.affected = 'top'

    def AUX(self, command):
        self.commands.append(('AUX', command))
        self.COMANS = ''
        return 7 if command == self.fail else 0

    def COM(self, command):
        self.commands.append(('COM', command))
        if command == self.fail:
            raise RuntimeError('simulated failure')
        if command.startswith('open_entity,'):
            self.COMANS = '42'
        elif command == 'get_work_layer':
            self.COMANS = 'top'
        elif command == 'get_affect_layer':
            self.COMANS = self.affected
        elif command == 'get_units':
            self.COMANS = 'mm'
        else:
            self.COMANS = ''
        return 0


CIRCLE = {'kind': 'circle', 'position': [1, 2], 'diameter_mm': 0.8}
CIRCLE_COMMAND = ('add_pad,attributes=no,x=1,y=2,symbol=r800,polarity=positive,'
                  'angle=0,mirror=no,nx=1,ny=1,dx=0,dy=0,xscale=1,yscale=1')
LINE = {'kind': 'line', 'start': [0, 1], 'end': [2, 3], 'symbol': 'r100'}
LINE_COMMAND = 'add_line,attributes=no,xs=0,ys=1,xe=2,ye=3,symbol=r100,polarity=positive'
PAD = {'kind': 'pad', 'position': [2, 4], 'symbol': 'r500'}
PAD_COMMAND = ('add_pad,attributes=no,x=2,y=4,symbol=r500,polarity=positive,'
               'angle=0,mirror=no,nx=1,ny=1,dx=0,dy=0,xscale=1,yscale=1')
TEXT = {'kind': 'text', 'position': [0, 0], 'text': 'TEST', 'font': 'standard',
        'width_mm': 1, 'height_mm': 2}
TEXT_COMMAND = ('add_text,attributes=no,type=string,x=0,y=0,text=TEST,x_size=1,y_size=2,'
                'w_factor=1,polarity=positive,angle=0,mirror=no,fontname=standard,ver=1')
SURFACE = {'kind': 'surface', 'vertices': [[0, 0], [1, 0], [1, 1], [0, 1]]}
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
ARC = {'kind': 'arc', 'start': [1, 0], 'end': [0, 1], 'center': [0, 0],
       'symbol': 'r100', 'direction': 'ccw'}
ARC_COMMAND = ('add_arc,attributes=no,xs=1,ys=0,xe=0,ye=1,xc=0,yc=0,symbol=r100,'
               'polarity=positive,direction=ccw')
BASELINE = {'circle': (CIRCLE, [CIRCLE_COMMAND]),
            'line': (LINE, [LINE_COMMAND]),
            'pad': (PAD, [PAD_COMMAND]),
            'text': (TEXT, [TEXT_COMMAND]),
            'surface': (SURFACE, SURFACE_COMMANDS),
            'arc': (ARC, [ARC_COMMAND])}

PAD_ALL = dict(PAD, angle=90, mirror='y', n_x=2, n_y=3, d_x=1.5, d_y=-2.25,
               x_scale=1.1, y_scale=0.9, attributes=['.smd'])
CHINESE = dict(TEXT, text='中文 字符', text_type='chinese', angle=180, mirror='y',
               width_factor=0.5, attributes=['.smd'])
CANNED = dict(TEXT, text_type='canned', attributes=['.canned_text'])
FULL_CIRCLE = {'kind': 'arc', 'start': [1, 0], 'end': [1, 0], 'center': [0, 0],
               'symbol': 'r100', 'direction': 'cw'}


def _manifest(kind, commands, unit='mm'):
    return {'schema': 'genesis-feature-write-manifest-v2', 'pid': 42,
            'job_name': '123', 'step_name': 'edit', 'layer_names': ['top'],
            'work_layer': 'top', 'unit': unit,
            'features': [{'kind': kind, 'commands': list(commands)}],
            'setup_commands': ['open_job,job=123'], 'runtime_checks': [],
            'effects': [], 'save_job': False, 'close_job': False,
            'rollback': False, 'limitations': []}


def _gateway_root():
    """Recorder whose transport claims the live-proven inch input channel."""
    root = Root()
    root.mode = SimpleNamespace(name='gateway')
    return root


def _accept(testcase, kind, commands):
    """Accept through both the reviewed-manifest and frozen-plan routes."""
    manifest = _manifest(kind, commands)
    testcase.assertIs(_validate_frozen_manifest(manifest), manifest)
    root = Root()
    result = _execute_frozen(root, '123', 'edit', ('top',),
                             ((kind, tuple(commands)),), lambda *args: True)
    testcase.assertEqual(result['commands_completed'], list(commands))
    testcase.assertEqual(result['features_completed'], 1)
    return root, result


def _reject(testcase, kind, commands):
    """Both routes must reject before any command is sent."""
    with testcase.assertRaises(ValueError):
        _validate_frozen_manifest(_manifest(kind, commands))
    root = Root()
    with testcase.assertRaises(ValueError):
        _execute_frozen(root, '123', 'edit', ('top',),
                        ((kind, tuple(commands)),), lambda *args: True)
    testcase.assertEqual(root.commands, [])


class PlanRoundTripTests(unittest.TestCase):
    """plan_feature output must pass executor validation unchanged."""

    def test_plain_baseline_round_trip_for_every_kind(self):
        for kind, (feature, expected) in BASELINE.items():
            with self.subTest(kind=kind):
                self.assertEqual(plan_feature(feature), expected)
                _accept(self, kind, plan_feature(feature))

    def test_attribute_wrapped_round_trip_for_every_kind(self):
        for kind, (feature, _expected) in BASELINE.items():
            with self.subTest(kind=kind):
                commands = plan_feature(dict(feature, attributes=['.smd', '.net_name=GND']))
                self.assertEqual(commands[0], 'cur_atr_reset')
                self.assertEqual(commands[-1], 'cur_atr_reset')
                self.assertIn('cur_atr_set,attribute=.net_name,text=GND,option=GND', commands)
                _accept(self, kind, commands)

    def test_attribute_values_with_spaces_and_unicode_round_trip(self):
        for value in (['.net_name=A B'], ['.net_name=网络'], ['.smd', '.a-b_c.d+e=1']):
            with self.subTest(value=value):
                _accept(self, 'line', plan_feature(dict(LINE, attributes=value)))

    def test_pad_all_layout_parameters_round_trip(self):
        commands = plan_feature(PAD_ALL)
        self.assertEqual(len(commands), 4)
        add = commands[2]
        for token in ('angle=90', 'mirror=y', 'nx=2', 'ny=3',
                      'xscale=1.1', 'yscale=0.9', 'attributes=yes'):
            self.assertIn(token, add)
        self.assertIn('dx=', add)  # mm input is converted to micrometres by the plan
        self.assertIn('dy=', add)
        _accept(self, 'pad', commands)

    def test_pad_parameter_bounds_round_trip(self):
        feature = dict(PAD, angle=270, n_x=1000, d_x=-2540, d_y=2540,
                       x_scale=1e-6, y_scale=1000)
        commands = plan_feature(feature)
        self.assertIn('angle=270', commands[0])
        self.assertIn('nx=1000', commands[0])
        self.assertIn('xscale=1e-06', commands[0])
        self.assertIn('yscale=1000', commands[0])
        _accept(self, 'pad', commands)

    def test_pad_angle_is_a_discrete_option(self):
        for angle in ('0', '90', '180', '270'):
            with self.subTest(angle=angle):
                command = PAD_COMMAND.replace(',angle=0,', ',angle=%s,' % angle)
                _accept(self, 'pad', [command])

    def test_distance_is_in_micrometres(self):
        for value in ('0', '0.5', '1000', '1500', '-2540000', '2540000'):
            with self.subTest(value=value):
                command = PAD_COMMAND.replace(',dx=0,', ',dx=%s,' % value)
                _accept(self, 'pad', [command])

    def test_plan_emits_integer_micrometres_for_spacing(self):
        commands = plan_feature(dict(PAD, d_x=0.5, d_y=-1))
        self.assertIn(',dx=500,dy=-1000,', commands[0])
        _accept(self, 'pad', commands)

    def test_text_string_unicode_spaces_and_equals_round_trip(self):
        feature = dict(TEXT, position=[1, 2], text='A B 中文=Q', width_mm=1.5,
                       height_mm=2.5, width_factor=0.8, angle=90, mirror='x',
                       polarity='negative')
        commands = plan_feature(feature)
        self.assertIn('text=A B 中文=Q', commands[0])
        self.assertIn('angle=90,mirror=x', commands[0])
        _accept(self, 'text', commands)

    def test_canned_text_round_trip(self):
        commands = plan_feature(CANNED)
        add = [command for command in commands if command.startswith('add_text,')][0]
        self.assertIn('type=canned_text', add)
        _accept(self, 'text', commands)

    def test_chinese_text_round_trip(self):
        commands = plan_feature(CHINESE)
        self.assertEqual(len(commands), 4)
        self.assertIn('text=中文 字符', commands[2])
        self.assertIn('bar_type=UPC39', commands[2])
        _accept(self, 'text', commands)

    def test_two_arc_full_circle_round_trip(self):
        for direction in ('cw', 'ccw'):
            with self.subTest(direction=direction):
                feature = dict(FULL_CIRCLE, direction=direction)
                commands = plan_feature(feature)
                self.assertEqual(len(commands), 2)
                self.assertTrue(all(command.startswith('add_arc,') for command in commands))
                _accept(self, 'arc', commands)

    def test_full_circle_with_attribute_block_round_trip(self):
        commands = plan_feature(dict(FULL_CIRCLE, attributes=['.smd']))
        self.assertEqual(len(commands), 5)
        _accept(self, 'arc', commands)

    def test_plan_for_tests_mixed_round_trip(self):
        from feature_write_execute import _plan_for_tests
        features = [dict(CIRCLE, attributes=['.smd']), PAD_ALL, dict(TEXT, text='中文'),
                    dict(FULL_CIRCLE, direction='cw'), dict(SURFACE, attributes=['.smd'])]
        expected = [command for feature in features for command in plan_feature(feature)]
        root = Root()
        result = _plan_for_tests(root, '123', 'edit', ['top'], features, lambda *args: True)
        self.assertEqual(result['commands_completed'], expected)
        self.assertEqual(result['features_completed'], len(features))

    def test_executor_sends_attribute_context_in_order(self):
        commands = plan_feature(dict(PAD, attributes=['.smd']))
        root, result = _accept(self, 'pad', commands)
        self.assertEqual(result['commands_completed'], commands)
        emitted = [command for channel, command in root.commands if channel == 'COM']
        feature_commands = [command for command in emitted
                            if command.startswith(('cur_atr_', 'add_'))]
        self.assertEqual(feature_commands, commands)
        for index, (channel, command) in enumerate(root.commands):
            if channel == 'COM' and command.startswith(('cur_atr_', 'add_')):
                self.assertEqual(root.commands[index - 1], ('AUX', 'set_group,group=42'))


class BaselineFormTests(unittest.TestCase):
    """Command forms accepted by the previous executor must remain accepted."""

    def test_exact_head_command_strings(self):
        cases = [
            ('circle', ['add_pad,attributes=no,x=1,y=1,symbol=r300,polarity=positive,'
                        'angle=0,mirror=no,nx=1,ny=1,dx=0,dy=0,xscale=1,yscale=1']),
            ('pad', [PAD_COMMAND]),
            ('line', [LINE_COMMAND]),
            ('text', [TEXT_COMMAND]),
            ('arc', [ARC_COMMAND]),
            ('surface', SURFACE_COMMANDS),
        ]
        for kind, commands in cases:
            with self.subTest(kind=kind):
                _accept(self, kind, commands)

    def test_frozen_setup_mismatch_fails_before_commands(self):
        root = Root()
        with self.assertRaisesRegex(ValueError, 'setup commands differ'):
            _execute_frozen(root, '123', 'edit', ('top',),
                            (('pad', (PAD_COMMAND,)),), lambda *args: True,
                            reviewed_setup=('wrong',))
        self.assertEqual(root.commands, [])

    def test_injected_plan_rejected_before_commands(self):
        for plans in [(('circle', ('COM bad',)),), (('surface', ('add_surf_cont,x=1',)),)]:
            with self.subTest(plans=plans):
                root = Root()
                with self.assertRaises(ValueError):
                    _execute_frozen(root, '123', 'edit', ('top',), plans, lambda *args: True)
                self.assertEqual(root.commands, [])

    def test_legacy_unreviewed_execute_stays_disabled(self):
        with self.assertRaisesRegex(RuntimeError, 'reviewed manifest workflow'):
            execute(Root(), '123', 'edit', ('top',), [CIRCLE], lambda *args: True)


class AttributeBlockRejectionTests(unittest.TestCase):
    LINE_YES = LINE_COMMAND.replace('attributes=no', 'attributes=yes')

    def _block(self, prefix, suffix=('cur_atr_reset',)):
        return ['cur_atr_reset'] + list(prefix) + [self.LINE_YES] + list(suffix)

    def test_unbalanced_reset_rejected(self):
        _reject(self, 'line', self._block(['cur_atr_set,attribute=.smd'], suffix=()))
        _reject(self, 'line', self._block(['cur_atr_set,attribute=.smd']) + ['cur_atr_reset'])

    def test_set_outside_block_rejected(self):
        _reject(self, 'line', ['cur_atr_set,attribute=.smd', LINE_COMMAND])
        _reject(self, 'line', [LINE_COMMAND, 'cur_atr_set,attribute=.smd'])

    def test_attributes_yes_without_block_rejected(self):
        _reject(self, 'line', [self.LINE_YES])

    def test_attributes_no_inside_block_rejected(self):
        _reject(self, 'line', ['cur_atr_reset', 'cur_atr_set,attribute=.smd',
                               LINE_COMMAND, 'cur_atr_reset'])

    def test_bad_attribute_names_rejected(self):
        cases = [
            'cur_atr_set,attribute=.smd x',
            'cur_atr_set,attribute=.smd=evil',
            'cur_atr_set,attribute=a/b',
            'cur_atr_set,attribute=',
            'cur_atr_set,attribute=.smd,text=x,option=y',
        ]
        for setting in cases:
            with self.subTest(setting=setting):
                _reject(self, 'line', ['cur_atr_reset', setting, self.LINE_YES, 'cur_atr_reset'])

    def test_attribute_value_injection_rejected(self):
        cases = [
            'cur_atr_set,attribute=.smd,text=a,option=a,b=1',
            'cur_atr_set,attribute=.smd,text=a,option=b',
            'cur_atr_set,attribute=.smd,text=a\x01b,option=a\x01b',
            'cur_atr_set,attribute=.smd,text= padded,option= padded',
            'cur_atr_set,attribute=.smd,text=x=y,option=x=y',
        ]
        for setting in cases:
            with self.subTest(setting=setting):
                _reject(self, 'line', ['cur_atr_reset', setting, self.LINE_YES, 'cur_atr_reset'])

    def test_attribute_count_limit(self):
        settings = ['cur_atr_set,attribute=.a%d' % index for index in range(33)]
        _reject(self, 'line', self._block(settings))

    def test_empty_attribute_block_rejected(self):
        _reject(self, 'line', ['cur_atr_reset', 'cur_atr_reset'])

    def test_set_after_geometry_rejected(self):
        _reject(self, 'line', ['cur_atr_reset', self.LINE_YES,
                               'cur_atr_set,attribute=.smd', 'cur_atr_reset'])

    def test_reset_with_parameters_rejected(self):
        _reject(self, 'line', ['cur_atr_reset,mode=all', LINE_COMMAND])


class LayoutParameterRejectionTests(unittest.TestCase):
    def test_bad_mirror(self):
        _reject(self, 'pad', [PAD_COMMAND.replace(',mirror=no,', ',mirror=yes,')])

    def test_angle_must_be_a_quadrant_value(self):
        for value in ('30', '45', '-90', '91', '360', '360001', 'nan', 'inf',
                      'ninety'):
            with self.subTest(value=value):
                _reject(self, 'pad', [PAD_COMMAND.replace(',angle=0,', ',angle=%s,' % value)])

    def test_counts_out_of_range(self):
        for old, new in (('nx=1', 'nx=0'), ('nx=1', 'nx=10001'), ('ny=1', 'ny=0'),
                         ('ny=1', 'ny=1.5')):
            with self.subTest(new=new):
                _reject(self, 'pad', [PAD_COMMAND.replace(',' + old + ',', ',' + new + ',')])

    def test_pad_array_copy_product_is_capped(self):
        # Defence in depth: a hand-built manifest bypassing the planner must
        # still not expand one add_pad into 10^8 copies.
        huge = PAD_COMMAND.replace(',nx=1,', ',nx=10000,').replace(',ny=1,', ',ny=10000,')
        with self.assertRaisesRegex(ValueError, r'nx\*ny must be at most 1000'):
            _validate_feature_commands('pad', [huge])
        for n_x, n_y in ((1000, 2), (2, 1000)):
            command = (PAD_COMMAND.replace(',nx=1,', ',nx=%d,' % n_x)
                       .replace(',ny=1,', ',ny=%d,' % n_y))
            with self.subTest(n_x=n_x, n_y=n_y):
                _reject(self, 'pad', [command])

    def test_pad_array_product_at_the_limit_is_accepted(self):
        for n_x, n_y in ((1000, 1), (1, 1000), (40, 25)):
            command = (PAD_COMMAND.replace(',nx=1,', ',nx=%d,' % n_x)
                       .replace(',ny=1,', ',ny=%d,' % n_y))
            with self.subTest(n_x=n_x, n_y=n_y):
                _accept(self, 'pad', [command])

    def test_distance_out_of_micrometre_range(self):
        for old, new in (('dx=0', 'dx=2540001'), ('dy=0', 'dy=-2540001'),
                         ('dx=0', 'dx=nan'), ('dy=0', 'dy=inf')):
            with self.subTest(new=new):
                _reject(self, 'pad', [PAD_COMMAND.replace(',' + old + ',', ',' + new + ',')])

    def test_distance_units_are_micrometres(self):
        with self.assertRaisesRegex(ValueError, 'micrometres'):
            _validate_feature_commands(
                'pad', [PAD_COMMAND.replace(',dx=0,', ',dx=2540001,')])

    def test_scale_out_of_range_or_non_finite(self):
        for old, new in (('xscale=1', 'xscale=nan'), ('xscale=1', 'xscale=-1'),
                         ('yscale=1', 'yscale=0'), ('yscale=1', 'yscale=1001'),
                         ('xscale=1', 'xscale=1e999'), ('xscale=1', 'xscale=abc')):
            with self.subTest(new=new):
                if old == 'yscale=1':
                    command = PAD_COMMAND.replace(',yscale=1', ',' + new)
                else:
                    command = PAD_COMMAND.replace(',' + old + ',', ',' + new + ',')
                _reject(self, 'pad', [command])

    def test_coordinate_out_of_range(self):
        _reject(self, 'pad', [PAD_COMMAND.replace(',x=2,', ',x=3000,')])
        _reject(self, 'line', [LINE_COMMAND.replace(',ye=3', ',ye=3000')])

    def test_non_finite_coordinate(self):
        _reject(self, 'pad', [PAD_COMMAND.replace(',y=4,', ',y=inf,')])

    def test_circle_layout_is_frozen_to_defaults(self):
        for old, new in (('angle=0', 'angle=90'), ('mirror=no', 'mirror=x'),
                         ('nx=1', 'nx=2'), ('xscale=1', 'xscale=2')):
            with self.subTest(new=new):
                _reject(self, 'circle', [CIRCLE_COMMAND.replace(old, new)])


class TextRejectionTests(unittest.TestCase):
    def test_text_angle_is_limited_to_quadrant_steps(self):
        commands = plan_feature(dict(TEXT, angle=180))
        self.assertIn('angle=180', commands[0])
        _accept(self, 'text', commands)

    def test_text_angle_rejects_non_quadrant_values(self):
        for value in ('15', '30', '45', 'nan', 'inf', '360001'):
            with self.subTest(value=value):
                _reject(self, 'text', [TEXT_COMMAND.replace(',angle=0,', ',angle=%s,' % value)])

    def test_oversized_text(self):
        _reject(self, 'text', [TEXT_COMMAND.replace('text=TEST', 'text=' + 'A' * 257)])
        _reject(self, 'text', [TEXT_COMMAND.replace('text=TEST', 'text=' + 'A' * 5000)])

    def test_control_characters_rejected(self):
        for character in ('\x00', '\x01', '\x7f', '\t', '\x85'):
            with self.subTest(character=repr(character)):
                _reject(self, 'text', [TEXT_COMMAND.replace('text=TEST', 'text=A' + character + 'B')])

    def test_comma_in_text_rejected(self):
        _reject(self, 'text', [TEXT_COMMAND.replace('text=TEST', 'text=A,B')])

    def test_unknown_text_type_rejected(self):
        _reject(self, 'text', [TEXT_COMMAND.replace('type=string', 'type=barcode')])

    def test_text_sizes_and_factor_out_of_range(self):
        cases = [('x_size=1', 'x_size=0'), ('y_size=2', 'y_size=3000'),
                 ('w_factor=1', 'w_factor=0'), ('w_factor=1', 'w_factor=1001')]
        for old, new in cases:
            with self.subTest(new=new):
                _reject(self, 'text', [TEXT_COMMAND.replace(old, new)])

    def test_non_token_font_and_version(self):
        _reject(self, 'text', [TEXT_COMMAND.replace('fontname=standard', 'fontname=bad font')])
        _reject(self, 'text', [TEXT_COMMAND.replace(',ver=1', ',ver=2')])

    def test_chinese_fixed_bar_arguments_are_frozen(self):
        chinese = plan_feature(CHINESE)[2]
        for old, new in (('bar_height=0.178', 'bar_height=0.2'),
                         ('bar_width=0.008', 'bar_width=0.01'),
                         ('bar_add_string=yes', 'bar_add_string=no'),
                         ('bar_char_set=full_ascii', 'bar_char_set=ascii'),
                         ('type=string', 'type=chinese')):
            with self.subTest(new=new):
                _reject(self, 'text', [chinese.replace(old, new)])


class GeneralRejectionTests(unittest.TestCase):
    def test_disallowed_verbs_rejected(self):
        for command in ('sel_delete_all,mode=all', 'change_text,text=x',
                        'sel_change_txt,text=x', 'delete_all_attributes',
                        'COM ' + LINE_COMMAND, 'AUX set_group,group=42'):
            with self.subTest(command=command):
                _reject(self, 'line', [command])

    def test_unknown_parameters_rejected(self):
        _reject(self, 'arc', [ARC_COMMAND + ',exec=bad'])
        _reject(self, 'pad', [PAD_COMMAND + ',attribute=evil'])
        _reject(self, 'line', [LINE_COMMAND.replace(',polarity=positive',
                                                    ',polarity=positive,polarity=negative')])

    def test_newline_and_whitespace_rejected(self):
        for command in (LINE_COMMAND + '\n', LINE_COMMAND + '\r', ' ' + LINE_COMMAND,
                        LINE_COMMAND + ' '):
            with self.subTest(command=repr(command)):
                _reject(self, 'line', [command])

    def test_wrong_verb_for_kind_rejected(self):
        _reject(self, 'line', [PAD_COMMAND])
        _reject(self, 'text', [LINE_COMMAND])
        _reject(self, 'arc', [PAD_COMMAND])
        _reject(self, 'pad', [LINE_COMMAND])

    def test_malformed_parameters_rejected(self):
        for command in ('add_line', 'add_line,', 'add_line,,x=1', 'add_line,x',
                        'add_line,x=', 'add_line,=1'):
            with self.subTest(command=command):
                _reject(self, 'line', [command])

    def test_surface_sequence_must_stay_well_formed(self):
        cases = [
            SURFACE_COMMANDS[1:],
            SURFACE_COMMANDS[:2] + SURFACE_COMMANDS[2:4] + SURFACE_COMMANDS[6:],
            SURFACE_COMMANDS + ['add_surf_strt,surf_type=feature'],
            [SURFACE_COMMANDS[0], SURFACE_COMMANDS[1], SURFACE_COMMANDS[1]]
            + SURFACE_COMMANDS[2:],
            SURFACE_COMMANDS[:-1] + ['add_surf_poly_end'],
        ]
        for commands in cases:
            with self.subTest(commands=commands):
                _reject(self, 'surface', commands)

    def test_arc_cannot_contain_more_than_two_commands(self):
        _reject(self, 'arc', [ARC_COMMAND] * 3)

    def test_two_arcs_must_form_one_full_circle(self):
        disconnected = ARC_COMMAND.replace(',xs=1,ys=0,', ',xs=5,ys=5,')
        wrong_direction = ARC_COMMAND.replace('direction=ccw', 'direction=cw')
        for second in (disconnected, wrong_direction):
            with self.subTest(second=second):
                _reject(self, 'arc', [ARC_COMMAND, second])

    def test_feature_command_count_is_bounded(self):
        _reject(self, 'arc', [ARC_COMMAND] * 1201)

    def test_empty_feature_and_invalid_kind_rejected(self):
        _reject(self, 'line', [])
        with self.assertRaisesRegex(ValueError, 'invalid feature kind'):
            _validate_feature_commands('bogus', [LINE_COMMAND])

    def test_manifest_feature_command_must_match_kind(self):
        manifest = _manifest('line', [PAD_COMMAND])
        with self.assertRaises(ValueError):
            _validate_frozen_manifest(manifest)
        manifest = _manifest('circle', ['add_pad,'])
        with self.assertRaises(ValueError):
            _validate_frozen_manifest(manifest)


class ExecutorSafetyTests(unittest.TestCase):
    def test_attribute_set_failure_is_reported_as_possible_write(self):
        commands = tuple(plan_feature(dict(PAD, attributes=['.smd'])))
        root = Root()
        root.fail = commands[1]
        with self.assertRaises(WriteFailure) as caught:
            _execute_frozen(root, '123', 'edit', ('top',), (('pad', commands),),
                            lambda *args: True)
        error = caught.exception
        self.assertEqual(error.phase, 'write')
        self.assertTrue(error.may_have_written)
        self.assertEqual(error.completed, [commands[0]])
        self.assertIn('completed_commands=1', str(error))

    def test_add_command_failure_after_attribute_block_reports_progress(self):
        commands = tuple(plan_feature(PAD_ALL))
        root = Root()
        root.fail = commands[2]
        with self.assertRaises(WriteFailure) as caught:
            _execute_frozen(root, '123', 'edit', ('top',), (('pad', commands),),
                            lambda *args: True)
        self.assertEqual(caught.exception.completed, list(commands[:2]))
        self.assertTrue(caught.exception.may_have_written)


class ChannelUnitConversionTests(unittest.TestCase):
    """A plan is canonical mm; a channel may read the same number differently.

    Live Genesis 10.05: Gateway stores ``xs=5`` as 127 mm while an in-process
    script stores it as 5 mm, yet ``get_units`` reports mm on both.  The
    conversion is explicit, applies to coordinates only and runs once.
    """

    def test_channel_map_declares_gateway_inches_and_defaults_to_mm(self):
        self.assertEqual(CHANNEL_INPUT_UNIT, {'gateway': 'inch'})
        self.assertEqual(CANONICAL_UNIT, 'mm')
        self.assertEqual(channel_input_unit(Root()), 'mm')
        self.assertEqual(channel_input_unit(
            SimpleNamespace(mode=SimpleNamespace(name='gateway'))), 'inch')
        self.assertEqual(channel_input_unit(
            SimpleNamespace(mode=SimpleNamespace(name='socket'))), 'mm')
        self.assertEqual(channel_input_unit(SimpleNamespace()), 'mm')

    def test_gateway_conversion_scales_only_coordinate_fields(self):
        command = ('add_pad,attributes=no,x=25.4,y=-50.8,symbol=r800,polarity=positive,'
                   'angle=90,mirror=y,nx=2,ny=3,dx=1000,dy=-2500,xscale=1.5,yscale=0.5')
        self.assertEqual(
            channel_command(command, command_unit='mm', channel_unit='inch'),
            'add_pad,attributes=no,x=1.0000000,y=-2.0000000,symbol=r800,polarity=positive,'
            'angle=90,mirror=y,nx=2,ny=3,dx=1000,dy=-2500,xscale=1.5,yscale=0.5')

    def test_line_and_arc_coordinates_are_scaled(self):
        line = 'add_line,attributes=no,xs=25.4,ys=0,xe=0,ye=25.4,symbol=r100,polarity=positive'
        self.assertEqual(
            channel_command(line, command_unit='mm', channel_unit='inch'),
            'add_line,attributes=no,xs=1.0000000,ys=0.0000000,xe=0.0000000,ye=1.0000000,'
            'symbol=r100,polarity=positive')
        arc = ('add_arc,attributes=no,xs=25.4,ys=0,xe=0,ye=25.4,xc=0,yc=0,symbol=r100,'
               'polarity=positive,direction=ccw')
        self.assertEqual(
            channel_command(arc, command_unit='mm', channel_unit='inch'),
            'add_arc,attributes=no,xs=1.0000000,ys=0.0000000,xe=0.0000000,ye=1.0000000,'
            'xc=0.0000000,yc=0.0000000,symbol=r100,polarity=positive,direction=ccw')

    def test_text_coordinates_scale_but_sizes_and_font_do_not(self):
        commands = plan_feature(dict(TEXT, position=[1, 2]), unit='inch')
        self.assertIn('x=25.4,y=50.8', commands[0])
        converted = convert_channel_commands(commands, command_unit='mm',
                                             channel_unit='inch')[0]
        self.assertIn('x=1.0000000,y=2.0000000', converted)
        self.assertIn('x_size=25.4,y_size=50.8', converted)
        self.assertIn('w_factor=1', converted)
        self.assertIn('fontname=standard', converted)
        self.assertIn('text=TEST', converted)

    def test_surface_polygon_coordinates_are_scaled(self):
        converted = convert_channel_commands(plan_feature(SURFACE, unit='inch'),
                                             command_unit='mm', channel_unit='inch')
        self.assertEqual(converted[0], 'add_surf_strt,surf_type=feature')
        self.assertEqual(converted[1], 'add_surf_poly_strt,x=0.0000000,y=0.0000000')
        self.assertEqual(converted[2], 'add_surf_poly_seg,x=1.0000000,y=0.0000000')
        self.assertEqual(converted[-2:], SURFACE_COMMANDS[-2:])

    def test_fixed_seven_decimals_and_never_scientific_notation(self):
        converted = channel_command(
            'add_line,attributes=no,xs=1e-06,ys=-1e-09,xe=25.4,ye=2540,symbol=r1,polarity=positive',
            command_unit='mm', channel_unit='inch')
        values = dict(pair.split('=', 1) for pair in converted.split(',')[1:])
        for name in ('xs', 'ys', 'xe', 'ye'):
            self.assertRegex(values[name], r'^-?\d+\.\d{7}$')
            self.assertNotIn('e', values[name].lower())
        self.assertEqual(values['xs'], '0.0000000')
        self.assertEqual(values['ys'], '0.0000000')  # no negative zero
        self.assertEqual(values['xe'], '1.0000000')
        self.assertEqual(values['ye'], '100.0000000')

    def test_mm_channel_is_a_byte_identical_no_op(self):
        for kind, (feature, expected) in BASELINE.items():
            with self.subTest(kind=kind):
                commands = plan_feature(feature)
                self.assertEqual(convert_channel_commands(commands, command_unit='mm',
                                                          channel_unit='mm'), expected)
                self.assertEqual(convert_channel_commands(commands), commands)
        # A matching unit must not reformat (no 'x=1.0000000' for 'x=1').
        self.assertIs(channel_command(LINE_COMMAND, command_unit='mm',
                                      channel_unit='mm'), LINE_COMMAND)

    def test_unknown_conversion_units_are_rejected(self):
        for kwargs in ({'command_unit': 'mil'}, {'channel_unit': 'in'}, {'command_unit': None}):
            with self.subTest(**kwargs), self.assertRaisesRegex(ValueError, "unit must be"):
                convert_channel_commands([LINE_COMMAND], **kwargs)

    def test_executor_applies_the_gateway_conversion_exactly_once(self):
        commands = tuple(plan_feature(dict(LINE, start=[25.4, 0], end=[0, 25.4])))
        root = _gateway_root()
        result = _execute_frozen(root, '123', 'edit', ('top',),
                                 (('line', commands),), lambda *args: True)
        expected = ['add_line,attributes=no,xs=1.0000000,ys=0.0000000,xe=0.0000000,'
                    'ye=1.0000000,symbol=r100,polarity=positive']
        self.assertEqual(result['commands_completed'], expected)
        # Applying the conversion twice would yield 1/25.4 = 0.0393701.
        self.assertNotIn('0.0393701', result['commands_completed'][0])
        sent = [text for channel, text in root.commands
                if channel == 'COM' and text.startswith('add_line')]
        self.assertEqual(sent, expected)
        self.assertEqual(result['unit'], 'mm')
        self.assertEqual(result['command_unit'], 'mm')
        self.assertEqual(result['channel'], 'gateway')
        self.assertEqual(result['channel_unit'], 'inch')

    def test_executor_skips_conversion_when_plan_and_channel_units_match(self):
        commands = tuple(plan_feature(dict(LINE, start=[1, 0], end=[0, 1])))
        root = _gateway_root()
        result = _execute_frozen(root, '123', 'edit', ('top',),
                                 (('line', commands),), lambda *args: True,
                                 command_unit='inch')
        self.assertEqual(result['commands_completed'], list(commands))
        self.assertEqual(result['channel_unit'], 'inch')

    def test_inch_declared_plan_round_trips_to_inch_on_the_gateway(self):
        feature = {'kind': 'line', 'start': [1, 0], 'end': [0, 1], 'symbol': 'r100'}
        commands = tuple(plan_feature(feature, unit='inch'))
        root = _gateway_root()
        result = _execute_frozen(root, '123', 'edit', ('top',),
                                 (('line', commands),), lambda *args: True)
        self.assertEqual(result['commands_completed'],
                         ['add_line,attributes=no,xs=1.0000000,ys=0.0000000,'
                          'xe=0.0000000,ye=1.0000000,symbol=r100,polarity=positive'])

    def test_mm_plan_on_an_mm_channel_reports_mm(self):
        _root, result = _accept(self, 'pad', plan_feature(PAD))
        self.assertEqual(result['unit'], 'mm')
        self.assertEqual(result['channel_unit'], 'mm')
        self.assertIsNone(result['channel'])


class ManifestUnitTests(unittest.TestCase):
    """The manifest records the declared unit; commands are always mm."""

    def test_a_declared_inch_unit_is_a_valid_manifest(self):
        manifest = _manifest('line', [LINE_COMMAND], unit='inch')
        self.assertIs(_validate_frozen_manifest(manifest), manifest)
        root = Root()
        result = _execute_frozen(root, '123', 'edit', ('top',),
                                 (('line', (LINE_COMMAND,)),), lambda *args: True)
        self.assertEqual(result['commands_completed'], [LINE_COMMAND])

    def test_unknown_manifest_units_are_rejected(self):
        for unit in ('mil', '', None, 'MM', 'inch '):
            with self.subTest(unit=unit), self.assertRaisesRegex(
                    ValueError, 'invalid manifest unit'):
                _validate_frozen_manifest(_manifest('line', [LINE_COMMAND], unit=unit))


if __name__ == '__main__':
    unittest.main()
