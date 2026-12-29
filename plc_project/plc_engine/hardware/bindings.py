"""Hardware binding protocol (bindings/<binding_id>.yaml) for 1xN vendor-neutral openControl."""
from __future__ import annotations

import re
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

BINDING_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
BINDING_FILE_RE = re.compile(r"^bindings/([A-Za-z0-9][A-Za-z0-9_-]{0,63})\.yaml$")

_TARGET_ALIASES = {
    "siemens": "siemens",
    "tia": "siemens",
    "tia_v19": "siemens",
    "codesys": "codesys",
    "codesys_v3": "codesys",
    "codesys_v35": "codesys",
    "codesys_v3.5": "codesys",
    "inovance": "inovance",
    "inoproshop": "inovance",
    "am600": "inovance",
    "ac800": "inovance",
    "twincat": "twincat3",
    "twincat3": "twincat3",
    "tc3": "twincat3",
    "beckhoff": "twincat3",
}


def normalize_target(raw: str) -> Literal["siemens", "codesys", "inovance", "twincat3"]:
    key = (raw or "").strip().lower()
    if key not in _TARGET_ALIASES:
        raise ValueError(f"不支持的目标后端: {raw!r}（支持 siemens / codesys / inovance / twincat3）")
    return _TARGET_ALIASES[key]  # type: ignore[return-value]


class SafetyChannelBindingSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    logical_signal: str = "Safety.EStopOk"
    channel_type: str = "HARDWIRED_SAFETY_RELAY"
    physical_address: str = ""
    safety_module: str = ""


class TaskConfigSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    type: Literal["cyclic", "event", "freewheeling"] = "cyclic"
    interval: str = "T#10ms"
    priority: int = 10
    pou_instance: str = "PRG_AF_Main"
    startup_pou: str = ""


class OpcUaBindingSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    endpoint: str = ""
    address_style: Literal["siemens_s7", "codesys_symbol", "twincat_ads"] = "siemens_s7"
    namespace: int = 3
    application_name: str = "Application"


class HardwareBindingSpec(BaseModel):
    """Target-specific hardware & runtime binding detached from logical cell.yaml."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    schema_: Literal["binding/1"] = Field(default="binding/1", alias="schema")
    binding_id: str
    display_name: str = ""
    target: Literal["siemens", "codesys", "inovance", "twincat3"]
    controller_model_id: str = ""
    profile: dict[str, str] = Field(default_factory=dict)
    io_bindings: dict[str, dict[str, str]] = Field(default_factory=dict)
    safety_channels: list[SafetyChannelBindingSpec] = Field(default_factory=list)
    tasks: list[TaskConfigSpec] = Field(default_factory=list)
    opcua: OpcUaBindingSpec = Field(default_factory=OpcUaBindingSpec)

    @field_validator("binding_id")
    @classmethod
    def _check_binding_id(cls, value: str) -> str:
        val = (value or "").strip()
        if not BINDING_ID_RE.fullmatch(val):
            raise ValueError(f"非法的 binding_id: {value!r}")
        return val

    @field_validator("target", mode="before")
    @classmethod
    def _norm_target(cls, value: Any) -> str:
        return normalize_target(str(value or ""))

    @model_validator(mode="before")
    @classmethod
    def _normalize_shorthands(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        raw_io = out.get("io_bindings")
        if isinstance(raw_io, dict):
            norm_io: dict[str, dict[str, str]] = {}
            for sig, item in raw_io.items():
                if isinstance(item, str):
                    norm_io[str(sig)] = {"address": item}
                elif isinstance(item, dict):
                    norm_io[str(sig)] = {
                        str(k): str(v) for k, v in item.items() if v is not None
                    }
            out["io_bindings"] = norm_io
        if not out.get("controller_model_id") and out.get("target"):
            t = normalize_target(str(out["target"]))
            defaults_by_target = {
                "siemens": "siemens_s7_1511",
                "codesys": "codesys_v35_generic",
                "inovance": "inovance_ac800",
                "twincat3": "beckhoff_cx5140",
            }
            out["controller_model_id"] = defaults_by_target[t]
        return out

    @model_validator(mode="after")
    def _check_controller_target_match(self) -> HardwareBindingSpec:
        if self.controller_model_id:
            from plc_engine.hardware.catalog import get_controller

            ctrl = get_controller(self.controller_model_id)
            if ctrl is not None and ctrl["target_family"] != self.target:
                raise ValueError(
                    f"控制器 {self.controller_model_id} 属于 {ctrl['target_family']}，与目标 {self.target} 不匹配"
                )
        return self


def load_binding_yaml(text: str, binding_id: str = "") -> HardwareBindingSpec:
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        raise TypeError("绑定文件必须是 YAML 对象")
    if binding_id and not data.get("binding_id"):
        data = {**data, "binding_id": binding_id}
    return HardwareBindingSpec.model_validate(data)


def dump_binding_yaml(binding: HardwareBindingSpec) -> str:
    payload = binding.model_dump(by_alias=True, exclude_none=True)
    return yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)


def binding_to_hardware_profile(binding: HardwareBindingSpec) -> dict[str, Any]:
    """Adapt a HardwareBindingSpec into the Hardware Fit Gate profile shape."""
    return {
        "controller_model_id": binding.controller_model_id,
        "profile_name": binding.display_name or binding.binding_id,
        "safety_channels": [ch.model_dump() for ch in binding.safety_channels],
    }


def strip_hardware_from_cell_yaml(
    cell_text: str,
    *,
    default_binding_id: str = "siemens-default",
) -> tuple[str, HardwareBindingSpec]:
    """Strip controller profile and physical IO addresses out of a legacy cell.yaml."""
    raw = yaml.safe_load(cell_text) or {}
    if not isinstance(raw, dict):
        raise TypeError("cell.yaml 必须是 YAML 对象")
    clean = dict(raw)
    profile = {
        str(k): str(v)
        for k, v in (clean.pop("profile", None) or {}).items()
        if v is not None
    }
    io_bindings: dict[str, dict[str, str]] = {}
    signals = clean.get("signals")
    if isinstance(signals, dict):
        new_signals: dict[str, Any] = {}
        for sig_name, sig_spec in signals.items():
            if not isinstance(sig_spec, dict):
                new_signals[sig_name] = sig_spec
                continue
            s_copy = dict(sig_spec)
            entry: dict[str, str] = {}
            for hw_key in ("address", "tag_name", "source_file", "source_row", "data_type"):
                val = s_copy.pop(hw_key, None)
                if val not in (None, ""):
                    entry[hw_key] = str(val)
            if entry.get("address") or entry.get("tag_name"):
                io_bindings[str(sig_name)] = entry
            new_signals[sig_name] = s_copy
        clean["signals"] = new_signals

    cpu = str(profile.get("cpu_type_id") or "")
    controller_model_id = (
        "siemens_s7_1515f" if "1515" in cpu or "F" in cpu.upper() else "siemens_s7_1511"
    )
    binding = HardwareBindingSpec(
        binding_id=default_binding_id,
        display_name=f"提取自 {clean.get('name', default_binding_id)}",
        target="siemens",
        controller_model_id=controller_model_id,
        profile=profile,
        io_bindings=io_bindings,
        safety_channels=[
            SafetyChannelBindingSpec(
                logical_signal="Safety.EStopOk",
                channel_type="HARDWIRED_SAFETY_RELAY",
                physical_address="",
            )
        ],
        opcua=OpcUaBindingSpec(
            endpoint=profile.get("monitor_endpoint", ""),
            address_style="siemens_s7",
            namespace=3,
        ),
    )
    return yaml.safe_dump(clean, allow_unicode=True, sort_keys=False), binding
