"""Internal feature-write execution scaffold; not an MCP tool.

Caller must acquire the Genesis process lock, obtain human authorization, and
independently verify the PID, job, step and group. This module never saves or
closes jobs and cannot restore the user's editor state.
"""
from __future__ import annotations

import re
from feature_write_plan import plan_feature


class WriteFailure(RuntimeError):
    def __init__(self, phase, command, completed, cause, may_have_written, may_have_changed_context=False, surface_state_unknown=False, completed_features=0, active_feature=None):
        self.phase = phase
        self.command = command
        self.completed = list(completed)
        self.may_have_written = may_have_written
        self.may_have_changed_context = may_have_changed_context
        self.surface_state_unknown = surface_state_unknown
        self.completed_features = completed_features
        self.active_feature = active_feature
        self.cause = str(cause)
        super().__init__(f'{phase}: {command}: {cause}; completed_commands={len(completed)}; '
                         f'completed_features={completed_features}; active_feature={active_feature}; '
                         f'partial_write_possible={may_have_written}; context_change_possible={may_have_changed_context}; '
                         f'surface_state_unknown={surface_state_unknown}; no rollback performed')


def compare_reviewed_manifest(reviewed_bytes, candidate_bytes):
    """Compare immutable manifest bytes; this is not proof of human authorization."""
    if not isinstance(reviewed_bytes, bytes) or not isinstance(candidate_bytes, bytes):
        raise ValueError('manifest snapshots must be immutable bytes')
    if not reviewed_bytes or not candidate_bytes or len(reviewed_bytes) > 4_000_000 or len(candidate_bytes) > 4_000_000:
        raise ValueError('manifest snapshot is empty or too large')
    if reviewed_bytes != candidate_bytes:
        raise ValueError('reviewed manifest does not match rebuilt candidate')
    return True


def verify_reviewed_operation(reviewed_bytes, pid, job, step, layers, features, *, build_manifest, canonicalize):
    """Rebuild and compare a reviewed artifact offline; does not authorize execution."""
    if not isinstance(reviewed_bytes, bytes) or not reviewed_bytes or len(reviewed_bytes) > 4_000_000:
        raise ValueError('reviewed manifest must be non-empty immutable bytes of at most 4000000 bytes')
    if not callable(build_manifest) or not callable(canonicalize):
        raise ValueError('manifest builder and canonicalizer are required')
    candidate = build_manifest(pid, job, step, layers, features)
    canonical = canonicalize(candidate)
    compare_reviewed_manifest(reviewed_bytes, canonical)
    return canonical


def _validate_frozen_manifest(manifest):
    import re
    if not isinstance(manifest, dict):
        raise ValueError('manifest must be an object')
    expected_keys = {'schema', 'pid', 'job_name', 'step_name', 'layer_names', 'work_layer', 'unit', 'features', 'setup_commands', 'runtime_checks', 'effects', 'save_job', 'close_job', 'rollback', 'limitations'}
    if set(manifest) != expected_keys or manifest.get('schema') != 'genesis-feature-write-manifest-v2':
        raise ValueError('manifest has unexpected schema or keys')
    pid = manifest.get('pid')
    if isinstance(pid, bool) or not isinstance(pid, int) or not 1 <= pid <= 0xFFFFFFFF:
        raise ValueError('invalid manifest pid')
    for key in ('job_name', 'step_name'):
        value = manifest.get(key)
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', value):
            raise ValueError(f'invalid manifest {key}')
    layers = manifest.get('layer_names')
    if not isinstance(layers, list) or not 1 <= len(layers) <= 32 or len(set(layers)) != len(layers):
        raise ValueError('invalid manifest layer_names')
    if any(not isinstance(layer, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', layer) for layer in layers):
        raise ValueError('invalid manifest layer_names')
    if manifest.get('unit') != 'mm' or manifest.get('work_layer') != layers[0]:
        raise ValueError('invalid manifest unit or work layer')
    for key in ('runtime_checks', 'effects', 'limitations'):
        if not isinstance(manifest.get(key), list) or any(not isinstance(value, str) for value in manifest[key]):
            raise ValueError(f'invalid manifest {key}')
    if manifest.get('save_job') is not False or manifest.get('close_job') is not False or manifest.get('rollback') is not False:
        raise ValueError('manifest must not save, close, or claim rollback')
    features = manifest.get('features')
    setup = manifest.get('setup_commands')
    if not isinstance(features, list) or not 1 <= len(features) <= 100 or not isinstance(setup, list):
        raise ValueError('invalid manifest feature or setup list')
    if len(setup) > 200 or any(not isinstance(command, str) or len(command) > 4096 or any(char in command for char in '\r\n\x00') for command in setup):
        raise ValueError('invalid manifest setup command')
    setup_prefixes = ('open_job,', 'open_entity,', 'display_layer,', 'work_layer,', 'affected_layer,', 'units,')
    if any(not command.startswith(setup_prefixes) for command in setup):
        raise ValueError('invalid manifest setup command')
    total = 0
    for item in features:
        if not isinstance(item, dict) or not isinstance(item.get('kind'), str) or item['kind'] not in {'circle', 'pad', 'line', 'surface', 'text', 'arc'}:
            raise ValueError('invalid manifest feature')
        commands = item.get('commands')
        if not isinstance(commands, list) or any(not isinstance(command, str) or len(command) > 4096 or any(char in command for char in '\r\n\x00') for command in commands):
            raise ValueError('invalid manifest feature commands')
        expected_prefixes = {'circle': ('add_pad,',), 'pad': ('add_pad,',), 'line': ('add_line,',),
                             'text': ('add_text,',), 'arc': ('add_arc,',),
                             'surface': ('add_surf_strt,', 'add_surf_poly_strt,', 'add_surf_poly_seg,', 'add_surf_poly_end', 'add_surf_end,')}
        if not commands or any(not command.startswith(expected_prefixes[item['kind']]) for command in commands):
            raise ValueError('manifest feature command does not match its kind')
        if item['kind'] == 'arc' and any(not re.fullmatch(r'add_arc,attributes=no,xs=[^,\r\n]+,ys=[^,\r\n]+,xe=[^,\r\n]+,ye=[^,\r\n]+,xc=[^,\r\n]+,yc=[^,\r\n]+,symbol=[A-Za-z0-9_.+-]+,polarity=(?:positive|negative),direction=(?:cw|ccw)', command) for command in commands):
            raise ValueError('invalid manifest arc command')
        if item['kind'] == 'surface' and (not commands[0].startswith('add_surf_strt,') or not commands[-1].startswith('add_surf_end') or any(command.startswith('add_surf_strt,') for command in commands[1:]) or any(command.startswith('add_surf_end') for command in commands[:-1])):
            raise ValueError('manifest surface command sequence is malformed')
        total += len(commands)
    if total > 10000:
        raise ValueError('manifest exceeds command limit')
    return manifest


def freeze_reviewed_operation(reviewed_bytes, pid, job, step, layers, features, *, build_manifest, canonicalize):
    """Produce immutable feature commands after comparison; no authorization is implied."""
    import json
    canonical = verify_reviewed_operation(reviewed_bytes, pid, job, step, layers, features,
                                          build_manifest=build_manifest, canonicalize=canonicalize)
    manifest = _validate_frozen_manifest(json.loads(canonical))
    frozen = (manifest['job_name'], manifest['step_name'], tuple(manifest['layer_names']),
              tuple((item['kind'], tuple(item['commands'])) for item in manifest['features']),
              tuple(manifest['setup_commands']))
    if frozen[0] != job or frozen[1] != step or frozen[2] != tuple(layers):
        raise ValueError('reviewed manifest target mismatch')
    return frozen


def execute_reviewed(root, pid, job, step, layers, features, reviewed_bytes, verify_group, *, build_manifest, canonicalize):
    """Execute a rebuilt reviewed plan in the local Genesis IDE session."""
    frozen_job, frozen_step, frozen_layers, plans, setup = freeze_reviewed_operation(
        reviewed_bytes, pid, job, step, layers, features,
        build_manifest=build_manifest, canonicalize=canonicalize)
    return _execute_frozen(root, frozen_job, frozen_step, frozen_layers, plans, verify_group, reviewed_setup=setup)


def execute_reviewed_with_gate(root, pid, job, step, layers, features, reviewed_bytes, verify_group, verify_evidence, *, build_manifest, canonicalize):
    """Execute after caller's local OCR/Gateway/Socket/manual confirmation gate."""
    if not callable(verify_evidence):
        raise ValueError('local confirmation gate is required')
    if verify_evidence(pid, job, step, tuple(layers), reviewed_bytes) is not True:
        raise PermissionError('local confirmation gate rejected operation')
    return execute_reviewed(root, pid, job, step, layers, features, reviewed_bytes, verify_group,
                            build_manifest=build_manifest, canonicalize=canonicalize)


def execute(root, job, step, layers, features, verify_group):
    """Legacy unreviewed entry remains disabled; use execute_reviewed."""
    raise RuntimeError('feature execution disabled: use reviewed manifest workflow')


def _plan_for_tests(root, job, step, layers, features, verify_group):
    """Unexposed simulation helper; use mock roots only, never live Genesis."""
    for name, value in [('job', job), ('step', step)]:
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', value):
            raise ValueError(f'invalid {name}')
    if not isinstance(layers, list) or not layers or len(layers) > 32:
        raise ValueError('layers must contain 1 to 32 explicit layer names')
    if any(not isinstance(layer, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', layer) for layer in layers) or len(set(layers)) != len(layers):
        raise ValueError('layer names must be valid and unique')
    layers = tuple(layers)
    if not isinstance(features, list) or not 1 <= len(features) <= 100:
        raise ValueError('features must contain 1 to 100 items')
    plans = []
    total_commands = 0
    for feature in features:
        commands = plan_feature(feature)
        total_commands += len(commands)
        if total_commands > 10000:
            raise ValueError('feature plan exceeds 10000 commands; split into separately confirmed operations')
        plans.append((feature['kind'], tuple(commands)))
    plans = tuple(plans)
    return _execute_frozen(root, job, step, layers, plans, verify_group)


def _execute_frozen(root, job, step, layers, plans, verify_group, reviewed_setup=None):
    """Execute an already validated frozen plan; caller owns authorization and locking."""
    for name, value in [('job', job), ('step', step)]:
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', value):
            raise ValueError(f'invalid {name}')
    if (not isinstance(layers, tuple) or not 1 <= len(layers) <= 32
            or any(not isinstance(layer, str) or not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', layer) for layer in layers)
            or len(set(layers)) != len(layers)):
        raise ValueError('frozen layer names must be valid and unique')
    if not isinstance(plans, tuple) or not 1 <= len(plans) <= 100:
        raise ValueError('frozen plans must contain 1 to 100 features')
    prefixes = {'circle': ('add_pad,',), 'pad': ('add_pad,',), 'line': ('add_line,',), 'text': ('add_text,',),
                'arc': ('add_arc,',), 'surface': ('add_surf_strt,', 'add_surf_poly_strt,', 'add_surf_poly_seg,', 'add_surf_poly_end', 'add_surf_end,')}
    command_total = 0
    for kind, commands in plans:
        if kind not in prefixes or not isinstance(commands, tuple) or not commands:
            raise ValueError('invalid frozen feature plan')
        if any(not isinstance(text, str) or len(text) > 4096 or any(char in text for char in '\r\n\x00') for text in commands):
            raise ValueError('invalid frozen feature command')
        if any(not text.startswith(prefixes[kind]) for text in commands):
            raise ValueError('frozen feature command does not match kind')
        for text in commands:
            if kind in ('circle', 'pad'):
                valid_command = bool(re.fullmatch(r'add_pad,attributes=no,x=[^,\r\n]+,y=[^,\r\n]+,symbol=[A-Za-z0-9_.+-]+,polarity=(?:positive|negative),angle=0,mirror=no,nx=1,ny=1,dx=0,dy=0,xscale=1,yscale=1', text))
            elif kind == 'line':
                valid_command = bool(re.fullmatch(r'add_line,attributes=no,xs=[^,\r\n]+,ys=[^,\r\n]+,xe=[^,\r\n]+,ye=[^,\r\n]+,symbol=[A-Za-z0-9_.+-]+,polarity=(?:positive|negative)', text))
            elif kind == 'text':
                valid_command = bool(re.fullmatch(r'add_text,attributes=no,type=string,x=[^,\r\n]+,y=[^,\r\n]+,text=[A-Za-z0-9_.+-]+,x_size=[^,\r\n]+,y_size=[^,\r\n]+,w_factor=[^,\r\n]+,polarity=(?:positive|negative),angle=0,mirror=no,fontname=[A-Za-z0-9_.+-]+,ver=1', text))
            elif kind == 'arc':
                valid_command = bool(re.fullmatch(r'add_arc,attributes=no,xs=[^,\r\n]+,ys=[^,\r\n]+,xe=[^,\r\n]+,ye=[^,\r\n]+,xc=[^,\r\n]+,yc=[^,\r\n]+,symbol=[A-Za-z0-9_.+-]+,polarity=(?:positive|negative),direction=(?:cw|ccw)', text))
            else:
                valid_command = (text == 'add_surf_strt,surf_type=feature' or
                                 bool(re.fullmatch(r'add_surf_poly_(?:strt|seg),x=[^,\r\n]+,y=[^,\r\n]+', text)) or
                                 text == 'add_surf_poly_end' or
                                 bool(re.fullmatch(r'add_surf_end,attributes=no,polarity=(?:positive|negative)', text)))
            if not valid_command:
                raise ValueError('frozen feature command has invalid syntax')
        if kind == 'surface' and (not commands[0].startswith('add_surf_strt,') or not commands[-1].startswith('add_surf_end,') or not any(text.startswith('add_surf_poly_strt,') for text in commands) or not any(text.startswith('add_surf_poly_end') for text in commands) or any(text.startswith('add_surf_strt,') for text in commands[1:]) or any(text.startswith('add_surf_end,') for text in commands[:-1])):
            raise ValueError('invalid frozen surface sequence')
        command_total += len(commands)
    if command_total > 10000:
        raise ValueError('frozen plan exceeds command limit')
    expected_setup = (f'open_job,job={job}', f'open_entity,job={job},type=step,name={step},iconic=no',
                      *(f'display_layer,name={layer},display=yes,number={index}' for index, layer in enumerate(layers, 1)),
                      f'work_layer,name={layers[0]}', 'affected_layer,mode=all,affected=no',
                      *(f'affected_layer,name={layer},mode=single,affected=yes' for layer in layers), 'units,type=mm')
    if reviewed_setup is not None and reviewed_setup != expected_setup:
        raise ValueError('reviewed setup commands differ from executor setup')
    if not callable(verify_group):
        raise ValueError('independent group identity verification is required')
    done = []
    phase = 'open_job'
    command = ''
    wrote = False
    changed_context = False
    surface_active = False
    completed_features = 0
    active_feature = None

    def call(channel, text, *, write_command=False):
        status = getattr(root, channel)(text)
        if isinstance(status, bool) or not isinstance(status, int) or status != 0:
            raise RuntimeError(f'{channel} status {status!r}')
        answer = root.COMANS
        if not isinstance(answer, str):
            raise RuntimeError(f'{channel} response is not text')
        return answer.strip()

    def scoped(text, is_write=False):
        nonlocal command, wrote, surface_active
        command = 'AUX set_group,group=' + group
        call('AUX', 'set_group,group=' + group)
        command = 'COM ' + text
        if is_write:
            wrote = True
            if text.startswith('add_surf_strt,'):
                surface_active = True
        return call('COM', text, write_command=is_write)

    try:
        command = f'COM open_job,job={job}'
        changed_context = True
        call('COM', f'open_job,job={job}')
        phase = 'open_step'
        command = f'COM open_entity,job={job},type=step,name={step},iconic=no'
        group = call('COM', f'open_entity,job={job},type=step,name={step},iconic=no')
        if not re.fullmatch(r'[A-Za-z0-9_.+-]{1,128}', group):
            raise RuntimeError('invalid or missing editor group')
        phase = 'verify_group'
        command = 'verify_group'
        live_state = verify_group(root, group, job, step)
        if live_state is not True:
            raise RuntimeError('editor group identity not verified')
        phase = 'prepare_layers'
        for index, layer in enumerate(layers, 1):
            scoped(f'display_layer,name={layer},display=yes,number={index}')
        scoped(f'work_layer,name={layers[0]}')
        scoped('affected_layer,mode=all,affected=no')
        for layer in layers:
            scoped(f'affected_layer,name={layer},mode=single,affected=yes')
        scoped('units,type=mm')
        phase = 'verify_context'
        def check_context():
            nonlocal command
            if scoped('get_work_layer') != layers[0]:
                raise RuntimeError('work layer mismatch')
            affected = scoped('get_affect_layer').split()
            if len(affected) != len(layers) or set(affected) != set(layers):
                raise RuntimeError('affected layer set mismatch')
            if scoped('get_units').lower() != 'mm':
                raise RuntimeError('unit mismatch')
            command = 'verify_group'
            current_state = verify_group(root, group, job, step)
            if current_state is not True and current_state != live_state:
                raise RuntimeError('editor group or affected-layer context changed')
        check_context()
        phase = 'write'
        for index, (kind, commands) in enumerate(plans):
            active_feature = index
            for text in commands:
                check_context()
                # Dispatch failure can leave a surface builder open.
                scoped(text, is_write=True)
                done.append(text)
                if kind == 'surface' and text.startswith('add_surf_end,'):
                    surface_active = False
            completed_features += 1
            active_feature = None
        expected_records = []
        for _kind, _commands in plans:
            expected_records.extend(_commands)
        return {'status': 'sent', 'commands_completed': done, 'group': group,
                'expected_commands_not_info_records': expected_records,
                'features_completed': completed_features,
                'job': job, 'step': step, 'layers': list(layers), 'unit': 'mm',
                'may_have_changed_context': changed_context,
                'warning': 'Commands acknowledged; geometric read-back not performed; no save or rollback.'}
    except Exception as exc:
        raise WriteFailure(phase, command, done, str(exc), wrote, changed_context, surface_active,
                           completed_features, active_feature) from exc
