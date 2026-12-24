"""Backend <-> WebUI v3 TypeScript contract and i18n parity tests."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal, get_args, get_origin

from hub.access_profiles import ProfileCreate, ProfileUpdate
from hub.client_connections import ConnectionCreate
from hub.permissions import AccessPolicy
from shared.workspace_contracts import (
    ConnectorRule,
    DeviceRule,
    FilesSettings,
    ProjectRule,
    ShellSettings,
    SourceInput,
    SourceRule,
    VPSBindingInput,
)

ROOT = Path(__file__).resolve().parents[1]
API_TS = ROOT / 'web/src/domains/api.ts'
POLICY_EDITOR_TSX = ROOT / 'web/src/ui/PolicyEditor.tsx'
EN_TS = ROOT / 'web/src/i18n/en.ts'
ZH_HANT_TS = ROOT / 'web/src/i18n/zh-Hant.ts'

_STRING_LITERAL_RE = re.compile(r"'([^'\\]*(?:\\.[^'\\]*)*)'|\"([^\"\\]*(?:\\.[^\"\\]*)*)\"")


def _iter_literal_values(annotation: Any) -> list[str]:
    origin = get_origin(annotation)
    if origin is Literal:
        return [arg for arg in get_args(annotation) if isinstance(arg, str)]
    values: list[str] = []
    for arg in get_args(annotation):
        values.extend(_iter_literal_values(arg))
    return values


def _pydantic_literals(model_cls: type, field_name: str) -> tuple[str, ...]:
    field = model_cls.model_fields[field_name]
    values = tuple(_iter_literal_values(field.annotation))
    assert values, f'No Literal string values found on {model_cls.__name__}.{field_name}'
    return values


def _extract_strings(snippet: str) -> tuple[str, ...]:
    return tuple(single or double for single, double in _STRING_LITERAL_RE.findall(snippet))


def _strip_ts_comments(text: str) -> str:
    """Strip // and /* */ comments while preserving quoted string literals."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"', '`'):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = text[i]
                out.append(c)
                if c == '\\' and i + 1 < n:
                    i += 1
                    out.append(text[i])
                elif c == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == '/' and i + 1 < n and text[i + 1] == '/':
            i += 2
            while i < n and text[i] != '\n':
                i += 1
            continue
        if ch == '/' and i + 1 < n and text[i + 1] == '*':
            i += 2
            while i + 1 < n and not (text[i] == '*' and text[i + 1] == '/'):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return ''.join(out)


def _extract_balanced_block(text: str, open_idx: int, open_ch: str = '{', close_ch: str = '}') -> str:
    assert text[open_idx] == open_ch
    depth = 0
    i = open_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"', '`'):
            quote = ch
            i += 1
            while i < n:
                if text[i] == '\\':
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[open_idx + 1 : i]
        i += 1
    raise AssertionError(f'Unclosed {open_ch}...{close_ch} block starting at index {open_idx}')


def _ts_interface_body(text: str, interface_name: str) -> str:
    clean = _strip_ts_comments(text)
    match = re.search(rf'\bexport\s+interface\s+{re.escape(interface_name)}\s*\{{', clean)
    assert match is not None, f'Interface {interface_name} not found'
    return _extract_balanced_block(clean, match.end() - 1)


def _ts_field_type(body: str, field_name: str) -> str:
    match = re.search(rf'(?:^|[;\n])\s*{re.escape(field_name)}\??\s*:', body)
    assert match is not None, f'Field {field_name} not found in interface body'
    pos = match.end()
    depth = 0
    i = pos
    n = len(body)
    while i < n:
        ch = body[i]
        if ch in ('{', '[', '(', '<'):
            depth += 1
        elif ch in ('}', ']', ')', '>'):
            depth -= 1
        elif ch == ';' and depth == 0:
            return body[pos:i].strip()
        i += 1
    return body[pos:].strip()


def _ts_type_alias(text: str, type_name: str) -> str:
    clean = _strip_ts_comments(text)
    match = re.search(rf'\bexport\s+type\s+{re.escape(type_name)}\s*=\s*([^;]+);', clean)
    assert match is not None, f'Type alias {type_name} not found'
    return match.group(1).strip()


def _ts_const_array(text: str, const_name: str) -> tuple[str, ...]:
    clean = _strip_ts_comments(text)
    match = re.search(rf'\bconst\s+{re.escape(const_name)}\b[^=]*=\s*\[', clean)
    assert match is not None, f'Const array {const_name} not found'
    block = _extract_balanced_block(clean, match.end() - 1, '[', ']')
    return _extract_strings(block)


def _ts_const_object(text: str, const_name: str) -> dict[str, str]:
    clean = _strip_ts_comments(text)
    match = re.search(rf'\bconst\s+{re.escape(const_name)}\b[^=]*=\s*\{{', clean)
    assert match is not None, f'Const object {const_name} not found'
    block = _extract_balanced_block(clean, match.end() - 1, '{', '}')
    entries: dict[str, str] = {}
    pattern = re.compile(
        r"""(?:^|[,\n])\s*(?:(?P<ident>[A-Za-z_$][A-Za-z0-9_$]*)|'(?P<sq>[^']+)'|"(?P<dq>[^"]+)")\s*:\s*(?:'(?P<vs>(?:[^'\\]|\\.)*)'|"(?P<vd>(?:[^"\\]|\\.)*)")""",
        re.DOTALL,
    )
    for m in pattern.finditer(block):
        key = m.group('ident') or m.group('sq') or m.group('dq')
        val = m.group('vs') if m.group('vs') is not None else m.group('vd')
        assert key is not None and val is not None
        assert key not in entries, f'Duplicate key {key!r} in {const_name}'
        entries[key] = val
    assert entries, f'No entries parsed for {const_name}'
    return entries


def test_access_policy_manage_capabilities_parity():
    backend_manage = _pydantic_literals(AccessPolicy, 'manage')

    api_text = API_TS.read_text(encoding='utf-8')
    ts_manage_union = _extract_strings(_ts_type_alias(api_text, 'ManageCapability'))
    assert ts_manage_union == backend_manage

    access_policy_body = _ts_interface_body(api_text, 'AccessPolicy')
    assert _ts_field_type(access_policy_body, 'manage') == 'ManageCapability[]'

    workspace_detail_body = _ts_interface_body(api_text, 'WorkspaceDetail')
    assert _ts_field_type(workspace_detail_body, 'manage') == 'ManageCapability[]'

    editor_text = POLICY_EDITOR_TSX.read_text(encoding='utf-8')
    editor_manage = _ts_const_array(editor_text, 'MANAGE_CAPABILITIES')
    assert editor_manage == backend_manage

    # Runtime verification: every capability rendered by PolicyEditor must validate cleanly.
    validated = AccessPolicy.model_validate({'manage': list(editor_manage)})
    assert tuple(validated.manage) == backend_manage


def test_policy_and_resource_literal_enums_parity():
    api_text = API_TS.read_text(encoding='utf-8')
    editor_text = POLICY_EDITOR_TSX.read_text(encoding='utf-8')

    # ProjectRule.actions
    backend_project_actions = _pydantic_literals(ProjectRule, 'actions')
    ts_project_actions = _extract_strings(_ts_field_type(_ts_interface_body(api_text, 'ProjectRule'), 'actions'))
    assert ts_project_actions == backend_project_actions
    editor_action_match = re.search(r'\(\[([^\]]+)\]\s+as\s+const\)\.map\(\(act\)', editor_text)
    assert editor_action_match is not None, 'Project action checkboxes not found in PolicyEditor.tsx'
    assert _extract_strings(editor_action_match.group(1)) == backend_project_actions

    # SourceRule.actions
    assert (
        _extract_strings(_ts_field_type(_ts_interface_body(api_text, 'SourceRule'), 'actions'))
        == _pydantic_literals(SourceRule, 'actions')
    )

    # DeviceRule.actions
    assert (
        _extract_strings(_ts_field_type(_ts_interface_body(api_text, 'DeviceRule'), 'actions'))
        == _pydantic_literals(DeviceRule, 'actions')
    )

    # ConnectorRule.loading
    backend_loading = _pydantic_literals(ConnectorRule, 'loading')
    assert (
        _extract_strings(_ts_field_type(_ts_interface_body(api_text, 'ConnectorRule'), 'loading'))
        == backend_loading
    )
    loading_options = tuple(re.findall(r'<option\s+value="(always|on_demand)"', editor_text))
    assert loading_options == backend_loading

    # SourceInput.mode -> SpaceSource.mode & ProjectItem.mode
    backend_source_mode = _pydantic_literals(SourceInput, 'mode')
    space_source_body = _ts_interface_body(api_text, 'SpaceSource')
    assert _extract_strings(_ts_field_type(space_source_body, 'mode')) == backend_source_mode
    assert _extract_strings(_ts_field_type(_ts_interface_body(api_text, 'ProjectItem'), 'mode')) == backend_source_mode

    # FilesSettings.mode & ShellSettings.mode -> SpaceSource.files.mode & SpaceSource.shell.mode
    files_field_block = _ts_field_type(space_source_body, 'files')
    files_inner = _extract_balanced_block(files_field_block, files_field_block.index('{'))
    assert _extract_strings(_ts_field_type(files_inner, 'mode')) == _pydantic_literals(FilesSettings, 'mode')

    shell_field_block = _ts_field_type(space_source_body, 'shell')
    shell_inner = _extract_balanced_block(shell_field_block, shell_field_block.index('{'))
    assert _extract_strings(_ts_field_type(shell_inner, 'mode')) == _pydantic_literals(ShellSettings, 'mode')

    # VPSBindingInput.display_mode -> SpaceVpsBinding.display_mode
    assert (
        _extract_strings(_ts_field_type(_ts_interface_body(api_text, 'SpaceVpsBinding'), 'display_mode'))
        == _pydantic_literals(VPSBindingInput, 'display_mode')
    )

    # ProfileCreate & ProfileUpdate builtin_tools / tool_descriptions -> AccessProfile
    profile_body = _ts_interface_body(api_text, 'AccessProfile')
    for model_cls in (ProfileCreate, ProfileUpdate):
        assert (
            _extract_strings(_ts_field_type(profile_body, 'builtin_tools'))
            == _pydantic_literals(model_cls, 'builtin_tools')
        )
        assert (
            _extract_strings(_ts_field_type(profile_body, 'tool_descriptions'))
            == _pydantic_literals(model_cls, 'tool_descriptions')
        )

    # ConnectionCreate.consent_mode -> ClientConnection.consent_mode
    assert (
        _extract_strings(_ts_field_type(_ts_interface_body(api_text, 'ClientConnection'), 'consent_mode'))
        == _pydantic_literals(ConnectionCreate, 'consent_mode')
    )


def test_i18n_key_parity_and_manage_capability_labels():
    en_dict = _ts_const_object(EN_TS.read_text(encoding='utf-8'), 'en')
    zh_dict = _ts_const_object(ZH_HANT_TS.read_text(encoding='utf-8'), 'zhHant')

    assert set(en_dict) == set(zh_dict), (
        f'i18n key drift: only in en={sorted(set(en_dict) - set(zh_dict))}, '
        f'only in zh-Hant={sorted(set(zh_dict) - set(en_dict))}'
    )
    assert all(v.strip() for v in en_dict.values()), 'Empty translation found in en.ts'
    assert all(v.strip() for v in zh_dict.values()), 'Empty translation found in zh-Hant.ts'

    editor_text = POLICY_EDITOR_TSX.read_text(encoding='utf-8')
    editor_manage = _ts_const_array(editor_text, 'MANAGE_CAPABILITIES')
    label_map = _ts_const_object(editor_text, 'MANAGE_CAPABILITY_LABELS')

    assert set(label_map) == set(editor_manage)
    for cap in editor_manage:
        i18n_key = label_map[cap]
        assert i18n_key in en_dict, f'Missing en.ts label {i18n_key!r} for manage capability {cap!r}'
        assert i18n_key in zh_dict, f'Missing zh-Hant.ts label {i18n_key!r} for manage capability {cap!r}'
        assert cap in en_dict[i18n_key], f'en.ts label for {cap!r} should include capability name'
        assert cap in zh_dict[i18n_key], f'zh-Hant.ts label for {cap!r} should include capability name'
