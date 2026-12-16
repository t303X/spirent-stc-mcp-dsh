"""Structured inputs for offline TestCenter HLT traffic and protocol configuration."""

from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network, IPv6Address
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    RootModel,
    StrictBool,
    Tag,
    field_validator,
    model_validator,
)

Port = Annotated[str, Field(pattern=r"^[1-9][0-9]*/[1-9][0-9]*$")]
Mac = Annotated[str, Field(pattern=r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")]
PositiveInteger = Annotated[int, Field(strict=True, gt=0)]
TransportPort = Annotated[int, Field(strict=True, ge=0, le=65535)]
Expectation = dict[Port, Literal["receive", "silent"]]
_BROADCAST_MAC = "ff:ff:ff:ff:ff:ff"
_LIMITED_BROADCAST = IPv4Address("255.255.255.255")


def _unicast_mac(mac: str) -> bool:
    octets = bytes.fromhex(mac.replace(":", ""))
    return any(octets) and not octets[0] & 1


def _unicast_ip(address: IPv4Address | IPv6Address) -> bool:
    if address.is_unspecified or address.is_multicast or address.is_loopback:
        return False
    if isinstance(address, IPv6Address):
        return address.scope_id is None and address.ipv4_mapped is None
    return address != _LIMITED_BROADCAST


def _multicast_mac(address: IPv4Address | IPv6Address) -> str:
    if isinstance(address, IPv4Address):
        return "01:00:5e:" + (int(address) & 0x7FFFFF).to_bytes(3, "big").hex(":")
    return "33:33:" + address.packed[-4:].hex(":")


class Stream(BaseModel):
    """One raw Ethernet stream with explicit expected receiving ports."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    tx_port: Port
    rx_ports: list[Port] = Field(
        description="Expected receiving ports. Use [] for expected full drop.",
    )
    name: str | None = Field(default=None, min_length=1, max_length=80, pattern=r"^[ -~]+$")
    frame_size: int = Field(strict=True, ge=64, le=16383)
    rate_pps: PositiveInteger | None = None
    rate_percent: float | None = Field(default=None, strict=True, gt=0, le=100)
    rate_bps: PositiveInteger | None = None
    mac_src: Mac
    mac_dst: Mac | None = Field(
        default=None,
        description="Destination MAC; optional when gateway is set for ARP MAC resolution.",
    )
    vlan_id: int | None = Field(default=None, strict=True, ge=0, le=4094)
    vlan_user_priority: int | None = Field(default=None, strict=True, ge=0, le=7)
    ether_type: str | None = Field(default=None, pattern=r"^(?:0[xX])?[0-9A-Fa-f]{4}$")
    l3_protocol: Literal["ipv4", "ipv6"] | None = None
    ip_src_addr: IPv4Address | None = None
    ip_dst_addr: IPv4Address | None = None
    ip_dst_prefix_length: int | None = Field(
        default=None, strict=True, ge=1, le=30,
        description="Destination subnet prefix length for IPv4 directed broadcast.",
    )
    gateway: IPv4Address | None = Field(
        default=None,
        description="IPv4 next-hop gateway for ARP destination MAC resolution.",
    )
    ipv6_src_addr: IPv6Address | None = None
    ipv6_dst_addr: IPv6Address | None = None
    ip_dscp: int | None = Field(default=None, strict=True, ge=0, le=63)
    l4_protocol: Literal["tcp", "udp"] | None = None
    tcp_src_port: TransportPort | None = None
    tcp_dst_port: TransportPort | None = None
    udp_src_port: TransportPort | None = None
    udp_dst_port: TransportPort | None = None

    @field_validator("ether_type")
    @classmethod
    def valid_ether_type(cls, value: str | None) -> str | None:
        """Use the four hex digits required by the vendor EtherType option."""
        if value is None:
            return None
        if int(value, 16) < 0x0600:
            raise ValueError("ether_type must be at least 0600")
        return value[-4:].upper()

    @model_validator(mode="after")
    def validate_stream(self) -> Stream:
        """Require consistent endpoints, encap, addresses, and fixed frame length."""
        if sum(rate is not None for rate in (self.rate_pps, self.rate_percent, self.rate_bps)) != 1:
            raise ValueError("provide exactly one of rate_pps, rate_percent, rate_bps")
        if self.tx_port in self.rx_ports or len(self.rx_ports) != len(set(self.rx_ports)):
            raise ValueError("rx_ports must be distinct and exclude tx_port")
        if self.mac_dst is None and self.gateway is None:
            raise ValueError("mac_dst is required unless gateway is provided")
        if not _unicast_mac(self.mac_src) or (
            self.mac_dst is not None and self.mac_dst == "00:00:00:00:00:00"
        ):
            raise ValueError("require a nonzero unicast source MAC and nonzero destination MAC")
        if len(self.rx_ports) > 1 and (self.mac_dst is None or _unicast_mac(self.mac_dst)):
            raise ValueError("multiple RX ports require a broadcast or multicast destination")
        if self.vlan_user_priority is not None and self.vlan_id is None:
            raise ValueError("vlan_user_priority requires vlan_id")

        minimum = 18 + 4 * (self.vlan_id is not None)
        for protocol, source, destination, header_size in (
            ("ipv4", self.ip_src_addr, self.ip_dst_addr, 20),
            ("ipv6", self.ipv6_src_addr, self.ipv6_dst_addr, 40),
        ):
            if self.l3_protocol == protocol:
                if source is None or not _unicast_ip(source) or destination is None:
                    raise ValueError(f"{protocol} requires a unicast source and a destination IP")
                self._validate_ip_destination(destination)
                minimum += header_size
            elif source is not None or destination is not None:
                raise ValueError(f"{protocol} addresses require l3_protocol={protocol}")
        if self.l3_protocol is not None and self.ether_type is not None:
            raise ValueError("IP streams require automatic EtherType")
        if self.ip_dst_prefix_length is not None and self.l3_protocol != "ipv4":
            raise ValueError("ip_dst_prefix_length requires l3_protocol=ipv4")
        if self.gateway is not None:
            if self.l3_protocol != "ipv4":
                raise ValueError("gateway requires l3_protocol=ipv4")
            if not _unicast_ip(self.gateway):
                raise ValueError("gateway requires a unicast IPv4 address")
            if self.ip_dst_prefix_length is not None or (
                self.ip_dst_addr is not None and not _unicast_ip(self.ip_dst_addr)
            ):
                raise ValueError("gateway requires a unicast ip_dst_addr")
        if self.ip_dscp is not None and self.l3_protocol != "ipv4":
            raise ValueError("ip_dscp requires l3_protocol=ipv4")

        for protocol, ports, header_size in (
            ("tcp", (self.tcp_src_port, self.tcp_dst_port), 20),
            ("udp", (self.udp_src_port, self.udp_dst_port), 8),
        ):
            if self.l4_protocol == protocol:
                if self.l3_protocol is None or any(port is None for port in ports):
                    raise ValueError(f"{protocol} requires IP and both transport ports")
                minimum += header_size
            elif any(port is not None for port in ports):
                raise ValueError(f"{protocol} ports require l4_protocol={protocol}")
        if self.frame_size < minimum:
            raise ValueError(f"frame_size must be at least {minimum} bytes for these headers")
        return self

    def _validate_ip_destination(self, address: IPv4Address | IPv6Address) -> None:
        mac = (self.mac_dst or "00:00:01:00:00:01").lower()
        prefix = self.ip_dst_prefix_length
        if prefix is not None:
            if not isinstance(address, IPv4Address) or not _unicast_ip(address):
                raise ValueError("ip_dst_prefix_length requires an IPv4 directed broadcast address")
            if address != IPv4Network((address, prefix), strict=False).broadcast_address:
                raise ValueError("ip_dst_addr must be a broadcast address for the supplied prefix")
        if prefix is not None or address == _LIMITED_BROADCAST:
            if mac != _BROADCAST_MAC:
                raise ValueError("IPv4 broadcast requires destination MAC ff:ff:ff:ff:ff:ff")
        elif address.is_multicast and getattr(address, "scope_id", None) is None:
            expected = _multicast_mac(address)
            if mac != expected:
                raise ValueError(f"multicast destination IP requires destination MAC {expected}")
        elif not _unicast_ip(address) or not _unicast_mac(mac):
            raise ValueError("unicast destinations require a unicast destination IP and MAC")


class TrafficHost(BaseModel):
    """One simulated IPv4 host with gateway on a logical port for L3 ARP/ping."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    port: Port
    ip_addr: IPv4Address
    prefix_length: int = Field(default=24, strict=True, ge=1, le=32)
    gateway: IPv4Address
    mac_addr: Mac
    vlan_id: int | None = Field(default=None, strict=True, ge=0, le=4094)
    vlan_user_priority: int | None = Field(default=None, strict=True, ge=0, le=7)
    enable_ping_response: StrictBool | None = None

    @field_validator("ip_addr", "gateway")
    @classmethod
    def unicast_address(cls, address: IPv4Address) -> IPv4Address:
        """Require unicast IPv4 addresses for host interface and gateway."""
        if not _unicast_ip(address):
            raise ValueError("requires a unicast IPv4 address")
        return address

    @model_validator(mode="after")
    def validate_host(self) -> TrafficHost:
        """Ensure unicast MAC, distinct gateway, and consistent VLAN priority."""
        if not _unicast_mac(self.mac_addr):
            raise ValueError("host mac_addr must be a nonzero unicast MAC")
        if self.ip_addr == self.gateway:
            raise ValueError("host ip_addr and gateway must differ")
        if self.vlan_user_priority is not None and self.vlan_id is None:
            raise ValueError("vlan_user_priority requires vlan_id")
        return self


def _validate_ports(
    ports: list[Port], streams: list[Stream], expect: Expectation | None,
    protocol_ports: set[Port] | None = None,
    host_ports: set[Port] | None = None,
) -> None:
    rx_ports = {port for stream in streams for port in stream.rx_ports}
    tx_ports = {stream.tx_port for stream in streams}
    tx_only = tx_ports - rx_ports
    used = rx_ports | tx_ports
    for protocol_port in protocol_ports or ():
        if (expect or {}).get(protocol_port) == "silent":
            raise ValueError(
                f"expect[{protocol_port}] is a protocol emulation port, not a silent observation "
                "port; omit it from expect"
            )
    for host_port in host_ports or ():
        if (expect or {}).get(host_port) == "silent":
            raise ValueError(
                f"expect[{host_port}] has a configured L3 host, not a silent observation "
                "port; omit it from expect"
            )
    for port, expected in (expect or {}).items():
        if expected == "silent" and port in tx_only:
            raise ValueError(
                f"expect[{port}] is a transmit-only port and must be omitted from expect; "
                "silent is only for observation ports that neither send nor receive traffic"
            )
        if (port in rx_ports) != (expected == "receive"):
            raise ValueError(f"expect[{port}] conflicts with the stream receiving ports")
        used.add(port)
    used.update(protocol_ports or ())
    used.update(host_ports or ())
    if set(ports) != used or len(ports) != len(used):
        raise ValueError("ports must list each referenced slot/port exactly once")


class _TrafficObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    expect: Expectation | None = Field(
        default=None,
        description=(
            "Planned outcome keyed by logical port. Use 'receive' for a port listed in a "
            "stream's rx_ports and 'silent' for an observation or isolation port that neither "
            "sends nor receives traffic. Omit every transmit-only port from expect."
        ),
    )
    duration_sec: float | None = Field(
        default=None, strict=True, gt=0,
        description="Planned duration in seconds for a later live observation of the traffic.",
    )
    max_loss_pct: float | None = Field(
        default=None, strict=True, ge=0, le=100,
        description="Maximum frame loss percentage at expected receivers in a live test.",
    )
    max_latency_us: float | None = Field(
        default=None, strict=True, ge=0,
        description=(
            "Upper limit in microseconds on each receiving stream's measured maximum latency. "
            "Applies independently of loss_scope."
        ),
    )
    loss_scope: Literal["per_stream", "aggregate"] | None = Field(
        default=None,
        description="Apply max_loss_pct per stream and receiver (default) or to all frames.",
    )

    @model_validator(mode="after")
    def validate_stream_thresholds(self):
        if self.loss_scope is not None and self.max_loss_pct is None:
            raise ValueError("loss_scope requires max_loss_pct")
        if not any(stream.rx_ports for stream in self.streams):
            for field in ("max_loss_pct", "max_latency_us"):
                if getattr(self, field) is not None:
                    raise ValueError(f"{field} requires at least one expected receiving port")
        return self


class Traffic(_TrafficObservation):
    """Fixed-length HLT streams on the supplied logical ports."""

    ports: list[Port] = Field(min_length=2)
    streams: list[Stream] = Field(min_length=1)
    prelearn: StrictBool | None = Field(
        default=None,
        description="Live only. Repeat the exact streams for duration_sec before measurement. "
                    "Keep the first counters separately and clear stats before the second run.",
    )
    hosts: list[TrafficHost] | None = Field(
        default=None, max_length=64,
        description="Optional L3 IPv4 hosts on ports for gateway ARP/ping response.",
    )
    arp_resolve: StrictBool | None = Field(
        default=None,
        description=(
            "Live mode: resolve ARP for hosts and gateway streams before traffic starts "
            "(defaults to true when hosts or stream.gateway are configured)."
        ),
    )

    @model_validator(mode="after")
    def validate_ports(self) -> Traffic:
        """Bind every stream, host, and ARP flag to the requested connection scope."""
        seen_hosts: set[tuple[str, IPv4Address]] = set()
        for host in self.hosts or ():
            key = (host.port, host.ip_addr)
            if key in seen_hosts:
                raise ValueError(f"duplicate host IP {host.ip_addr} on port {host.port}")
            seen_hosts.add(key)
        has_arp = bool(self.hosts) or any(stream.gateway is not None for stream in self.streams)
        if self.arp_resolve is True and not has_arp:
            raise ValueError("arp_resolve=true requires hosts or at least one stream with gateway")
        _validate_ports(
            self.ports, self.streams, self.expect,
            host_ports={host.port for host in self.hosts or ()},
        )
        return self


class _ProtocolConfig(_TrafficObservation):
    ports: list[Port] = Field(min_length=1)
    port: Port
    streams: list[Stream] = Field(default_factory=list)
    require_protocol_up: StrictBool | None = Field(
        default=None,
        description="Live mode: require protocol sessions up/bound for PASS (defaults to true).",
    )

    @model_validator(mode="after")
    def validate_ports(self) -> _ProtocolConfig:
        """Bind the protocol and any raw traffic to the same local configuration."""
        if not self.streams and (self.expect is not None or self.duration_sec is not None):
            raise ValueError("traffic observation criteria require at least one stream")
        _validate_ports(self.ports, self.streams, self.expect, {self.port})
        return self


class _BgpFields(BaseModel):
    """Shared BGP IPv4 unicast peer parameters."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    protocol: Literal["bgp"]
    local_as: int = Field(strict=True, ge=1, le=65535)
    remote_as: int = Field(strict=True, ge=1, le=65535)
    local_ip_addr: IPv4Address
    remote_ip_addr: IPv4Address
    next_hop_ip: IPv4Address
    netmask: int = Field(strict=True, ge=1, le=32)
    local_router_id: IPv4Address

    @field_validator("local_ip_addr", "remote_ip_addr", "next_hop_ip", "local_router_id")
    @classmethod
    def unicast_address(cls, address: IPv4Address) -> IPv4Address:
        """Require routable address forms for the BGP configuration."""
        if not _unicast_ip(address):
            raise ValueError("requires a unicast IPv4 address")
        return address


class _OspfFields(BaseModel):
    """Shared OSPFv2 router parameters."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    protocol: Literal["ospf"]
    intf_ip_addr: IPv4Address
    gateway_ip_addr: IPv4Address
    intf_prefix_length: int = Field(strict=True, ge=1, le=32)
    router_id: IPv4Address
    area_id: IPv4Address
    network_type: Literal["broadcast", "ptop", "native"]

    @field_validator("intf_ip_addr", "gateway_ip_addr", "router_id")
    @classmethod
    def unicast_address(cls, address: IPv4Address) -> IPv4Address:
        """Require unicast addresses for the OSPF interface, gateway, and router ID."""
        if not _unicast_ip(address):
            raise ValueError("requires a unicast IPv4 address")
        return address


class _DhcpFields(BaseModel):
    """Shared untagged DHCPv4 client group parameters."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    protocol: Literal["dhcp"]
    mac_addr: Mac
    num_sessions: int = Field(strict=True, ge=1, le=65536)
    request_rate: int = Field(strict=True, ge=1, le=10000)
    release_rate: int = Field(strict=True, ge=1, le=10000)

    @model_validator(mode="after")
    def validate_mac_range(self) -> _DhcpFields:
        """Keep every incremented client address within the unicast range."""
        low_bits = int(self.mac_addr[3:].replace(":", ""), 16)
        if not _unicast_mac(self.mac_addr) or low_bits + self.num_sessions > 1 << 40:
            raise ValueError("DHCP client addresses must stay within one unicast MAC range")
        return self


class Bgp(_ProtocolConfig, _BgpFields):
    """One BGP IPv4 unicast peer with a two-byte local and remote AS."""


class Ospf(_ProtocolConfig, _OspfFields):
    """One OSPFv2 router with an explicit interface and network type."""


class Dhcp(_ProtocolConfig, _DhcpFields):
    """One untagged DHCPv4 client group with incrementing MAC addresses."""


class BgpSession(_BgpFields):
    """One BGP session entry inside a multi-port protocol request."""

    port: Port


class OspfSession(_OspfFields):
    """One OSPFv2 session entry inside a multi-port protocol request."""

    port: Port


class DhcpSession(_DhcpFields):
    """One DHCPv4 client group entry inside a multi-port protocol request."""

    port: Port


ProtocolSession = Annotated[BgpSession | OspfSession | DhcpSession, Field(discriminator="protocol")]


class MultiProtocol(_TrafficObservation):
    """Multiple BGP, OSPFv2, or DHCPv4 port sessions with optional raw traffic streams."""

    ports: list[Port] = Field(min_length=1)
    sessions: list[ProtocolSession] = Field(min_length=1, max_length=64)
    streams: list[Stream] = Field(default_factory=list)
    require_protocol_up: StrictBool | None = Field(
        default=None,
        description=(
            "Live mode: require all protocol sessions up/bound for PASS (defaults to true)."
        ),
    )

    @model_validator(mode="after")
    def validate_ports(self) -> MultiProtocol:
        """Bind every protocol session, stream, and observation port to the connection scope."""
        if not self.streams and (self.expect is not None or self.duration_sec is not None):
            raise ValueError("traffic observation criteria require at least one stream")
        seen: set[tuple[str, str]] = set()
        for session in self.sessions:
            key = (session.port, session.protocol)
            if key in seen:
                raise ValueError(f"duplicate {session.protocol} session on port {session.port}")
            seen.add(key)
        _validate_ports(
            self.ports, self.streams, self.expect, {session.port for session in self.sessions},
        )
        return self


def _protocol_choice(value: object) -> str:
    if isinstance(value, dict):
        if "sessions" in value and "protocol" not in value:
            return "multi"
        return str(value.get("protocol", ""))
    if hasattr(value, "sessions"):
        return "multi"
    return str(getattr(value, "protocol", ""))


ProtocolChoice = Annotated[
    Annotated[Bgp, Tag("bgp")]
    | Annotated[Ospf, Tag("ospf")]
    | Annotated[Dhcp, Tag("dhcp")]
    | Annotated[MultiProtocol, Tag("multi")],
    Discriminator(_protocol_choice),
]


class Protocol(RootModel[ProtocolChoice]):
    """Choose a single-port or multi-port protocol emulation configuration."""

    @property
    def ports(self) -> list[Port]:
        """Expose logical port order to the common HLT session driver."""
        return self.root.ports
