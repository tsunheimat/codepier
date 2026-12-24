"""One explicit public catalog for native and reviewed remote backends.

Unknown/internal names are never used as a gateway fallback. Catalog visibility
is not authorization: both backends revalidate at execution boundaries.
"""
from __future__ import annotations
from dataclasses import dataclass
from hub import iam
from hub.principal import refresh_principal
from hub.unified_tools import apply_schema_mode, catalog_definitions, visible_directory
from shared.contracts import ADMIN_TOOLS, native_tool_names, tool_definitions
from shared.core_contracts import REPLACED_MCP_TOOLS
from shared.unified_contracts import UNIFIED_TOOLS
from shared.util import DevError

@dataclass(frozen=True)
class ToolRoute:
    backend: str
    name: str

class ToolRouter:
    def __init__(self, store, gateway):
        self.store, self.gateway = store, gateway

    @iam.read_decision
    def definitions(self, principal, *, builtin_tools='all', tool_descriptions='full'):
        principal = refresh_principal(self.store, principal)
        native = catalog_definitions(
            tool_definitions(),
            builtin_tools=builtin_tools,
            store=self.store,
            principal=principal,
            gateway_enabled=bool(self.gateway and self.gateway.enabled),
        )
        external = self.gateway.tools(principal, builtin_tools=builtin_tools)
        combined = apply_schema_mode(native + external, tool_descriptions=tool_descriptions)
        names = [item['name'] for item in combined]
        if len(names) != len(set(names)):
            raise DevError('TOOL_NAME_COLLISION', '工具发布名称冲突；未选择任意后端', 409)
        native_count = len(native)
        return principal, combined[:native_count], combined[native_count:]

    def list_tools(self, principal, cursor=None, *, builtin_tools='all', tool_descriptions='full'):
        principal, native, external = self.definitions(
            principal, builtin_tools=builtin_tools, tool_descriptions=tool_descriptions
        )
        from hub.gateway.catalog import page
        scope = [principal.space_id, principal.user_id, principal.grant_id, principal.profile_id]
        if builtin_tools != 'all' or tool_descriptions != 'full':
            scope.extend([builtin_tools, tool_descriptions])
        return page(native + external, cursor, scope, self.gateway.secret)

    @iam.read_decision
    def resolve(self, principal, name, *, builtin_tools='all'):
        if name in ADMIN_TOOLS:
            raise DevError('OWNER_REQUIRED', '此操作只接受已授权的管理入口', 403)
        if name in UNIFIED_TOOLS:
            refresh_principal(self.store, principal)
            return ToolRoute('unified', name)
        principal = refresh_principal(self.store, principal)
        native_all = native_tool_names()
        gateway_enabled = bool(self.gateway and self.gateway.enabled)
        if not gateway_enabled:
            if name in native_all:
                return ToolRoute('native', name)
            raise DevError('UNKNOWN_TOOL', '工具不存在或不在当前授权目录', 404)
        external = self.gateway.tools(principal, builtin_tools=builtin_tools)
        external_names = [item['name'] for item in external]
        if builtin_tools == 'compact':
            if external_names:
                visible = visible_directory(self.store, principal, gateway_enabled=True)
                compact_names = [key for key in ('query', 'act') if visible.get(key)] + ['get_profile']
                if len(compact_names) + len(external_names) != len(set(compact_names) | set(external_names)):
                    raise DevError('TOOL_NAME_COLLISION', '工具发布名称冲突；未选择任意后端', 409)
            if name == 'get_profile':
                return ToolRoute('native', name)
            external_all_names = [item['name'] for item in self.gateway.tools(principal, builtin_tools='all')]
            if len(native_all) + len(external_all_names) != len(native_all | set(external_all_names)):
                raise DevError('TOOL_NAME_COLLISION', '工具发布名称冲突；未选择任意后端', 409)
            if name in native_all:
                return ToolRoute('native', name)
        else:
            if len(native_all) + len(external_names) != len(native_all | set(external_names)):
                raise DevError('TOOL_NAME_COLLISION', '工具发布名称冲突；未选择任意后端', 409)
            if name in native_all:
                return ToolRoute('native', name)
        if name in external_names or self.gateway.can_resolve(principal, name):
            return ToolRoute('remote', name)
        raise DevError('UNKNOWN_TOOL', '工具不存在或不在当前授权目录', 404)
