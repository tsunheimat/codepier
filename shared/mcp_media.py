"""Bounded MCP image handling and sanitized diagnostic details."""
from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import json
import math
import re
import struct
import time

from shared.util import DevError, valid_json_value

MAX_IMAGE_BYTES = 3 * 1024 * 1024
MAX_CONTENT_BYTES = 5 * 1024 * 1024
MAX_TEXT_CHARS = 100000
MEDIA_TTL_SECONDS = 900

MEDIA_EXPIRY = "COALESCE(json_extract(result,'$.data.media_expires_at'),json_extract(result,'$.data.computer_expires_at'))"
MEDIA_PENDING = f"result IS NOT NULL AND COALESCE(json_extract(result,'$.data.media_expired'),0)=0 AND {MEDIA_EXPIRY} IS NOT NULL"
OUTCOMES = {'started', 'completed', 'failed', 'cancelled', 'accept', 'decline', 'cancel'}


def safe_detail(detail: dict) -> dict:
    result = {}
    for key in ('duration_ms', 'provider_exit_code', 'native_error_code'):
        value = detail.get(key)
        if type(value) is int and -(2**31) <= value < 2**31 and (not key.endswith('_ms') or value >= 0):
            result[key] = value
    value = detail.get('outcome')
    if isinstance(value, str) and value in OUTCOMES:
        result['outcome'] = value
    value = detail.get('error_code')
    if isinstance(value, str) and re.fullmatch(r'(?:QUEUE_EXPIRED|CANCELLED|[A-Z][A-Z0-9_]{1,79})', value) and len(value) <= 80:
        result['error_code'] = value
    return result


def dimensions(raw: bytes, mime: str) -> tuple[int, int]:
    if mime == 'image/png' and raw.startswith(b'\x89PNG\r\n\x1a\n') and len(raw) >= 24:
        return struct.unpack('>II', raw[16:24])
    if mime == 'image/jpeg' and raw.startswith(b'\xff\xd8'):
        i = 2
        while i + 4 <= len(raw):
            if raw[i] != 255:
                break
            marker = raw[i + 1]
            if marker == 255:
                i += 1
                continue
            if marker in {0xD8, 0xD9, 0x01} or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            length = int.from_bytes(raw[i + 2:i + 4], 'big')
            if length < 2 or i + 2 + length > len(raw):
                break
            if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF} and length >= 7:
                return (int.from_bytes(raw[i + 7:i + 9], 'big'), int.from_bytes(raw[i + 5:i + 7], 'big'))
            i += 2 + length
    raise DevError('IMAGE_INVALID', '圖片必須是有效的 PNG 或 JPEG 格式')


def normalize_content(result: dict) -> dict:
    if not isinstance(result, dict) or not valid_json_value(result):
        raise DevError('MEDIA_PROTOCOL', '媒體內容格式無效')
    source = result.get('content', [])
    if not isinstance(source, list) or len(source) > 32:
        raise DevError('MEDIA_PROTOCOL', '媒體內容區塊數量無效')
    blocks, images, text, total, truncated = [], [], [], 0, False
    for block in source:
        if not isinstance(block, dict):
            raise DevError('MEDIA_PROTOCOL', '媒體內容區塊無效')
        if block.get('type') == 'image':
            mime, encoded = block.get('mimeType'), block.get('data')
            if mime not in {'image/png', 'image/jpeg'} or not isinstance(encoded, str) or len(encoded) > (MAX_IMAGE_BYTES + 2) // 3 * 4:
                raise DevError('IMAGE_LIMIT', '圖片類型或大小超出限制')
            try:
                raw = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise DevError('IMAGE_INVALID', '圖片 Base64 編碼無效') from exc
            if len(raw) > MAX_IMAGE_BYTES or len(images) >= 4:
                raise DevError('IMAGE_LIMIT', '圖片超過單張 3 MiB 或每次 4 張限制')
            width, height = dimensions(raw, mime)
            if not 0 < width <= 32768 or not 0 < height <= 32768 or width * height > 64000000:
                raise DevError('IMAGE_LIMIT', '圖片解析度超出限制')
            images.append({'mimeType': mime, 'width': width, 'height': height, 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()})
            blocks.append({'type': 'image', 'mimeType': mime, 'data': encoded})
            total += len(encoded)
        elif block.get('type') == 'text' and isinstance(block.get('text'), str):
            remaining = max(0, MAX_TEXT_CHARS - sum(map(len, text)))
            value = block['text'][:remaining]
            truncated |= len(value) != len(block['text'])
            text.append(value)
            total += len(value.encode('utf-8'))
        else:
            raise DevError('MEDIA_UNSUPPORTED', '不支援的媒體內容區塊')
        if total > MAX_CONTENT_BYTES:
            raise DevError('IMAGE_LIMIT', '媒體回傳內容超過 5 MiB')
    joined = '\n'.join(text)
    return {
        'text': joined,
        'images': images,
        '_media_content': blocks,
        'content_truncated': truncated,
        'media_expires_at': time.time() + MEDIA_TTL_SECONDS,
    }


def scrub_expired(value: dict, now: float | None = None) -> dict:
    """Keep receipts, remove expired inline image/media payloads."""
    now = time.time() if now is None else now
    data = value.get('data') if isinstance(value.get('data'), dict) else value
    candidates = [
        v for v in (data.get('media_expires_at'), data.get('computer_expires_at'))
        if isinstance(v, (int, float)) and math.isfinite(v)
    ]
    if candidates and min(candidates) <= now:
        data.pop('_media_content', None)
        data.pop('_computer_content', None)
        data.pop('text', None)
        data['media_expired'] = True
    return value


def mcp_result(name: str, value: dict) -> dict:
    """Return metadata as JSON text and explicit read images as native MCP image blocks."""
    public = copy.deepcopy(value)
    is_read = name == 'read'
    target = public
    if name in {'operations_get', 'operations_wait'} and public.get('tool') == 'read':
        is_read = True
        nested = public.get('result')
        target = nested.get('data', {}) if isinstance(nested, dict) else {}
    patch = name == 'apply_patch' or name in {'operations_get', 'operations_wait'} and public.get('tool') == 'apply_patch'
    nested = public.get('result')
    patch_data = public if name == 'apply_patch' else nested.get('data', {}) if isinstance(nested, dict) else {}
    if not isinstance(patch_data, dict):
        patch_data = {}
    images = []
    if is_read and isinstance(target, dict):
        scrub_expired(target)
        supplied = target.pop('_media_content', None) or target.pop('_computer_content', None) or []
        if supplied:
            checked = normalize_content({'content': supplied})
            images = checked['_media_content']
        target.pop('state_fingerprint', None)
    error = is_read and bool(public.get('error')) and not public.get('pending')
    if is_read and public.get('state') in {'failed', 'cancelled', 'needs_review', 'interrupted'}:
        error = True
    if patch and (patch_data.get('success') is False or public.get('state') in {'failed', 'needs_review', 'interrupted', 'cancelled'}):
        error = True
    return {'content': [{'type': 'text', 'text': json.dumps(public, ensure_ascii=False)}, *images],
            'structuredContent': public, 'isError': error}


def purge_database(db, table: str, now: float | None = None) -> int:
    """Incremental media cleanup inside the owner's DB lock/transaction."""
    if table not in {'calls', 'operations'}:
        raise ValueError('Unknown result table')
    now = time.time() if now is None else now
    db.execute(f"CREATE INDEX IF NOT EXISTS {table}_media_expiry ON {table}({MEDIA_EXPIRY}) WHERE {MEDIA_PENDING}")
    rows = db.execute(f"SELECT id FROM {table} WHERE {MEDIA_PENDING} AND {MEDIA_EXPIRY}<=? LIMIT 64", (now,)).fetchall()
    for row in rows:
        stored = db.execute(f'SELECT result FROM {table} WHERE id=?', (row['id'],)).fetchone()
        if not stored:
            continue
        result = scrub_expired(json.loads(stored['result']), now)
        db.execute(f'UPDATE {table} SET result=? WHERE id=?', (json.dumps(result, ensure_ascii=False), row['id']))
    return len(rows)
