"""Structured inputs for TestCenter's built-in benchmark configurations."""

from __future__ import annotations

from ipaddress import IPv4Address
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Port = Annotated[str, Field(pattern=r"^[1-9]\d*/[1-9]\d*$")]
MAC = Annotated[str, Field(pattern=r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")]
Percent = Annotated[float, Field(gt=0, le=100)]
PositiveInt = Annotated[int, Field(gt=0)]
FrameSize = Annotated[int, Field(ge=64, le=16383)]
Direction = Literal["unidirectional", "bidirectional"]


class BenchmarkModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Threshold(BenchmarkModel):
    """User's optional DUT acceptance criterion. Evaluated only with measured results."""
    metric: Literal["throughput_pct", "latency_us", "frame_loss_pct", "burst_frames",
                    "forwarding_fps", "address_count", "learning_fps"]
    comparison: Literal["at_least", "at_most"]
    value: float = Field(ge=0, allow_inf_nan=False)


class Search(BenchmarkModel):
    mode: Literal["binary", "step", "combo"] = "binary"
    min_pct: Percent = 1
    start_pct: Percent = 10
    max_pct: Percent = 100
    resolution_pct: Percent = 1
    step_pct: Percent = 10

    @model_validator(mode="after")
    def validate_range(self) -> Search:
        if not self.min_pct <= self.start_pct <= self.max_pct:
            raise ValueError("search rates must satisfy min_pct <= start_pct <= max_pct")
        return self


class IPv4Stream(BenchmarkModel):
    src_mac: MAC
    dst_mac: MAC
    src_ip: IPv4Address
    dst_ip: IPv4Address
    vlan_id: int | None = Field(default=None, ge=1, le=4094)
    vlan_pcp: int = Field(default=0, ge=0, le=7)

    @model_validator(mode="after")
    def validate_vlan(self) -> IPv4Stream:
        if self.vlan_pcp and self.vlan_id is None:
            raise ValueError("vlan_pcp requires vlan_id")
        return self


class BenchmarkPorts(BenchmarkModel):
    frame_sizes: list[FrameSize] = Field(
        default=[64, 128, 256, 512, 1024, 1280, 1518], min_length=1, max_length=128
    )
    trials: PositiveInt = 1
    direction: Direction = "unidirectional"
    threshold: Threshold | None = None

    def validate_ports(self, ports: list[str]) -> None:
        if len(ports) != len(set(ports)):
            raise ValueError("benchmark ports must be distinct")
        if self.threshold is not None:
            metrics = {"throughput": "throughput_pct", "latency": "latency_us",
                       "frame_loss": "frame_loss_pct", "back_to_back": "burst_frames",
                       "forwarding": "forwarding_fps", "max_forwarding": "forwarding_fps",
                       "addr_caching": "address_count", "addr_learning": "learning_fps"}
            if self.threshold.metric != metrics[self.test_type]:
                raise ValueError(f"Expected threshold metric {metrics[self.test_type]}")


class RFC2544(BenchmarkPorts):
    test_type: Literal["throughput", "latency", "frame_loss", "back_to_back"]
    ports: list[Port] = Field(min_length=2, max_length=2, description="Source, destination")
    duration_sec: PositiveInt = 60
    search: Search | None = Field(default=None, description="Throughput search rates")
    loads_pct: list[Percent] | None = Field(
        default=None, min_length=1, max_length=128, description="Latency or frame loss loads"
    )
    rate_pct: Percent | None = Field(default=None, description="Back-to-back burst load")
    stream: IPv4Stream | None = Field(default=None, description="Supply an IPv4 stream block")

    @model_validator(mode="after")
    def validate_method(self) -> RFC2544:
        self.validate_ports(self.ports)
        if self.stream is not None and self.direction != "unidirectional":
            raise ValueError("A supplied IPv4 stream uses unidirectional traffic")
        if self.search is not None and self.test_type != "throughput":
            raise ValueError("search applies to throughput")
        if self.loads_pct is not None and self.test_type not in {"latency", "frame_loss"}:
            raise ValueError("loads_pct applies to latency and frame_loss")
        if self.rate_pct is not None and self.test_type != "back_to_back":
            raise ValueError("rate_pct applies to back_to_back")

        if self.test_type == "throughput" and self.search is None:
            self.search = Search()
        if self.test_type == "latency" and self.loads_pct is None:
            self.loads_pct = [10, 20, 30, 40, 50]
        if self.test_type == "frame_loss" and self.loads_pct is None:
            self.loads_pct = [100, 90, 80, 70, 60, 50, 40, 30, 20, 10]
        if self.test_type == "back_to_back" and self.rate_pct is None:
            self.rate_pct = 100
        return self


class AddressCount(BenchmarkModel):
    min_count: PositiveInt = 1
    initial_count: PositiveInt = 20480
    max_count: PositiveInt = 65536
    learning_rate_fps: PositiveInt = 1000

    @model_validator(mode="after")
    def validate_range(self) -> AddressCount:
        if not self.min_count <= self.initial_count <= self.max_count:
            raise ValueError("address counts must satisfy min_count <= initial_count <= max_count")
        return self


class LearningRate(BenchmarkModel):
    mac_count: int = Field(default=1, ge=1, le=16777216,
                           description="Number of MAC addresses per transmitting test port")
    min_fps: PositiveInt = Field(default=1488, description="Minimum learning frames per second")
    initial_fps: PositiveInt = Field(default=1488, description="Initial learning frames per second")
    max_fps: PositiveInt = Field(default=14880, description="Maximum learning frames per second")

    @model_validator(mode="after")
    def validate_range(self) -> LearningRate:
        if not self.min_fps <= self.initial_fps <= self.max_fps:
            raise ValueError("learning rates must satisfy min_fps <= initial_fps <= max_fps")
        return self


class RFC2889(BenchmarkPorts):
    test_type: Literal["forwarding", "max_forwarding", "addr_caching", "addr_learning"]
    ports: list[Port] = Field(
        min_length=2, max_length=3, description="Source, destination, optional monitor"
    )
    duration_sec: PositiveInt | None = Field(default=None, description="Forwarding trial duration")
    search: Search | None = Field(default=None, description="Forwarding search rates")
    loads_pct: list[Percent] | None = Field(
        default=None, min_length=1, max_length=128, description="Max forwarding offered loads"
    )
    address_count: AddressCount | None = Field(default=None, description="Address caching bounds")
    learning_rate: LearningRate | None = Field(default=None, description="Address learning bounds")

    @model_validator(mode="after")
    def validate_method(self) -> RFC2889:
        self.validate_ports(self.ports)
        if self.duration_sec is not None and self.test_type not in {"forwarding", "max_forwarding"}:
            raise ValueError("duration_sec applies to forwarding and max_forwarding")
        for field, method in (
            ("search", "forwarding"),
            ("loads_pct", "max_forwarding"),
            ("address_count", "addr_caching"),
            ("learning_rate", "addr_learning"),
        ):
            if getattr(self, field) is not None and self.test_type != method:
                raise ValueError(f"{field} applies to {method}")

        if self.test_type in {"forwarding", "max_forwarding"} and self.duration_sec is None:
            self.duration_sec = 30
        if self.test_type == "forwarding" and self.search is None:
            self.search = Search(start_pct=10)
        if self.test_type == "max_forwarding" and self.loads_pct is None:
            self.loads_pct = [10, 20, 30, 40, 50]
        if self.test_type == "addr_caching" and self.address_count is None:
            self.address_count = AddressCount()
        if self.test_type == "addr_learning" and self.learning_rate is None:
            self.learning_rate = LearningRate()
        return self
