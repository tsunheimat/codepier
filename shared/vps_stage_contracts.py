"""Contracts for Runner-owned OpenSSH SFTP file staging."""

from __future__ import annotations

from pydantic import Field

from shared.coding_contracts import CodingArgs

VPS_STAGE_TOOLS = frozenset({"vps_artifact_stage"})


class VPSArtifactStage(CodingArgs):
    project: str = Field(min_length=1, max_length=100)
    path: str = Field(min_length=1, max_length=1024)
    target: str = Field(pattern=r"^vps:[a-f0-9]{32}$")
    timeout_seconds: int = Field(default=300, ge=5, le=3600)
    idempotency_key: str = Field(min_length=8, max_length=128)


def register(tool, tools, schemas):
    tools["vps_artifact_stage"] = tool(
        VPSArtifactStage,
        "execute",
        "Stage a project file onto an authorized workspace VPS over Runner-owned OpenSSH SFTP without remote shell expansion. Verifies remote byte length and SHA-256 readback before publishing a 0600 file under /tmp.",
        True,
        False,
    )
    string, integer, boolean = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
    schemas["vps_artifact_stage"] = {
        "type": "object",
        "properties": {
            "operation_id": string,
            "target": string,
            "path": string,
            "sha256": string,
            "bytes": integer,
            "directory": string,
            "staged_path": string,
            "verified_remote_sha256": boolean,
        },
        "required": ["operation_id", "target", "path", "sha256", "bytes", "staged_path"],
        "additionalProperties": True,
    }
