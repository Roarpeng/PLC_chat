"""Protocol-level whitelist Domain Patch DSL & strict No-Codegen guard."""
from __future__ import annotations

import json
import re
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from plc_engine.af.station import expr
from plc_engine.af.station.spec import SpecError

# Strict regex catching raw Siemens SCL, IEC 61131-3 ST, TC6 XML, TIA Openness XML, and raw %I/%Q/%M addresses.
_PLC_CODE_FORBIDDEN_CORE_PATTERN = (
    r"(?:"
    r"\b(?:FUNCTION_BLOCK|END_FUNCTION_BLOCK|FUNCTION|END_FUNCTION|"
    r"ORGANIZATION_BLOCK|END_ORGANIZATION_BLOCK|PROGRAM|END_PROGRAM|"
    r"DATA_BLOCK|END_DATA_BLOCK|VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|"
    r"VAR_GLOBAL|VAR_TEMP|END_VAR|END_STRUCT|END_IF|END_CASE|END_FOR|"
    r"END_WHILE|REGION|END_REGION)\b|"
    r":=|"
    r"\bAT\s+%[IQM]|"
    r"<SW\.Blocks\.|"
    r"<\?xml\b|"
    r"<project\b|"
    r"<pou\b|"
    r"<ST\b[^>]*>|"
    r"\bTYPE\s+[A-Za-z_]\w*\s*:\s*STRUCT\b"
    r")"
)
_PLC_CODE_ALLOW_ADDR_RE = re.compile(_PLC_CODE_FORBIDDEN_CORE_PATTERN, re.IGNORECASE)
_PLC_CODE_FORBIDDEN_RE = re.compile(
    rf"(?:{_PLC_CODE_FORBIDDEN_CORE_PATTERN}|%[IQM](?:[XBWD]?\d))",
    re.IGNORECASE,
)
_MAX_BATCH_DEPTH = 5
_STMT_KEYS = frozenset({"set", "value", "call", "index", "args", "if", "do"})
_IDENT_DOTTED_RE = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*$")

ALLOWED_PATCH_KINDS: frozenset[str] = frozenset({
    "step",
    "edit_step",
    "insert_step",
    "delete_step",
    "link",
    "unlink",
    "add_device",
    "update_device",
    "delete_device",
    "instantiate_flow_node",
    "tune_flow_node",
    "detach_flow_node",
    "clarify",
})

ALLOWED_PROPOSAL_KINDS: frozenset[str] = frozenset({
    *ALLOWED_PATCH_KINDS,
    "activate_position",
    "batch",
    "bind_io",
    "cancel_plan",
    "capture_quality",
    "close_review",
    "confirm_plan",
    "coordinate",
    "create_stations",
    "delete_guard",
    "delete_handshake",
    "delete_port",
    "delete_position",
    "delete_var",
    "import_files",
    "monitor_endpoint",
    "nl",
    "pin_methods",
    "reorder_steps",
    "reserve_position",
    "restore",
    "review_scope",
    "set_station_meta",
    "set_step_exits",
    "simple_transfer",
    "update_link",
    "upsert_guard",
    "upsert_handshake",
    "upsert_port",
    "upsert_var",
})


def _assert_import_cell_yaml_no_plc_code(content: str, *, field_path: str) -> None:
    """Allow %I/%Q addresses inside cell.yaml signals[*].address while blocking all SCL/ST/XML and %M."""
    match = _PLC_CODE_ALLOW_ADDR_RE.search(content)
    if match:
        raise ValueError(
            f"字段 {field_path} 包含原始 PLC 代码片段 ({match.group(0)!r})，已触发 No-Codegen 白名单拦截"
        )
    try:
        doc = yaml.safe_load(content)
    except yaml.YAMLError:
        assert_no_plc_code(content, field_path=field_path, _allow_io_address=False)
        return
    if not isinstance(doc, dict):
        assert_no_plc_code(content, field_path=field_path, _allow_io_address=False)
        return
    for top_k, top_v in doc.items():
        assert_no_plc_code(top_k, field_path=f"{field_path}.<key>")
        if top_k == "signals" and isinstance(top_v, dict):
            for sig_name, sig_spec in top_v.items():
                assert_no_plc_code(sig_name, field_path=f"{field_path}.signals.<key>")
                if isinstance(sig_spec, dict):
                    for sk, sv in sig_spec.items():
                        assert_no_plc_code(sk, field_path=f"{field_path}.signals.{sig_name}.<key>")
                        if sk == "address" and isinstance(sv, str):
                            if re.search(r"%M", sv, re.IGNORECASE):
                                raise ValueError(
                                    f"字段 {field_path}.signals.{sig_name}.address 包含原始 PLC 代码片段 ('%M')，已触发 No-Codegen 白名单拦截"
                                )
                            assert_no_plc_code(
                                sv,
                                field_path=f"{field_path}.signals.{sig_name}.address",
                                _allow_io_address=True,
                            )
                        else:
                            assert_no_plc_code(sv, field_path=f"{field_path}.signals.{sig_name}.{sk}")
                else:
                    assert_no_plc_code(sig_spec, field_path=f"{field_path}.signals.{sig_name}")
        else:
            assert_no_plc_code(top_v, field_path=f"{field_path}.{top_k}")


def assert_no_plc_code(value: Any, *, field_path: str = "$", _allow_io_address: bool = False) -> None:
    """Recursively reject raw PLC code (SCL/ST/XML) in structured NL or patch payloads."""
    if isinstance(value, str):
        pattern = _PLC_CODE_ALLOW_ADDR_RE if _allow_io_address else _PLC_CODE_FORBIDDEN_RE
        match = pattern.search(value)
        if match:
            raise ValueError(
                f"字段 {field_path} 包含原始 PLC 代码片段 ({match.group(0)!r})，已触发 No-Codegen 白名单拦截"
            )
        return
    if isinstance(value, dict):
        is_bind_io = value.get("kind") == "bind_io"
        is_import_files = value.get("kind") == "import_files"
        for k, v in value.items():
            assert_no_plc_code(k, field_path=f"{field_path}.<key>")
            if is_import_files and k == "files" and isinstance(v, dict):
                for fname, fcontent in v.items():
                    assert_no_plc_code(fname, field_path=f"{field_path}.files.<key>")
                    if fname == "cell.yaml" and isinstance(fcontent, str):
                        _assert_import_cell_yaml_no_plc_code(fcontent, field_path=f"{field_path}.files.{fname}")
                    else:
                        assert_no_plc_code(fcontent, field_path=f"{field_path}.files.{fname}")
            else:
                assert_no_plc_code(
                    v,
                    field_path=f"{field_path}.{k}",
                    _allow_io_address=(is_bind_io and k == "address"),
                )
        return
    if isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            assert_no_plc_code(item, field_path=f"{field_path}[{idx}]")


def _validate_af_expr(text: Any, label: str) -> None:
    if text is None:
        return
    if not isinstance(text, str):
        raise TypeError(f"{label} 必须是 AF 条件表达式字符串")
    stripped = text.strip()
    if not stripped:
        return
    try:
        expr.parse(stripped)
    except Exception as exc:
        raise ValueError(f"{label} 不是合法的 AF 逻辑表达式 ({stripped!r}): {exc}") from exc


def _validate_statements(stmts: Any, label: str, *, _depth: int = 0) -> None:
    if stmts is None:
        return
    if _depth > 3:
        raise ValueError(f"{label} 嵌套语句层级过深")
    if not isinstance(stmts, (list, tuple)):
        raise TypeError(f"{label} 必须是语句列表")
    for idx, stmt in enumerate(stmts):
        item_label = f"{label}[{idx}]"
        if not isinstance(stmt, dict):
            raise TypeError(f"{item_label} 必须是语句对象")
        unknown = set(stmt) - _STMT_KEYS
        if unknown:
            raise ValueError(f"{item_label} 包含未授权字段: {sorted(unknown)}")
        if not any(stmt.get(k) is not None for k in ("set", "call", "if", "do")):
            raise ValueError(f"{item_label} 必须包含 set/call/if/do 之一")
        if stmt.get("set") is not None:
            target = stmt["set"]
            if not isinstance(target, str) or not _IDENT_DOTTED_RE.fullmatch(target.strip()):
                raise ValueError(f"{item_label}.set 目标标识符非法: {target!r}")
        if stmt.get("call") is not None:
            callee = stmt["call"]
            if not isinstance(callee, str) or not _IDENT_DOTTED_RE.fullmatch(callee.strip()):
                raise ValueError(f"{item_label}.call 方法标识符非法: {callee!r}")
        if stmt.get("args") is not None:
            args = stmt["args"]
            if not isinstance(args, (list, tuple)):
                raise TypeError(f"{item_label}.args 必须是列表")
            for a_idx, arg in enumerate(args):
                if not isinstance(arg, (bool, int, float, str)):
                    raise TypeError(f"{item_label}.args[{a_idx}] 类型不支持")
        if stmt.get("if") is not None:
            _validate_af_expr(stmt["if"], f"{item_label}.if")
        if stmt.get("do") is not None:
            _validate_statements(stmt["do"], f"{item_label}.do", _depth=_depth + 1)


def _validate_step_payload_expressions(payload: dict[str, Any], prefix: str) -> None:
    if "wait" in payload and payload["wait"] is not None:
        _validate_af_expr(payload["wait"], f"{prefix}.wait")
    for stmt_key in ("do", "then"):
        if stmt_key in payload and payload[stmt_key] is not None:
            _validate_statements(payload[stmt_key], f"{prefix}.{stmt_key}")
    for key in ("when", "guards"):
        items = payload.get(key)
        if isinstance(items, list):
            for idx, entry in enumerate(items):
                if isinstance(entry, dict):
                    if entry.get("if") is not None:
                        _validate_af_expr(entry["if"], f"{prefix}.{key}[{idx}].if")
                    if entry.get("do") is not None:
                        _validate_statements(entry["do"], f"{prefix}.{key}[{idx}].do")


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StepPatchOp(_StrictModel):
    kind: Literal["step"]
    station: str = Field(min_length=1)
    step: int
    changes: dict[str, Any] = Field(min_length=1)
    prompt: str = ""

    @model_validator(mode="after")
    def _check_exprs(self) -> StepPatchOp:
        _validate_step_payload_expressions(self.changes, "step.changes")
        return self


class EditStepPatchOp(_StrictModel):
    kind: Literal["edit_step"]
    station: str = Field(min_length=1)
    step: int
    changes: dict[str, Any] = Field(default_factory=dict)
    guards: list[dict[str, Any]] | None = None
    prompt: str = ""

    @model_validator(mode="after")
    def _check_exprs(self) -> EditStepPatchOp:
        _validate_step_payload_expressions(self.changes, "edit_step.changes")
        if self.guards is not None:
            _validate_step_payload_expressions({"guards": self.guards}, "edit_step")
        return self


class InsertStepPatchOp(_StrictModel):
    kind: Literal["insert_step"]
    station: str = Field(min_length=1)
    after_step: int
    new_step: dict[str, Any] = Field(min_length=1)
    prompt: str = ""

    @model_validator(mode="after")
    def _check_exprs(self) -> InsertStepPatchOp:
        _validate_step_payload_expressions(self.new_step, "insert_step.new_step")
        return self


class DeleteStepPatchOp(_StrictModel):
    kind: Literal["delete_step"]
    station: str = Field(min_length=1)
    step: int
    prompt: str = ""


class LinkPatchOp(_StrictModel):
    kind: Literal["link"]
    id: str = Field(min_length=1)
    source: str = Field(min_length=1)
    target: str = Field(min_length=1)
    relation: str = ""
    role: str = ""
    prompt: str = ""


class UnlinkPatchOp(_StrictModel):
    kind: Literal["unlink"]
    id: str = Field(min_length=1)
    prompt: str = ""


class AddDevicePatchOp(_StrictModel):
    kind: Literal["add_device"]
    station: str = Field(min_length=1)
    prompt: str = ""
    driver: str = ""
    label: str = ""
    device: str = ""
    device_id: str = ""
    location: str = ""
    count: int | None = None
    io: dict[str, Any] | list[dict[str, Any]] | None = None


class UpdateDevicePatchOp(_StrictModel):
    kind: Literal["update_device"]
    station: str = Field(min_length=1)
    device: str = Field(min_length=1)
    device_id: str | None = None
    location: str | None = None
    label: str | None = None
    prompt: str = ""


class DeleteDevicePatchOp(_StrictModel):
    kind: Literal["delete_device"]
    station: str = Field(min_length=1)
    device: str = Field(min_length=1)
    prompt: str = ""


class InstantiateFlowNodePatchOp(_StrictModel):
    kind: Literal["instantiate_flow_node"]
    template_id: str = Field(min_length=1)
    mode: str = "pair"
    station: str = ""
    hand_station: str = ""
    name: str = ""
    profile: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    prompt: str = ""


class TuneFlowNodePatchOp(_StrictModel):
    kind: Literal["tune_flow_node"]
    station: str = Field(min_length=1)
    node_id: str = ""
    profile: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    hooks: dict[str, dict[str, Any]] | None = None
    prompt: str = ""


class DetachFlowNodePatchOp(_StrictModel):
    kind: Literal["detach_flow_node"]
    station: str = Field(min_length=1)
    node_id: str = ""
    prompt: str = ""


class ClarifyPatchOp(_StrictModel):
    kind: Literal["clarify"]
    message: str = ""
    candidates: list[Any] = Field(default_factory=list)


PatchOperation = Annotated[
    StepPatchOp | EditStepPatchOp | InsertStepPatchOp | DeleteStepPatchOp | LinkPatchOp | UnlinkPatchOp | AddDevicePatchOp | UpdateDevicePatchOp | DeleteDevicePatchOp | InstantiateFlowNodePatchOp | TuneFlowNodePatchOp | DetachFlowNodePatchOp | ClarifyPatchOp,
    Field(discriminator="kind"),
]

_PATCH_OP_ADAPTER = TypeAdapter(PatchOperation)


class IntentEnvelopeModel(_StrictModel):
    understood_summary: str = ""
    operations: list[PatchOperation] = Field(default_factory=list)
    ambiguities: list[dict[str, Any]] = Field(default_factory=list)
    missing_slots: list[str] = Field(default_factory=list)
    unmapped_clauses: list[str] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)
    candidates: list[Any] = Field(default_factory=list)


def validate_patch_operation(raw: str | dict[str, Any], *, strict: bool = True) -> dict[str, Any]:
    """Validate a single domain patch operation against the No-Codegen guard and strict whitelist."""
    data = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(data, dict):
        raise TypeError("Patch 操作必须是 JSON 对象")
    assert_no_plc_code(data, field_path="operation")
    kind = str(data.get("kind") or "")
    if kind not in ALLOWED_PATCH_KINDS:
        raise ValueError(f"不在白名单内的 Patch 操作类型: {kind!r}")
    if strict:
        model = _PATCH_OP_ADAPTER.validate_python(data)
        return model.model_dump(exclude_none=True)
    return dict(data)


def validate_intent_envelope(raw: str | dict[str, Any]) -> dict[str, Any]:
    """Validate LLM intent JSON against No-Codegen rules and Pydantic IntentEnvelope schema."""
    if isinstance(raw, str):
        assert_no_plc_code(raw, field_path="llm_raw")
        data = json.loads(raw)
    else:
        assert_no_plc_code(raw, field_path="llm_envelope")
        data = raw
    if not isinstance(data, dict):
        raise TypeError("IntentEnvelope 必须是 JSON 对象")
    model = IntentEnvelopeModel.model_validate(data)
    return model.model_dump(exclude_none=True)


def validate_proposal_payload(operation: dict[str, Any], *, _depth: int = 0) -> None:
    """Protocol-level proposal check enforced before staging any blueprint diff."""
    if not isinstance(operation, dict):
        raise SpecError("提案操作必须是 JSON 对象", code="invalid_patch")
    try:
        assert_no_plc_code(operation, field_path="proposal.operation")
    except ValueError as exc:
        raise SpecError(str(exc), code="codegen_guard_rejected") from exc
    kind = str(operation.get("kind") or "")
    if kind not in ALLOWED_PROPOSAL_KINDS:
        raise SpecError(f"不支持的提案操作：{kind}", code="unsupported_proposal_kind")
    if kind == "batch":
        if _depth >= _MAX_BATCH_DEPTH:
            raise SpecError(
                f"批量操作嵌套深度超过上限（最多 {_MAX_BATCH_DEPTH} 层）",
                code="invalid_patch",
            )
        sub_ops = operation.get("operations")
        if not isinstance(sub_ops, list) or not sub_ops:
            raise SpecError("批量操作必须包含至少一项子操作", code="invalid_patch")
        for sub in sub_ops:
            validate_proposal_payload(sub, _depth=_depth + 1)
        return
    try:
        for container_key in ("changes", "new_step"):
            sub = operation.get(container_key)
            if isinstance(sub, dict):
                _validate_step_payload_expressions(sub, f"proposal.{container_key}")
        guard_obj = operation.get("guard")
        if isinstance(guard_obj, dict):
            _validate_step_payload_expressions({"guards": [guard_obj]}, "proposal.guard")
        if operation.get("if") is not None:
            _validate_af_expr(operation["if"], "proposal.if")
        _validate_step_payload_expressions(operation, "proposal")
    except (ValueError, TypeError) as exc:
        raise SpecError(f"Patch DSL 表达式校验失败: {exc}", code="invalid_patch_dsl") from exc


def assert_clean_intake_text(raw: Any) -> None:
    """Guard for multi-turn intake LLM outputs."""
    assert_no_plc_code(raw, field_path="intake")
