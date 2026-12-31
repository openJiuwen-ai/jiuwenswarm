"""已绑定演示文稿转标准编辑后，核对交接范围和原生保存凭据。"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4


def accepted_handoff(policy: dict, segment: dict) -> dict | None:
    target = segment.get('standard_handoff')
    if policy.get('skill') != 'pptx-craft' or policy.get('repair_request'):
        return None
    if not policy['delivery_required'] or policy['extensions'] != ['.pptx']:
        return None
    if segment.get('accelerator') != 'generate' or segment.get('status') != 'failed':
        return None
    if not isinstance(target, dict) or target.get('kind') != 'live_edit' or target.get('binding_confirmed') is not True:
        return None
    document = target.get('document_id')
    revision = target.get('source_revision')
    if not isinstance(document, str) or not document.strip():
        return None
    if type(revision) is not int or revision < 0:
        return None
    # 宿主仅授权接管这两个余段，不能借交接跳过其它未完成工作。
    remaining = [s['id'] for s in policy['steps'] if s['id'] not in policy['completed']]
    if remaining != ['generate', 'export'] or target.get('replaced_stages') != remaining:
        return None
    return {'document_id': document, 'source_revision': revision, 'replaced_stages': remaining}


def _receipt_object(value: object) -> dict | None:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def save_receipt(payload: object) -> dict | None:
    envelope = _receipt_object(payload)
    if envelope is None or envelope.get('success') is False:
        return None
    if 'data' in envelope and 'result' not in envelope and envelope.get('status') in (None, 'success'):
        envelope = _receipt_object(envelope['data'])
        if envelope is None or envelope.get('success') is False:
            return None
    data = _receipt_object(envelope.get('result', envelope))
    if data is None or data.get('success') is False or data.get('dirty') is True:
        return None
    if data.get('status') != 'saved' or data.get('saveStatus') != 'saved':
        return None
    if data.get('deliveryOwnership') != 'verified' or data.get('deliveryStatus') != 'delivered':
        return None
    if data.get('deliverySyncRequired') is not False or type(data.get('revision')) is not int:
        return None
    path, digest = data.get('deliveryPath'), data.get('deliveryHash')
    if not isinstance(path, str) or not Path(path).is_absolute() or Path(path).suffix.lower() != '.pptx':
        return None
    if not isinstance(digest, str) or len(digest) != 64:
        return None
    return data


def attach_save(handoff: dict, data: dict) -> bool:
    if data.get('documentId') != handoff['document_id'] or data['revision'] <= handoff['source_revision']:
        return False
    previous = handoff.get('save', {})
    # 原生工作副本与对外交付副本可能不同。重复保存同一版本不使已确认的发送失效。
    save = {'revision': data['revision'], 'path': data['deliveryPath'], 'sha256': data['deliveryHash'].lower()}
    if (previous.get('revision', -1) > save['revision']
            or all(previous.get(key) == value for key, value in save.items())):
        return False
    handoff['save'] = {**save, 'id': uuid4().hex}
    return True


def matching_save(policy: dict, record: dict) -> str | None:
    save = policy.get('standard_handoff', {}).get('save')
    if (save and Path(save['path']) == Path(record['path'])
            and save['sha256'] == record['sha256']):
        return save['id']
    return None
