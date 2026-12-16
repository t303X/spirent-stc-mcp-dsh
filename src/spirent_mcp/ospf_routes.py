"""Common IPv4 addressing for the OSPFv2 data-plane tests."""
from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .traffic_models import OspfSession, Port


class OspfRoutes(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    ports: list[Port] = Field(
        min_length=2, max_length=3, description="Ingress, primary egress, optional backup egress"
    )
    sessions: list[OspfSession] = Field(
        min_length=2, max_length=3, description="One OSPFv2 adjacency per port in port order"
    )
    prefix_start: IPv4Address
    prefix_length: int = Field(strict=True, ge=1, le=32)
    route_count: int = Field(strict=True, ge=1, le=65535)
    frame_size: int = Field(strict=True, ge=64, le=16383)

    @model_validator(mode="after")
    def validate_routes(self) -> OspfRoutes:
        if self.ports != [s.port for s in self.sessions] or len(set(self.ports)) != len(self.ports):
            raise ValueError("OSPF session ports must match distinct ports in the supplied order")
        if len({s.router_id for s in self.sessions}) != len(self.sessions):
            raise ValueError("Distinct OSPF router IDs required")
        block = IPv4Network((self.prefix_start, self.prefix_length))
        low = int(self.prefix_start)
        high = low + self.route_count * block.num_addresses - 1
        if low < 1 << 24 or high >= 224 << 24 or (low < 128 << 24 and high >= 127 << 24):
            raise ValueError("Advertised range must consist of unicast IPv4 prefixes")
        links: list[IPv4Network] = []
        for s in self.sessions:
            link = IPv4Network((s.intf_ip_addr, s.intf_prefix_length), strict=False)
            if s.gateway_ip_addr not in link or s.gateway_ip_addr == s.intf_ip_addr:
                raise ValueError("OSPF gateway must be a distinct address on the interface subnet")
            if link.prefixlen < 31 and {s.gateway_ip_addr, s.intf_ip_addr}.intersection(
                (link.network_address, link.broadcast_address)
            ):
                raise ValueError("OSPF link requires host addresses")
            if any(link.overlaps(other) for other in links):
                raise ValueError("OSPF link subnets must be disjoint")
            if low <= int(link.broadcast_address) and high >= int(link.network_address):
                raise ValueError("Advertised prefixes overlap an OSPF interface subnet")
            links.append(link)
        return self
