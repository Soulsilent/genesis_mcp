"""Conservative mixed evidence gate for a reviewed Genesis operation.

Gateway/process context, Socket editor state, and OCR are independent observations;
none proves identity alone. A human must confirm the exact canonical plan digest.
This module never sends COM/AUX and never executes a write.
"""
from __future__ import annotations
import re

_NAME = re.compile(r'^[A-Za-z0-9_.+-]{1,128}$')


def evaluate_identity_evidence(*, expected_job, expected_step, expected_layers, gateway, socket, ocr_text, plan_sha256, manual_confirmation, allow_ocr_fallback=False):
    if not isinstance(expected_job, str) or not _NAME.fullmatch(expected_job):
        raise ValueError('invalid expected_job')
    if not isinstance(expected_step, str) or not _NAME.fullmatch(expected_step):
        raise ValueError('invalid expected_step')
    if not isinstance(expected_layers, (list, tuple)) or not expected_layers or len(set(expected_layers)) != len(expected_layers):
        raise ValueError('expected_layers must be unique')
    if any(not isinstance(layer, str) or not _NAME.fullmatch(layer) for layer in expected_layers):
        raise ValueError('invalid expected layer')
    if not isinstance(plan_sha256, str) or not re.fullmatch(r'[0-9a-f]{64}', plan_sha256):
        raise ValueError('plan_sha256 must be lowercase SHA-256')
    if not isinstance(gateway, dict) or gateway.get('job') != expected_job or gateway.get('step') != expected_step:
        return _result(False, 'gateway process context mismatch')
    if not isinstance(socket, dict) or socket.get('job') != expected_job or socket.get('step') != expected_step:
        return _result(False, 'socket context mismatch')
    if socket.get('work_layer') != expected_layers[0] or tuple(socket.get('affected_layers', ())) != tuple(expected_layers) or socket.get('units', '').lower() != 'mm':
        return _result(False, 'socket editor state mismatch')
    if manual_confirmation is not True:
        return _result(False, 'separate human confirmation of exact digest is required')
    ocr_ok = isinstance(ocr_text, str) and expected_job in ocr_text and expected_step in ocr_text
    if not ocr_ok and not (allow_ocr_fallback is True and isinstance(ocr_text, str) and not ocr_text.strip()):
        return _result(False, 'OCR did not contain expected Job and Step')
    warning = 'Evidence is advisory and not cryptographic editor identity; do not treat this as server-verifiable human provenance.'
    if not ocr_ok:
        warning += ' OCR unavailable; explicit local operator fallback was used.'
    return {'approved_for_assistant_flow': True, 'plan_sha256': plan_sha256,
            'ocr_verified': ocr_ok, 'operator_fallback': not ocr_ok, 'warning': warning}


def _result(ok, reason):
    return {'approved_for_assistant_flow': False, 'reason': reason,
            'warning': 'Gateway, Socket and OCR observations can race or be spoofed; human confirmation remains mandatory.'}
