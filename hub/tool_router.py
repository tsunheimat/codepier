"""One explicit public catalog for native and reviewed remote backends.

Unknown/internal names are never used as a gateway fallback. Catalog visibility
is not authorization: both backends revalidate at execution boundaries.
"""
from __future__ import annotations
from dataclasses import dataclass
from hub import iam
from hub.principal import refresh_principal
from hub.unified_tools import apply_schema_mode, catalog_definitions
from shared.contracts import tool_definitions
from shared.core_contracts import REPLACED_MCP_TOOLS
from shared.integration_contracts import ADMIN_TOOLS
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
    def definitions(self, principal, *, catalog='default', schemas='full'):
        principal = refresh_principal(self.store, principal)
        native = catalog_definitions(
            tool_definitions(), catalog=catalog, store=self.store, principal=principal
        )
        external = self.gateway.tools(principal)
        combined = apply_schema_mode(native + external, schemas=schemas)
        names = [item['name'] for item in combined]
        if len(names) != len(set(names)):
            raise DevError('TOOL_NAME_COLLISION', '工具发布名称冲突；未选择任意后端', 409)
        native_count = len(native)
        return principal, combined[:native_count], combined[native_count:]

    def list_tools(self, principal, cursor=None, *, catalog='default', schemas='full'):
        principal, native, external = self.definitions(principal, catalog=catalog, schemas=schemas)
        from hub.gateway.catalog import page
        scope = [principal.space_id, principal.user_id, principal.grant_id, principal.profile_id]
        if catalog != 'default' or schemas != 'full':
            scope.extend([catalog, schemas])
        return page(native + external, cursor, scope, self.gateway.secret)

    def resolve(self, principal, name, *, catalog='default'):
        if name in ADMIN_TOOLS:
            raise DevError('OWNER_REQUIRED', '此操作只接受已授权的管理入口', 403)
        if name in UNIFIED_TOOLS:
            refresh_principal(self.store, principal)
            return ToolRoute('unified', name)
        _, native, external = self.definitions(principal, catalog=catalog)
        if any(item['name'] == name for item in native):
            return ToolRoute('native', name)
        if catalog in {'unified', 'compact'}:
            _, default_native, _ = self.definitions(principal, catalog='default')
            if any(item['name'] == name for item in default_native):
                return ToolRoute('native', name)
        if any(item['name'] == name for item in external):
            return ToolRoute('remote', name)
        raise DevError('UNKNOWN_TOOL', '工具不存在或不在当前授权目录', 404)
