from . import common_pb2 as _common_pb2
from . import gateway_pb2 as _gateway_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class WorkspaceRef(_message.Message):
    __slots__ = ("name", "path")
    NAME_FIELD_NUMBER: _ClassVar[int]
    PATH_FIELD_NUMBER: _ClassVar[int]
    name: str
    path: str
    def __init__(self, name: _Optional[str] = ..., path: _Optional[str] = ...) -> None: ...

class Workspace(_message.Message):
    __slots__ = ("api_version", "kind", "metadata", "spec", "status")
    API_VERSION_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    METADATA_FIELD_NUMBER: _ClassVar[int]
    SPEC_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    api_version: str
    kind: str
    metadata: _common_pb2.ObjectMeta
    spec: WorkspaceSpec
    status: WorkspaceStatus
    def __init__(self, api_version: _Optional[str] = ..., kind: _Optional[str] = ..., metadata: _Optional[_Union[_common_pb2.ObjectMeta, _Mapping]] = ..., spec: _Optional[_Union[WorkspaceSpec, _Mapping]] = ..., status: _Optional[_Union[WorkspaceStatus, _Mapping]] = ...) -> None: ...

class WorkspaceSpec(_message.Message):
    __slots__ = ("mcp", "profile", "setup")
    MCP_FIELD_NUMBER: _ClassVar[int]
    PROFILE_FIELD_NUMBER: _ClassVar[int]
    SETUP_FIELD_NUMBER: _ClassVar[int]
    mcp: MCPConfig
    profile: _common_pb2.Profile
    setup: WorkspaceSetup
    def __init__(self, mcp: _Optional[_Union[MCPConfig, _Mapping]] = ..., profile: _Optional[_Union[_common_pb2.Profile, _Mapping]] = ..., setup: _Optional[_Union[WorkspaceSetup, _Mapping]] = ...) -> None: ...

class WorkspaceSetup(_message.Message):
    __slots__ = ("git", "files", "skills", "commands", "gateway")
    GIT_FIELD_NUMBER: _ClassVar[int]
    FILES_FIELD_NUMBER: _ClassVar[int]
    SKILLS_FIELD_NUMBER: _ClassVar[int]
    COMMANDS_FIELD_NUMBER: _ClassVar[int]
    GATEWAY_FIELD_NUMBER: _ClassVar[int]
    git: _containers.RepeatedCompositeFieldContainer[GitRepo]
    files: _containers.RepeatedCompositeFieldContainer[File]
    skills: SkillsConfig
    commands: _containers.RepeatedScalarFieldContainer[str]
    gateway: _gateway_pb2.GatewayRef
    def __init__(self, git: _Optional[_Iterable[_Union[GitRepo, _Mapping]]] = ..., files: _Optional[_Iterable[_Union[File, _Mapping]]] = ..., skills: _Optional[_Union[SkillsConfig, _Mapping]] = ..., commands: _Optional[_Iterable[str]] = ..., gateway: _Optional[_Union[_gateway_pb2.GatewayRef, _Mapping]] = ...) -> None: ...

class GitRepo(_message.Message):
    __slots__ = ("name", "repo", "dir", "depth", "ref")
    NAME_FIELD_NUMBER: _ClassVar[int]
    REPO_FIELD_NUMBER: _ClassVar[int]
    DIR_FIELD_NUMBER: _ClassVar[int]
    DEPTH_FIELD_NUMBER: _ClassVar[int]
    REF_FIELD_NUMBER: _ClassVar[int]
    name: str
    repo: str
    dir: str
    depth: int
    ref: str
    def __init__(self, name: _Optional[str] = ..., repo: _Optional[str] = ..., dir: _Optional[str] = ..., depth: _Optional[int] = ..., ref: _Optional[str] = ...) -> None: ...

class File(_message.Message):
    __slots__ = ("path", "content")
    PATH_FIELD_NUMBER: _ClassVar[int]
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    path: str
    content: str
    def __init__(self, path: _Optional[str] = ..., content: _Optional[str] = ...) -> None: ...

class MCPConfig(_message.Message):
    __slots__ = ("registries", "servers")
    REGISTRIES_FIELD_NUMBER: _ClassVar[int]
    SERVERS_FIELD_NUMBER: _ClassVar[int]
    registries: _containers.RepeatedCompositeFieldContainer[MCPRegistry]
    servers: _containers.RepeatedCompositeFieldContainer[MCPServer]
    def __init__(self, registries: _Optional[_Iterable[_Union[MCPRegistry, _Mapping]]] = ..., servers: _Optional[_Iterable[_Union[MCPServer, _Mapping]]] = ...) -> None: ...

class MCPRegistry(_message.Message):
    __slots__ = ("provider", "project", "query", "servers")
    PROVIDER_FIELD_NUMBER: _ClassVar[int]
    PROJECT_FIELD_NUMBER: _ClassVar[int]
    QUERY_FIELD_NUMBER: _ClassVar[int]
    SERVERS_FIELD_NUMBER: _ClassVar[int]
    provider: str
    project: str
    query: str
    servers: _containers.RepeatedCompositeFieldContainer[MCPServer]
    def __init__(self, provider: _Optional[str] = ..., project: _Optional[str] = ..., query: _Optional[str] = ..., servers: _Optional[_Iterable[_Union[MCPServer, _Mapping]]] = ...) -> None: ...

class MCPServer(_message.Message):
    __slots__ = ("name", "endpoint", "command", "args")
    NAME_FIELD_NUMBER: _ClassVar[int]
    ENDPOINT_FIELD_NUMBER: _ClassVar[int]
    COMMAND_FIELD_NUMBER: _ClassVar[int]
    ARGS_FIELD_NUMBER: _ClassVar[int]
    name: str
    endpoint: str
    command: str
    args: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, name: _Optional[str] = ..., endpoint: _Optional[str] = ..., command: _Optional[str] = ..., args: _Optional[_Iterable[str]] = ...) -> None: ...

class SkillsConfig(_message.Message):
    __slots__ = ("registries", "path")
    REGISTRIES_FIELD_NUMBER: _ClassVar[int]
    PATH_FIELD_NUMBER: _ClassVar[int]
    registries: _containers.RepeatedCompositeFieldContainer[SkillRegistry]
    path: str
    def __init__(self, registries: _Optional[_Iterable[_Union[SkillRegistry, _Mapping]]] = ..., path: _Optional[str] = ...) -> None: ...

class SkillRegistry(_message.Message):
    __slots__ = ("provider", "project", "query")
    PROVIDER_FIELD_NUMBER: _ClassVar[int]
    PROJECT_FIELD_NUMBER: _ClassVar[int]
    QUERY_FIELD_NUMBER: _ClassVar[int]
    provider: str
    project: str
    query: str
    def __init__(self, provider: _Optional[str] = ..., project: _Optional[str] = ..., query: _Optional[str] = ...) -> None: ...

class WorkspaceStatus(_message.Message):
    __slots__ = ("phase", "conditions", "last_setup_error")
    PHASE_FIELD_NUMBER: _ClassVar[int]
    CONDITIONS_FIELD_NUMBER: _ClassVar[int]
    LAST_SETUP_ERROR_FIELD_NUMBER: _ClassVar[int]
    phase: str
    conditions: _containers.RepeatedCompositeFieldContainer[_common_pb2.Condition]
    last_setup_error: str
    def __init__(self, phase: _Optional[str] = ..., conditions: _Optional[_Iterable[_Union[_common_pb2.Condition, _Mapping]]] = ..., last_setup_error: _Optional[str] = ...) -> None: ...

class GetWorkspaceRequest(_message.Message):
    __slots__ = ("atespace", "name")
    ATESPACE_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    atespace: str
    name: str
    def __init__(self, atespace: _Optional[str] = ..., name: _Optional[str] = ...) -> None: ...

class ListWorkspacesRequest(_message.Message):
    __slots__ = ("atespace", "page_size", "page_token")
    ATESPACE_FIELD_NUMBER: _ClassVar[int]
    PAGE_SIZE_FIELD_NUMBER: _ClassVar[int]
    PAGE_TOKEN_FIELD_NUMBER: _ClassVar[int]
    atespace: str
    page_size: int
    page_token: str
    def __init__(self, atespace: _Optional[str] = ..., page_size: _Optional[int] = ..., page_token: _Optional[str] = ...) -> None: ...

class ListWorkspacesResponse(_message.Message):
    __slots__ = ("workspaces", "next_page_token")
    WORKSPACES_FIELD_NUMBER: _ClassVar[int]
    NEXT_PAGE_TOKEN_FIELD_NUMBER: _ClassVar[int]
    workspaces: _containers.RepeatedCompositeFieldContainer[Workspace]
    next_page_token: str
    def __init__(self, workspaces: _Optional[_Iterable[_Union[Workspace, _Mapping]]] = ..., next_page_token: _Optional[str] = ...) -> None: ...

class CreateWorkspaceRequest(_message.Message):
    __slots__ = ("workspace",)
    WORKSPACE_FIELD_NUMBER: _ClassVar[int]
    workspace: Workspace
    def __init__(self, workspace: _Optional[_Union[Workspace, _Mapping]] = ...) -> None: ...

class DeleteWorkspaceRequest(_message.Message):
    __slots__ = ("atespace", "name")
    ATESPACE_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    atespace: str
    name: str
    def __init__(self, atespace: _Optional[str] = ..., name: _Optional[str] = ...) -> None: ...
