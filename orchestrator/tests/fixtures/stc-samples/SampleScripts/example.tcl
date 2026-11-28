# Synthetic offline index fixture: Project Port StreamBlock OSPF capture
# Purpose: Illustrates a project with OSPF router and stream blocks
set project [stc::create Project]
set port [stc::create Port -under $project]
set ospf [stc::create OspfRouterConfig -under $port]
stc::apply
