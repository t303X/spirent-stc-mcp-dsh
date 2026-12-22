"""Structured inputs for TestCenter's built-in benchmark configurations."""

from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictInt, model_validator

from .traffic_models import TrafficHost


def _reject_bool_or_str(value: object) -> object:
    if isinstance(value, (bool, str)):
        raise ValueError("numeric field must be a number, not boolean or string")
    return value


def _unicast_mac(mac: str) -> bool:
    octets = bytes.fromhex(mac.replace(":", ""))
    return any(octets) and not octets[0] & 1


def _unicast_ip(address: IPv4Address) -> bool:
    return not (
        address.is_unspecified
        or address.is_multicast
        or address.is_loopback
        or address == IPv4Address("255.255.255.255")
    )


Port = Annotated[str, Field(pattern=r"^[1-9]\d*/[1-9]\d*$")]
MAC = Annotated[str, Field(pattern=r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")]
Percent = Annotated[
    float, BeforeValidator(_reject_bool_or_str), Field(gt=0, le=100, allow_inf_nan=False)
]
PositiveInt = Annotated[StrictInt, Field(gt=0)]
FrameSize = Annotated[StrictInt, Field(ge=64, le=16383)]
Direction = Literal["unidirectional", "bidirectional"]


class BenchmarkModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Threshold(BenchmarkModel):
    """User's optional DUT acceptance criterion. Evaluated only with measured results."""
    metric: Literal["throughput_pct", "latency_us", "frame_loss_pct", "burst_frames",
                    "forwarding_fps", "address_count", "learning_fps"]
    comparison: Literal["at_least", "at_most"]
    value: Annotated[float, BeforeValidator(_reject_bool_or_str), Field(ge=0, allow_inf_nan=False)]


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


class Gateway(BenchmarkModel):
    """IPv4 next hop on one transmitting port."""

    ip: IPv4Address
    mac: MAC

    @model_validator(mode="after")
    def unicast(self) -> Gateway:
        if not _unicast_ip(self.ip) or not _unicast_mac(self.mac):
            raise ValueError("Gateway requires unicast IPv4 and MAC addresses")
        return self


class BenchmarkStream(BenchmarkModel):
    """Custom L2 Ethernet/VLAN or IPv4 header for RFC 2544 (IPv6 and L4 ports unsupported)."""

    src_mac: MAC
    dst_mac: MAC
    src_ip: IPv4Address | None = None
    dst_ip: IPv4Address | None = None
    src_gateway: Gateway | None = Field(default=None, description="Next hop on the source port")
    dst_gateway: Gateway | None = Field(default=None, description="Next hop on the reverse path")
    ether_type: str | None = Field(default=None, pattern=r"^[0-9A-Fa-f]{4}$")
    vlan_id: StrictInt | None = Field(default=None, ge=0, le=4094)
    vlan_pcp: StrictInt | None = Field(default=None, ge=0, le=7)

    @model_validator(mode="after")
    def validate_headers(self) -> BenchmarkStream:
        if self.vlan_pcp is not None and self.vlan_id is None:
            raise ValueError("vlan_pcp requires vlan_id")
        if self.vlan_id is not None and self.vlan_pcp is None:
            self.vlan_pcp = 0
        if not _unicast_mac(self.src_mac) or self.dst_mac == "00:00:00:00:00:00":
            raise ValueError("require a nonzero unicast src_mac and nonzero dst_mac")
        if (self.src_ip is None) != (self.dst_ip is None):
            raise ValueError("src_ip and dst_ip must be supplied together")
        for gateway in (self.src_gateway, self.dst_gateway):
            if gateway and (self.src_ip is None or gateway.ip in (self.src_ip, self.dst_ip)):
                raise ValueError("A gateway requires IPv4 endpoints distinct from the next hop")
        if self.src_ip is not None and (
            not _unicast_ip(self.src_ip)
            or self.dst_ip.is_unspecified
            or self.dst_ip.is_loopback
        ):
            raise ValueError("stream IPv4 addresses require unicast src_ip and valid dst_ip")
        if self.ether_type is not None:
            if self.src_ip is not None or int(self.ether_type, 16) < 0x600:
                raise ValueError("ether_type from 0600 applies to Ethernet-only streams")
            self.ether_type = self.ether_type.upper()
        return self


class BenchmarkPorts(BenchmarkModel):
    frame_sizes: list[FrameSize] = Field(
        default=[64, 128, 256, 512, 1024, 1280, 1518], min_length=1, max_length=128
    )
    trials: PositiveInt = 1
    direction: Direction = "unidirectional"
    threshold: Threshold | None = Field(
        default=None, description="Pass criterion retained offline, separate from search bounds."
    )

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
    duration_sec: PositiveInt | None = Field(
        default=None, description="60 seconds by default, 10 for back-to-back"
    )
    search: Search | None = Field(
        default=None, description="Throughput search rates. Minimum resolution_pct is 0.001."
    )
    loads_pct: list[Percent] | None = Field(
        default=None, min_length=1, max_length=128, description="Latency or frame loss loads"
    )
    rate_pct: Percent | None = Field(default=None, description="Back-to-back burst load")
    stream: BenchmarkStream | None = Field(
        default=None,
        description=(
            "Explicit L2 Ethernet/VLAN or IPv4 (src_ip/dst_ip) stream only; IPv6 and L4 ports "
            "are unsupported. For routed traffic supply each transmitting port's gateway."
        ),
    )
    learning: Literal["none", "l2", "l3"] = "none"
    hosts: list[TrafficHost] | None = Field(
        default=None, min_length=2, max_length=2,
        description="Custom l3 only. One IPv4 host per port. Required for one-way routed learning.",
    )

    def _validate_hosts(self, stream: BenchmarkStream) -> None:
        src, dst = self.ports
        endpoints = (
            ("src", src, stream.src_ip, stream.src_mac, stream.src_gateway, stream.dst_ip),
            ("dst", dst, stream.dst_ip, stream.dst_mac, stream.dst_gateway, stream.src_ip),
        )
        if self.hosts is None:
            if stream.src_gateway and not stream.dst_gateway:
                raise ValueError(
                    "One-way routed l3 learning requires both hosts, including the receiving "
                    "host MAC and gateway. Use learning=none only with verified static forwarding."
                )
            # For direct neighbors the opposite host is the ARP target. Routed
            # bidirectional streams already specify both local next hops.
            self.hosts = [
                TrafficHost(port=port, ip_addr=ip, mac_addr=mac,
                            gateway=gw.ip if gw else peer, vlan_id=stream.vlan_id,
                            vlan_user_priority=stream.vlan_pcp)
                for _, port, ip, mac, gw, peer in endpoints
            ]
        by_port = {host.port: host for host in self.hosts}
        if set(by_port) != set(self.ports):
            raise ValueError("Supply one l3 host on each RFC 2544 port")
        for side, port, ip, mac, gateway, peer in endpoints:
            host = by_port[port]
            if host.ip_addr != ip:
                raise ValueError(f"{side} host IPv4 address disagrees with stream")
            if side == "src" or self.direction == "bidirectional" or not stream.src_gateway:
                if host.mac_addr.lower() != mac.lower():
                    raise ValueError(f"{side} host MAC disagrees with stream")
            if gateway and host.gateway != gateway.ip:
                raise ValueError(f"{side} host gateway disagrees with stream")
            if not stream.src_gateway and host.gateway != peer:
                raise ValueError("Direct l3 learning requires each peer as the ARP target")
            subnet = IPv4Network((host.ip_addr, host.prefix_length), strict=False)
            reserved = {subnet.network_address, subnet.broadcast_address}
            if (host.gateway not in subnet or
                    (host.prefix_length < 31 and {ip, host.gateway} & reserved)):
                raise ValueError(f"{side} host and gateway must be usable on-link IPs")
            if host.vlan_id is None and stream.vlan_id is not None:
                host.vlan_id, host.vlan_user_priority = stream.vlan_id, stream.vlan_pcp
            if (host.vlan_id != stream.vlan_id
                    or (host.vlan_user_priority or 0) != (stream.vlan_pcp or 0)):
                raise ValueError(f"{side} host VLAN disagrees with stream")

    @model_validator(mode="after")
    def validate_method(self) -> RFC2544:
        self.validate_ports(self.ports)
        if self.stream and (self.stream.src_gateway or self.stream.dst_gateway):
            if not self.stream.src_gateway or (
                (self.direction == "bidirectional") != bool(self.stream.dst_gateway)
            ):
                raise ValueError("Supply a gateway for each transmitting port only")
        if self.direction == "bidirectional" and self.stream is not None:
            if not _unicast_mac(self.stream.dst_mac):
                raise ValueError("bidirectional RFC 2544 stream requires a unicast dst_mac")
            if self.stream.dst_ip is not None and not _unicast_ip(self.stream.dst_ip):
                raise ValueError("bidirectional RFC 2544 stream requires a unicast dst_ip")
        if self.stream is not None and self.learning == "l3":
            if self.stream.src_ip is None:
                raise ValueError("l3 learning with a custom stream requires IPv4 addresses")
            self._validate_hosts(self.stream)
        elif self.hosts is not None:
            raise ValueError("hosts require a custom stream and learning=l3")
        if self.search is not None and self.test_type != "throughput":
            raise ValueError("search applies to throughput")
        if self.search is not None and self.search.resolution_pct < 0.001:
            raise ValueError(
                "TestCenter 5.18 RFC 2544 requires resolution_pct >= 0.001. "
                "For finer checks use stc_traffic with a fixed rate_bps."
            )
        if self.loads_pct is not None and self.test_type not in {"latency", "frame_loss"}:
            raise ValueError("loads_pct applies to latency and frame_loss")
        if self.rate_pct is not None and self.test_type != "back_to_back":
            raise ValueError("rate_pct applies to back_to_back")

        if self.duration_sec is None:
            self.duration_sec = 10 if self.test_type == "back_to_back" else 60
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
    mac_count: StrictInt = Field(default=1, ge=1, le=16777216,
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
        min_length=2,
        description="Active ports (test then learning for MAC tests), optional monitor",
    )
    topology: Literal["pair", "mesh", "backbone"] = "pair"
    monitor_port: Port | None = Field(
        default=None,
        description="Dedicated monitor included in ports. Pair defaults to its third port.",
    )
    duration_sec: PositiveInt | None = Field(default=None, description="Forwarding trial duration")
    search: Search | None = Field(default=None, description="Forwarding search rates")
    loads_pct: list[Percent] | None = Field(
        default=None, min_length=1, max_length=128, description="Max forwarding offered loads"
    )
    address_count: AddressCount | None = Field(
        default=None, description="addr_caching only: count bounds and fixed learning_rate_fps"
    )
    learning_rate: LearningRate | None = Field(
        default=None, description="addr_learning only: learning rate bounds and fixed mac_count"
    )

    @model_validator(mode="after")
    def validate_method(self) -> RFC2889:
        self.validate_ports(self.ports)
        if self.topology == "pair" and len(self.ports) == 3 and self.monitor_port is None:
            self.monitor_port = self.ports[2]
        if self.monitor_port is not None and self.monitor_port not in self.ports:
            raise ValueError("monitor_port must be included in ports")
        active_count = len(self.ports) - (self.monitor_port is not None)
        if self.topology == "pair" and active_count != 2:
            raise ValueError("pair requires two active ports and at most one monitor")
        if self.topology != "pair" and active_count < 2:
            raise ValueError(f"{self.topology} requires at least two active ports")
        if self.topology != "pair" and self.test_type in {"addr_caching", "addr_learning"}:
            raise ValueError("address caching and learning require pair topology")
        if (
            self.direction != "unidirectional"
            and self.test_type in {"addr_caching", "addr_learning"}
        ):
            raise ValueError("address caching and learning require unidirectional traffic")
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
