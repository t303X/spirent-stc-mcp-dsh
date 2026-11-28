"""Structured inputs for offline TestCenter HLT traffic and protocol configuration."""

from __future__ import annotations

from ipaddress import IPv4Address, IPv6Address
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, field_validator, model_validator

Port = Annotated[str, Field(pattern=r"^[1-9][0-9]*/[1-9][0-9]*$")]
Mac = Annotated[str, Field(pattern=r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")]
PositiveInteger = Annotated[int, Field(strict=True, gt=0)]
TransportPort = Annotated[int, Field(strict=True, ge=0, le=65535)]
Expectation = dict[Port, Literal["receive", "silent"]]


def _unicast_mac(mac: str) -> bool:
    octets = bytes.fromhex(mac.replace(":", ""))
    return any(octets) and not octets[0] & 1


def _unicast_ip(address: IPv4Address | IPv6Address) -> bool:
    if address.is_unspecified or address.is_multicast or address.is_loopback:
        return False
    if isinstance(address, IPv6Address):
        return address.scope_id is None and address.ipv4_mapped is None
    return address != IPv4Address("255.255.255.255")


class Stream(BaseModel):
    """One raw Ethernet stream with explicit expected receiving ports."""

    model_config = ConfigDict(extra="forbid")

    tx_port: Port
    rx_ports: list[Port] = Field(min_length=1)
    name: str | None = Field(default=None, min_length=1, max_length=80, pattern=r"^[ -~]+$")
    frame_size: int = Field(strict=True, ge=64, le=16383)
    rate_pps: PositiveInteger | None = None
    rate_percent: float | None = Field(default=None, strict=True, gt=0, le=100)
    rate_bps: PositiveInteger | None = None
    mac_src: Mac
    mac_dst: Mac
    vlan_id: int | None = Field(default=None, strict=True, ge=0, le=4094)
    vlan_user_priority: int | None = Field(default=None, strict=True, ge=0, le=7)
    ether_type: str | None = Field(default=None, pattern=r"^(?:0[xX])?[0-9A-Fa-f]{4}$")
    l3_protocol: Literal["ipv4", "ipv6"] | None = None
    ip_src_addr: IPv4Address | None = None
    ip_dst_addr: IPv4Address | None = None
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
        if not _unicast_mac(self.mac_src) or self.mac_dst == "00:00:00:00:00:00":
            raise ValueError("require a nonzero unicast source MAC and nonzero destination MAC")
        if len(self.rx_ports) > 1 and _unicast_mac(self.mac_dst):
            raise ValueError("multiple RX ports require a broadcast or multicast destination")
        if self.vlan_user_priority is not None and self.vlan_id is None:
            raise ValueError("vlan_user_priority requires vlan_id")

        minimum = 18 + 4 * (self.vlan_id is not None)
        for protocol, addresses, header_size in (
            ("ipv4", (self.ip_src_addr, self.ip_dst_addr), 20),
            ("ipv6", (self.ipv6_src_addr, self.ipv6_dst_addr), 40),
        ):
            if self.l3_protocol == protocol:
                if any(address is None or not _unicast_ip(address) for address in addresses):
                    raise ValueError(f"{protocol} requires both unicast source and destination IPs")
                minimum += header_size
            elif any(address is not None for address in addresses):
                raise ValueError(f"{protocol} addresses require l3_protocol={protocol}")
        if self.l3_protocol is not None and (
            self.ether_type is not None or not _unicast_mac(self.mac_dst)
        ):
            raise ValueError("IP streams require a unicast destination MAC and automatic EtherType")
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


def _validate_ports(
    ports: list[Port], streams: list[Stream], expect: Expectation | None,
    protocol_port: Port | None = None,
) -> None:
    rx_ports = {port for stream in streams for port in stream.rx_ports}
    used = rx_ports | {stream.tx_port for stream in streams}
    for port, expected in (expect or {}).items():
        if (port in rx_ports) != (expected == "receive"):
            raise ValueError(f"expect[{port}] conflicts with the stream receiving ports")
        used.add(port)
    if protocol_port is not None:
        used.add(protocol_port)
    if set(ports) != used or len(ports) != len(used):
        raise ValueError("ports must list each referenced slot/port exactly once")


class _TrafficObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expect: Expectation | None = Field(
        default=None, description="Planned receive or silent outcome by logical port.",
    )
    duration_sec: float | None = Field(
        default=None, strict=True, gt=0,
        description="Planned duration in seconds for a later live observation of the traffic.",
    )


class Traffic(_TrafficObservation):
    """Fixed-length HLT streams on the supplied logical ports."""

    ports: list[Port] = Field(min_length=2)
    streams: list[Stream] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_ports(self) -> Traffic:
        """Bind every stream to exactly the requested connection scope."""
        _validate_ports(self.ports, self.streams, self.expect)
        return self


class _ProtocolConfig(_TrafficObservation):
    ports: list[Port] = Field(min_length=1)
    port: Port
    streams: list[Stream] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_ports(self) -> _ProtocolConfig:
        """Bind the protocol and any raw traffic to the same local configuration."""
        if not self.streams and (self.expect or self.duration_sec is not None):
            raise ValueError("traffic observation criteria require at least one stream")
        _validate_ports(self.ports, self.streams, self.expect, self.port)
        return self


class Bgp(_ProtocolConfig):
    """One BGP IPv4 unicast peer with a two-byte local and remote AS."""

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


class Ospf(_ProtocolConfig):
    """One OSPFv2 router with an explicit interface and network type."""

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


class Dhcp(_ProtocolConfig):
    """One untagged DHCPv4 client group with incrementing MAC addresses."""

    protocol: Literal["dhcp"]
    mac_addr: Mac
    num_sessions: int = Field(strict=True, ge=1, le=65536)
    request_rate: int = Field(strict=True, ge=1, le=10000)
    release_rate: int = Field(strict=True, ge=1, le=10000)

    @model_validator(mode="after")
    def validate_mac_range(self) -> Dhcp:
        """Keep every incremented client address within the unicast range."""
        low_bits = int(self.mac_addr[3:].replace(":", ""), 16)
        if not _unicast_mac(self.mac_addr) or low_bits + self.num_sessions > 1 << 40:
            raise ValueError("DHCP client addresses must stay within one unicast MAC range")
        return self


class Protocol(RootModel[Annotated[Bgp | Ospf | Dhcp, Field(discriminator="protocol")]]):
    """Choose one of the supported protocol configurations by name."""

    @property
    def ports(self) -> list[Port]:
        """Expose logical port order to the common HLT session driver."""
        return self.root.ports
