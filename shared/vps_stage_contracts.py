"""Contracts for Runner-owned OpenSSH SFTP artifact staging and remote tmux probing."""

from __future__ import annotations

from pydantic import Field

from shared.coding_contracts import CodingArgs

VPS_STAGE_TOOLS = frozenset({"vps_artifact_stage", "vps_tmux_probe"})


class VPSArtifactStage(CodingArgs):
    project: str = Field(default="", max_length=100)
    workspace_id: str = Field(default="", pattern=r"^(|[a-f0-9]{32})$")
    artifact_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    target: str = Field(pattern=r"^vps:[a-f0-9]{32}$")
    timeout_seconds: int = Field(default=300, ge=5, le=3600)
    idempotency_key: str = Field(min_length=8, max_length=128)


class VPSTmuxProbe(CodingArgs):
    project: str = Field(default="", max_length=100)
    target: str = Field(pattern=r"^vps:[a-f0-9]{32}$")
    timeout_seconds: int = Field(default=15, ge=2, le=60)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)


def register(tool, tools, schemas):
    tools["vps_artifact_stage"] = tool(
        VPSArtifactStage,
        "execute",
        "Stage an immutable registered artifact onto an authorized workspace VPS over Runner-owned OpenSSH SFTP without remote shell expansion. Verifies remote byte length and SHA-256 readback before publishing a 0600 file under /tmp.",
        True,
        False,
    )
    tools["vps_tmux_probe"] = tool(
        VPSTmuxProbe,
        "execute",
        "Probe verified tmux availability and version on an authorized workspace VPS over Runner-owned OpenSSH without opening a PTY or modifying packages.",
        False,
        False,
    )
    string, integer, boolean = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
    schemas["vps_artifact_stage"] = {
        "type": "object",
        "properties": {
            "operation_id": string,
            "target": string,
            "artifact_id": string,
            "sha256": string,
            "bytes": integer,
            "directory": string,
            "staged_path": string,
            "verified_remote_sha256": boolean,
        },
        "required": ["operation_id", "target", "artifact_id", "sha256", "bytes", "staged_path"],
        "additionalProperties": True,
    }
    schemas["vps_tmux_probe"] = {
        "type": "object",
        "properties": {
            "operation_id": string,
            "target": string,
            "available": boolean,
            "binary": {"type": ["string", "null"]},
            "version": {"type": ["string", "null"]},
            "reason": {"type": ["string", "null"]},
        },
        "required": ["operation_id", "target", "available"],
        "additionalProperties": True,
    }
