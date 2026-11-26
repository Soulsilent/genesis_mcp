import unittest
from feature_write_execute import _plan_for_tests as execute, WriteFailure


class Root:
    def __init__(self):
        self.commands = []
        self.COMANS = ''
        self.fail = None
        self.affected = 'top bot'
    def AUX(self, cmd):
        self.commands.append(('AUX', cmd))
        self.COMANS = ''
        return 7 if self.fail == cmd else 0
    def COM(self, cmd):
        self.commands.append(('COM', cmd))
        if self.fail == cmd:
            raise RuntimeError('simulated failure')
        if cmd.startswith('open_entity,'):
            self.COMANS = '42'
        elif cmd == 'get_work_layer':
            self.COMANS = 'top'
        elif cmd == 'get_affect_layer':
            self.COMANS = self.affected
        elif cmd == 'get_units':
            self.COMANS = 'mm'
        else:
            self.COMANS = ''
        return 0


class WriteExecutorTests(unittest.TestCase):
    def setUp(self):
        self.root = Root()
        self.features = [{'kind': 'circle', 'position': [0, 1], 'diameter_mm': 0.3}]
    def execute(self, verify=lambda *args: True):
        return execute(self.root, '123', 'edit', ['top', 'bot'], self.features, verify)
    def test_frozen_manifest_schema_rejects_malicious_commands(self):
        from feature_write_execute import _validate_frozen_manifest
        valid = {'schema': 'genesis-feature-write-manifest-v2', 'pid': 42, 'job_name': '123', 'step_name': 'edit', 'layer_names': ['top'], 'work_layer': 'top', 'unit': 'mm',
                 'runtime_checks': [], 'effects': [], 'save_job': False, 'close_job': False, 'rollback': False, 'limitations': [],
                 'setup_commands': ['open_job,job=123'], 'features': [{'kind': 'circle', 'commands': ['add_pad,']}]}
        self.assertIs(_validate_frozen_manifest(valid), valid)
        for bad in [
            {**valid, 'features': [{'kind': 'arc', 'commands': ['add_arc,attributes=no,xs=1,ys=0,xe=0,ye=1,xc=0,yc=0,symbol=r100,polarity=positive,direction=ccw,exec=bad']}]},
            {**valid, 'features': [{'kind': 'arc', 'commands': ['add_arc,attributes=no,xs=1,ys=0,xe=0,ye=1,xc=0,yc=0,symbol=r100,polarity=positive,direction=sideways']}]},
            {**valid, 'features': [{'kind': 'surface', 'commands': ['add_surf_cont,x=1']}]},
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _validate_frozen_manifest(bad)

    def test_reviewed_operation_rebuild_detects_changes(self):
        import server
        from feature_write_execute import verify_reviewed_operation as verify_impl
        def verify_reviewed_operation(*args):
            return verify_impl(*args, build_manifest=server._build_feature_manifest, canonicalize=server._canonical_feature_manifest)
        artifact = server._canonical_feature_manifest(server._build_feature_manifest(42, '123', 'edit', ['top', 'bot'], self.features))
        result = verify_reviewed_operation(artifact, 42, '123', 'edit', ['top', 'bot'], self.features)
        self.assertEqual(result, artifact)
        self.assertIsInstance(result, bytes)
        for pid, job, layers, features in [(43, '123', ['top', 'bot'], self.features),
                                            (42, 'other', ['top', 'bot'], self.features),
                                            (42, '123', ['bot', 'top'], self.features),
                                            (42, '123', ['top', 'bot'], [{'kind': 'circle', 'position': [1, 1], 'diameter_mm': 0.3}])]:
            with self.subTest(pid=pid, job=job, layers=layers), self.assertRaisesRegex(ValueError, 'does not match'):
                verify_reviewed_operation(artifact, pid, job, 'edit', layers, features)
        with self.assertRaisesRegex(ValueError, 'does not match'):
            verify_reviewed_operation(artifact + b' ', 42, '123', 'edit', ['top', 'bot'], self.features)
        import copy
        manifest = server._build_feature_manifest(42, '123', 'edit', ['top', 'bot'], self.features)
        for field, altered in [('effects', []), ('setup_commands', []), ('runtime_checks', []), ('schema', 'other'), ('extra', True)]:
            mutated = copy.deepcopy(manifest)
            mutated[field] = altered
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'does not match'):
                verify_reviewed_operation(server._canonical_feature_manifest(mutated), 42, '123', 'edit', ['top', 'bot'], self.features)
        self.assertEqual(self.root.commands, [])

        from feature_write_execute import freeze_reviewed_operation
        with self.assertRaisesRegex(ValueError, 'does not match'):
            freeze_reviewed_operation(artifact, 42, '123', 'other', ['top', 'bot'], self.features,
                                      build_manifest=server._build_feature_manifest, canonicalize=server._canonical_feature_manifest)

    def test_reviewed_executor_runs_only_matching_manifest(self):
        import server
        from feature_write_execute import execute_reviewed
        artifact = server._canonical_feature_manifest(server._build_feature_manifest(42, '123', 'edit', ['top', 'bot'], self.features))
        result = execute_reviewed(self.root, 42, '123', 'edit', ['top', 'bot'], self.features, artifact, lambda *args: True,
                                  build_manifest=server._build_feature_manifest, canonicalize=server._canonical_feature_manifest)
        prior = len(self.root.commands)
        with self.assertRaisesRegex(ValueError, 'does not match'):
            execute_reviewed(self.root, 43, '123', 'edit', ['top', 'bot'], self.features, artifact, lambda *args: True,
                             build_manifest=server._build_feature_manifest, canonicalize=server._canonical_feature_manifest)
        self.assertEqual(len(self.root.commands), prior)

        from feature_write_execute import execute as disabled_execute
        with self.assertRaisesRegex(RuntimeError, 'reviewed manifest workflow'):
            disabled_execute(self.root, '123', 'edit', ['top', 'bot'], self.features, lambda *args: True)



    def test_frozen_executor_rejects_injected_plan_before_commands(self):
        from feature_write_execute import _execute_frozen
        for plans in [(('circle', ('COM bad',)),), (('surface', ('add_surf_cont,x=1',)),)]:
            with self.subTest(plans=plans), self.assertRaises(ValueError):
                _execute_frozen(self.root, '123', 'edit', ('top',), plans, lambda *args: True)
        self.assertEqual(self.root.commands, [])

    def test_frozen_invalid_layers_fail_before_commands(self):
        from feature_write_execute import _execute_frozen
        for layers in [('top', 'top'), ('top', 'other,affected=yes'), ()]:
            with self.subTest(layers=layers), self.assertRaisesRegex(ValueError, 'layer names'):
                _execute_frozen(self.root, '123', 'edit', layers, (), lambda *args: True)
        self.assertEqual(self.root.commands, [])

    def test_frozen_setup_mismatch_fails_before_commands(self):
        from feature_write_execute import _execute_frozen
        with self.assertRaisesRegex(ValueError, 'setup commands differ'):
            _execute_frozen(self.root, '123', 'edit', ('top', 'bot'), (('circle', ('add_pad,attributes=no,x=1,y=1,symbol=r300,polarity=positive,angle=0,mirror=no,nx=1,ny=1,dx=0,dy=0,xscale=1,yscale=1',)),), lambda *args: True, ('wrong',))
        self.assertEqual(self.root.commands, [])

    def test_reviewed_executor_compares_before_commands(self):
        import server
        from feature_write_execute import execute_reviewed
        artifact = server._canonical_feature_manifest(server._build_feature_manifest(42, '123', 'edit', ['top', 'bot'], self.features))
        options = {'build_manifest': server._build_feature_manifest, 'canonicalize': server._canonical_feature_manifest}
        result = execute_reviewed(self.root, 42, '123', 'edit', ['top', 'bot'], self.features, artifact, lambda *args: True, **options)
        self.assertEqual(result['features_completed'], 1)
        self.assertTrue(self.root.commands)

    def test_freeze_reviewed_operation_has_exact_commands(self):
        import server
        from feature_write_execute import freeze_reviewed_operation
        manifest = server._build_feature_manifest(42, '123', 'edit', ['top', 'bot'], self.features)
        artifact = server._canonical_feature_manifest(manifest)
        frozen = freeze_reviewed_operation(artifact, 42, '123', 'edit', ['top', 'bot'], self.features,
                                           build_manifest=server._build_feature_manifest,
                                           canonicalize=server._canonical_feature_manifest)
        self.features[0]['diameter_mm'] = 0.8
        self.assertEqual(frozen[:3], ('123', 'edit', ('top', 'bot')))
        self.assertEqual(frozen[3][0][1], tuple(manifest['features'][0]['commands']))
        self.assertEqual(frozen[4], tuple(manifest['setup_commands']))
        self.assertIn('symbol=r300', frozen[3][0][1][0])
        self.assertEqual(self.root.commands, [])

    def test_manifest_rebuild_failure_stops_before_normalization(self):
        from unittest.mock import Mock
        from feature_write_execute import verify_reviewed_operation
        builder = Mock(side_effect=ValueError('invalid features'))
        canonicalizer = Mock()
        with self.assertRaisesRegex(ValueError, 'invalid features'):
            verify_reviewed_operation(b'{}', 42, '123', 'edit', ['top'], self.features,
                                      build_manifest=builder, canonicalize=canonicalizer)
        canonicalizer.assert_not_called()
        self.assertEqual(self.root.commands, [])

    def test_invalid_reviewed_bytes_do_not_build(self):
        from unittest.mock import Mock
        from feature_write_execute import verify_reviewed_operation
        builder, canonicalizer = Mock(), Mock()
        for invalid in (b'', bytearray(b'1'), b'x' * 4_000_001):
            with self.subTest(size=len(invalid)), self.assertRaises(ValueError):
                verify_reviewed_operation(invalid, 42, '123', 'edit', ['top'], self.features,
                                          build_manifest=builder, canonicalize=canonicalizer)
        builder.assert_not_called()
        canonicalizer.assert_not_called()
        self.assertEqual(self.root.commands, [])

    def test_manifest_byte_comparison_is_not_authorization(self):
        from feature_write_execute import compare_reviewed_manifest
        self.assertTrue(compare_reviewed_manifest(b'{"x":1}', b'{"x":1}'))
        with self.assertRaisesRegex(ValueError, 'does not match'):
            compare_reviewed_manifest(b'{"x":1}', b'{"x":2}')
        with self.assertRaisesRegex(ValueError, 'immutable bytes'):
            compare_reviewed_manifest(bytearray(b'x'), b'x')
        self.assertEqual(self.root.commands, [])

    def test_order_and_affected_layers(self):
        result = self.execute()
        self.assertEqual(result['status'], 'sent')
        self.assertEqual(result['features_completed'], 1)
        commands = [cmd for channel, cmd in self.root.commands if channel == 'COM']
        self.assertEqual(commands[:2], ['open_job,job=123', 'open_entity,job=123,type=step,name=edit,iconic=no'])
        self.assertLess(commands.index('work_layer,name=top'), commands.index('affected_layer,mode=all,affected=no'))
        self.assertIn('affected_layer,name=bot,mode=single,affected=yes', commands)
        self.assertIn('symbol=r300', commands[-1])
        for index, (channel, cmd) in enumerate(self.root.commands):
            if channel == 'COM' and index >= 2:
                self.assertEqual(self.root.commands[index - 1], ('AUX', 'set_group,group=42'))
    def test_wrong_affected_layers_abort_before_write(self):
        self.root.affected = 'top other'
        with self.assertRaises(WriteFailure) as error:
            self.execute()
        self.assertFalse(error.exception.may_have_written)
        self.assertFalse(any(cmd.startswith('add_') for _, cmd in self.root.commands))
    def test_missing_identity_verifier_rejected_without_commands(self):
        with self.assertRaises(ValueError):
            execute(self.root, '123', 'orig', ['top'], self.features, None)
        self.assertEqual(self.root.commands, [])

    def test_unverified_group_aborts(self):
        with self.assertRaises(WriteFailure):
            self.execute(lambda *args: False)
        self.assertFalse(any(cmd.startswith('display_layer') for _, cmd in self.root.commands))
    def test_non_text_group_response_aborts(self):
        original = self.root.COM
        def command(text):
            status = original(text)
            if text.startswith('open_entity,'):
                self.root.COMANS = None
            return status
        self.root.COM = command
        with self.assertRaises(WriteFailure) as error:
            self.execute()
        self.assertEqual(error.exception.phase, 'open_step')
        self.assertFalse(error.exception.may_have_written)
        self.assertFalse(any(cmd.startswith('display_layer') for _, cmd in self.root.commands))

    def test_boolean_status_is_not_success(self):
        self.root.COM = lambda command: False
        with self.assertRaises(WriteFailure) as error:
            self.execute()
        self.assertEqual(error.exception.phase, 'open_job')
        self.assertFalse(error.exception.may_have_written)

    def test_identity_verifier_failure_names_actual_step(self):
        calls = 0
        def verify(*args):
            nonlocal calls
            calls += 1
            return calls < 2
        with self.assertRaises(WriteFailure) as error:
            self.execute(verify)
        self.assertEqual(error.exception.command, 'verify_group')
        self.assertFalse(error.exception.may_have_written)

    def test_failed_group_abort(self):
        self.root.fail = 'set_group,group=42'
        with self.assertRaises(WriteFailure):
            self.execute()
        self.assertFalse(any(cmd.startswith('display_layer') for _, cmd in self.root.commands))
    def test_failed_write_reports_uncertain(self):
        self.root.fail = 'add_pad,attributes=no,x=0,y=1,symbol=r300,polarity=positive,angle=0,mirror=no,nx=1,ny=1,dx=0,dy=0,xscale=1,yscale=1'
        with self.assertRaises(WriteFailure) as error:
            self.execute()
        self.assertTrue(error.exception.may_have_written)
        self.assertEqual(error.exception.completed, [])
    def test_affected_layers_drift_between_features_stops_write(self):
        self.features.append({'kind': 'circle', 'position': [2, 1], 'diameter_mm': 0.3})
        original = self.root.COM
        def command(text):
            status = original(text)
            if text.startswith('add_pad,'):
                self.root.affected = 'other'
            return status
        self.root.COM = command
        with self.assertRaises(WriteFailure) as error:
            self.execute()
        self.assertTrue(error.exception.may_have_written)
        self.assertEqual(len(error.exception.completed), 1)
        self.assertEqual(sum(cmd.startswith('add_pad,') for _, cmd in self.root.commands), 1)

    def test_manifest_matches_fake_executor_commands(self):
        import server
        self.features.append({'kind': 'surface', 'vertices': [[0, 0], [1, 0], [1, 1], [0, 1]]})
        manifest = server.preview_bound_feature_write(10, '123', 'edit', ['top', 'bot'], self.features)['manifest']
        result = self.execute()
        self.assertEqual(result['commands_completed'], [cmd for item in manifest['features'] for cmd in item['commands']])
        emitted = [cmd for channel, cmd in self.root.commands if channel == 'COM']
        positions = [emitted.index(cmd) for cmd in manifest['setup_commands']]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('not verified', manifest['limitations'][0])
        self.assertFalse(manifest['rollback'])

    def test_feature_targets_frozen_before_callback(self):
        def verifier(*args):
            self.features[0]['diameter_mm'] = 0.8
            self.features[0]['position'][0] = 12
            return True
        result = self.execute(verifier)
        self.assertIn('x=0,y=1,symbol=r300', result['commands_completed'][0])
        self.assertNotIn('symbol=r800', result['commands_completed'][0])

    def test_layer_targets_frozen_before_callback(self):
        targets = ['top', 'bot']
        def verifier(*args):
            targets[:] = ['other']
            return True
        result = execute(self.root, '123', 'edit', targets, self.features, verifier)
        self.assertEqual(result['layers'], ['top', 'bot'])
        commands = [cmd for _, cmd in self.root.commands]
        self.assertNotIn('affected_layer,name=other,mode=single,affected=yes', commands)

    def test_failure_reports_completed_feature_and_active_index(self):
        self.features.append({'kind': 'surface', 'vertices': [[0, 0], [1, 0], [1, 1], [0, 1]]})
        self.root.fail = 'add_surf_poly_seg,x=1,y=1'
        with self.assertRaises(WriteFailure) as error:
            self.execute()
        self.assertEqual(error.exception.completed_features, 1)
        self.assertEqual(error.exception.active_feature, 1)
        self.assertTrue(error.exception.surface_state_unknown)
        self.assertIn('completed_features=1', str(error.exception))
        self.assertIn('active_feature=1', str(error.exception))
        self.assertEqual(error.exception.cause, 'simulated failure')

    def test_affected_layer_drift_inside_surface_stops_builder(self):
        self.features = [{'kind': 'surface', 'vertices': [[0, 0], [1, 0], [1, 1], [0, 1]]}]
        original = self.root.COM
        def command(text):
            status = original(text)
            if text.startswith('add_surf_poly_strt,'):
                self.root.affected = 'top other'
            return status
        self.root.COM = command
        with self.assertRaises(WriteFailure) as error:
            self.execute()
        self.assertTrue(error.exception.may_have_written)
        self.assertTrue(error.exception.surface_state_unknown)
        self.assertEqual(error.exception.completed_features, 0)
        self.assertEqual(error.exception.active_feature, 0)
        self.assertFalse(any(cmd.startswith('add_surf_poly_seg,') for _, cmd in self.root.commands))
        self.assertFalse(any(cmd.startswith('add_surf_end,') for _, cmd in self.root.commands))

    def test_surface_interrupted_reports_unknown_builder_state(self):
        self.features = [{'kind': 'surface', 'vertices': [[0, 0], [1, 0], [1, 1], [0, 1]]}]
        self.root.fail = 'add_surf_poly_seg,x=1,y=1'
        with self.assertRaises(WriteFailure) as error:
            self.execute()
        self.assertTrue(error.exception.may_have_changed_context)
        self.assertTrue(error.exception.may_have_written)
        self.assertTrue(error.exception.surface_state_unknown)
        self.assertFalse(any(cmd.startswith('add_surf_end') for _, cmd in self.root.commands))

    def test_open_job_failure_reports_context_uncertain(self):
        self.root.fail = 'open_job,job=123'
        with self.assertRaises(WriteFailure) as error:
            self.execute()
        self.assertTrue(error.exception.may_have_changed_context)
        self.assertFalse(error.exception.may_have_written)
        self.assertFalse(error.exception.surface_state_unknown)

    def test_excessive_plan_rejected_before_open(self):
        from unittest.mock import patch
        self.features = [{'kind': 'circle'}] * 11
        with patch('feature_write_execute.plan_feature', return_value=['command'] * 1000):
            with self.assertRaisesRegex(ValueError, '10000 commands'):
                self.execute()
        self.assertEqual(self.root.commands, [])

    def test_plan_failure_does_not_open_job(self):
        self.features = [{'kind': 'circle', 'position': [0, 0], 'diameter_mm': -1}]
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.root.commands, [])


if __name__ == '__main__':
    unittest.main()
