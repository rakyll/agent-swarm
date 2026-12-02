import datetime

from google.protobuf import empty_pb2 as _empty_pb2
from google.protobuf import struct_pb2 as _struct_pb2
from google.protobuf import timestamp_pb2 as _timestamp_pb2
from . import agent_pb2 as _agent_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class ExecutionState(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    EXECUTION_STATE_UNSPECIFIED: _ClassVar[ExecutionState]
    EXECUTION_STATE_RUNNING: _ClassVar[ExecutionState]
    EXECUTION_STATE_REQUIRES_ACTION: _ClassVar[ExecutionState]
    EXECUTION_STATE_COMPLETED: _ClassVar[ExecutionState]
    EXECUTION_STATE_INCOMPLETE: _ClassVar[ExecutionState]
    EXECUTION_STATE_FAILED: _ClassVar[ExecutionState]
    EXECUTION_STATE_CANCELLED: _ClassVar[ExecutionState]
EXECUTION_STATE_UNSPECIFIED: ExecutionState
EXECUTION_STATE_RUNNING: ExecutionState
EXECUTION_STATE_REQUIRES_ACTION: ExecutionState
EXECUTION_STATE_COMPLETED: ExecutionState
EXECUTION_STATE_INCOMPLETE: ExecutionState
EXECUTION_STATE_FAILED: ExecutionState
EXECUTION_STATE_CANCELLED: ExecutionState

class Execution(_message.Message):
    __slots__ = ("id", "agent", "state", "steps", "last_step_index", "error", "create_time", "update_time")
    ID_FIELD_NUMBER: _ClassVar[int]
    AGENT_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    STEPS_FIELD_NUMBER: _ClassVar[int]
    LAST_STEP_INDEX_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    CREATE_TIME_FIELD_NUMBER: _ClassVar[int]
    UPDATE_TIME_FIELD_NUMBER: _ClassVar[int]
    id: str
    agent: _agent_pb2.AgentRef
    state: ExecutionState
    steps: _containers.RepeatedCompositeFieldContainer[Step]
    last_step_index: int
    error: str
    create_time: _timestamp_pb2.Timestamp
    update_time: _timestamp_pb2.Timestamp
    def __init__(self, id: _Optional[str] = ..., agent: _Optional[_Union[_agent_pb2.AgentRef, _Mapping]] = ..., state: _Optional[_Union[ExecutionState, str]] = ..., steps: _Optional[_Iterable[_Union[Step, _Mapping]]] = ..., last_step_index: _Optional[int] = ..., error: _Optional[str] = ..., create_time: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ..., update_time: _Optional[_Union[datetime.datetime, _timestamp_pb2.Timestamp, _Mapping]] = ...) -> None: ...

class Step(_message.Message):
    __slots__ = ("user_input", "model_output", "thought", "function_call", "function_result", "mcp_server_tool_call", "mcp_server_tool_result")
    USER_INPUT_FIELD_NUMBER: _ClassVar[int]
    MODEL_OUTPUT_FIELD_NUMBER: _ClassVar[int]
    THOUGHT_FIELD_NUMBER: _ClassVar[int]
    FUNCTION_CALL_FIELD_NUMBER: _ClassVar[int]
    FUNCTION_RESULT_FIELD_NUMBER: _ClassVar[int]
    MCP_SERVER_TOOL_CALL_FIELD_NUMBER: _ClassVar[int]
    MCP_SERVER_TOOL_RESULT_FIELD_NUMBER: _ClassVar[int]
    user_input: UserInputStep
    model_output: ModelOutputStep
    thought: ThoughtStep
    function_call: FunctionCallStep
    function_result: FunctionResultStep
    mcp_server_tool_call: McpServerToolCallStep
    mcp_server_tool_result: McpServerToolResultStep
    def __init__(self, user_input: _Optional[_Union[UserInputStep, _Mapping]] = ..., model_output: _Optional[_Union[ModelOutputStep, _Mapping]] = ..., thought: _Optional[_Union[ThoughtStep, _Mapping]] = ..., function_call: _Optional[_Union[FunctionCallStep, _Mapping]] = ..., function_result: _Optional[_Union[FunctionResultStep, _Mapping]] = ..., mcp_server_tool_call: _Optional[_Union[McpServerToolCallStep, _Mapping]] = ..., mcp_server_tool_result: _Optional[_Union[McpServerToolResultStep, _Mapping]] = ...) -> None: ...

class UserInputStep(_message.Message):
    __slots__ = ("content",)
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    content: _containers.RepeatedCompositeFieldContainer[Content]
    def __init__(self, content: _Optional[_Iterable[_Union[Content, _Mapping]]] = ...) -> None: ...

class ModelOutputStep(_message.Message):
    __slots__ = ("content",)
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    content: _containers.RepeatedCompositeFieldContainer[Content]
    def __init__(self, content: _Optional[_Iterable[_Union[Content, _Mapping]]] = ...) -> None: ...

class ThoughtStep(_message.Message):
    __slots__ = ("signature", "summary")
    SIGNATURE_FIELD_NUMBER: _ClassVar[int]
    SUMMARY_FIELD_NUMBER: _ClassVar[int]
    signature: str
    summary: _containers.RepeatedCompositeFieldContainer[Content]
    def __init__(self, signature: _Optional[str] = ..., summary: _Optional[_Iterable[_Union[Content, _Mapping]]] = ...) -> None: ...

class FunctionCallStep(_message.Message):
    __slots__ = ("id", "name", "arguments")
    ID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    ARGUMENTS_FIELD_NUMBER: _ClassVar[int]
    id: str
    name: str
    arguments: _struct_pb2.Struct
    def __init__(self, id: _Optional[str] = ..., name: _Optional[str] = ..., arguments: _Optional[_Union[_struct_pb2.Struct, _Mapping]] = ...) -> None: ...

class FunctionResultStep(_message.Message):
    __slots__ = ("call_id", "name", "result", "is_error")
    CALL_ID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    RESULT_FIELD_NUMBER: _ClassVar[int]
    IS_ERROR_FIELD_NUMBER: _ClassVar[int]
    call_id: str
    name: str
    result: _struct_pb2.Value
    is_error: bool
    def __init__(self, call_id: _Optional[str] = ..., name: _Optional[str] = ..., result: _Optional[_Union[_struct_pb2.Value, _Mapping]] = ..., is_error: _Optional[bool] = ...) -> None: ...

class McpServerToolCallStep(_message.Message):
    __slots__ = ("id", "server_name", "name", "arguments")
    ID_FIELD_NUMBER: _ClassVar[int]
    SERVER_NAME_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    ARGUMENTS_FIELD_NUMBER: _ClassVar[int]
    id: str
    server_name: str
    name: str
    arguments: _struct_pb2.Struct
    def __init__(self, id: _Optional[str] = ..., server_name: _Optional[str] = ..., name: _Optional[str] = ..., arguments: _Optional[_Union[_struct_pb2.Struct, _Mapping]] = ...) -> None: ...

class McpServerToolResultStep(_message.Message):
    __slots__ = ("call_id", "server_name", "name", "result", "is_error")
    CALL_ID_FIELD_NUMBER: _ClassVar[int]
    SERVER_NAME_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    RESULT_FIELD_NUMBER: _ClassVar[int]
    IS_ERROR_FIELD_NUMBER: _ClassVar[int]
    call_id: str
    server_name: str
    name: str
    result: _struct_pb2.Value
    is_error: bool
    def __init__(self, call_id: _Optional[str] = ..., server_name: _Optional[str] = ..., name: _Optional[str] = ..., result: _Optional[_Union[_struct_pb2.Value, _Mapping]] = ..., is_error: _Optional[bool] = ...) -> None: ...

class Content(_message.Message):
    __slots__ = ("text",)
    TEXT_FIELD_NUMBER: _ClassVar[int]
    text: str
    def __init__(self, text: _Optional[str] = ...) -> None: ...

class FunctionDeclaration(_message.Message):
    __slots__ = ("name", "description", "parameters")
    NAME_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    PARAMETERS_FIELD_NUMBER: _ClassVar[int]
    name: str
    description: str
    parameters: _struct_pb2.Struct
    def __init__(self, name: _Optional[str] = ..., description: _Optional[str] = ..., parameters: _Optional[_Union[_struct_pb2.Struct, _Mapping]] = ...) -> None: ...

class CreateExecutionRequest(_message.Message):
    __slots__ = ("agent", "steps", "functions")
    AGENT_FIELD_NUMBER: _ClassVar[int]
    STEPS_FIELD_NUMBER: _ClassVar[int]
    FUNCTIONS_FIELD_NUMBER: _ClassVar[int]
    agent: _agent_pb2.AgentRef
    steps: _containers.RepeatedCompositeFieldContainer[Step]
    functions: _containers.RepeatedCompositeFieldContainer[FunctionDeclaration]
    def __init__(self, agent: _Optional[_Union[_agent_pb2.AgentRef, _Mapping]] = ..., steps: _Optional[_Iterable[_Union[Step, _Mapping]]] = ..., functions: _Optional[_Iterable[_Union[FunctionDeclaration, _Mapping]]] = ...) -> None: ...

class StreamExecutionRequest(_message.Message):
    __slots__ = ("atespace", "id", "step_offset")
    ATESPACE_FIELD_NUMBER: _ClassVar[int]
    ID_FIELD_NUMBER: _ClassVar[int]
    STEP_OFFSET_FIELD_NUMBER: _ClassVar[int]
    atespace: str
    id: str
    step_offset: int
    def __init__(self, atespace: _Optional[str] = ..., id: _Optional[str] = ..., step_offset: _Optional[int] = ...) -> None: ...

class SubmitInputsRequest(_message.Message):
    __slots__ = ("atespace", "id", "steps")
    ATESPACE_FIELD_NUMBER: _ClassVar[int]
    ID_FIELD_NUMBER: _ClassVar[int]
    STEPS_FIELD_NUMBER: _ClassVar[int]
    atespace: str
    id: str
    steps: _containers.RepeatedCompositeFieldContainer[Step]
    def __init__(self, atespace: _Optional[str] = ..., id: _Optional[str] = ..., steps: _Optional[_Iterable[_Union[Step, _Mapping]]] = ...) -> None: ...

class CancelExecutionRequest(_message.Message):
    __slots__ = ("atespace", "id")
    ATESPACE_FIELD_NUMBER: _ClassVar[int]
    ID_FIELD_NUMBER: _ClassVar[int]
    atespace: str
    id: str
    def __init__(self, atespace: _Optional[str] = ..., id: _Optional[str] = ...) -> None: ...

class DeleteExecutionRequest(_message.Message):
    __slots__ = ("atespace", "id")
    ATESPACE_FIELD_NUMBER: _ClassVar[int]
    ID_FIELD_NUMBER: _ClassVar[int]
    atespace: str
    id: str
    def __init__(self, atespace: _Optional[str] = ..., id: _Optional[str] = ...) -> None: ...
